"""Central settings: ~/.config/vlow/config.toml is the source of truth.

The Settings window (settings_window.py → native/VlowSettings.swift) edits
these values; this module validates them, writes the file and mirrors the
env-backed keys into os.environ so the running app picks them up.
"""

import json
import os
from pathlib import Path

from . import login_item
from .config import AAI_REGIONS, CONFIG_PATH, TOML_TO_ENV, load as load_config
from .hotkey import HOTKEYS
from .local_models import DEFAULT_MODEL, MODELS
from .replay import validate_hotkey
from .transcribe import DEFAULT_AUTO_THRESHOLD_SEC, VALID_BACKENDS

VALID_MODES = ("toggle", "ptt")
VALID_TAPS = ("double", "single")

# Everything the Settings window shows, with the value a fresh install gets.
DEFAULTS: dict = {
    "hotkey": "fn",
    "mode": "toggle",
    "repaste_hotkey": "",  # pynput spec, e.g. "<ctrl>+<cmd>+v"; empty = off
    "paste_to_origin_app": True,  # batch mode: paste into the app that was frontmost at start
    "return_focus_after_paste": True,  # ... and then go back to where the user is now
    "hold_to_stream": True,  # toggle mode: holding the hotkey streams live (Parakeet on-device, else AssemblyAI)
    "tap_to_record": "double",  # toggle mode: "double" or "single" tap starts and stops
    "stream_to_start_tab": False,  # meum: a held stream keeps feeding the tab it started in
    "backend": "mlx",
    "local_model": DEFAULT_MODEL,
    "auto_threshold_sec": DEFAULT_AUTO_THRESHOLD_SEC,
    "assemblyai_api_key": "",
    "aai_language": "",
    "aai_region": "eu",
    "aai_keep_remote": False,
    "known_words": ["vlow"],
    "meetings_dir": "~/Transcriptions",  # meeting transcripts; audio in its audio/ folder
    "meeting_name_speakers": True,  # ask AssemblyAI to put names to the speakers
    "check_updates": True,
    "install_updates_when_idle": False,  # install a found update unasked once vlow is idle
    "board": "",  # vinea board fed by the running vlow; empty = none
}

_HEADER = """\
# vlow configuration — edited by the Settings window (menubar → Settings…).
# Values here take precedence over .env and environment variables.
"""


def current() -> dict:
    """Effective values as the Settings window should display them."""
    conf = load_config()  # merges config.toml over .env / env into os.environ
    out = {}
    for key, default in DEFAULTS.items():
        env_key = TOML_TO_ENV.get(key)
        if env_key:
            value = os.environ.get(env_key)
            if value is None or value == "":
                value = conf.get(key, default)
        else:
            value = conf.get(key, default)
        out[key] = value
    out = normalize(out)
    out["config_path"] = str(CONFIG_PATH)
    # Not a config.toml key: the LaunchAgent on disk is the source of truth,
    # so the toggle always shows what macOS will actually do at next login.
    out["start_at_login"] = login_item.enabled()
    # The window renders the model picker and download rows from this list,
    # so Python stays the single source of truth for names and sizes.
    out["local_models"] = [
        {
            "key": m.key,
            "name": m.display,
            "size": f"About {m.approx_bytes / 1e9:.1f} GB",
            "blurb": m.blurb,
        }
        for m in MODELS.values()
    ]
    # Nor is the CLI symlink a config key: the link on disk is the truth, and
    # the window also needs to know whether the user's shell can see it.
    from . import cli_link

    link = cli_link.status()
    out["cli_state"] = link["state"]
    out["cli_link"] = link["link"]
    out["cli_on_path"] = link["on_path"]
    out["cli_path_line"] = link["path_line"]

    from .updater import current_version, last_auto_update  # local: updater pulls in AppKit lazily

    out["app_version"] = current_version()
    out["last_auto_update"] = last_auto_update()
    # Read-only facts the window explains: what macOS does with the Fn key
    # itself, and where the recordings are kept.
    from .describe import fn_key_action
    from .recordings import KEEP, RECORDINGS_DIR

    out["fn_key_action"] = fn_key_action()
    out["recordings_dir"] = str(RECORDINGS_DIR)
    out["recordings_kept"] = KEEP
    from .board import availability, default_board_id

    out["board_unavailable"] = availability()
    out["board_default"] = default_board_id()
    from .board import QUESTION

    out["board_question"] = QUESTION
    return out


