"""Meeting mode: record a conversation in the room, transcribe it later with
speakers told apart.

A meeting starts as an ordinary recording (double tap) and is turned into a
meeting by a third tap right after. From then on:

- MeetingWriter moves the captured audio to a WAV file every few seconds, so
  a crash or a quit loses at most those seconds, and memory stays flat over
  an hour.
- On stop, the meeting goes into a small waiting list (one JSON file each in
  vlow's support folder) and is transcribed with AssemblyAI, speakers labelled
  and, if set, named (transcribe_speakers), with known_words as keyterms. The
  Markdown goes to meetings_dir, the audio to its `audio` subfolder; the
  folder is created at the first meeting.
- Offline, or when the transcription fails, the meeting stays in the list and
  is tried again later and at the next launch. Nothing is pasted.

A meeting entered while recording ("recording" in its JSON) whose app died
counts as finished at the next launch: the WAV on disk is valid up to its
last write.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import wave
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

from .config import AAI_REGIONS, aai_region, load

SAMPLE_RATE = 16000
SPILL_EVERY_SEC = 2.0
# After this many failed runs in a row while AssemblyAI was reachable, a
# meeting counts as failed: from then on it is tried at each launch and every
# RETRY_FAILED_SEC. Still failing after GIVE_UP_DAYS, it stops and waits for
# the person (one menu line with the cause, click to retry).
MAX_ATTEMPTS = 3
RETRY_FAILED_SEC = 3 * 3600
GIVE_UP_DAYS = 3

SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "vlow"
WAITING_DIR = SUPPORT_DIR / "meetings"


def meetings_dir() -> Path:
    """Where meeting transcripts go (config `meetings_dir`); the audio goes to
    its `audio` subfolder."""
    raw = str(load().get("meetings_dir") or "~/Transcriptions")
    return Path(raw).expanduser()


def name_speakers() -> bool:
    return load().get("meeting_name_speakers", True) is not False


def has_key() -> bool:
    """Meetings need AssemblyAI: speakers are told apart only there."""
    import os

    load()  # mirrors config.toml's key into the environment
    return bool(os.environ.get("ASSEMBLYAI_API_KEY"))


def new_paths(when: datetime | None = None, folder: Path | None = None) -> tuple[Path, Path]:
    """Audio and Markdown paths for a meeting starting now, named
    YYMMDD_HHMM_meeting, never overwriting an earlier one."""
    when = when or datetime.now()
    folder = folder or meetings_dir()
    base = when.strftime("%y%m%d_%H%M") + "_meeting"
    n = 1
    while True:
        stem = base if n == 1 else f"{base}-{n}"
        audio, md = folder / "audio" / f"{stem}.wav", folder / f"{stem}.md"
        if not audio.exists() and not md.exists():
            return audio, md
        n += 1


# ── recording to disk ───────────────────────────────────────────────────


class MeetingWriter:
    """Moves a Recorder's captured chunks into a 16 kHz mono PCM16 WAV.

    The audio callback appends to `chunks` on its own thread; the writer
    takes everything before a snapshot length and deletes exactly that from
    the front of the list (both list operations are atomic), so chunks
    appended meanwhile stay for the next round. Python's wave module patches
    the header on every write, so the file is valid between writes."""

    def __init__(self, chunks: list, path: Path) -> None:
        self._chunks = chunks
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Only the owner reads a meeting, whatever the folder's permissions.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        self._fh = os.fdopen(fd, "wb")
        self._wav = wave.open(self._fh, "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(SAMPLE_RATE)
        self._frames = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="vlow-meeting-writer", daemon=True)
        self._thread.start()

    @property
    def seconds(self) -> float:
        return self._frames / SAMPLE_RATE

    def _loop(self) -> None:
        while not self._stop.wait(SPILL_EVERY_SEC):
            try:
                self.spill()
            except Exception as e:  # keep recording; the next round retries
                print(f"[meeting] writing audio failed: {e!r}", flush=True)

    def spill(self) -> None:
        with self._lock:
            if self._wav is None:
                return
            n = len(self._chunks)
            if not n:
                return
            taken = self._chunks[:n]
            del self._chunks[:n]
            audio = np.concatenate(taken).flatten()
            pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
            self._wav.writeframes(pcm.tobytes())
            self._frames += pcm.size

    def take_back(self) -> np.ndarray:
        """Undo: close the file, delete it, and return its audio as the
        Recorder's float32 (n, 1) chunk, to put back in front of the chunks
        recorded since."""
        self.close()
        with wave.open(str(self.path), "rb") as f:
            pcm = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
        self.path.unlink(missing_ok=True)
        return (pcm.astype(np.float32) / 32767).reshape(-1, 1)

    def close(self) -> Path:
        """Write what is left and close the file. Safe to call twice."""
        self._stop.set()
        self.spill()
        with self._lock:
            if self._wav is not None:
                self._wav.close()  # does not close a file object it was given
                self._fh.close()
                self._wav = None
        return self.path


# ── the waiting list ────────────────────────────────────────────────────


@dataclass
class Waiting:
    audio: str
    markdown: str
    started: str
    state: str = "recording"  # recording | waiting | failed
    attempts: int = 0
    last_error: str = ""
    seconds: float = 0.0
    id: str = field(default="")
    # AssemblyAI's transcript id once the audio is there: a retry picks the
    # transcript up by it instead of uploading the meeting again.
    remote_id: str = ""
    failed_since: str = ""  # when it first counted as failed
    last_try: str = ""
    needs_you: bool = False  # retried for GIVE_UP_DAYS, now waits for a click

    def file(self) -> Path:
        return WAITING_DIR / f"{self.id}.json"

    def save(self) -> None:
        WAITING_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.file().with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=1))
        tmp.chmod(0o600)
        tmp.replace(self.file())

    def drop(self) -> None:
        self.file().unlink(missing_ok=True)


def register(audio: Path, markdown: Path) -> Waiting:
    item = Waiting(
        audio=str(audio), markdown=str(markdown),
        started=datetime.now().isoformat(timespec="seconds"), id=audio.stem,
    )
    item.save()
    return item


def waiting() -> list[Waiting]:
    """Every meeting not yet transcribed, oldest first. Entries whose audio
    is gone are dropped."""
    if not WAITING_DIR.is_dir():
        return []
    out = []
    for f in sorted(WAITING_DIR.glob("*.json")):
        try:
            item = Waiting(**json.loads(f.read_text()))
        except Exception:
            continue
        if not (item.audio.endswith(".wav") and item.markdown.endswith(".md")):
            continue  # not one vlow wrote
        if not Path(item.audio).is_file():
            # The audio was deleted by hand: what AssemblyAI holds of it goes too.
            if item.remote_id:
                try:
                    forget_remote(item)
                except Exception as e:
                    print(f"[meeting] could not delete transcript {item.remote_id} at AssemblyAI ({e!r}); delete it by hand", flush=True)
            f.unlink(missing_ok=True)
            continue
        out.append(item)
    return out


def recover_interrupted(active: set[str] = frozenset()) -> list[Waiting]:
    """At launch: a meeting still marked "recording" by a run that ended is
    finished as far as it got."""
    fixed = []
    for item in waiting():
        if item.state == "recording" and item.id not in active:
            item.state = "waiting"
            item.save()
            fixed.append(item)
    return fixed


# ── transcribing ────────────────────────────────────────────────────────


def online(timeout: float = 3.0) -> bool:
    """Can we reach AssemblyAI's API host for the configured region?"""
    host = urlparse(AAI_REGIONS[aai_region()][0]).hostname
    try:
        with socket.create_connection((host, 443), timeout=timeout):
            return True
    except OSError:
        return False


