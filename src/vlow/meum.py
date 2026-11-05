"""Paste into the meum terminal tab a dictation started in.

meum (a terminal workspace app, bundle id io.github.mcurses.meum) keeps many
terminal tabs in one window, so remembering "the app that was in front" is not
enough: by the time the text is ready the user may be in another workspace.
When a recording starts in meum, vlow asks meum's control socket which tab
has focus and keeps its id; when the text is ready, it asks meum to paste
into that tab. meum inserts it as a real (bracketed) paste without changing
focus or touching the clipboard.

The socket speaks newline-delimited JSON-RPC:
  request : {"id": 1, "method": "workspace.list", "params": {}}
  response: {"id": 1, "result": ...} or {"id": 1, "error": {"code": "not_found", ...}}
It is mode 0600, so only this user's processes can connect.
"""

import json
import os
import socket
from pathlib import Path
from typing import NamedTuple

BUNDLE_ID = "io.github.mcurses.meum"

# Asked on the main thread when a recording starts, so it has to be quick;
# a local socket answers in a few milliseconds.
FOCUS_TIMEOUT_SEC = 0.5
PASTE_TIMEOUT_SEC = 3.0


class MeumError(Exception):
    """meum answered with an error, or could not be reached (code "offline")."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


def socket_path() -> Path:
    env = os.environ.get("MEUM_SOCKET")
    return Path(env) if env else Path.home() / ".local" / "state" / "meum" / "meum.sock"


def _call(method: str, params: dict, timeout: float):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(socket_path()))
            s.sendall(json.dumps({"id": 1, "method": method, "params": params}).encode() + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError as e:
        raise MeumError("offline", str(e)) from e
    try:
        reply = json.loads(buf)
    except ValueError as e:
        raise MeumError("bad_reply", buf[:200].decode(errors="replace")) from e
    if reply.get("error"):
        err = reply["error"]
        raise MeumError(str(err.get("code", "error")), str(err.get("message", "")))
    return reply.get("result")


def is_meum(app) -> bool:
    """True if `app` (an NSRunningApplication) is meum."""
    try:
        return app is not None and str(app.bundleIdentifier() or "") == BUNDLE_ID
    except Exception:
        return False


class Focused(NamedTuple):
    tab: str
    # The session running in the tab, the tab's labels (put there by
    # whatever tool knows them) and the workspace's name, as meum
    # reports them. Display only: any local process can name itself
    # anything, so delivery always goes by tab id.
    name: str | None = None
    labels: tuple[str, ...] = ()
    workspace: str | None = None

    def caption(self) -> str:
        """What the recording pill shows: "Shop · reviewer", the
        workspace alone without labels, or "" when meum named neither."""
        return " · ".join(x for x in (self.workspace, " ".join(self.labels)) if x)


def _clean(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _workspaces() -> list:
    try:
        found = _call("workspace.list", {}, FOCUS_TIMEOUT_SEC)
    except MeumError:
        return []
    return [w for w in found if isinstance(w, dict)] if isinstance(found, list) else []


def focused() -> Focused | None:
    """The terminal tab that has focus in meum, or None if meum can't say or
    the focused tab is a widget (a browser, say), which takes no paste; then
    the ordinary app paste applies."""
    try:
        result = _call("tab.focused", {}, FOCUS_TIMEOUT_SEC) or {}
        tab = result.get("tab")
        if not tab or result.get("widget"):
            return None
        labels = result.get("labels")
        labels = tuple(x for x in map(_clean, labels if isinstance(labels, list) else []) if x)
        ws_id = result.get("workspace")
        ws_name = next((_clean(w.get("name")) for w in _workspaces() if ws_id and w.get("id") == ws_id), "")
        return Focused(str(tab), _clean(result.get("name")) or None, labels, ws_name or None)
    except MeumError as e:
        if e.code != "method_not_found":
            return None
    except AttributeError:  # a result that isn't an object
        return None
    # Older meum: the selected workspace's focused tab says the same thing.
    for ws in _workspaces():
        if ws.get("selected") and ws.get("focusedTabID"):
            return Focused(str(ws["focusedTabID"]), workspace=_clean(ws.get("name")) or None)
    return None


def diagnose() -> str:
    """One line for `vlow status`: whether vlow can reach meum and whether
    that meum serves what vlow uses. Without it, dictating into meum falls
    back to an ordinary paste and the pill names no tab."""
    path = socket_path()
    if not path.exists():
        return f"not found (no socket at {path}): dictating into meum uses an ordinary paste"
    try:
        info = _call("system.ping", {}, FOCUS_TIMEOUT_SEC) or {}
    except MeumError as e:
        if e.code == "method_not_found":
            return f"reachable at {path} (an older meum without system.ping)"
        return f"socket at {path}, but meum doesn't answer ({e.code})"
    methods = set(info.get("methods") or []) if isinstance(info, dict) else set()
    missing = [m for m in ("tab.focused", "tab.paste") if methods and m not in methods]
    version = info.get("version") or "development build"
    line = f"meum {version}, API {info.get('api', '?')}, at {path}"
    if missing:
        line += f"; missing {', '.join(missing)}: dictation pastes the ordinary way"
    return line


def paste(tab: str, text: str, submit: bool = False) -> bool:
    """Paste `text` into `tab`. Raises MeumError if meum can't (tab closed:
    "not_found"; no terminal for it: "unavailable"; meum not running:
    "offline"; a meum without this method: "method_not_found").
    Returns whether meum pressed Return: a meum older than the submit flag
    ignores it and answers without "submitted", and then the text simply
    stays unsent (no separate Return: it could overtake the paste)."""
    params = {"tab": tab, "text": text}
    if submit:
        # meum presses Return after the pasted text, on the same path, so the
        # Return can't overtake a long paste.
        params["submit"] = True
    result = _call("tab.paste", params, PASTE_TIMEOUT_SEC)
    return isinstance(result, dict) and result.get("submitted") is True
