import subprocess
import threading
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000

# PortAudio's init/teardown is process-global, and sd._terminate() invalidates
# every open stream. Since the transcription queue lets a new recording start
# while the previous recorder is still closing on another thread, those two
# must never overlap — re-initializing underneath a closing stream is a
# use-after-free, not just an error. Everything that touches the global state
# or a stream handle takes this lock.
_pa_lock = threading.RLock()

# Closing a stream normally takes ~110ms. CoreAudio can deadlock inside the
# close (seen when the input device changes at the wrong moment): the call
# never returns and the thread that made it is lost. So streams are closed on
# a helper thread, and whoever waits gives up after STOP_TIMEOUT. The audio
# captured so far is already in memory and is kept.
STOP_TIMEOUT = 5.0
# How long a start waits for the lock before treating the audio system as
# stuck. Never block the caller (often the main thread) indefinitely.
LOCK_TIMEOUT = 5.0
STUCK_MESSAGE = (
    "The Mac's audio system stopped responding while closing the microphone. "
    "Your last recording was kept. Quit vlow and open it again to record."
)

_stuck = False  # once a close has hung, PortAudio is not touched again


class AudioStuck(RuntimeError):
    """The audio system hung in an earlier close; a new stream cannot open
    until vlow is restarted."""


def is_stuck() -> bool:
    return _stuck


def _mark_stuck(what: str) -> None:
    global _stuck
    _stuck = True
    print(f"[audio] {what} did not return within {STOP_TIMEOUT:.0f}s; "
          "audio system marked stuck", flush=True)


def ensure_usable() -> None:
    """Raise AudioStuck if an earlier close hung."""
    if _stuck:
        raise AudioStuck(STUCK_MESSAGE)


def close_stream(stream, timeout: float | None = None) -> bool:
    """Stop and close a sounddevice stream without risking the caller.

    Runs on a helper thread under _pa_lock. Returns True when the stream is
    closed, False when the close hung (the helper thread is then abandoned and
    the audio system is marked stuck). An error raised by the close itself is
    re-raised here."""
    timeout = STOP_TIMEOUT if timeout is None else timeout
    done = threading.Event()
    errors: list[BaseException] = []

    def run() -> None:
        try:
            with _pa_lock:
                stream.stop()
                stream.close()
        except BaseException as e:
            errors.append(e)
        finally:
            done.set()

    threading.Thread(target=run, name="vlow-audio-close", daemon=True).start()
    if not done.wait(timeout):
        _mark_stuck("closing the microphone")
        return False
    if errors:
        raise errors[0]
    return True


def refresh_devices() -> None:
    """Re-init PortAudio so newly-attached devices (e.g. just-connected
    Bluetooth headsets) show up. sounddevice's device list is otherwise
    a snapshot taken at first import. Does nothing when the audio system is
    stuck or its lock cannot be had in time."""
    if _stuck:
        return
    if not _pa_lock.acquire(timeout=LOCK_TIMEOUT):
        print("[audio] refresh skipped: audio lock busy", flush=True)
        return
    try:
        sd._terminate()
        sd._initialize()
    except Exception as e:
        print(f"[audio] refresh failed: {e}", flush=True)
    finally:
        _pa_lock.release()


def prepare_input() -> None:
    """Before opening an input stream: refuse if stuck, else re-scan devices."""
    ensure_usable()
    refresh_devices()


def list_input_devices() -> list[dict]:
    """Return all currently-visible input devices.

    Each entry: {'index': int, 'name': str, 'is_default': bool}.
    Calls refresh_devices() first so a freshly-plugged mic shows up.
    Empty when the audio system is stuck (querying it could hang too).
    """
    if _stuck:
        return []
    refresh_devices()
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = None
    out: list[dict] = []
    for i, d in enumerate(sd.query_devices()):
        if d.get("max_input_channels", 0) > 0:
            out.append({
                "index": i,
                "name": d["name"],
                "is_default": (i == default_in),
            })
    return out


def default_input_name() -> str:
    """Best-effort human-readable name for the current default input."""
    if _stuck:
        return "unknown"
    try:
        return sd.query_devices(kind="input")["name"]
    except Exception:
        return "unknown"


class Recorder:
    def __init__(
        self,
        device: int | None = None,
        on_level: "callable | None" = None,
    ) -> None:
        """device=None → follow whatever PortAudio reports as the default at
        start() time. Any int → that explicit device index.

        on_level, if given, is called from the audio callback thread with the
        RMS level (0.0–1.0) of each captured chunk."""
        self._device = device
        self._on_level = on_level
        self._chunks: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None

    def start(self) -> None:
        # Re-scan first so the BT mic that connected after launch is usable.
        # Held across the open: a concurrent stop() must finish closing before
        # refresh_devices() can terminate PortAudio.
        ensure_usable()
        if not _pa_lock.acquire(timeout=LOCK_TIMEOUT):
            raise AudioStuck(STUCK_MESSAGE)
        try:
            refresh_devices()
            self._chunks = []
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                callback=self._cb,
                device=self._device,
            )
            self._stream.start()
        finally:
            _pa_lock.release()

    def _cb(self, indata, frames, time_info, status) -> None:
        self._chunks.append(indata.copy())
        if self._on_level is not None:
            try:
                self._on_level(float(np.sqrt(np.mean(np.square(indata)))))
            except Exception:
                pass  # never let a UI hiccup break capture

    def snapshot(self) -> np.ndarray:
        """Everything captured so far, without stopping the stream. Safe to
        call from any thread while the audio callback keeps appending (used
        by the SIGTERM emergency save)."""
        chunks = list(self._chunks)
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).flatten().astype(np.float32)

    def stop(self) -> np.ndarray:
        if self._stream is None:
            return np.zeros(0, dtype=np.float32)
        stream, self._stream = self._stream, None
        close_stream(stream)  # a hang returns after STOP_TIMEOUT; the audio stays
        return self.snapshot()


def load_file(path: str | Path) -> np.ndarray:
    """Decode an audio file to the same 16 kHz mono float32 the Recorder
    produces, so every backend can take it unchanged.

    ffmpeg does the decoding, which is what makes `vlow transcribe` accept
    anything from .wav to .m4a to the audio track of a video file.
    """
    src = Path(path).expanduser()
    if not src.exists():
        raise FileNotFoundError(f"no such file: {src}")
    cmd = [
        "ffmpeg", "-nostdin", "-threads", "0", "-i", str(src),
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le",
        "-ar", str(SAMPLE_RATE), "-",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True).stdout
    except FileNotFoundError as e:
        raise RuntimeError(
            "ffmpeg not found — install it with 'brew install ffmpeg'"
        ) from e
    except subprocess.CalledProcessError as e:
        tail = e.stderr.decode(errors="replace").strip().splitlines()[-1:]
        raise RuntimeError(f"ffmpeg failed on {src.name}: {' '.join(tail)}") from e
    # s16le → float32 in [-1, 1], the range the models expect.
    return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0
