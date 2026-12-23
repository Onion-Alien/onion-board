"""Gamepads as hotkeys: an Xbox, PlayStation, Switch or generic pad, by cable, dongle or
Bluetooth. A button, or one held while another is pressed, is stored where a key combo
would be:

    pad:rt            the right trigger
    pad:view+rb       RB pressed while View is held

The buttons have the Xbox names whatever the pad (Cross is `a`), so a hotkey set on one
pad works on another. A pad whose layout isn't known has numbers: `pad:b5`.

Windows' own reading, over ctypes: XInput for Xbox-type pads, winmm's joystick calls for
every other one. Both work with a game in front, and both only read: the game gets every
button too, and nothing here hides one from it.

They have to be asked, so a thread does that, only while something needs it: a hotkey that
uses a pad, the open overlay, or the hotkey dialog. With no pad connected it only looks for
one now and then.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import re
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal

from soundboard.core.runtime import pollthread
from soundboard.i18n import _

log = logging.getLogger(__name__)

PREFIX = "pad:"
# button -> what it's called on (an Xbox pad, a PlayStation pad)
NAMES = {
    "a": ("A", "Cross"), "b": ("B", "Circle"), "x": ("X", "Square"), "y": ("Y", "Triangle"),
    "lb": ("LB", "L1"), "rb": ("RB", "R1"), "lt": ("LT", "L2"), "rt": ("RT", "R2"),
    "view": ("View", "Share"), "menu": ("Menu", "Options"),
    "ls": ("LS", "L3"), "rs": ("RS", "R3"), "guide": ("Xbox", "PS"),
    "up": ("D-pad ↑", "D-pad ↑"), "down": ("D-pad ↓", "D-pad ↓"),
    "left": ("D-pad ←", "D-pad ←"), "right": ("D-pad →", "D-pad →"),
}
STICK = {"lup": "up", "ldown": "down", "lleft": "left", "lright": "right"}
IDLE_S, FAST_S = 0.030, 0.015   # between looks at a connected pad; while the overlay is up
SCAN_S = 3.0                    # between looks for a pad that has been plugged in
TRIGGER_ON, TRIGGER_OFF = 0.5, 0.35   # how far down a trigger counts as pressed / let go
STICK_ON, STICK_OFF = 0.6, 0.4

playstation = False   # the last pad used is a PlayStation one: say Cross, not A


def is_pad(combo: str) -> bool:
    return combo.startswith(PREFIX)


def _known(button: str) -> bool:
    return button in NAMES or bool(re.fullmatch(r"b([1-9]|[12]\d|3[0-2])", button))


def parse(combo: str) -> tuple[str, str] | None:
    """'pad:view+rb' -> ('view', 'rb'), 'pad:rt' -> ('', 'rt'). None if it isn't one."""
    if not is_pad(combo):
        return None
    held, plus, button = combo[len(PREFIX):].rpartition("+")
    if not _known(button) or (plus and (not _known(held) or held == button)):
        return None
    return held, button


def make(button: str, held: str = "") -> str:
    return PREFIX + (f"{held}+{button}" if held else button)


def name(button: str) -> str:
    """'rb' -> 'RB' ('R1' with a PlayStation pad), 'b5' -> 'Button 5'."""
    if button in NAMES:
        return NAMES[button][playstation]
    return _("Button {n}", n=button[1:])


def short(combo: str) -> str:
    """'pad:view+rb' -> 'View + RB'."""
    p = parse(combo)
    return " + ".join(name(b) for b in p if b) if p else combo


def pretty(combo: str) -> str:
    """'pad:rt' -> 'Gamepad RT'."""
    return _("Gamepad {button}", button=short(combo)) if parse(combo) else combo


# ---------------------------------------------------------------------- the devices
def _axis(value: float) -> float:
    return max(-1.0, min(1.0, value))


class Reading:
    """What one pad says right now: the buttons down, the left stick (-1..1, up and right
    are positive) and the triggers (0..1)."""
    __slots__ = ("buttons", "lt", "rt", "x", "y")

    def __init__(self, buttons=(), x=0.0, y=0.0, lt=0.0, rt=0.0):
        self.buttons, self.x, self.y, self.lt, self.rt = frozenset(buttons), x, y, lt, rt


