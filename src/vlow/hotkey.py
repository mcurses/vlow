import os
import threading
import time
from typing import Callable, Optional

from Cocoa import NSEvent
from Foundation import NSOperationQueue


def _on_main_thread(fn: Callable[[], None]) -> None:
    """Dispatch a no-arg callable onto the main NSOperationQueue. Safe from
    any thread; AppKit objects must only be touched from the main thread."""
    NSOperationQueue.mainQueue().addOperationWithBlock_(fn)

NSEventMaskFlagsChanged = 1 << 12
NSEventMaskKeyDown = 1 << 10
NSEventTypeKeyDown = 10
# Shift, Control, Option, Command, Fn: a change in any other than the
# hotkey's own while it is held makes the press a chord.
_MODIFIER_MASK = (1 << 17) | (1 << 18) | (1 << 19) | (1 << 20) | (1 << 23)


class _EventStats:
    """Liveness counters for the NSEvent monitors, read by the watchdog
    heartbeat. If `last` keeps growing while the user is typing, the monitors
    are no longer receiving events (the 2026-08-05 wedge symptom)."""

    def __init__(self) -> None:
        self.total = 0
        self.hotkey = 0
        self._last_seen = 0.0

    def note(self, is_hotkey: bool) -> None:
        self.total += 1
        if is_hotkey:
            self.hotkey += 1
        self._last_seen = time.monotonic()

    def summary(self) -> str:
        if self.total == 0:
            return "flags-events: none seen yet"
        age = time.monotonic() - self._last_seen
        return f"flags-events: total={self.total} hotkey={self.hotkey} last={age:.0f}s ago"


EVENT_STATS = _EventStats()

HOTKEYS = {
    "fn":        (63, 1 << 23),  # NSEventModifierFlagFunction
    "right_cmd": (54, 1 << 20),  # NSEventModifierFlagCommand
    "right_opt": (61, 1 << 19),  # NSEventModifierFlagOption
    "left_opt":  (58, 1 << 19),  # NSEventModifierFlagOption
}
DEFAULT_HOTKEY = "fn"

DEBUG = bool(os.environ.get("VLOW_DEBUG"))


