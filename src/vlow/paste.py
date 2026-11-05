import os
import time

import objc

from AppKit import (
    NSApplicationActivateIgnoringOtherApps,
    NSPasteboard,
    NSPasteboardContentsCurrentHostOnly,
    NSPasteboardItem,
    NSPasteboardTypeString,
    NSWorkspace,
    NSWorkspaceApplicationKey,
    NSWorkspaceDidActivateApplicationNotification,
)
from Foundation import NSObject
from Foundation import NSData
from Quartz import (
    CGEventCreateKeyboardEvent,
    CGEventPost,
    CGEventSetFlags,
    kCGEventFlagMaskCommand,
    kCGHIDEventTap,
)

KEYCODE_V = 9
KEYCODE_RETURN = 36

# How long to wait after Cmd+V before restoring the user's clipboard. The
# target app has to consume the paste on its main thread; too short and we
# restore before it's read our text, too long and the user notices the flicker.
POST_PASTE_WAIT_SEC = 0.15


# Markers from nspasteboard.org that clipboard managers honor: don't record
# this (transient), and don't show it (concealed).
_TRANSIENT = "org.nspasteboard.TransientType"
_CONCEALED = "org.nspasteboard.ConcealedType"


def set_clipboard(text: str, transient: bool = True) -> None:
    """Put `text` on the clipboard for vlow's own Cmd+V. By default it stays
    on this Mac (no Universal Clipboard) and clipboard managers skip it: it
    is only there for the paste. `transient=False` is for text the user is
    meant to paste themselves later; that one is an ordinary clipboard entry."""
    pb = NSPasteboard.generalPasteboard()
    if transient:
        pb.prepareForNewContentsWithOptions_(NSPasteboardContentsCurrentHostOnly)
    pb.clearContents()
    item = NSPasteboardItem.alloc().init()
    item.setString_forType_(text, NSPasteboardTypeString)
    if transient:
        item.setString_forType_("", _TRANSIENT)
        item.setString_forType_("", _CONCEALED)
    if not pb.writeObjects_([item]):
        raise RuntimeError("could not write to the clipboard")


def synth_cmd_v() -> None:
    down = CGEventCreateKeyboardEvent(None, KEYCODE_V, True)
    CGEventSetFlags(down, kCGEventFlagMaskCommand)
    up = CGEventCreateKeyboardEvent(None, KEYCODE_V, False)
    CGEventSetFlags(up, kCGEventFlagMaskCommand)
    CGEventPost(kCGHIDEventTap, down)
    CGEventPost(kCGHIDEventTap, up)


def synth_return() -> None:
    """Press Return in the frontmost app (no modifiers: a plain Enter)."""
    for down in (True, False):
        event = CGEventCreateKeyboardEvent(None, KEYCODE_RETURN, down)
        CGEventSetFlags(event, 0)
        CGEventPost(kCGHIDEventTap, event)


def snapshot_clipboard() -> list[dict[str, bytes]]:
    """Capture every type of every item currently on the general pasteboard,
    so we can restore images, RTF, file URLs, etc. — not just plain text."""
    try:
        pb = NSPasteboard.generalPasteboard()
        items = pb.pasteboardItems() or []
        snap: list[dict[str, bytes]] = []
        for it in items:
            payload: dict[str, bytes] = {}
            for t in list(it.types() or []):
                data = it.dataForType_(t)
                if data is not None:
                    payload[str(t)] = bytes(data)
            if payload:
                snap.append(payload)
        return snap
    except Exception:
        return []


def restore_clipboard(snap: list[dict[str, bytes]]) -> None:
    try:
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        if not snap:
            return
        new_items = []
        for payload in snap:
            item = NSPasteboardItem.alloc().init()
            for t, b in payload.items():
                ns_data = NSData.dataWithBytes_length_(b, len(b))
                item.setData_forType_(ns_data, t)
            new_items.append(item)
        pb.writeObjects_(new_items)
    except Exception:
        pass  # a restore failure must never surface as a paste failure


def paste(text: str, submit: bool = False) -> None:
    """One-shot paste that preserves the user's clipboard: snapshot → write
    our text → Cmd+V → wait for target to consume → restore snapshot.
    `submit` presses Return after the paste, in the same app."""
    snap = snapshot_clipboard()
    set_clipboard(text)
    time.sleep(0.05)
    synth_cmd_v()
    time.sleep(POST_PASTE_WAIT_SEC)
    if submit:
        # After the wait: the app has read the paste by now, so the Return
        # lands behind the text, not in the middle of it.
        synth_return()
    restore_clipboard(snap)