def transcribe(item: Waiting) -> Path:
    """Transcribe one waiting meeting and write its Markdown. Raises on
    failure; the caller decides about retrying."""
    from .transcribe_speakers import transcribe_file

    audio = Path(item.audio)
    md = Path(item.markdown)

    def submitted(remote_id: str) -> None:
        item.remote_id = remote_id
        item.save()

    text = transcribe_file(  # known_words apply
        audio, name_speakers=name_speakers(),
        resume_id=item.remote_id or None, on_submitted=submitted)
    md.parent.mkdir(parents=True, exist_ok=True)
    tmp = md.with_suffix(".md.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    tmp.replace(md)
    from .transcripts import note

    note(audio, md)
    return md


def forget_remote(item: Waiting) -> None:
    """A meeting given up on leaves nothing at AssemblyAI (unless kept)."""
    if not item.remote_id:
        return
    from .config import aai_keep_remote
    from .transcribe_aai import delete_remote

    if aai_keep_remote() or delete_remote(item.remote_id):
        item.remote_id = ""


def _age(stamp: str, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(stamp)).total_seconds()
    except ValueError:
        return float("inf")


def _due(item: Waiting, now: datetime, at_launch: bool) -> bool:
    """A failed meeting is tried again on its own: at launch and every
    RETRY_FAILED_SEC, until it has failed for GIVE_UP_DAYS."""
    if item.needs_you:
        return False
    return at_launch or _age(item.last_try, now) >= RETRY_FAILED_SEC


def run_waiting(*, force: bool = False, notify=None, is_online=online,
                at_launch: bool = False, now: datetime | None = None) -> int:
    """Try every meeting that waits, the failed ones that are due again (all
    failed ones with force: the person clicked retry). `notify(kind, item,
    detail)` is told about "done", "offline", "failed" (newly failed) and
    "needs_you" (gave up after GIVE_UP_DAYS). Returns how many are still
    waiting afterwards."""
    now = now or datetime.now()
    for item in waiting():
        if (item.state == "failed" and not item.needs_you
                and _age(item.failed_since or item.started, now) >= GIVE_UP_DAYS * 86400):
            item.needs_you = True
            item.save()
            if notify:
                notify("needs_you", item, item.last_error)
    items = [i for i in waiting() if i.state == "waiting"
             or (i.state == "failed" and (force or _due(i, now, at_launch)))]
    if items and not is_online():
        if notify:
            notify("offline", items[0], "")
        return len([i for i in waiting() if i.state != "recording"])
    for item in items:
        was_failed = item.state == "failed"
        try:
            md = transcribe(item)
        except Exception as e:
            item.attempts += 1
            item.last_error = str(e)[:300]
            if not is_online():
                item.attempts -= 1  # the connection dropped: not the meeting's fault
                item.save()
                if notify:
                    notify("offline", item, "")
                break
            item.last_try = now.isoformat(timespec="seconds")
            if item.attempts >= MAX_ATTEMPTS or force or was_failed:
                item.state = "failed"
                if force or not item.failed_since:
                    # A click starts the days of retrying over.
                    item.failed_since, item.needs_you = item.last_try, False
                forget_remote(item)
            item.save()
            if notify and not was_failed and item.state == "failed":
                notify("failed", item, item.last_error)
            continue
        item.drop()
        if notify:
            notify("done", item, str(md))
    return len([i for i in waiting() if i.state != "recording"])


def elapsed_caption(seconds: float) -> str:
    s = int(seconds)
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    clock = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"● Meeting · {clock}"


def describe_waiting(items: list[Waiting]) -> str:
    """The menu line: empty when nothing waits."""
    waiting_n = sum(1 for i in items if i.state == "waiting")
    retrying_n = sum(1 for i in items if i.state == "failed" and not i.needs_you)
    stuck = [i for i in items if i.state == "failed" and i.needs_you]
    parts = []
    if waiting_n:
        parts.append(f"{waiting_n} meeting{'s' if waiting_n != 1 else ''} waiting to be transcribed")
    if retrying_n:
        parts.append(f"{retrying_n} failed, trying again every few hours")
    if stuck:
        cause = stuck[0].last_error.splitlines()[0][:60] if stuck[0].last_error else "unknown error"
        n = len(stuck)
        parts.append(f"{n} not transcribed after {GIVE_UP_DAYS} days ({cause}), click to retry")
    return "; ".join(parts)