class TapHoldDetector:
    """Taps and holds of one modifier key: the toggle-mode gestures.

    `taps` is 2 (default) or 1. on_tap fires on a double-tap within
    `dt_threshold`, or, with taps=1, as soon as a single quick tap is
    released. on_hold_start fires when the key is held for `hold_threshold`
    and on_hold_end on its release; pass on_hold_start=None to turn holding
    off (every press then counts as a tap, however long).

    on_triple, if given, fires when a third press follows a double tap within
    `dt_threshold` of its second press. The double tap fires at once as
    always; the third tap only upgrades what it started.

    A press that is part of a chord (another key typed, or another modifier
    pressed, while it is down: Option+e, Fn+arrow) is never a tap or a hold,
    so a single-tap hotkey doesn't fire while the user types with it.
    `cancel_press()` marks the current press as such a chord from outside
    (used by SubmitTap, whose keys never reach the NSEvent monitors).

    Uses BOTH a global and a local NSEvent monitor: the global one fires
    while other apps are active (the common case for a menubar app), the
    local one covers the moments our own process is active. Requires
    Accessibility permission for the host process.
    """

    def __init__(
        self,
        on_tap: Callable[[], None],
        on_hold_start: Optional[Callable[[], None]] = None,
        on_hold_end: Optional[Callable[[], None]] = None,
        hotkey: str = DEFAULT_HOTKEY,
        taps: int = 2,
        dt_threshold: float = 0.35,
        hold_threshold: float = 0.30,
        on_triple: Optional[Callable[[], None]] = None,
    ) -> None:
        if hotkey not in HOTKEYS:
            raise ValueError(
                f"Unknown hotkey {hotkey!r}. Choose from: {', '.join(HOTKEYS)}"
            )
        if taps not in (1, 2):
            raise ValueError(f"taps must be 1 or 2, got {taps!r}")
        self._keycode, self._mask = HOTKEYS[hotkey]
        self._hotkey_name = hotkey
        self._on_tap = on_tap
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end or (lambda: None)
        self._taps = taps
        self._on_triple = on_triple
        self._double_press_time: Optional[float] = None
        self._dt_threshold = dt_threshold
        self._hold_threshold = hold_threshold
        self._lock = threading.Lock()
        # states: idle | pressed | released | held | doubletap | tripletap | chord
        self._state = "idle"
        self._first_press_time = 0.0
        self._was_pressed = False
        self._hold_timer: Optional[threading.Timer] = None
        self._dt_timer: Optional[threading.Timer] = None
        self._monitors: list = []

    def start(self) -> None:
        self._monitors = [
            NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged | NSEventMaskKeyDown, self._handle
            ),
            NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
                NSEventMaskFlagsChanged | NSEventMaskKeyDown, self._handle_local
            ),
        ]

    def stop(self) -> None:
        for m in self._monitors:
            if m is not None:
                NSEvent.removeMonitor_(m)
        self._monitors = []
        with self._lock:
            self._cancel_timers_locked()

    def cancel_press(self) -> None:
        """The key currently held is part of a chord: no tap, no hold."""
        with self._lock:
            if self._state in ("pressed", "doubletap", "tripletap"):
                self._cancel_timers_locked()
                self._double_press_time = None
                self._state = "chord"

    def _handle_local(self, event):
        self._handle(event)
        return event

    def _handle(self, event) -> None:
        if event.type() == NSEventTypeKeyDown:
            if self._was_pressed:
                self.cancel_press()
            return
        EVENT_STATS.note(event.keyCode() == self._keycode)
        if event.keyCode() != self._keycode:
            # Another modifier went down while ours is held: a chord.
            if self._was_pressed and event.modifierFlags() & _MODIFIER_MASK & ~self._mask:
                self.cancel_press()
            return
        pressed = bool(event.modifierFlags() & self._mask)
        if DEBUG:
            print(
                f"[hotkey] {self._hotkey_name} {'down' if pressed else 'up'} "
                f"state={self._state}",
                flush=True,
            )
        if pressed and not self._was_pressed:
            self._was_pressed = True
            self._on_physical_press()
        elif not pressed and self._was_pressed:
            self._was_pressed = False
            self._on_physical_release()

    def _on_physical_press(self) -> None:
        now = time.monotonic()
        fire_tap = False
        fire_triple = False
        with self._lock:
            self._cancel_timers_locked()
            double_at, self._double_press_time = self._double_press_time, None
            if (self._on_triple is not None and double_at is not None
                    and self._state in ("idle", "doubletap")
                    and now - double_at < self._dt_threshold):
                # A third tap right after a double tap. The double tap has
                # already fired (nothing waits for this one); this upgrades it.
                self._state = "tripletap"
                fire_triple = True
            elif (self._taps == 2 and self._state == "released"
                    and now - self._first_press_time < self._dt_threshold):
                self._state = "doubletap"
                self._double_press_time = now
                fire_tap = True
            else:
                self._state = "pressed"
                self._first_press_time = now
                if self._on_hold_start is not None:
                    self._hold_timer = threading.Timer(self._hold_threshold, self._hold_timeout)
                    self._hold_timer.daemon = True
                    self._hold_timer.start()
        if fire_tap:
            self._fire(self._on_tap)
        elif fire_triple:
            self._fire(self._on_triple)

    def _on_physical_release(self) -> None:
        fire = None
        with self._lock:
            if self._state == "pressed":
                # released before the hold threshold (or holding is off)
                self._cancel_timers_locked()
                if self._taps == 1:
                    self._state = "idle"
                    fire = self._on_tap
                else:  # may be the first half of a double-tap
                    self._state = "released"
                    self._dt_timer = threading.Timer(self._dt_threshold, self._dt_timeout)
                    self._dt_timer.daemon = True
                    self._dt_timer.start()
            elif self._state == "held":
                self._state = "idle"
                fire = self._on_hold_end
            elif self._state in ("doubletap", "tripletap", "chord"):
                self._state = "idle"
        if fire is not None:
            self._fire(fire)

    def _hold_timeout(self) -> None:
        # Timer fires on a Python thread — bounce the callback onto the main
        # runloop because consumers will likely touch AppKit (overlay, menubar).
        fire = False
        with self._lock:
            if self._state == "pressed":
                self._state = "held"
                fire = True
        if fire and self._on_hold_start is not None:
            _on_main_thread(lambda: self._fire(self._on_hold_start))

    def _dt_timeout(self) -> None:
        with self._lock:
            if self._state == "released":
                self._state = "idle"

    def _cancel_timers_locked(self) -> None:
        if self._hold_timer is not None:
            self._hold_timer.cancel()
            self._hold_timer = None
        if self._dt_timer is not None:
            self._dt_timer.cancel()
            self._dt_timer = None

    def _fire(self, callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception as e:
            print(f"hotkey callback error: {e}", flush=True)


class HoldDetector:
    """Fire on_press / on_release for a single modifier key — push-to-talk.

    Uses the same global+local NSEvent monitor pair as TapHoldDetector so
    presses are seen regardless of which app is active.
    """

    def __init__(
        self,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
        hotkey: str = DEFAULT_HOTKEY,
    ) -> None:
        if hotkey not in HOTKEYS:
            raise ValueError(
                f"Unknown hotkey {hotkey!r}. Choose from: {', '.join(HOTKEYS)}"
            )
        self._keycode, self._mask = HOTKEYS[hotkey]
        self._hotkey_name = hotkey
        self._on_press = on_press
        self._on_release = on_release
        self._was_pressed = False
        self._global_monitor = None
        self._local_monitor = None

    def start(self) -> None:
        self._global_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged, self._handle
        )
        self._local_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged, self._handle_local
        )

    def stop(self) -> None:
        for m in (self._global_monitor, self._local_monitor):
            if m is not None:
                NSEvent.removeMonitor_(m)
        self._global_monitor = None
        self._local_monitor = None

    def _handle_local(self, event):
        self._handle(event)
        return event

    def _handle(self, event) -> None:
        EVENT_STATS.note(event.keyCode() == self._keycode)
        if event.keyCode() != self._keycode:
            return
        pressed = bool(event.modifierFlags() & self._mask)
        if DEBUG:
            print(
                f"[hotkey-ptt] {self._hotkey_name} {'down' if pressed else 'up'}",
                flush=True,
            )
        if pressed and not self._was_pressed:
            self._was_pressed = True
            try:
                self._on_press()
            except Exception as e:
                print(f"on_press error: {e}", flush=True)
        elif not pressed and self._was_pressed:
            self._was_pressed = False
            try:
                self._on_release()
            except Exception as e:
                print(f"on_release error: {e}", flush=True)


