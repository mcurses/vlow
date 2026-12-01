"""User config: ~/.config/vlow/config.toml (edited by the Settings window)
with .env / environment variables as fallbacks for keys it doesn't set."""

import os
import tomllib
from pathlib import Path

from .resources import dotenv_candidates

CONFIG_PATH = Path.home() / ".config" / "vlow" / "config.toml"

_DEFAULTS = {
    "hotkey": "fn",
    "mode": "toggle",  # "toggle" (double-tap) or "ptt" (hold-to-talk)
    "repaste_hotkey": "",  # global shortcut for Re-paste Last; empty = none
    "paste_to_origin_app": True,  # batch: deliver text to the app that was frontmost at start
    "return_focus_after_paste": True,  # then return to the app the user is in now
    "hold_to_stream": True,  # toggle mode: hold the hotkey to stream live (AssemblyAI)
    "tap_to_record": "double",  # toggle mode: "double" or "single" tap starts and stops
    "known_words": [],  # bias all backends toward these names/terms
    "aai_region": "eu",  # where AssemblyAI processes and stores: "eu" or "us"
    "aai_keep_remote": False,  # False: delete each transcript at AssemblyAI once read
    "meetings_dir": "~/Transcriptions",  # meeting transcripts; audio in its audio/ folder
    "meeting_name_speakers": True,  # meetings: AssemblyAI puts names to the speakers
    "stream_to_start_tab": False,  # meum: a held stream keeps feeding the tab it started in
    "board": "",  # the vinea board vlow feeds (vlow board connect); empty = none
}

# Per region: the pre-recorded API and the streaming host. EU keeps audio and
# transcripts inside the EU.
AAI_REGIONS = {
    "eu": ("https://api.eu.assemblyai.com", "streaming.eu.assemblyai.com"),
    "us": ("https://api.assemblyai.com", "streaming.us.assemblyai.com"),
}


def aai_region() -> str:
    """The AssemblyAI region from config.toml (re-read per call, like
    known_words); anything unknown falls back to EU."""
    region = str(load().get("aai_region") or "eu").lower()
    return region if region in AAI_REGIONS else "eu"


def aai_keep_remote() -> bool:
    return load().get("aai_keep_remote") is True


def known_words() -> list[str]:
    """Return the configured list of names / terms to bias transcription
    toward. Always re-reads config so users can edit config.toml without
    restarting (relevant for streaming which constructs config per session)."""
    conf = load()
    raw = conf.get("known_words") or []
    return [str(w).strip() for w in raw if str(w).strip()]


def load_dotenv() -> None:
    """Load .env files into os.environ (won't overwrite existing vars).

    Checked in order: the repo root (dev checkout), then ~/.config/vlow/.env
    (the release bundle has no repo). setdefault keeps the first hit."""
    for path in dotenv_candidates():
        if path.exists():
            _load_env_file(path)


def _load_env_file(path: Path) -> None:
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key or not _:
            continue
        os.environ.setdefault(key, value)


TOML_TO_ENV = {
    "assemblyai_api_key": "ASSEMBLYAI_API_KEY",
    "backend": "VLOW_BACKEND",
    "local_model": "VLOW_LOCAL_MODEL",
    "auto_threshold_sec": "VLOW_AUTO_THRESHOLD_SEC",
    "aai_language": "VLOW_AAI_LANGUAGE",
}


def load() -> dict:
    load_dotenv()
    conf = dict(_DEFAULTS)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            conf.update(tomllib.load(f))
    # Mirror the env-backed keys into os.environ (other modules read that).
    # config.toml is the central config, so a key it sets overrides .env and
    # the shell; keys it leaves out fall back to whatever the environment has.
    for toml_key, env_key in TOML_TO_ENV.items():
        if toml_key not in conf:
            continue
        value = conf[toml_key]
        if value is None or value == "":
            os.environ.pop(env_key, None)
        else:
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            os.environ[env_key] = str(value)
    return conf
