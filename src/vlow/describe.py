"""The words vlow uses to tell a user how it works right now.

The menu, the "vlow ready" notification and the hold gesture all describe
the same facts (which key, tap or double-tap, whether holding streams and
where). They are derived here from the live settings, in one place, so no
surface can say "hold to stream" while holding in fact can't.
"""

import os

from . import local_models
from .transcribe import auto_threshold_sec, backend_name

# The names the Settings window uses for the hotkeys.
HOTKEY_NAMES = {
    "fn": "Fn / Globe",
    "right_opt": "Right Option",
    "left_opt": "Left Option",
    "right_cmd": "Right Command",
}

PARAKEET = "parakeet-tdt-0.6b-v3"


def hotkey_name(key: str) -> str:
    return HOTKEY_NAMES.get(key, key.replace("_", " ").title())


def short_model(key: str) -> str:
    return "Parakeet" if key.startswith("parakeet") else "Whisper"


def backend_label() -> str:
    """The menu's backend line, in the Settings window's words."""
    name = backend_name()
    model = short_model(local_models.selected_key())
    if name == "auto":
        if not os.environ.get("ASSEMBLYAI_API_KEY"):
            return f"Backend: Auto ({model}; add an AssemblyAI key for recordings over {auto_threshold_sec():.0f} s)"
        return f"Backend: Auto ({model}; AssemblyAI over {auto_threshold_sec():.0f} s)"
    if name == "mlx":
        return f"Backend: On-device ({model})"
    return "Backend: AssemblyAI"


def streaming_route() -> str:
    """Where a hold would stream right now, without side effects:

    "on-device"  Parakeet is selected and downloaded
    "assemblyai" the cloud streams it (a key is set)
    "whisper"    on-device backend with Whisper: refused, Whisper can't stream
    "no-key"     the cloud would stream it, but no AssemblyAI key is set
    """
    backend = backend_name()
    has_key = bool(os.environ.get("ASSEMBLYAI_API_KEY"))
    if backend != "assemblyai":
        model = local_models.selected()
        if model.key == PARAKEET and local_models.is_downloaded(model):
            return "on-device"
        if backend == "mlx":
            return "whisper"
    return "assemblyai" if has_key else "no-key"


_ROUTE_WORDS = {
    "on-device": "hold streams on this Mac",
    "assemblyai": "hold streams via AssemblyAI",
    "whisper": "hold can't stream with Whisper (pick Parakeet)",
    "no-key": "hold can't stream: no AssemblyAI key",
}


def gesture_lines(config: dict) -> list[str]:
    """The menu's first lines: how to dictate, in this configuration."""
    key = hotkey_name(config.get("hotkey", "fn"))
    if config.get("mode", "toggle") == "ptt":
        return [f"Hold {key} to talk"]
    tap = "Tap" if config.get("tap_to_record") == "single" else "Double-tap"
    first = f"{tap} {key} to record"
    if config.get("hold_to_stream", True) and streaming_route() in ("on-device", "assemblyai"):
        first += " · hold to stream"
    return [first, "⌥ Return twice while recording: paste and send"]


def ready_notification(config: dict) -> tuple[str, str, str]:
    """(title, subtitle, message) for the one-time "vlow ready" card."""
    key = hotkey_name(config.get("hotkey", "fn"))
    backend = backend_label().removeprefix("Backend: ")
    if config.get("mode", "toggle") == "ptt":
        words = _ROUTE_WORDS[streaming_route()].removeprefix("hold ")
        return "vlow ready", f"Push to talk · {words}", f"Hold {key} to talk."
    tap = "Tap" if config.get("tap_to_record") == "single" else "Double-tap"
    if not config.get("hold_to_stream", True):
        return "vlow ready", f"{backend} · hold to stream is off", f"{tap} {key} to record."
    route = streaming_route()
    message = f"{tap} {key} to record"
    message += ", hold to stream." if route in ("on-device", "assemblyai") else "."
    return "vlow ready", f"{backend} · {_ROUTE_WORDS[route]}", message


# System Settings → Keyboard → "Press 🌐 key to", by its stored value.
_FN_ACTIONS = {
    1: "changes the input source",
    2: "shows Emoji & Symbols",
    3: "starts macOS dictation",
}


def fn_key_action() -> str:
    """What macOS itself does on a Fn / Globe press, in words; "" when it
    does nothing (or the setting can't be read). With Fn as the hotkey any
    action here fires on the same taps vlow listens to."""
    try:
        from CoreFoundation import CFPreferencesCopyAppValue

        value = CFPreferencesCopyAppValue("AppleFnUsageType", "com.apple.HIToolbox")
    except Exception:
        return ""
    if value is None:  # never changed: macOS acts on the key by default
        return "reacts to it too"
    try:
        return _FN_ACTIONS.get(int(value), "")
    except (TypeError, ValueError):
        return ""
