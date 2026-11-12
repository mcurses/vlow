"""Every menubar vlow running for this user, whichever copy it is.

Since the single-instance lock (single.py) a second copy refuses to start.
An older copy that predates the lock (a source checkout, an earlier
release) still runs beside a new one, and each copy points the `vlow`
command and the login item at itself when it starts, so the last one
started wins. The running copy uses this list to leave both alone while
an older copy runs, and `vlow status` prints it. vlow never quits or
signals another copy; it only names it.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import NamedTuple

# A menubar vlow is a vlow started without a subcommand:
#   …/vlow.app/Contents/MacOS/vlow             the release bundle
#   …/vlow.app/Contents/MacOS/vlow -m vlow     the thin launchd bundle
#   …/.venv/bin/vlow                           the console script
#   …/python3.12 -m vlow                       a checkout run by hand
# A command with anything after it (`vlow status`) is the CLI, not the app.
_APP = re.compile(r"^(?P<exe>.*/vlow)(?: -m vlow)?$|^(?P<py>.*/python[0-9.]*) -m vlow$")


class Instance(NamedTuple):
    pid: int
    path: str  # the executable, as the process was started

    def describe(self) -> str:
        return f"pid {self.pid}: {self.path}"


def parse(ps_output: str, exclude: int | None = None) -> list[Instance]:
    found = []
    for line in ps_output.splitlines():
        pid_text, _, command = line.strip().partition(" ")
        if not pid_text.isdigit():
            continue
        m = _APP.match(command.strip())
        if m is None or int(pid_text) == exclude:
            continue
        found.append(Instance(int(pid_text), m.group("exe") or m.group("py")))
    return found


def running(exclude_self: bool = True) -> list[Instance]:
    """Menubar vlows of this user, oldest pid first; [] if ps fails."""
    try:
        out = subprocess.run(
            ["ps", "-x", "-o", "pid=,command="], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted(parse(out, os.getpid() if exclude_self else None))