RETURN_KEYCODES = (36, 76)  # Return, keypad Enter
ESCAPE_KEYCODE = 53
_OPTION = 1 << 19
_CMD_CTRL = (1 << 18) | (1 << 20)


class SubmitTap:
    """Option + Return twice, while recording: on_submit fires on the second
    Return within `threshold`. Both Returns are swallowed, so the app being
    dictated into doesn't get two newlines before the text.

    Swallowing needs a CGEventTap (NSEvent monitors can only watch), and an
    active tap sits in front of every keystroke. So the tap is only enabled
    while a recording runs (`enable(True)`), and it runs on its own thread:
    keystrokes never wait for vlow's main thread. Needs Accessibility.
    """

    def __init__(self, on_submit: Callable[[], None], on_key: Callable[[], None] = lambda: None,
                 threshold: float = 0.35, on_escape: Callable[[], None] | None = None) -> None:
        self._on_submit = on_submit
        self._on_escape = on_escape  # a plain Escape while enabled: discard
        self._returns = True  # Option+Return counts (recordings only, not streams)
        self._on_key = on_key  # a Return was swallowed (the hotkey press is a chord now)
        self._threshold = threshold
        self._last = 0.0
        self._tap = None
        self._enabled = False
        self._ready = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="vlow-submit-tap", daemon=True).start()
        self._ready.wait(2.0)
        if self._tap is None:
            raise RuntimeError("could not create the keyboard event tap (Accessibility?)")

    def enable(self, on: bool, returns: bool = True) -> None:
        import Quartz
        self._enabled = on
        self._returns = returns
        self._last = 0.0
        if self._tap is not None:
            Quartz.CGEventTapEnable(self._tap, on)

    def _run(self) -> None:
        import Quartz
        self._tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionDefault,
            Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown),
            self._callback,
            None,
        )
        self._ready.set()
        if self._tap is None:
            return
        Quartz.CGEventTapEnable(self._tap, False)
        source = Quartz.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), source, Quartz.kCFRunLoopCommonModes)
        Quartz.CFRunLoopRun()

    def _callback(self, _proxy, event_type, event, _refcon):
        import Quartz
        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            if self._enabled and self._tap is not None:
                Quartz.CGEventTapEnable(self._tap, True)  # macOS switched it off; we still want it
            return event
        if not self._enabled or event_type != Quartz.kCGEventKeyDown:
            return event
        flags = Quartz.CGEventGetFlags(event)
        keycode = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        if keycode == ESCAPE_KEYCODE and self._on_escape is not None and not flags & (_OPTION | _CMD_CTRL):
            if not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
                _on_main_thread(self._on_escape)
            return None  # swallowed: Escape meant "throw this dictation away"
        if not self._returns or keycode not in RETURN_KEYCODES or not flags & _OPTION or flags & _CMD_CTRL:
            return event
        self._on_key()
        if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
            return None
        now = time.monotonic()
        if now - self._last < self._threshold:
            self._last = 0.0
            _on_main_thread(self._fire)
        else:
            self._last = now
        return None

    def _fire(self) -> None:
        try:
            self._on_submit()
        except Exception as e:
            print(f"submit callback error: {e}", flush=True)
