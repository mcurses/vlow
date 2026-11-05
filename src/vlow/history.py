"""A short record of each dictation, for `vlow status --json` and the board.

One JSON line per dictation in vlow's own folder: when, how long, which
engine, and how it ended. Never the text: that stays in the recordings
folder, next to its audio. The file keeps about two months (enough for
"AssemblyAI minutes this month") and at most MAX_LINES lines.
"""

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

PATH = Path.home() / "Library" / "Application Support" / "vlow" / "history.jsonl"
MAX_LINES = 5000
KEEP_DAYS = 62

_lock = threading.Lock()
_writes = 0
on_record = None  # the running app's hook: feed the board after a dictation
enabled = False  # the running app turns this on while a board is connected


def record(kind: str, seconds: float, engine: str, result: str,
           reason: str = "", chars: int = 0, sent: bool = False) -> None:
    """kind: "recording" | "stream". engine: "on-device" | "assemblyai".
    result: "ok" | "failed" | "no speech" | "silence". Never raises.
    Records nothing unless `enabled`: the history exists for the board."""
    global _writes
    if not enabled:
        return
    entry = {
        "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind,
        "seconds": round(float(seconds), 1),
        "engine": engine,
        "result": result,
    }
    if reason:
        entry["reason"] = reason.strip().splitlines()[0][:160] if reason.strip() else ""
    if chars:
        entry["chars"] = int(chars)
    if sent:
        entry["sent"] = True
    try:
        with _lock:
            PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
            _writes += 1
            if _writes % 50 == 1:
                _trim()
    except OSError:
        pass
    if on_record is not None:
        try:
            on_record()
        except Exception:
            pass


def read(since: datetime | None = None) -> list[dict]:
    """Entries, oldest first; only those at or after `since` if given."""
    try:
        lines = PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
            t = datetime.fromisoformat(e["t"])
        except (ValueError, KeyError, TypeError):
            continue
        if since is None or t >= since:
            e["_t"] = t
            out.append(e)
    return out


def _trim() -> None:
    """Drop entries older than KEEP_DAYS and beyond MAX_LINES (lock held)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
    try:
        lines = PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    kept = []
    for line in lines[-MAX_LINES:]:
        try:
            if datetime.fromisoformat(json.loads(line)["t"]) >= cutoff:
                kept.append(line)
        except (ValueError, KeyError, TypeError):
            continue
    if len(kept) == len(lines):
        return
    tmp = PATH.with_suffix(f".{int(time.time())}.tmp")
    tmp.write_text("".join(l + "\n" for l in kept), encoding="utf-8")
    tmp.replace(PATH)