class _XPad(ctypes.Structure):
    _fields_ = [("packet", wt.DWORD), ("buttons", wt.WORD), ("lt", ctypes.c_ubyte),
                ("rt", ctypes.c_ubyte), ("lx", ctypes.c_short), ("ly", ctypes.c_short),
                ("rx", ctypes.c_short), ("ry", ctypes.c_short)]


XBITS = {0x1: "up", 0x2: "down", 0x4: "left", 0x8: "right", 0x10: "menu", 0x20: "view",
         0x40: "ls", 0x80: "rs", 0x100: "lb", 0x200: "rb", 0x1000: "a", 0x2000: "b",
         0x4000: "x", 0x8000: "y"}


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [(n, wt.DWORD) for n in ("size", "flags", "x", "y", "z", "r", "u", "v",
                                        "buttons", "number", "pov", "r1", "r2")]


class _JOYCAPSW(ctypes.Structure):
    _fields_ = [("mid", wt.WORD), ("pid", wt.WORD), ("name", wt.WCHAR * 32),
                *((n, wt.UINT) for n in ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax",
                                         "num_buttons", "period_min", "period_max", "rmin",
                                         "rmax", "umin", "umax", "vmin", "vmax", "caps",
                                         "max_axes", "num_axes", "max_buttons")),
                ("reg_key", wt.WCHAR * 32), ("oem", wt.WCHAR * 260)]


SONY, NINTENDO = 0x054C, 0x057E
# winmm's button numbers, in order, for the makers whose pads all share one layout
LAYOUTS = {
    SONY: ("x", "a", "b", "y", "lb", "rb", "lt", "rt", "view", "menu", "ls", "rs", "guide"),
    # (as printed on it: A is on the right)
    NINTENDO: ("b", "a", "y", "x", "lb", "rb", "lt", "rt", "view", "menu", "ls", "rs",
               "guide"),
}
POV = {0: ("up",), 45: ("up", "right"), 90: ("right",), 135: ("right", "down"),
       180: ("down",), 225: ("down", "left"), 270: ("left",), 315: ("left", "up")}


def joy_reading(maker: int, buttons: int, pov: int, x: float, y: float) -> Reading:
    """A pad read through winmm: its button bits, its hat (hundredths of a degree, or
    0xFFFF) and its stick (0..1, down is 1)."""
    layout = LAYOUTS.get(maker, ())
    down = {layout[i] if i < len(layout) else f"b{i + 1}"
            for i in range(32) if buttons >> i & 1}
    if 0 <= pov < 36000:
        down.update(POV[round(pov / 4500) % 8 * 45])
    return Reading(down, _axis(x * 2 - 1), _axis(1 - y * 2))


class _RawDevice(ctypes.Structure):
    _fields_ = [("handle", wt.HANDLE), ("kind", wt.DWORD)]


def usb_id(path: str) -> tuple[int, int] | None:
    """(maker, product) from a device path, by USB ('VID_045E&PID_028E') or Bluetooth
    ('VID&0002054C_PID&0CE6')."""
    m = re.search(r"VID[_&](?:[0-9A-F]{4})?([0-9A-F]{4})[_&]+PID[_&]([0-9A-F]{4})", path, re.I)
    return (int(m[1], 16), int(m[2], 16)) if m else None