def paste_no_restore(text: str) -> None:
    """Paste without touching the caller's snapshot — used inside streaming
    sessions where snapshot/restore is managed at session granularity to
    avoid flicker between chunks."""
    set_clipboard(text)
    time.sleep(0.05)
    synth_cmd_v()


# How long an app may take to become frontmost after we activate it, and
# how long to let it settle (become key) before the synthesized Cmd+V.
ACTIVATE_TIMEOUT_SEC = 1.5
ACTIVATE_SETTLE_SEC = 0.1


def frontmost_app():
    """The NSRunningApplication that owns the menu bar right now, or None."""
    try:
        return NSWorkspace.sharedWorkspace().frontmostApplication()
    except Exception:
        return None


def is_self(app) -> bool:
    """True when `app` is this vlow process (alerts and the Settings window
    make vlow the active app; it must never be a paste target)."""
    try:
        return app is not None and int(app.processIdentifier()) == os.getpid()
    except Exception:
        return False


class _ActivationObserver(NSObject):
    def initWithTracker_(self, tracker):
        self = objc.super(_ActivationObserver, self).init()
        if self is None:
            return None
        self._tracker = tracker
        return self

    def appActivated_(self, note) -> None:
        try:
            app = note.userInfo()[NSWorkspaceApplicationKey]
        except Exception:
            return
        if not is_self(app):
            self._tracker.last_other = app


class FrontmostTracker:
    """Remembers the most recent frontmost app that is not vlow, so a paste
    target can be chosen even while vlow itself is active (alert just
    dismissed, Settings window in front). Start on the main thread."""

    def __init__(self) -> None:
        self.last_other = None
        self._observer = None

    def start(self) -> None:
        front = frontmost_app()
        if not is_self(front):
            self.last_other = front
        self._observer = _ActivationObserver.alloc().initWithTracker_(self)
        NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self._observer, "appActivated:", NSWorkspaceDidActivateApplicationNotification, None
        )

    def target(self):
        """Where a transcription started now should be pasted: the frontmost
        app, unless that is vlow — then the app active before it."""
        front = frontmost_app()
        if not is_self(front):
            return front
        return self.last_other


def app_label(app) -> str:
    if app is None:
        return "none"
    try:
        return f"{app.localizedName()} (pid {app.processIdentifier()})"
    except Exception:
        return "unknown app"


def _is_frontmost(app) -> bool:
    cur = frontmost_app()
    return cur is not None and cur.processIdentifier() == app.processIdentifier()


def activate_and_wait(app, timeout: float = ACTIVATE_TIMEOUT_SEC) -> bool:
    """Bring `app` to the front and wait until macOS reports it frontmost.
    Call from a worker thread: NSWorkspace only learns about the switch
    while the main runloop is free to run."""
    if app is None or app.isTerminated():
        return False
    if _is_frontmost(app):
        return True
    app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_frontmost(app):
            return True
        time.sleep(0.01)
    return False


def paste_into(text: str, target, return_focus: bool = True, submit: bool = False) -> str:
    """Paste `text` into `target` (an NSRunningApplication captured when the
    recording started), then hand focus back to whatever the user is looking
    at now. Falls back to a plain paste into the current app when the target
    is gone or refuses to come forward. Blocking — run on a worker thread.
    `submit` presses Return after the paste, before focus goes back.
    Returns "direct" | "switched" | "fallback" for the log."""
    current = frontmost_app()
    if target is None:
        paste(text, submit)
        return "direct"
    if target.isTerminated() or is_self(target):
        # The app it belongs to is gone: paste where the user is, but don't
        # send it off there (same rule as the fallback below).
        paste(text)
        return "fallback"
    if current is not None and current.processIdentifier() == target.processIdentifier():
        paste(text, submit)
        return "direct"
    if not activate_and_wait(target):
        # The text lands wherever the user is now; sending it off there
        # with a Return would be one step too far.
        paste(text)
        return "fallback"
    time.sleep(ACTIVATE_SETTLE_SEC)
    paste(text, submit)
    # Hand focus back to where the user is — unless that is vlow itself
    # (an alert or the Settings window), which has nothing to type into.
    if return_focus and current is not None and not is_self(current):
        activate_and_wait(current)
    return "switched"
