import os
import sys
import threading
import traceback
import time
from enum import Enum
from pathlib import Path


def _log(msg: str) -> None:
    print(f"[vlow {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)

import numpy as np
import rumps
from ApplicationServices import (
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    kAXTrustedCheckOptionPrompt,
)
from Foundation import NSOperationQueue

from . import audio as _audio
from .audio import Recorder, default_input_name, list_input_devices, refresh_devices
from . import settings as settings_mod
from . import cli_link, describe, history, local_models, login_item, updater
from .jobs import TranscriptionQueue
from .config import load as load_config
from .diag import Watchdog, install_termination_hook
from .hotkey import EVENT_STATS, HoldDetector, SubmitTap, TapHoldDetector
from .overlay import Overlay
from .resources import menubar_icon_dir
from .paste import (
    FrontmostTracker,
    activate_and_wait,
    app_label,
    frontmost_app,
    is_self,
    paste_into,
    POST_PASTE_WAIT_SEC,
    paste,
    paste_no_restore,
    restore_clipboard,
    set_clipboard,
    snapshot_clipboard,
)
from . import meeting
from . import meum
from .recordings import (
    RECORDINGS_DIR,
    reveal_in_finder,
    save_float32,
    save_int16_bytes,
    save_transcript,
    sweep_pending as recordings_sweep,
)
from .replay import ReplayHotkey
from .settings_window import (
    open_settings,
    set_model_status,
    set_update_progress,
    set_update_status,
    update_settings,
)
from . import stream_aai, stream_mlx
from .transcribe import backend_name, transcribe, warmup


# A denied microphone delivers exact digital zeros; a quiet room still
# measures around 1e-3. Anything below this is no signal at all.
SILENCE_PEAK = 1e-4


def _reason_phrase(error: str) -> str:
    """A failure in vlow's own words for the board: the raw exception can
    carry a local path, a host name or an HTTP body, which must not leave
    this Mac."""
    if not error:
        return ""
    e = error.lower()
    for needles, phrase in (
        (("no assemblyai api key",), "no AssemblyAI API key"),
        (("401", "unauthorized", "invalid api key", "authentication"), "AssemblyAI rejected the API key"),
        (("429", "rate limit", "too many requests"), "AssemblyAI rate limit"),
        (("timed out", "timeout"), "timed out"),
        (("connection", "network", "resolve", "unreachable", "ssl"), "network problem"),
        (("not downloaded",), "model not downloaded"),
        (("downloading",), "model still downloading"),
        (("memory", "metal"), "on-device model ran out of memory"),
    ):
        if any(n in e for n in needles):
            return phrase
    return "transcription error (details in vlow logs)"


def _engine_word(backend: str) -> str:
    return "assemblyai" if backend == "assemblyai" else "on-device" if backend == "mlx" else backend


def _is_silent(audio) -> bool:
    return audio.size > 0 and float(np.abs(audio).max()) < SILENCE_PEAK


def _notify_silent() -> None:
    rumps.notification(
        "vlow heard only silence",
        "The microphone gave no signal.",
        "Check System Settings → Privacy & Security → Microphone, "
        "and the Input Device in vlow's menu.",
    )


_stuck_notified = False


def _notify_if_audio_stuck() -> None:
    """Once per run: the microphone close hung, so vlow needs a restart."""
    global _stuck_notified
    if _audio.is_stuck() and not _stuck_notified:
        _stuck_notified = True
        _log("audio system stuck after a hung microphone close; restart vlow to record again")
        rumps.notification("vlow needs a restart", "Your recording was kept.", _audio.STUCK_MESSAGE)


@rumps.notifications
def _on_notification_click(info) -> None:
    """A notification that names a file (a finished meeting) opens it."""
    try:
        path = (info or {}).get("open")
    except Exception:
        path = None
    if path:
        import subprocess as _sp
        _sp.run(["open", str(path)], check=False)


MEETING_RETRY_SEC = 300  # while meetings wait, try again this often
UPDATE_IDLE_SEC = 600  # "install updates when idle": this long without a state change
MEETING_UNDO_SEC = 30  # Escape this early turns a meeting back into a dictation
MEETING_NOTICE_SEC = 5  # how long each meeting's start says where the audio goes


def request_accessibility() -> bool:
    """Trigger the macOS Accessibility prompt if not yet granted. Returns
    True if the process is currently trusted, False otherwise."""
    options = {kAXTrustedCheckOptionPrompt: True}
    return bool(AXIsProcessTrustedWithOptions(options))


class State(Enum):
    IDLE = "idle"
    RECORDING = "recording"      # batch mic capture (toggle gesture)
    STREAMING = "streaming"      # live AAI stream (hold gesture)
    FINALIZING = "finalizing"    # stream stopped, awaiting last finals
    # Batch transcription has no state here: it runs in TranscriptionQueue,
    # concurrently with whatever the mic is doing next.


def alert(*args, **kwargs):
    """rumps.alert that hands focus back afterwards. The modal alert makes
    vlow the active app and, having no windows of its own, vlow would stay
    active — the user's next double-tap would then target vlow itself."""
    prev = frontmost_app()
    try:
        return rumps.alert(*args, **kwargs)
    finally:
        if prev is not None and not is_self(prev):
            threading.Thread(target=activate_and_wait, args=(prev,), daemon=True).start()


def on_main_thread(fn):
    def guarded():
        try:
            fn()
        except Exception as e:  # an exception escaping into AppKit aborts the process
            _log(f"main-thread callback failed: {e!r}")

    NSOperationQueue.mainQueue().addOperationWithBlock_(guarded)


VALID_MODES = ("toggle", "ptt")
# ~29 level pushes/s (the 30 ms throttle gave ~32/s; 10% slower scroll of the
# recording waveform). Mic callbacks arrive far faster than this, so the
# throttle sets the rate.
LEVEL_PUSH_INTERVAL_SEC = 1 / 29

# Menubar status icons (SF Symbol renders, see scripts/gen-menubar-icons.py).
# key → (filename, is_template). Template icons adapt to menubar appearance;
# the recording icon is vlow's purple, one colour that reads on both.
_ICON_DIR = menubar_icon_dir()
_STATUS_ICONS = {
    "loading": ("mark-dim.png", True),
    "idle": ("mark.png", True),
    "recording": ("mark-recording.png", False),
    "busy": ("waveform.png", True),
    "error": ("warn.png", True),
}


class VlowApp(rumps.App):
    def __init__(self) -> None:
        super().__init__("vlow", quit_button="Quit")
        self._status_key = ""
        self._set_status_icon("loading")
        if settings_mod.ensure_config_file():
            _log(f"created default config at {settings_mod.CONFIG_PATH}")
        self._config = load_config()
        self._mode = self._config.get("mode", "toggle")
        if self._mode not in VALID_MODES:
            raise ValueError(f"config.mode must be one of {VALID_MODES}, got {self._mode!r}")
        self._state = State.IDLE
        self._input_device: int | None = None  # None → follow system default
        self._recorder = Recorder()
        self._stream: StreamingSession | None = None
        self._pasted_in_session = False
        self._preserved_clipboard: list[dict[str, bytes]] | None = None
        self._overlay: Overlay | None = None
        self._last_level_ts = 0.0  # throttles meter updates onto the main thread
        self._last_text = ""
        self._target_app = None  # frontmost app when the batch recording started
        self._target_meum_tab = None  # ... and its focused tab, when that app is meum
        self._frontmost = FrontmostTracker()  # last non-vlow app, for when vlow itself is active
        self._replay = ReplayHotkey(lambda: self._last_text, self._config.get("repaste_hotkey", ""))
        self._ready = False
        self._model_prompted = False  # the missing model is fetched by itself once per run
        self._meeting_running = False
        self._download_line = ""  # the state line while that download runs
        self._update_busy = False
        self._update_offered: str | None = None  # version already shown by the auto-check
        self._last_active = time.monotonic()  # last state change: an idle install waits on it
        # Batch transcriptions run here, so stopping a recording never blocks
        # the hotkey. Callbacks land on worker threads; _on_queue_change hops
        # to the main thread itself.
        self._queue = TranscriptionQueue(
            deliver=self._deliver_job,
            on_change=self._on_queue_change,
            log=_log,
            on_nothing=self._on_job_empty,
        )
        n = recordings_sweep()
        if n:
            _log(f"dropped {n} stale queued recording(s) from a previous run")

        self._submit_tap: SubmitTap | None = None  # started in _deferred_setup
        # meum is asked off the main thread, one question at a time.
        from concurrent.futures import ThreadPoolExecutor
        self._meum_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vlow-meum")
        self._meum_token = None
        self._stream_tab = None  # Future of the meum tab a stream feeds (opt-in)
        self._stream_lost: list[str] | None = None  # words after that tab closed
        self._meeting_writer: meeting.MeetingWriter | None = None
        self._meeting_item: meeting.Waiting | None = None
        self._meeting_started = 0.0
        self._meeting_kick = threading.Event()
        self._meeting_force = False
        self._meeting_announce = False  # say "offline" for the meeting just stopped
        self._meeting_targets = (None, None)  # paste targets, back on an undo
        self._hotkey = self._make_detector(self._mode, self._config["hotkey"])

        # The first lines say how to dictate in this configuration; the
        # second gesture line is hidden in push-to-talk mode.
        self._state_item = rumps.MenuItem("vlow:state")
        self._state_item.set_callback(None)
        self._gesture_item = rumps.MenuItem("vlow:gesture")
        self._gesture_item.set_callback(None)
        self._submit_item = rumps.MenuItem("vlow:submit")
        self._submit_item.set_callback(None)
        # Menubar fallbacks — reliable escape hatches if the hotkey misfires.
        self._backend_item = rumps.MenuItem(describe.backend_label())
        self._backend_item.set_callback(None)
        self._stop_item = rumps.MenuItem("Stop & Transcribe", callback=self._menu_stop)
        self._discard_item = rumps.MenuItem("Discard Recording", callback=self._menu_discard)
        self._replay_item = rumps.MenuItem("Re-paste Last", callback=self._menu_replay)
        self._copy_item = rumps.MenuItem("Copy Last Transcript", callback=self._menu_copy_last)
        self._reveal_item = rumps.MenuItem("Reveal Last Recording", callback=self._menu_reveal)
        self._settings_item = rumps.MenuItem("Settings…", callback=self._menu_settings, key=",")
        self._update_item = rumps.MenuItem("Check for Updates…", callback=self._menu_check_updates)
        self._device_menu = rumps.MenuItem("Input Device")
        # Shown only while meetings wait; a click tries them all again now.
        self._meetings_item = rumps.MenuItem("Meetings", callback=self._menu_retry_meetings)
        self._meetings_item._menuitem.setHidden_(True)
        self._populate_device_menu()
        self.menu = [
            self._state_item,
            self._gesture_item,
            self._submit_item,
            None,
            self._backend_item,
            self._device_menu,
            None,
            self._stop_item,
            self._discard_item,
            self._replay_item,
            self._copy_item,
            self._reveal_item,
            self._meetings_item,
            None,
            self._settings_item,
            self._update_item,
            None,
        ]

        self._refresh_menu_text()
        self._show_state_line(self._status_key)

        # NSEvent monitor + NSPanel + threads don't actually need NSApp.run()
        # to be active; both rumps.Timer and NSOperationQueue main-queue
        # one-shots were never firing on macOS 26, so run setup inline.
        self._deferred_setup(None)

    def _refresh_menu_text(self) -> None:
        """Rewrite the menu's description lines from the live settings."""
        lines = describe.gesture_lines(self._config | {"mode": self._mode})
        self._gesture_item.title = lines[0]
        if len(lines) > 1:
            self._submit_item.title = lines[1]
        self._submit_item._menuitem.setHidden_(len(lines) < 2)
        self._backend_item.title = describe.backend_label()

    def _rearm_hold_if_changed(self) -> None:
        if self._mode == "ptt":
            return
        can = bool(self._config.get("hold_to_stream", True)) and (
            describe.streaming_route() in ("on-device", "assemblyai"))
        if can == getattr(self, "_hold_armed", can):
            return
        try:
            self._hotkey.stop()
            self._hotkey = self._make_detector(self._mode, self._config["hotkey"])
            self._hotkey.start()
            _log(f"hold gesture {'armed' if can else 'off'}: streaming is {describe.streaming_route()}")
        except Exception as e:
            _log(f"hotkey re-arm failed: {e}")

    def _make_detector(self, mode: str, hotkey: str):
        if mode == "ptt":
            return HoldDetector(self._start_stream, self._stop_stream, hotkey=hotkey)
        # toggle — tap(s) = batch, hold = streaming (unless holding is off)
        # Only arm the hold when holding can stream: otherwise a slow tap
        # would run into a refusal and the double-tap would be lost.
        hold = bool(self._config.get("hold_to_stream", True)) and (
            describe.streaming_route() in ("on-device", "assemblyai"))
        self._hold_armed = hold
        return TapHoldDetector(
            on_tap=self._on_double_tap,
            on_hold_start=self._start_stream if hold else None,
            on_hold_end=self._stop_stream if hold else None,
            hotkey=hotkey,
            taps=1 if self._config.get("tap_to_record") == "single" else 2,
            on_triple=self._on_triple_tap,
        )

    def _menu_settings(self, _) -> None:
        self._open_settings()

    def _open_settings(self) -> None:
        try:
            open_settings(settings_mod.current(), self._apply_settings, self._on_settings_action)
            for st in local_models.all_status():
                set_model_status(st)
        except Exception as e:
            _log(f"settings window failed: {e}")
            rumps.notification("vlow", "Settings unavailable", str(e))

    def _on_settings_action(self, name: str) -> None:
        _log(f"settings action: {name}")
        if name.startswith("downloadModel"):
            # "downloadModel:<key>" from the per-model rows; bare form → selected.
            _, _, key = name.partition(":")
            model = local_models.MODELS.get(key) or local_models.selected()
            if local_models.is_downloading():
                return
            threading.Thread(target=self._download_model, args=(model,), daemon=True).start()
        elif name.startswith("removeModel:"):
            _, _, key = name.partition(":")
            model = local_models.MODELS.get(key)
            if model is None:
                return
            if self._state is not State.IDLE or self._queue.is_busy():
                rumps.notification("vlow", "Model in use", "Finish the current recording first.")
                return
            threading.Thread(target=self._remove_model, args=(model,), daemon=True).start()
        elif name == "checkUpdates":
            self._check_updates(interactive=True)
        elif name == "installCli":
            threading.Thread(target=self._install_cli, daemon=True).start()
        elif name == "uninstall":
            self._uninstall()

    def _uninstall(self) -> None:
        """Settings → Uninstall…: ask, clean up, show what is left, quit."""
        from . import uninstall

        choice = alert(
            "Uninstall vlow?",
            "vlow quits, stops starting at login and removes the `vlow` command.\n\n"
            f"\"Uninstall and Delete Data\" also deletes {uninstall.data_summary()}.",
            ok="Uninstall",
            cancel="Cancel",
            other="Uninstall and Delete Data",
        )
        if choice == 0:
            return
        delete_data = choice == -1
        _log(f"uninstall (delete data: {delete_data})")
        try:
            uninstall.remove(delete_data, log=_log)
        except Exception as e:
            _log(f"uninstall failed: {e!r}")
            alert("Uninstall failed", str(e))
            return
        from .updater import app_path

        app = app_path()
        alert("vlow is uninstalled", uninstall.leftover())
        if app is not None:
            import subprocess as _sp

            _sp.run(["open", "-R", str(app)], check=False)
        # Under launchd, bootout ends this process; otherwise quit normally
        # (KeepAlive never restarts a successful exit).
        uninstall.stop_running()
        rumps.quit_application()

    def _connect_board(self, board_id: str) -> None:
        """Settings → "Show a board in vinea" turned on: apply the board's
        definition and feed it once; on failure turn the switch back off."""
        from . import board

        try:
            for line in board.connect(board_id):
                _log(f"board: {line}")
        except Exception as e:
            msg = str(e)
            _log(f"board connect failed: {msg}")
            try:
                settings_mod.set_value("board", "")
            except Exception:
                pass
            on_main_thread(lambda: update_settings(settings_mod.current()))
            on_main_thread(lambda: alert("vinea board", f"vlow couldn't set up its board: {msg}"))

    def _install_cli(self) -> None:
        """Settings → "The `vlow` command". force=True because pressing the
        button is the explicit consent that startup linking does not have."""
        try:
            cli_link.migrate_legacy()
            cli_link.install(force=True)
            # They may have just fixed their PATH; do not report a stale answer.
            cli_link.shell_path(refresh=True)
        except Exception as e:
            msg = str(e)  # bind now: `e` is gone once the except block ends
            _log(f"cli install failed: {msg}")
            on_main_thread(lambda: alert("Command line tool", msg))
            return
        on_main_thread(lambda: update_settings(settings_mod.current()))

    # --- updates ---------------------------------------------------------

    def _menu_check_updates(self, _) -> None:
        self._check_updates(interactive=True)

    def _check_updates(self, interactive: bool) -> None:
        if self._update_busy:
            return
        self._update_busy = True
        self._set_update_status("Checking…")
        threading.Thread(target=self._do_check_updates, args=(interactive,), daemon=True).start()

    def _do_check_updates(self, interactive: bool) -> None:
        try:
            info = updater.check()
        except updater.UpdateError as e:
            msg = str(e)  # bind now: `e` is gone once the except block ends
            _log(f"update check failed: {msg}")
            self._update_busy = False
            self._set_update_status(msg)
            if interactive:
                on_main_thread(lambda: alert("Check for Updates", msg))
            return
        self._update_busy = False
        if not info["is_newer"]:
            _log(f"up to date ({info['current']})")
            self._set_update_status(f"You're up to date ({info['current']}).")
            if interactive:
                on_main_thread(
                    lambda: alert("You're up to date", f"vlow {info['current']} is the latest version.")
                )
            return
        _log(f"update available: {info['current']} → {info['latest']}")
        self._set_update_status(f"Version {info['latest']} is available.")
        if not interactive and self._update_offered == info["latest"]:
            return
        self._update_offered = info["latest"]
        if (not interactive and updater.install_kind() == "bundle"
                and settings_mod.current().get("install_updates_when_idle", False)):
            # The person allowed this beforehand: no dialog, install once idle.
            threading.Thread(target=self._install_when_idle, args=(info,), daemon=True).start()
            return
        _log(f"waited-for-you: update {info['latest']} offered")
        on_main_thread(lambda: self._offer_update(info))

    def _is_idle(self) -> bool:
        return (self._state is State.IDLE and not self._queue.is_busy()
                and self._meeting_writer is None and not self._meeting_running
                and time.monotonic() - self._last_active >= UPDATE_IDLE_SEC)

    def _install_when_idle(self, info: dict) -> None:
        """Install `info` unasked once nothing has happened for a while. The
        relaunched vlow says what it installed (updater.note_auto_update)."""
        _log(f"update {info['latest']}: installing it once vlow has been idle "
             f"{UPDATE_IDLE_SEC // 60} min")
        while not self._is_idle():
            time.sleep(30)
            if not settings_mod.current().get("install_updates_when_idle", False):
                _log(f"update {info['latest']}: install when idle turned off; offering it instead")
                self._update_offered = None
                return
        updater.note_auto_update(info)
        self._install_update(info)

    def _offer_update(self, info: dict) -> None:
        kind = updater.install_kind()
        if kind == "bundle":
            how = (
                "vlow downloads the update, checks its signature, replaces itself and "
                "relaunches. If macOS asks for Accessibility again, grant it and relaunch vlow."
            )
        elif kind == "source":
            how = (
                f"This copy runs from the source checkout at {updater.source_checkout()}: "
                "vlow pulls the latest commit, runs uv sync, rebuilds the app bundle and restarts."
            )
        else:
            choice = alert(
                f"vlow {info['latest']} is available",
                f"You have {info['current']}. This copy can't update itself, so grab the new "
                "DMG from GitHub.",
                ok="Open Releases",
                cancel="Later",
            )
            if choice == 1:
                import subprocess as _sp

                _sp.run(["open", info["notes_url"]], check=False)
            return
        choice = alert(
            f"vlow {info['latest']} is available",
            f"You have {info['current']}. Install it now? {how}",
            ok="Install and Relaunch",
            cancel="Later",
        )
        if choice == 1:
            threading.Thread(target=self._install_update, args=(info,), daemon=True).start()

    def _install_update(self, info: dict) -> None:
        if self._update_busy:
            return
        if self._state is not State.IDLE:
            on_main_thread(
                lambda: alert("Update postponed", "Finish the current recording first, then check again.")
            )
            return
        self._update_busy = True
        on_main_thread(lambda: self._set_status_icon("busy"))
        rumps.notification("vlow", f"Updating to {info['latest']}…", "vlow relaunches when it's done.")
        self._set_update_progress(None, "Starting…")
        try:
            updater.install_update(info, on_progress=self._set_update_progress)
        except updater.UpdateError as e:
            msg = str(e)
            _log(f"update failed: {msg}")
            updater.note_auto_update(None)
            self._update_offered = None  # the next daily check offers it again
            self._update_busy = False
            self._set_update_progress(None, f"Update failed: {msg}", visible=False)
            on_main_thread(lambda: self._set_status_icon("idle" if self._ready else "error"))
            on_main_thread(lambda: alert("Update failed", msg))

    def _set_update_progress(self, fraction: float | None, text: str, visible: bool = True) -> None:
        """Mirror install progress into Settings (bar + caption) and the
        menubar item, so it is visible even with the window closed."""
        def push() -> None:
            if visible:
                pct = f" {fraction:.0%}" if fraction is not None and fraction < 1 else ""
                self._update_item.title = f"Updating…{pct}"
            else:
                self._update_item.title = "Check for Updates…"
            try:
                set_update_status(text)
                set_update_progress(fraction, visible)
            except Exception:
                pass  # window never opened / dylib missing — status is only cosmetic

        on_main_thread(push)

    def _set_update_status(self, text: str) -> None:
        self._set_update_progress(None, text, visible=False)

    def _auto_update_loop(self) -> None:
        """Daily background check, opt-out via Settings → Updates. First,
        say what an unasked install did before this launch."""
        time.sleep(5)
        note = updater.take_auto_update_note()
        if note:
            _log(f"updated by itself: {note.get('from')} → {note['to']} (install when idle)")
            rumps.notification(
                f"vlow updated itself to {note['to']}",
                f"From {note.get('from') or 'the previous version'}, while you weren't dictating.",
                "Click for what's new. To be asked first, turn off "
                "Settings → Updates → Install updates when vlow is idle.",
                data={"open": note["notes_url"] if str(note.get("notes_url", "")).startswith(
                    updater.RELEASES_URL) else updater.RELEASES_URL},
            )
        time.sleep(40)  # let warmup and the first-run prompts settle
        while True:
            try:
                if settings_mod.current().get("check_updates", True):
                    self._check_updates(interactive=False)
            except Exception as e:
                _log(f"auto update check error: {e}")
            time.sleep(24 * 3600)

    def _download_model(self, model: local_models.LocalModel) -> None:
        shown = {"pct": -1}

        def push(st: dict) -> None:
            on_main_thread(lambda: set_model_status(st))
            # While vlow waits for this model, the progress shows where the
            # dictation state does: the menu's top line and the icon tooltip.
            if (not self._ready and model.key == local_models.selected_key()
                    and st.get("state") == "downloading"):
                pct = int(st.get("progress", 0) * 100)
                if pct != shown["pct"]:
                    shown["pct"] = pct
                    self._download_line = f"Downloading {model.display}… {pct}% ({st.get('detail', '')})"
                    on_main_thread(lambda: self._status_key == "loading" and self._show_state_line("loading"))

        try:
            local_models.download(model, push)
        except Exception as e:
            _log(f"{model.key} download failed: {e}")
            self._download_line = ""
            local_models.note_removed(model)  # a failed download is not retried unasked
            rumps.notification("vlow", f"{model.display} download failed", str(e))
            if not self._ready and model.key == local_models.selected_key():
                why = f"{model.display} download failed: Settings → On-device model → Download"
                on_main_thread(lambda: self._set_status_icon("error", why))
            return
        self._download_line = ""
        _log(f"{model.key} downloaded ({local_models.size_on_disk(model) / 1e9:.1f} GB)")
        if model.key == local_models.selected_key():
            rumps.notification("vlow", f"{model.display} ready", "Loading it now…")
            self._warmup()
        else:
            rumps.notification(
                "vlow", f"{model.display} ready", "Select it under On-device model to use it."
            )

    def _remove_model(self, model: local_models.LocalModel) -> None:
        try:
            freed = local_models.remove(model)
        except Exception as e:
            _log(f"{model.key} remove failed: {e}")
            rumps.notification("vlow", f"Could not remove {model.display}", str(e))
            return
        _log(f"{model.key} removed ({freed / 1e9:.1f} GB freed)")
        on_main_thread(lambda: set_model_status(local_models.status(model)))
        if model.key == local_models.selected_key() and self._needs_model():
            # The selected model is gone: drop readiness and let warmup run
            # its missing-model path. The person just removed it, so it is not
            # fetched again on its own; Settings → Download brings it back.
            self._ready = False
            self._model_prompted = True
            local_models.note_removed(model)  # and not after a relaunch either
            on_main_thread(lambda: self._set_status_icon("loading"))
            self._warmup()
        else:
            rumps.notification("vlow", f"{model.display} removed", f"{freed / 1e9:.1f} GB freed.")

    def _needs_model(self) -> bool:
        return self._mode != "ptt" and backend_name() in ("mlx", "auto")

    def _apply_settings(self, data: dict) -> None:
        """Called (main thread) for every debounced edit in the Settings window."""
        before = settings_mod.current()
        try:
            new = settings_mod.normalize(data)
        except ValueError as e:
            _log(f"settings rejected: {e}")
            return
        # Not part of config.toml — the LaunchAgent on disk holds this one.
        want_login = bool(data.get("start_at_login", False))
        if want_login != login_item.enabled():
            try:
                login_item.set_enabled(want_login)
                _log(f"start at login: {'on' if want_login else 'off'}")
            except Exception as e:
                _log(f"start at login change failed: {e}")

        settings_mod.save(new)
        settings_mod.apply_env(new)
        self._config = load_config()
        changed = {k for k in new if new[k] != before.get(k)}
        _log(f"settings saved ({', '.join(sorted(changed)) or 'no change'})")

        if changed & {"hotkey", "mode", "hold_to_stream", "tap_to_record",
                      "backend", "local_model", "assemblyai_api_key"}:
            try:
                self._hotkey.stop()
            except Exception as e:
                _log(f"hotkey stop failed: {e}")
            self._mode = new["mode"]
            self._hotkey = self._make_detector(new["mode"], new["hotkey"])
            try:
                self._hotkey.start()
                _log(f"hotkey monitor restarted ({type(self._hotkey).__name__}, {new['hotkey']})")
            except Exception as e:
                _log(f"hotkey restart failed: {e}")
        history.enabled = bool(new.get("board"))
        if "board" in changed and new["board"]:
            threading.Thread(target=self._connect_board, args=(new["board"],), daemon=True).start()
        if "repaste_hotkey" in changed:
            try:
                self._replay.set_hotkey(new["repaste_hotkey"])
                _log(f"replay hotkey now {new['repaste_hotkey'] or 'none'}")
            except Exception as e:
                _log(f"replay hotkey change failed: {e}")
        self._refresh_menu_text()
        if changed & {"backend", "local_model", "mode", "assemblyai_api_key"}:
            # A new backend may need its model loaded / key verified.
            self._ready = False
            self._set_status_icon("loading")
            threading.Thread(target=self._warmup, daemon=True).start()

    def _populate_device_menu(self) -> None:
        try:
            self._device_menu.clear()
        except Exception:
            pass
        # Item 0: follow system default. Selection shows as a native checkmark.
        default_item = rumps.MenuItem(
            "Use System Default", callback=self._select_default_device
        )
        default_item.state = 1 if self._input_device is None else 0
        self._device_menu.add(default_item)
        # One item per discovered input device.
        for d in list_input_devices():
            tag_str = "  (system default)" if d["is_default"] else ""
            item = rumps.MenuItem(
                f"{d['name']}{tag_str}", callback=self._make_device_selector(d["index"], d["name"])
            )
            item.state = 1 if self._input_device == d["index"] else 0
            self._device_menu.add(item)
        self._device_menu.add(None)  # separator
        self._device_menu.add(
            rumps.MenuItem("Refresh Devices", callback=self._menu_refresh_devices)
        )

    def _make_device_selector(self, idx: int, name: str):
        def cb(_sender):
            self._input_device = idx
            self._populate_device_menu()
            rumps.notification(
                "vlow", "Input device", f"Recording from {name} until you quit vlow."
            )
        return cb

    def _select_default_device(self, _) -> None:
        self._input_device = None
        self._populate_device_menu()
        rumps.notification(
            "vlow",
            "Input device",
            f"Following the system default ({default_input_name()})",
        )

    def _menu_refresh_devices(self, _) -> None:
        refresh_devices()
        self._populate_device_menu()
        rumps.notification("vlow", "Input devices", "Device list refreshed")

    def _menu_stop(self, _) -> None:
        _log(f"menu: stop & transcribe (state={self._state.value})")
        if self._meeting_writer is not None:
            self._stop_meeting()
        elif self._state == State.RECORDING:
            self._stop_and_transcribe()
        elif self._state == State.STREAMING:
            self._stop_stream()

    def _menu_discard(self, _) -> None:
        _log(f"menu: discard (state={self._state.value})")
        if self._meeting_writer is not None:
            # Stop without transcribing; the audio file stays where it is.
            self._stop_meeting(transcribe=False)
        elif self._state == State.RECORDING:
            # Nothing is pasted, but the audio is kept with the recent
            # recordings, as streams keep theirs: a discard by mistake
            # (Escape is quick to hit) can still be recovered.
            recorder, self._recorder = self._recorder, Recorder()
            self._reset()

            def keep():
                try:
                    audio = recorder.stop()
                    if audio.size:
                        _log(f"discarded recording kept at {save_float32(audio)}")
                except Exception as e:
                    _log(f"discard: keeping the audio failed: {e!r}")

            threading.Thread(target=keep, daemon=True).start()
        elif self._state == State.STREAMING and self._stream is not None:
            try:
                self._stream.stop()
            except Exception as e:
                print(f"discard stream error: {e}", flush=True)
            self._stream = None
            self._reset()

    def _menu_replay(self, _) -> None:
        if self._last_text:
            paste(self._last_text)

    def _menu_copy_last(self, _) -> None:
        """Put the last transcript on the clipboard as an ordinary entry, for
        when a paste landed nowhere (vlow restores the clipboard after it)."""
        text = self._last_text
        if not text:
            from .recordings import latest
            path = latest()
            txt = path.with_suffix(".txt") if path is not None else None
            text = txt.read_text(encoding="utf-8").strip() if txt is not None and txt.exists() else ""
        if not text:
            rumps.notification("vlow", "", "No transcript yet.")
            return
        set_clipboard(text, transient=False)
        rumps.notification("vlow", "Last transcript copied", "Paste it with ⌘V.")

    def _menu_reveal(self, _) -> None:
        if not reveal_in_finder():
            rumps.notification(
                "vlow",
                "no recording yet",
                f"{RECORDINGS_DIR} is empty — record something first.",
            )

    def _deferred_setup(self, _sender) -> None:
        _log(f"deferred setup: mode={self._mode} hotkey={self._config['hotkey']}")
        try:
            trusted = request_accessibility()
        except Exception as e:
            _log(f"accessibility check failed: {e}")
            trusted = False
        _log(f"accessibility trusted={trusted}")
        if not trusted:
            rumps.notification(
                "vlow needs Accessibility",
                "",
                "Grant Accessibility in System Settings → Privacy & Security, then relaunch vlow.",
            )
        try:
            self._overlay = Overlay()
            _log("overlay built")
        except Exception as e:
            _log(f"overlay build failed: {e}")
        try:
            self._hotkey.start()
            _log(f"hotkey monitor started ({type(self._hotkey).__name__})")
        except Exception as e:
            _log(f"hotkey start failed: {e}")
        try:
            self._submit_tap = SubmitTap(self._on_submit, on_key=self._submit_key_seen,
                                         on_escape=self._on_escape)
            self._submit_tap.start()
            _log("submit gesture ready (Option+Return twice while recording)")
        except Exception as e:
            self._submit_tap = None
            _log(f"submit gesture unavailable: {e}")
        try:
            self._replay.start()
            _log(f"replay hotkey started ({self._replay.hotkey or 'none'})")
        except Exception as e:
            _log(f"replay start failed: {e}")
        self._set_status_icon("loading")
        threading.Thread(target=self._warmup, daemon=True).start()
        _log("warmup thread spawned")
        self._watchdog = Watchdog(
            on_main=on_main_thread,
            probe_main=self._probe_main,
            get_state=lambda: self._state.value,
            is_idle=lambda: self._state is State.IDLE,
        )
        self._watchdog.start()
        _log("watchdog started (ping 60s, heartbeat ~5min, `kill -USR1` dumps stacks)")
        try:
            self._frontmost.start()
        except Exception as e:
            _log(f"frontmost tracker failed: {e}")
        try:
            install_termination_hook(self.emergency_save)
        except Exception as e:
            _log(f"termination hook failed to install: {e}")
        # Point the login agent and `vlow` on the user's PATH at this copy,
        # so moving from a checkout to /Applications doesn't leave them on a
        # path that no longer exists. Off the main thread: the PATH check
        # asks the login shell, which can take a moment.
        threading.Thread(target=self._repoint_to_self, daemon=True).start()
        threading.Thread(target=self._auto_update_loop, daemon=True).start()
        threading.Thread(target=self._watch_accessibility, args=(trusted,), daemon=True).start()
        history.enabled = bool(settings_mod.current().get("board"))
        self._board_kick = threading.Event()
        history.on_record = self._board_kick.set
        threading.Thread(target=self._board_loop, daemon=True).start()
        self._board_kick.set()  # show this start on the board at once
        threading.Thread(target=self._meeting_loop, daemon=True).start()

    def _board_live(self) -> dict:
        try:
            trusted = bool(AXIsProcessTrusted())
        except Exception:
            trusted = None
        return {"running": True, "pid": os.getpid(), "state": self._state.value,
                "queued": self._queue.depth(), "accessibility": trusted}

    def _board_loop(self) -> None:
        """Feed the vinea board, if one is connected: every few minutes, and
        a few seconds after each dictation. Runs only `vinea`; a failure is
        logged once until the feed works again."""
        from . import board

        last_error = ""
        while True:
            kicked = self._board_kick.wait(board.FEED_EVERY_S)
            if kicked:
                time.sleep(3)  # let a burst of dictations settle
                self._board_kick.clear()
            try:
                board_id = settings_mod.current().get("board", "")
                history.enabled = bool(board_id)
                if not board_id:
                    continue
                board.feed(board_id, self._board_live())
                if last_error:
                    _log(f"board feed works again ({board_id})")
                last_error = ""
            except Exception as e:
                if str(e) != last_error:
                    _log(f"board feed failed: {e}")
                last_error = str(e)

    def _watch_accessibility(self, trusted: bool) -> None:
        """The launch check only covers launch. Losing the grant later (it
        was removed in System Settings, or macOS dropped it) silently stops
        the hotkey, so look once a minute and say so, once per loss."""
        while True:
            time.sleep(60)
            try:
                now = bool(AXIsProcessTrusted())
            except Exception:
                continue
            if now == trusted:
                continue
            trusted = now
            _log(f"accessibility trusted={now} (changed while running)")
            if now:
                rumps.notification(
                    "vlow has Accessibility again", "", "Relaunch vlow so the hotkey works again."
                )
            else:
                rumps.notification(
                    "vlow lost Accessibility",
                    "The hotkey and pasting stop working.",
                    "Grant it again in System Settings → Privacy & Security → Accessibility, "
                    "then relaunch vlow.",
                )

    def _repoint_to_self(self) -> None:
        """Keep the login agent and `vlow` on PATH pointing here, silently:
        both live in the user's own folders. Not while an older copy runs
        (one from before the single-instance lock): each copy would take
        them back at its start, so the last started would win. Name it and
        leave it running; quitting it is the user's call."""
        from . import instances

        others = instances.running()
        if others:
            names = "; ".join(o.describe() for o in others)
            _log(f"another vlow is running ({names}): leaving the login item and the cli link alone")
            rumps.notification(
                "vlow",
                "Another copy of vlow is running",
                f"{names}. Quit the copy you don't use; until then this one leaves "
                "the `vlow` command and the login item as they are.",
            )
            return
        try:
            login_item.refresh()
        except Exception as e:
            _log(f"login item refresh failed: {e}")
        try:
            cli_link.ensure()
        except Exception as e:
            _log(f"cli link refresh failed: {e}")

    def _probe_main(self) -> str:
        """Runs on the main thread via the watchdog ping; summarizes UI health."""
        bits = [f"icon={self._status_key}", EVENT_STATS.summary()]
        try:
            item = self._nsapp.nsstatusitem
            button = item.button()
            window = button.window() if button is not None else None
            win_no = int(window.windowNumber()) if window is not None else None
            bits.append(f"statusitem: win={win_no} visible={bool(item.isVisible())}")
        except Exception as e:
            bits.append(f"statusitem: probe failed ({e})")
        return " ".join(bits)

    def _to_state(self, new: "State", why: str) -> None:
        _log(f"state: {self._state.value} → {new.value} ({why})")
        self._state = new
        self._last_active = time.monotonic()
        # Option+Return+Return only means "send" while a recording runs; the
        # tap that swallows those keys is off the rest of the time.
        if self._submit_tap is not None:
            self._submit_tap.enable(new in (State.RECORDING, State.STREAMING),
                                    returns=new is State.RECORDING)

    def _submit_key_seen(self) -> None:
        """An Option+Return was swallowed. With Option as the hotkey, that
        Option press is a chord now, not a tap (the Return never reaches the
        hotkey's own monitors)."""
        cancel = getattr(self._hotkey, "cancel_press", None)
        if cancel is not None:
            cancel()

    def _on_escape(self) -> None:
        """Escape while recording or streaming: throw the dictation away,
        as menubar → Discard Recording does."""
        if self._meeting_writer is not None:
            if time.monotonic() - self._meeting_started < MEETING_UNDO_SEC:
                self._undo_meeting()  # a third tap by mistake
            else:
                # An hour of conversation is not thrown away by one stray key.
                _log("escape ignored: a meeting is recording (menu → Discard Recording stops it)")
            return
        _log(f"escape: discard (state={self._state.value})")
        self._menu_discard(None)

    def _on_submit(self) -> None:
        """Option + Return twice while recording: stop, and press Return
        once the text is pasted."""
        if self._meeting_writer is not None:
            self._stop_meeting()  # nothing is pasted, so no Return either
        elif self._state == State.RECORDING:
            self._stop_and_transcribe(press_return=True)

    def _warmup(self) -> None:
        import os as _os
        try:
            _log(f"warmup start (mode={self._mode}, backend={backend_name()})")
            t0 = time.time()
            if self._mode == "ptt":
                if not _os.environ.get("ASSEMBLYAI_API_KEY"):
                    local_ready = local_models.selected_key() == "parakeet-tdt-0.6b-v3" and (
                        local_models.is_downloaded(local_models.selected())
                    )
                    if not local_ready:
                        raise RuntimeError(
                            "ptt mode needs either the Parakeet model (on-device "
                            "streaming) or ASSEMBLYAI_API_KEY."
                        )
            elif self._needs_model() and not local_models.is_downloaded(local_models.selected()):
                model = local_models.selected()
                size = f"about {model.approx_bytes / 1e9:.1f} GB"
                if not self._model_prompted and not local_models.was_removed(model):
                    # The backend the person chose needs this model: fetch it
                    # now rather than wait for a click. Once per launch; if
                    # that fails, the Download button in Settings retries.
                    self._model_prompted = True
                    _log(f"{model.key} not downloaded — downloading it now ({size})")
                    self._download_line = f"Downloading {model.display}…"
                    on_main_thread(lambda: self._set_status_icon("loading"))
                    rumps.notification(
                        f"vlow is downloading {model.display}",
                        f"One-time download, {size}",
                        "Dictation works once it's done. Until then a double tap "
                        "records nothing and tells you so.",
                    )
                    if not local_models.is_downloading():
                        threading.Thread(target=self._download_model, args=(model,), daemon=True).start()
                    return
                _log(f"waited-for-you: {model.key} not downloaded, waiting for Settings → Download")
                why = f"{model.display} not downloaded: Settings → On-device model"
                on_main_thread(lambda: self._set_status_icon("error", why))
                return
            else:
                # toggle mode: mlx for batch; aai key needed for the hold gesture.
                warmup()
            _log(f"warmup done in {time.time()-t0:.1f}s — hotkey is live")
            self._ready = True
            on_main_thread(self._refresh_status_icon)
            # A model download changes what holding can do: re-say it, and
            # re-arm the hold if it can stream now (or no longer can).
            on_main_thread(self._refresh_menu_text)
            on_main_thread(self._rearm_hold_if_changed)
            card = describe.ready_notification(self._config | {"mode": self._mode})
            if card != getattr(self, "_last_ready_card", None):  # not again for every key edit
                self._last_ready_card = card
                rumps.notification(*card)
        except Exception as e:
            print(f"warmup failed: {e}", flush=True)
            why = f"Couldn't start: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}"
            on_main_thread(lambda: self._set_status_icon("error", why))
            rumps.notification("vlow couldn't start", "", str(e).splitlines()[0] if str(e) else type(e).__name__)

    def _set_status_icon(self, key: str, reason: str = "") -> None:
        if key == "error":
            self._error_reason = reason or getattr(self, "_error_reason", "") or "Something went wrong: see vlow logs"
        self._show_state_line(key)
        if key == self._status_key:
            return
        self._status_key = key
        filename, is_template = _STATUS_ICONS[key]
        # Order matters: rumps' template setter re-applies the current icon,
        # and its icon setter reads the current template flag.
        self.template = is_template
        self.icon = str(_ICON_DIR / filename)

    def _show_state_line(self, key: str) -> None:
        """Say in words what the icon shows: the menu's top line and the
        icon's tooltip. The warning state names its reason."""
        text = {
            "loading": getattr(self, "_download_line", "") or "Loading the model…",
            "idle": "Ready",
            "recording": "Recording",
            "busy": "Transcribing",
            "error": getattr(self, "_error_reason", ""),
        }.get(key, key)
        item = getattr(self, "_state_item", None)
        if item is not None:
            item.title = ("⚠︎ " if key == "error" else "") + text
        try:
            self._nsapp.nsstatusitem.button().setToolTip_(f"vlow: {text}")
        except Exception:
            pass  # the status item exists only once the app runs

    def _on_double_tap(self) -> None:
        if self._update_busy and self._state == State.IDLE:
            # The install ends in a relaunch, which would cut a new recording off.
            rumps.notification("vlow is updating", "Nothing was recorded.",
                               "vlow relaunches in a moment; dictate again then.")
            return
        if not self._ready:
            self._say_not_ready()
            return
        if self._state == State.IDLE:
            # Queued transcriptions no longer block a new recording; they keep
            # running while this one captures.
            self._start_recording()
        elif self._state == State.RECORDING:
            if self._meeting_writer is not None:
                self._stop_meeting()
            else:
                self._stop_and_transcribe()
        else:
            # streaming owns the mic exclusively
            _log(f"double-tap ignored (state={self._state.value})")

    def _say_not_ready(self) -> None:
        if getattr(self, "_download_line", ""):
            rumps.notification("vlow can't record yet", self._download_line,
                               "Nothing was recorded. Dictate again once the download is done.")
        elif self._status_key == "error":
            rumps.notification("vlow can't record yet", "", getattr(self, "_error_reason", ""))
        else:
            rumps.notification("vlow", "", "Still loading the model, a few seconds…")

    def _streaming_engine(self) -> "tuple[object, str] | None":
        """Which engine the hold gesture should use, following the Backend
        setting just as batch transcription does.

        Only Parakeet can stream on-device — Whisper attends over whole 30 s
        windows. If the user has explicitly chosen the on-device backend and
        the model can't stream, we refuse rather than quietly uploading their
        audio; "auto" does permit the cloud, so there it falls back.
        """
        route = describe.streaming_route()
        if route == "on-device":
            return stream_mlx.StreamingSession, "on-device"
        if route == "whisper":
            rumps.notification(
                "vlow can't stream on-device",
                "",
                "Hold-to-stream needs the Parakeet model — Whisper can't stream. "
                "Pick it in Settings, or switch the backend to auto or AssemblyAI.",
            )
            return None
        return stream_aai.StreamingSession, "assemblyai"

    def _start_stream(self) -> None:
        # Hold gesture can fire while the user is also in a batch session —
        # ignore unless we're idle.
        if not self._ready or self._state != State.IDLE:
            _log(f"hold ignored (ready={self._ready}, state={self._state.value})")
            if not self._ready:
                self._say_not_ready()
            return
        engine = self._streaming_engine()
        if engine is None:
            return
        session_cls, label = engine
        self._stream_engine = label
        _log(f"streaming via {label}")
        self._to_state(State.STREAMING, "hold start")
        self._pasted_in_session = False
        self._last_text = ""
        # Preserve the user's clipboard for the whole streaming session so we
        # don't flicker it back-and-forth between finalized turns.
        self._preserved_clipboard = snapshot_clipboard()
        self._set_status_icon("recording")
        # Pending transcriptions move out into blobs: the pill is the mic now.
        self._sync_overlay()
        # Opt-in: in meum, keep feeding the tab the stream started in, even
        # if focus moves to another tab or app while you speak.
        self._stream_tab = None
        if self._overlay is not None:
            self._overlay.set_target(None)
        if self._config.get("stream_to_start_tab", False) and meum.is_meum(self._frontmost.target()):
            self._stream_tab = self._lookup_meum_tab(State.STREAMING)
        self._stream = session_cls(
            on_final=self._on_stream_final,
            on_level=self._on_level,
            device=self._input_device,
        )
        try:
            self._stream.start()
        except Exception as e:
            print(f"stream start error: {e}", flush=True)
            rumps.notification("vlow stream error", "", str(e))
            self._stream = None
            self._reset()

    def _stop_stream(self) -> None:
        if self._state != State.STREAMING or self._stream is None:
            return
        self._to_state(State.FINALIZING, "hold end")
        self._set_status_icon("busy")
        if self._overlay is not None:
            self._overlay.show_busy()
        threading.Thread(target=self._finish_stream, daemon=True).start()

    def _finish_stream(self) -> None:
        session = self._stream
        try:
            if session is not None:
                text = session.stop()  # late finals fire via on_final during this
                _notify_if_audio_stuck()
                save_transcript(getattr(session, "recording_path", None), text)
                pcm = np.frombuffer(session.snapshot_pcm16(), dtype=np.int16)
                seconds = pcm.size / 16000
                engine = getattr(self, "_stream_engine", "")
                if self._stream_lost:
                    history.record("stream", seconds, engine, "on clipboard",
                                   reason="the meum tab closed mid-stream", chars=len(self._last_text))
                elif (text or "").strip() or self._pasted_in_session:
                    history.record("stream", seconds, engine, "ok", chars=len(self._last_text))
                elif pcm.size and _is_silent(pcm.astype(np.float32) / 32768.0):
                    history.record("stream", seconds, engine, "silence")
                    _notify_silent()
                elif pcm.size >= 16000:  # under a second is a slipped key, not a dictation
                    history.record("stream", seconds, engine, "no speech")
                    rumps.notification(
                        "vlow heard no speech", "Nothing was pasted.",
                        "The audio is saved: menubar → Reveal Last Recording.",
                    )
        except Exception as e:
            print(f"stream stop error: {e}", flush=True)
        finally:
            self._stream = None
        on_main_thread(self._after_stream)

    def _after_stream(self) -> None:
        self._stream_tab = None
        lost, self._stream_lost = self._stream_lost, None
        self._to_state(State.IDLE, "stream finished")
        self._sync_overlay()
        self._refresh_status_icon()  # a queued batch job may still be running
        self._restore_preserved_clipboard()
        if lost:
            set_clipboard(" ".join(lost), transient=False)  # meant for the user's own ⌘V
            _log(f"stream: {len(lost)} final(s) after the meum tab closed left on the clipboard")

    def _restore_preserved_clipboard(self) -> None:
        snap = self._preserved_clipboard
        if snap is None:
            return
        self._preserved_clipboard = None
        # Give the target app a beat to finish consuming the last paste
        # before we overwrite the pasteboard with the restored contents.
        time.sleep(POST_PASTE_WAIT_SEC)
        restore_clipboard(snap)

    def _on_level(self, rms: float) -> None:
        # Called from the audio callback thread; throttle so the main queue
        # isn't flooded by small-blocksize devices. Each push shifts the
        # overlay bars one step, so this interval is also the scroll speed
        # of the recording waveform (keep LEVEL_PUSH_HZ in VlowGlass.swift
        # in sync).
        if self._overlay is None:
            return
        now = time.monotonic()
        if now - self._last_level_ts < LEVEL_PUSH_INTERVAL_SEC:
            return
        self._last_level_ts = now
        on_main_thread(lambda: self._overlay.push_level(rms))

    def _on_stream_final(self, text: str) -> None:
        # Paste each final turn progressively so dictation appears live in the
        # focused app. Add a leading space between turns of the same session.
        if self._pasted_in_session:
            chunk = " " + text
        else:
            chunk = text
            self._pasted_in_session = True
        if self._stream_lost is not None:
            # The start tab is gone: keep the words for the clipboard.
            self._stream_lost.append(text)
        else:
            tab = None
            if self._stream_tab is not None:
                try:
                    tab = self._stream_tab.result(timeout=1.0)
                except Exception:
                    tab = None
            try:
                if tab is None:
                    paste_no_restore(chunk)
                else:
                    meum.paste(tab, chunk)
            except meum.MeumError as e:
                # Tab closed or meum gone: never feed whatever has focus now
                # (it may be another agent's prompt). The rest goes on the
                # clipboard when the stream ends.
                _log(f"stream into meum tab {tab} failed ({e}); the rest goes to the clipboard")
                self._stream_lost = [text]
                on_main_thread(lambda: rumps.notification(
                    "vlow", "The meum tab is gone",
                    "The rest of this dictation goes on the clipboard when you let go.",
                ))
            except Exception as e:
                print(f"live paste error: {e}", flush=True)
        self._last_text = (self._last_text + " " + text).strip() if self._last_text else text

    def _start_recording(self) -> None:
        self._to_state(State.RECORDING, "double-tap")
        # Remember where the text belongs: the user may wander off to another
        # app while the transcription runs (see _finish).
        self._target_app = self._frontmost.target()
        front = frontmost_app()
        note = " (vlow itself is active — using the app before it)" if is_self(front) else ""
        _log(f"target app: {app_label(self._target_app)}{note}")
        self._target_meum_tab = None
        if self._overlay is not None:
            self._overlay.set_target(None)
        self._set_status_icon("recording")
        # Pending transcriptions move out into blobs: the pill is the mic now.
        self._sync_overlay()
        # The mic opens first: nothing below may delay it, or the first
        # words are not recorded. Re-create the Recorder each session so
        # device selection (and any newly-attached BT mic) takes effect.
        self._recorder = Recorder(device=self._input_device, on_level=self._on_level)
        try:
            self._recorder.start()
        except Exception as e:
            print(f"failed to start audio: {e}")
            rumps.notification("vlow audio error", "", str(e))
            self._reset()
            return
        # In meum the app alone is too coarse: remember the tab, so the text
        # lands there even if the user switches workspaces meanwhile. Only
        # when the text goes back to where it started; otherwise the pill
        # must not promise a tab.
        if self._config.get("paste_to_origin_app", True) and meum.is_meum(self._target_app):
            self._target_meum_tab = self._lookup_meum_tab(State.RECORDING)

    def _lookup_meum_tab(self, state: "State"):
        """Ask meum for its focused tab on a worker thread, so a slow meum
        never stalls the main thread (the pill, the stop tap). Returns a
        Future of the tab id or None; the caption is set when meum answers,
        if the same session still runs."""
        token = object()
        self._meum_token = token

        def ask():
            t0 = time.monotonic()
            focused = meum.focused()
            took = time.monotonic() - t0
            if took > 0.25:
                _log(f"meum took {took:.2f}s to name the focused tab")
            if focused is None and not getattr(self, "_meum_unreachable_logged", False):
                # The caption silently disappears otherwise; say why, once per run.
                self._meum_unreachable_logged = True
                _log("meum is in front but named no terminal tab (a widget tab, or meum "
                     f"unreachable); meum: {meum.diagnose()}")
            if focused:
                who = ", ".join(filter(None, [focused.workspace, *focused.labels]))
                _log(f"target meum tab: {focused.tab}" + (f" ({who})" if who else ""))

            # Show where the text goes (workspace and the tab's labels), so a
            # recording started in the wrong tab is caught while it is spoken.
            def show():
                if self._meum_token is token and self._state is state and self._overlay is not None:
                    self._overlay.set_target(focused.caption() if focused else None)

            on_main_thread(show)
            return focused.tab if focused else None

        return self._meum_pool.submit(ask)

    # ── meetings ─────────────────────────────────────────────────────────

    def _on_triple_tap(self) -> None:
        """A third tap right after the double tap: the recording it started
        becomes a meeting. Anything else ignores it."""
        if self._state is not State.RECORDING or self._meeting_writer is not None:
            _log(f"third tap ignored (state={self._state.value})")
            return
        if not meeting.has_key():
            _log("third tap: no AssemblyAI key, staying a dictation")
            self._flash_caption("Meetings need an AssemblyAI key", 3.0)
            return
        audio, md = meeting.new_paths()
        try:
            writer = meeting.MeetingWriter(self._recorder._chunks, audio)
            item = meeting.register(audio, md)
        except Exception as e:
            _log(f"meeting could not start: {e!r}; staying a dictation")
            self._flash_caption("Meeting could not start", 3.0)
            return
        self._meeting_writer, self._meeting_item = writer, item
        self._meeting_started = time.monotonic()
        self._meum_token = None  # a late meum answer must not take the caption
        # Nothing is pasted from a meeting; kept for an undo with Escape.
        self._meeting_targets = (self._target_app, self._target_meum_tab)
        self._target_app = self._target_meum_tab = None
        _log(f"meeting started → {audio}")
        threading.Thread(target=self._meeting_clock, args=(writer,), daemon=True).start()

    def _undo_meeting(self) -> None:
        """Escape early in a meeting: it becomes the dictation it started as.
        Its audio goes back into the recording, its file and entry go away."""
        writer, item = self._meeting_writer, self._meeting_item
        self._meeting_writer = self._meeting_item = None
        try:
            # The callback keeps appending behind; this goes in front.
            self._recorder._chunks.insert(0, writer.take_back())
        except Exception as e:
            _log(f"meeting undo: the audio file could not be read back: {e!r}; it stays at {writer.path}")
        item.drop()
        self._target_app, self._target_meum_tab = self._meeting_targets
        _log("escape: meeting turned back into a dictation")
        self._flash_caption("Back to dictation", 2.0)

    def _flash_caption(self, text: str, seconds: float) -> None:
        if self._overlay is None:
            return
        self._overlay.set_target(text)
        state = self._state

        def clear():
            time.sleep(seconds)

            def back():
                if self._overlay is not None and self._state is state and self._meeting_writer is None:
                    self._overlay.set_target(None)

            on_main_thread(back)

        threading.Thread(target=clear, daemon=True).start()

    def _meeting_clock(self, writer) -> None:
        """Caption above the pill: where the audio goes and how to undo, at
        every meeting's start, then the running time, once a second."""

        def show(text: str) -> None:
            def push():
                if self._overlay is not None and self._meeting_writer is writer:
                    self._overlay.set_target(text)

            on_main_thread(push)

        show(f"Meeting → AssemblyAI {meeting.aai_region().upper()} · Esc undoes")
        time.sleep(MEETING_NOTICE_SEC)
        while self._meeting_writer is writer:
            show(meeting.elapsed_caption(time.monotonic() - self._meeting_started))
            time.sleep(1.0)

    def _stop_meeting(self, transcribe: bool = True) -> None:
        writer, item = self._meeting_writer, self._meeting_item
        recorder, self._recorder = self._recorder, Recorder()
        self._meeting_writer = self._meeting_item = None
        if self._overlay is not None:
            self._overlay.set_target(None)
        self._reset()

        def finish():
            try:
                recorder.stop()  # gives up after a few seconds if the audio system hangs
            except Exception as e:
                _log(f"meeting: closing the microphone failed: {e!r}")
            _notify_if_audio_stuck()
            try:
                writer.close()
            except Exception as e:
                _log(f"meeting: finishing the audio file failed: {e!r}")
            _log(f"meeting stopped: {writer.seconds:.0f}s in {writer.path}")
            if not transcribe:
                item.drop()
                _log(f"meeting discarded; its audio stays at {writer.path}")
                self._refresh_meetings_item()
                return
            item.state = "waiting"
            item.seconds = round(writer.seconds, 1)
            item.save()
            self._meeting_announce = True
            self._meeting_kick.set()

        threading.Thread(target=finish, daemon=True).start()

    def _meeting_loop(self) -> None:
        """Transcribes waiting meetings: at launch, after each stop, every
        few minutes while some wait, and on the menu's retry."""
        active = {self._meeting_item.id} if self._meeting_item else set()
        for item in meeting.recover_interrupted(active):
            _log(f"meeting {item.id}: interrupted by a quit, transcribing what was recorded")
        self._meeting_kick.set()
        at_launch = True  # failed meetings get one more try at each launch
        while True:
            self._meeting_kick.wait(MEETING_RETRY_SEC)
            self._meeting_kick.clear()
            force, self._meeting_force = self._meeting_force, False
            announce, self._meeting_announce = self._meeting_announce, False
            launch, at_launch = at_launch, False
            self._meeting_running = True  # an update waits: a relaunch mid-upload uploads again
            try:
                meeting.run_waiting(
                    force=force, at_launch=launch,
                    notify=lambda k, i, d: self._meeting_news(k, i, d, announce))
            except Exception as e:
                _log(f"meeting transcription loop: {e!r}")
            finally:
                self._meeting_running = False
            self._refresh_meetings_item()

    def _meeting_news(self, kind: str, item, detail: str, announce: bool) -> None:
        if kind == "done":
            _log(f"meeting {item.id} transcribed → {detail}")
            rumps.notification("Meeting transcript ready", Path(detail).name,
                               "Click to open it.", data={"open": detail})
        elif kind == "offline":
            _log(f"meeting {item.id}: offline, will try again")
            if announce:
                rumps.notification("Offline now", "The meeting is saved.",
                                   "It will be transcribed when you're back online.")
        elif kind == "failed":
            _log(f"meeting {item.id}: transcription failed ({item.attempts}x): {detail}")
            rumps.notification("Meeting not transcribed yet", detail[:80],
                               f"The audio is kept. vlow tries again every few hours for "
                               f"{meeting.GIVE_UP_DAYS} days.")
        elif kind == "needs_you":
            _log(f"waited-for-you: meeting {item.id} still failing after "
                 f"{meeting.GIVE_UP_DAYS} days ({item.attempts} tries): {detail}")
            rumps.notification("Meeting still not transcribed", detail[:80],
                               "vlow stopped retrying. Its menu → retry, once the cause is fixed.")
        self._refresh_meetings_item()

    def _refresh_meetings_item(self) -> None:
        text = meeting.describe_waiting(meeting.waiting())

        def push():
            self._meetings_item.title = text or "Meetings"
            self._meetings_item._menuitem.setHidden_(not text)

        on_main_thread(push)

    def _menu_retry_meetings(self, _) -> None:
        _log("menu: retry waiting meetings")
        self._meeting_force = True
        self._meeting_kick.set()

    def _stop_and_transcribe(self, press_return: bool = False) -> None:
        """Hand the recording to the queue and go straight back to idle, so
        the next double-tap can start recording immediately. `press_return`
        sends the text off with Return once it is pasted."""
        target, self._target_app = self._target_app, None
        meum_tab, self._target_meum_tab = self._target_meum_tab, None
        why = "Option+Return stop → queued, then Return" if press_return else "stop → queued"
        self._to_state(State.IDLE, why)
        if self._overlay is not None:
            # Morph straight to the transcribing wave. The job reaches the
            # queue ~110ms later on the worker thread; going through _sync
            # here would hide the pill and re-show it, which flickers.
            self._overlay.show_busy()
        # recorder.stop() blocks ~110ms in PortAudio stream teardown — off
        # the main thread, or the overlay's transition drops frames.
        threading.Thread(
            target=self._enqueue, args=(self._recorder, target, meum_tab, press_return),
            daemon=True
        ).start()
        self._recorder = Recorder()  # the queue owns the old one's buffer now

    def _enqueue(self, recorder, target, meum_tab=None, press_return=False) -> None:
        if meum_tab is not None and hasattr(meum_tab, "result"):
            try:
                meum_tab = meum_tab.result(timeout=2.0)  # normally answered long ago
            except Exception:
                meum_tab = None
        try:
            audio = recorder.stop()
        except Exception as e:
            _log(f"recorder stop failed: {e!r}")
            traceback.print_exc()
            sys.stderr.flush()
            return
        _notify_if_audio_stuck()
        if audio.size == 0 or _is_silent(audio):
            _log(f"nothing captured ({audio.size / 16000:.1f}s, silent) — not queueing")
            on_main_thread(lambda: (self._sync_overlay(), self._refresh_status_icon()))
            if audio.size:
                try:
                    from .transcribe import resolve_backend
                    engine = _engine_word(resolve_backend(audio))
                except Exception:
                    engine = ""
                history.record("recording", audio.size / 16000, engine, "silence")
                _notify_silent()
            return
        if not self._config.get("paste_to_origin_app", True):
            target = meum_tab = None  # paste wherever focus is when the text is ready
        self._queue.submit(audio, target, meum_tab, press_return)

    def _on_job_empty(self, job) -> None:
        """A transcription failed or came back empty: say so, rather than let
        its blob dissolve with nothing pasted."""
        history.record("recording", job.seconds, _engine_word(job.backend),
                       "failed" if job.error else "no speech", reason=_reason_phrase(job.error))
        if job.error:
            reason = job.error.splitlines()[0][:160] if job.error.strip() else "unknown error"
            rumps.notification(
                "Transcription failed",
                reason,
                "The audio is saved: menubar → Reveal Last Recording.",
            )
        else:
            rumps.notification(
                "vlow heard no speech",
                "Nothing was pasted.",
                "The audio is saved: menubar → Reveal Last Recording.",
            )

    def _on_queue_change(self) -> None:
        """Queue depth changed (any thread) — resync the overlay and icon."""
        def push() -> None:
            self._sync_overlay()
            self._refresh_status_icon()
        on_main_thread(push)

    def _sync_overlay(self) -> None:
        """The pill always shows *the current thing*: live audio while
        recording, otherwise the newest transcription still running. Only the
        older pending ones bud off to its left as blobs — so a single
        recording transcribes in the pill exactly as it always did, and a
        second one is what pushes the first out into a blob."""
        if self._overlay is None:
            return
        ids = self._queue.pending_ids()  # oldest first
        if self._state in (State.RECORDING, State.STREAMING):
            # The pill is showing live audio, so every job needs its own blob.
            self._overlay.set_jobs(ids)
            self._overlay.show_recording()
        elif self._state is State.FINALIZING:
            self._overlay.set_jobs(ids)
            self._overlay.show_busy()
        elif ids:
            self._overlay.set_jobs(ids[:-1])  # newest one is the pill
            self._overlay.show_busy()
        else:
            self._overlay.set_jobs([])
            self._overlay.hide()

    def _refresh_status_icon(self) -> None:
        """One place that decides the menubar icon, now that recording and
        transcribing can be true at the same time."""
        if not self._ready:
            self._set_status_icon("loading")
        elif self._state in (State.RECORDING, State.STREAMING):
            self._set_status_icon("recording")
        elif self._state is State.FINALIZING or self._queue.is_busy():
            self._set_status_icon("busy")
        else:
            self._set_status_icon("idle")

    def _deliver_job(self, job) -> None:
        """Paste one finished job (delivery thread, already in order)."""
        self._last_text = job.text
        engine = _engine_word(job.backend)
        outcome = self._deliver_to_meum(job.text, job.meum_tab, job.submit) if job.meum_tab else None
        if outcome is None:
            if job.target is None:
                paste(job.text, job.submit)
            else:
                return_focus = bool(self._config.get("return_focus_after_paste", True))
                self._deliver(job.text, job.target, return_focus, job.submit)
            outcome = ("ok", "")
        result, reason = outcome
        history.record("recording", job.seconds, engine, result, reason=reason,
                       chars=len(job.text), sent=job.submit and result == "ok")

    def _deliver_to_meum(self, text: str, tab: str, submit: bool = False):
        """Paste into the meum tab the recording started in. If meum can't
        (tab closed, meum quit), leave the text on the clipboard and say so,
        rather than pasting it into whatever is in front. Returns the outcome
        for the history, (result, reason), or None for a meum that has no
        tab.paste yet: then the ordinary app paste applies."""
        try:
            submitted = meum.paste(tab, text, submit)
            note = ""
            if submit:
                note = " with Return" if submitted else " (meum too old to press Return: not sent)"
                if not submitted:
                    on_main_thread(lambda: rumps.notification(
                        "Pasted, not sent", "This meum can't press Return after a paste.",
                        "Press Return in the tab yourself, or update meum.",
                    ))
            _log(f"pasted into meum tab {tab}{note}")
            if submit and not submitted:
                return ("not sent", "pasted, but this meum can't press Return")
            return ("ok", "")
        except meum.MeumError as e:
            code = e.code
            if code == "method_not_found":
                return None
            _log(f"meum paste into {tab} failed ({e}); text left on the clipboard")
        set_clipboard(text, transient=False)  # meant for the user's own ⌘V
        reason = {
            "not_found": "The meum tab you dictated into is closed.",
            "offline": "meum isn't running.",
        }.get(code, "meum couldn't paste it into the tab.")
        on_main_thread(lambda: rumps.notification(
            "vlow", "Transcription is on the clipboard", f"{reason} Paste it with ⌘V."
        ))
        return ("on clipboard", reason)

    def _deliver(self, text: str, target, return_focus: bool, submit: bool = False) -> None:
        try:
            how = paste_into(text, target, return_focus=return_focus, submit=submit)
            if how != "direct":
                _log(f"paste {how}: target {app_label(target)}")
        except Exception as e:
            _log(f"paste to target failed: {e!r}")
            try:
                paste(text)
            except Exception as e2:
                _log(f"paste failed: {e2!r}")

    def emergency_save(self) -> None:
        """SIGTERM while capturing: write whatever audio exists so far to the
        recordings folder. Runs on the termination thread, touches no UI.
        Queued jobs already have their own file under recordings.PENDING_DIR,
        written the moment they were enqueued."""
        state = self._state
        writer = self._meeting_writer
        if writer is not None:
            # The WAV is written as the meeting goes; add the last seconds.
            # Its waiting entry stays "recording" and is finished at launch.
            try:
                writer.close()
                _log(f"emergency save: meeting {writer.seconds:.0f}s → {writer.path}")
            except Exception as e:
                _log(f"emergency save: meeting audio failed: {e!r}")
            return
        queued = self._queue.depth()
        if queued:
            _log(f"emergency save: {queued} queued recording(s) already on disk")
        if state is State.RECORDING:
            audio = self._recorder.snapshot()
            path = save_float32(audio)
            _log(f"emergency save: {audio.size / 16000:.1f}s of recording → {path}")
        elif state is State.STREAMING and self._stream is not None:
            pcm = self._stream.snapshot_pcm16()
            path = save_int16_bytes(pcm)
            _log(f"emergency save: {len(pcm) / 32000:.1f}s of stream → {path}")
        else:
            _log(f"emergency save: nothing in flight (state={state.value})")

    def _reset(self) -> None:
        self._to_state(State.IDLE, "reset")
        self._sync_overlay()  # queued jobs keep their pill/blobs
        self._refresh_status_icon()
        self._restore_preserved_clipboard()