class WinPads:
    """The real pads. Everything here runs on PadIn's thread."""

    def __init__(self):
        self._x: Any = None
        self._joy: Any = None
        self._found: tuple | None = None      # the device list at the last scan
        self._xinput: list[int] = []          # the XInput slots with a pad in them
        self._sticks: dict[int, tuple] = {}   # winmm's number -> (maker, xmin, w, ymin, h)

    def _load(self):
        if self._joy is not None:
            return
        for dll in ("xinput1_4", "xinput9_1_0"):
            try:
                self._x = ctypes.WinDLL(dll)
                self._x.XInputGetState.argtypes = (wt.DWORD, ctypes.POINTER(_XPad))
                break
            except (OSError, AttributeError):
                self._x = None
        joy = ctypes.WinDLL("winmm")
        joy.joyGetPosEx.argtypes = (wt.UINT, ctypes.POINTER(_JOYINFOEX))
        joy.joyGetDevCapsW.argtypes = (ctypes.c_size_t, ctypes.POINTER(_JOYCAPSW), wt.UINT)
        joy.joyConfigChanged.argtypes = (wt.DWORD,)
        self._joy = joy

    @staticmethod
    def _paths() -> list[str]:
        """The device paths of everything Windows lists that isn't a keyboard or mouse."""
        user32 = ctypes.WinDLL("user32")   # (our own copy: argtypes stay ours)
        user32.GetRawInputDeviceInfoW.argtypes = (wt.HANDLE, wt.UINT, ctypes.c_void_p,
                                                  ctypes.POINTER(wt.UINT))
        n, size = wt.UINT(0), ctypes.sizeof(_RawDevice)
        user32.GetRawInputDeviceList(None, ctypes.byref(n), size)
        devices = (_RawDevice * (n.value + 8))()
        n = wt.UINT(len(devices))
        got = user32.GetRawInputDeviceList(devices, ctypes.byref(n), size)
        out = []
        for d in devices[:got if 0 <= got <= len(devices) else 0]:
            if d.kind == 2:
                buf = ctypes.create_unicode_buffer(400)
                chars = wt.UINT(len(buf))
                if user32.GetRawInputDeviceInfoW(d.handle, 0x20000007, buf,
                                                 ctypes.byref(chars)) not in (0, 0xFFFFFFFF):
                    out.append(buf.value)
        return sorted(out)

    def scan(self) -> list[str]:
        """Look for pads: a key for each one connected, for read()."""
        self._load()
        state = _XPad()
        self._xinput = [i for i in range(4) if self._x is not None
                        and self._x.XInputGetState(i, ctypes.byref(state)) == 0]
        found = tuple(self._paths())
        if found != self._found:
            if self._found is not None:   # winmm keeps its old list until it's told
                self._joy.joyConfigChanged(0)
            self._found = found
            # an Xbox-type pad is on winmm's list too: XInput reads those
            theirs = {usb_id(p) for p in found if "IG_" in p.upper()}
            self._sticks = {}
            for i in range(self._joy.joyGetNumDevs()):
                info = _JOYINFOEX(size=ctypes.sizeof(_JOYINFOEX), flags=0xFF)
                caps = _JOYCAPSW()
                if (self._joy.joyGetPosEx(i, ctypes.byref(info)) == 0
                        and self._joy.joyGetDevCapsW(i, ctypes.byref(caps),
                                                     ctypes.sizeof(caps)) == 0
                        and (caps.mid, caps.pid) not in theirs):
                    self._sticks[i] = (caps.mid, caps.xmin, max(1, caps.xmax - caps.xmin),
                                       caps.ymin, max(1, caps.ymax - caps.ymin))
        return [f"x{i}" for i in self._xinput] + [f"j{i}" for i in self._sticks]

    def maker(self, key: str) -> int:
        return self._sticks[int(key[1:])][0] if key[0] == "j" else 0

    def read(self, key: str) -> Reading | None:
        """What that pad says now, or None once it's gone."""
        i = int(key[1:])
        if key[0] == "x":
            s = _XPad()
            if self._x is None or self._x.XInputGetState(i, ctypes.byref(s)) != 0:
                return None
            return Reading([n for bit, n in XBITS.items() if s.buttons & bit],
                           _axis(s.lx / 32767), _axis(s.ly / 32767), s.lt / 255, s.rt / 255)
        info = _JOYINFOEX(size=ctypes.sizeof(_JOYINFOEX), flags=0xFF)
        if i not in self._sticks or self._joy.joyGetPosEx(i, ctypes.byref(info)) != 0:
            self._found = ()   # look at the whole list again
            return None
        maker, xmin, w, ymin, h = self._sticks[i]
        return joy_reading(maker, info.buttons, info.pov, (info.x - xmin) / w,
                           (info.y - ymin) / h)


