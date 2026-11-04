"""One menubar vlow per user.

Two copies would mean two icons, two hotkey monitors and every dictation
pasted twice. The running copy holds an exclusive lock on a file in vlow's
own folder; the kernel drops the lock when that process exits in any way,
crash included, so a stale file never blocks a start. The file holds the
pid, only so the refusal can name it.
"""

import fcntl
import os
from pathlib import Path

LOCK_PATH = Path.home() / "Library" / "Application Support" / "vlow" / "app.lock"

_held = None  # the open lock file; kept for the life of the process


def running_pid() -> int | None:
    """The pid of the menubar vlow, or None when none runs."""
    try:
        with open(LOCK_PATH, "r") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                text = f.read().strip()
                return int(text) if text.isdigit() else -1
            fcntl.flock(f, fcntl.LOCK_UN)
            return None
    except FileNotFoundError:
        return None


def claim() -> int | None:
    """Become the one menubar vlow. Returns None on success, else the pid
    of the copy that already runs (-1 if it can't be read)."""
    global _held
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOCK_PATH, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        text = f.read().strip()
        f.close()
        return int(text) if text.isdigit() else -1
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    _held = f
    return None