def normalize(data: dict) -> dict:
    """Coerce + validate a settings dict (from the UI or from disk)."""
    out = {}
    hotkey = str(data.get("hotkey") or DEFAULTS["hotkey"])
    if hotkey not in HOTKEYS:
        raise ValueError(f"hotkey must be one of {', '.join(HOTKEYS)}, got {hotkey!r}")
    out["hotkey"] = hotkey

    mode = str(data.get("mode") or DEFAULTS["mode"])
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {VALID_MODES}, got {mode!r}")
    out["mode"] = mode

    taps = str(data.get("tap_to_record") or DEFAULTS["tap_to_record"]).lower()
    if taps not in VALID_TAPS:
        raise ValueError(f"tap_to_record must be one of {VALID_TAPS}, got {taps!r}")
    out["tap_to_record"] = taps

    out["repaste_hotkey"] = validate_hotkey(str(data.get("repaste_hotkey") or ""))

    for key in ("paste_to_origin_app", "return_focus_after_paste", "hold_to_stream", "stream_to_start_tab"):
        out[key] = _bool(data.get(key, DEFAULTS[key]))

    backend = str(data.get("backend") or DEFAULTS["backend"]).lower()
    if backend not in VALID_BACKENDS:
        raise ValueError(f"backend must be one of {VALID_BACKENDS}, got {backend!r}")
    out["backend"] = backend

    local_model = str(data.get("local_model") or DEFAULTS["local_model"]).lower()
    if local_model not in MODELS:
        raise ValueError(f"local_model must be one of {tuple(MODELS)}, got {local_model!r}")
    out["local_model"] = local_model

    raw = data.get("auto_threshold_sec", DEFAULTS["auto_threshold_sec"])
    try:
        threshold = float(raw)
    except (TypeError, ValueError) as e:
        raise ValueError(f"auto_threshold_sec must be a number, got {raw!r}") from e
    if threshold <= 0:
        raise ValueError("auto_threshold_sec must be positive")
    out["auto_threshold_sec"] = threshold

    out["assemblyai_api_key"] = str(data.get("assemblyai_api_key") or "").strip()
    out["aai_language"] = str(data.get("aai_language") or "").strip().lower()
    region = str(data.get("aai_region") or DEFAULTS["aai_region"]).lower()
    if region not in AAI_REGIONS:
        raise ValueError(f"aai_region must be one of {tuple(AAI_REGIONS)}, got {region!r}")
    out["aai_region"] = region
    out["aai_keep_remote"] = _bool(data.get("aai_keep_remote", DEFAULTS["aai_keep_remote"]))

    words: list[str] = []
    for w in data.get("known_words") or []:
        w = str(w).strip()
        if w and w not in words:
            words.append(w)
    out["known_words"] = words

    out["meetings_dir"] = str(data.get("meetings_dir") or DEFAULTS["meetings_dir"]).strip()
    out["meeting_name_speakers"] = _bool(
        data.get("meeting_name_speakers", DEFAULTS["meeting_name_speakers"]))
    out["check_updates"] = _bool(data.get("check_updates", DEFAULTS["check_updates"]))
    out["install_updates_when_idle"] = _bool(
        data.get("install_updates_when_idle", DEFAULTS["install_updates_when_idle"]))
    board = str(data.get("board") or "").strip()
    if board and (board.count("/") != 2 or not all(board.split("/"))):
        raise ValueError(f"board must be <owner>/<project>/<board>, got {board!r}")
    out["board"] = board
    return out


def set_value(key: str, value) -> None:
    """Change one setting in config.toml, keeping the others."""
    data = current()
    data[key] = value
    new = normalize(data)
    save(new)
    apply_env(new)


def _bool(raw) -> bool:
    return raw if isinstance(raw, bool) else str(raw).lower() in ("1", "true", "yes")


def apply_env(data: dict) -> None:
    """Mirror the env-backed keys into os.environ (empty → unset)."""
    for key, env_key in TOML_TO_ENV.items():
        value = data.get(key)
        if value is None or value == "":
            os.environ.pop(env_key, None)
        else:
            os.environ[env_key] = _env_str(value)


def _env_str(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def save(data: dict, path: Path = CONFIG_PATH) -> None:
    """Write config.toml atomically (tmp + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(_HEADER + to_toml(data))
    tmp.chmod(0o600)  # may hold the AssemblyAI key
    os.replace(tmp, path)


def ensure_config_file(path: Path = CONFIG_PATH) -> bool:
    """First launch: create config.toml seeded from whatever is effective now
    (.env / env vars) plus the one example known word. Returns True if the
    file was created."""
    if path.exists():
        return False
    save(current(), path)
    return True


def to_toml(data: dict) -> str:
    """Serialize our flat schema (strings, numbers, string lists)."""
    lines = []
    for key in DEFAULTS:
        if key not in data:
            continue
        lines.append(f"{key} = {_toml_value(data[key])}")
    return "\n".join(lines) + "\n"


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        inner = ",\n".join(f"    {_toml_value(v)}" for v in value)
        return f"[\n{inner},\n]"
    # TOML basic strings share JSON's escaping rules for our content.
    return json.dumps(str(value), ensure_ascii=False)