# ---------------------------------------------------------------------- one pad's buttons
class _Pad:
    """A connected pad: which buttons are down, with the triggers and the stick made into
    buttons. One that's down when the pad is first seen (plugged in with it held, or a
    device with a switch stuck on) counts from its next press."""

    def __init__(self, first: Reading):
        self._down: set[str] = set()
        self._stale = self._buttons(first)

    def _buttons(self, r: Reading) -> set[str]:
        out = set(r.buttons)
        for b, v in (("lt", r.lt), ("rt", r.rt)):
            if v >= (TRIGGER_OFF if b in self._down else TRIGGER_ON):
                out.add(b)
        sideways = abs(r.x) > abs(r.y)
        for b, v, mine in (("lright", r.x, sideways), ("lleft", -r.x, sideways),
                           ("lup", r.y, not sideways), ("ldown", -r.y, not sideways)):
            if mine and v >= (STICK_OFF if b in self._down else STICK_ON):
                out.add(b)
        return out

    def update(self, r: Reading) -> set[str]:
        now = self._down = self._buttons(r)
        self._stale &= now
        return now - self._stale


class PadIn(QObject):
    """Reads the gamepads while something needs them.

    pressed(button) / released(button): a button went down / up, by its name ('rb', 'lup'
    for the stick pushed up). Two pads count as one. On the UI thread."""
    pressed = Signal(str)
    released = Signal(str)
    pads_changed = Signal(int)   # how many are connected
    _event = Signal(int, str, bool)

    def __init__(self, backend=None):
        super().__init__()
        self.backend = backend or WinPads()
        self.count = 0
        self._wanted = self._capturing = self._watching = self.fast = False
        self._run = 0                 # which start of the thread is the one to listen to
        self._wake = threading.Event()
        self._event.connect(self._on_event)
        self._down: set[str] = set()

    @property
    def running(self) -> bool:
        return self._reading or self._watching

    @property
    def _reading(self) -> bool:
        return self._wanted or self._capturing

    def want(self, on: bool, fast: bool = False):
        """Read the pads (or stop) for the hotkeys; `fast`: the overlay is being driven."""
        self.fast = fast
        self._set(on, self._capturing, self._watching)

    def capture(self, on: bool):
        """Read them while the hotkey dialog listens for a button."""
        self._set(self._wanted, on, self._watching)

    def watch(self, on: bool):
        """Only look for one being plugged in, now and then (`count`, pads_changed)."""
        self._set(self._wanted, self._capturing, on)

    def close_all(self):
        self.fast = False
        self._set(False, False, False)

    def _set(self, wanted: bool, capturing: bool, watching: bool):
        was = (self._reading, self.running)
        self._wanted, self._capturing, self._watching = wanted, capturing, watching
        if (self._reading, self.running) == was:
            return
        self._run += 1
        self._wake.set()
        if self.running:
            self._wake = threading.Event()
            run, wake = self._run, self._wake
            pollthread.start(lambda: self._loop(run, wake), "gamepads")
        else:
            self.count = 0
        if not self._reading:   # nothing more is coming: let go of what's held
            for b in sorted(self._down):
                self._on_event(self._run, b, False)

    def _on_event(self, run: int, button: str, down: bool):
        global playstation
        if run != self._run:   # from a thread that has been told to stop
            return
        if button.startswith("#"):
            self.count = int(button[1:])
            self.pads_changed.emit(self.count)
        elif button in ("ps", "xbox"):
            playstation = button == "ps"
        elif down and self._reading:
            self._down.add(button)
            self.pressed.emit(button)
        elif button in self._down:
            self._down.discard(button)
            self.released.emit(button)

    # -- the thread
    def _loop(self, run: int, wake: threading.Event):
        reader = _Reader(self.backend, lambda b, down: self._event.emit(run, b, down))
        said = ""
        while run == self._run:
            try:
                reader.look()
            except Exception as e:  # noqa: BLE001 - a driver's hiccup: look again later
                if repr(e) != said:   # (once, not every few seconds)
                    said = repr(e)
                    log.exception("gamepads: reading failed")
                wake.wait(SCAN_S)
            if wake.wait((FAST_S if self.fast or self._capturing else IDLE_S)
                         if reader.pads and self._reading else SCAN_S):
                return


class _Reader:
    """What the thread does each time round (tests call it themselves)."""

    def __init__(self, backend, tell):
        self.backend, self.tell = backend, tell
        self.pads: dict[str, _Pad] = {}
        self._each: dict[str, set[str]] = {}   # pad -> its buttons down
        self._down: set[str] = set()
        self._next_scan = 0.0
        self._count = -1

    def look(self, now: float | None = None):
        now = time.monotonic() if now is None else now
        if now >= self._next_scan:
            self._next_scan = now + SCAN_S
            self._scan()
        for key, pad in list(self.pads.items()):
            r = self.backend.read(key)
            if r is None:
                self._gone(key)
                continue
            was, self._each[key] = self._each.get(key, set()), pad.update(r)
            if self._each[key] - was:
                self.tell("ps" if self.backend.maker(key) == SONY else "xbox", True)
        down = set().union(*self._each.values())
        # let go first: rolling from one button to the next isn't one held with the other
        for b in sorted(self._down - down):
            self.tell(b, False)
        for b in sorted(down - self._down):
            self.tell(b, True)
        self._down = down
        if len(self.pads) != self._count:
            self._count = len(self.pads)
            self.tell(f"#{self._count}", True)
            log.info("gamepads connected: %d", self._count)

    def _scan(self):
        keys = self.backend.scan()
        for key in [k for k in self.pads if k not in keys]:
            self._gone(key)
        for key in keys:
            if key not in self.pads and (first := self.backend.read(key)) is not None:
                self.pads[key] = _Pad(first)

    def _gone(self, key: str):
        self.pads.pop(key, None)
        self._each.pop(key, None)


# ---------------------------------------------------------------------- buttons -> hotkeys
class Matcher:
    """Turns buttons into hotkeys. `press` and `release` give the actions that fire and
    the ones let go. A pair ('view+rb') goes before RB on its own. A button that has a
    hotkey of its own and also starts a pair fires as it's let go, if no pair used it,
    except where the hotkey lasts while it's held (`holds`)."""

    def __init__(self):
        self._map: dict[tuple[str, str], str] = {}
        self._holds: frozenset[str] = frozenset()
        self._down: list[str] = []            # in the order pressed
        self._waiting: dict[str, str] = {}    # button -> its action, if no pair uses it
        self._live: dict[tuple[str, str], str] = {}   # what fired and is still held

    def set(self, mapping: dict[str, str], holds=()):
        """combo -> action. What's held now still gets its release."""
        self._map = {p: a for c, a in mapping.items() if (p := parse(c) or _stick(c))}
        self._holds = frozenset(holds)
        self._waiting = {}

    def press(self, button: str) -> list[str]:
        held = [] if button in STICK else self._down
        pair = next(((h, button) for h in reversed(held) if (h, button) in self._map), None)
        if button not in STICK and button not in self._down:
            self._down.append(button)
        hit = pair or ("", button)
        act = self._map.get(hit)
        if act is None:
            return []
        if pair:
            self._waiting.pop(pair[0], None)
        elif act not in self._holds and any(h == button for h, __ in self._map):
            self._waiting[button] = act
            return []
        self._live[hit] = act
        return [act]

    def release(self, button: str) -> tuple[list[str], list[str]]:
        """(the actions that fire now, the actions let go)."""
        if button in self._down:
            self._down.remove(button)
        late = self._waiting.pop(button, None)
        gone = [self._live.pop(hit) for hit in list(self._live) if button in hit]
        return ([late] if late else []), ([late] if late else []) + gone


def _stick(combo: str) -> tuple[str, str] | None:
    """'pad:lup' -> ('', 'lup'): the overlay's own use of the stick."""
    b = combo[len(PREFIX):] if is_pad(combo) else ""
    return ("", b) if b in STICK else None
