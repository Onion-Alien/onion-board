"""Global hotkeys and key presses using plain Win32 APIs — no keyboard hook.

Why: the `keyboard` package installs a low-level keyboard hook, which puts this
Python process in the path of *every* keypress on the PC. When Python is busy
(e.g. starting up and decoding sounds) Windows waits on the hook, input stalls,
and keys can appear stuck (a held W in a game kept "moving" for ~10 s).

RegisterHotKey is different: Windows only notifies us when one of *our* combos
is pressed, and never waits on us, so we can't lag or block anyone's input. But it
takes the key: a game never sees a W that plays a sound.

So by default (`Hotkeys.share`) keys are read from Windows' raw input instead: a copy
of every key press is posted to our thread after the fact, so the game still gets the
key and, as with RegisterHotKey, nobody ever waits on us. Keys that must not reach the
game (the overlay's number keys while it's open) are still taken with RegisterHotKey.
A combo another program already took that way is shown to nobody else, raw input
included. Windows still says whether its key is down, so it's watched instead (a check of
that one key every POLL_MS): the hotkey works, and the other program gets it too.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import html
import logging
import os
import threading
import time

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent

from soundboard.core.community import achievements
from soundboard.control.hotkeys import midi, pads
from soundboard.i18n import _

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_APP, WM_TIMER = 0x0312, 0x8000, 0x0113
WM_INPUT, WM_QUIT = 0x00FF, 0x0012
HELD_POLL_MS = 25     # while a hotkey is held: how often we look for it being let go
MODS = {"ctrl": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "windows": MOD_WIN}
MOD_ALIASES = {"control": "ctrl", "win": "windows", "left windows": "windows",
               "right windows": "windows", "left ctrl": "ctrl", "right ctrl": "ctrl",
               "left alt": "alt", "right alt": "alt", "alt gr": "alt",
               "left shift": "shift", "right shift": "shift"}

# key name (as stored in config) -> virtual-key code
VK: dict[str, int] = {}
VK.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
VK = {k.lower(): v for k, v in VK.items()}
VK.update({str(d): 0x30 + d for d in range(10)})
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({f"num {d}": 0x60 + d for d in range(10)})
VK.update({
    "num *": 0x6A, "num +": 0x6B, "num -": 0x6D, "num .": 0x6E, "num /": 0x6F,
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "page up": 0x21, "page down": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "print screen": 0x2C, "scroll lock": 0x91, "caps lock": 0x14,
    "num lock": 0x90, "menu": 0x5D,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "play/pause media": 0xB3, "next track": 0xB0, "previous track": 0xB1,
    "volume up": 0xAF, "volume down": 0xAE, "volume mute": 0xAD,
})
ALIASES = {"escape": "esc", "return": "enter", "spacebar": "space", "del": "delete",
           "pgup": "page up", "pgdn": "page down", "prtsc": "print screen",
           "decimal": "num .", "multiply": "num *", "add": "num +", "subtract": "num -",
           "divide": "num /", "plus": "=", "+": "=", "minus": "-"}
NAME = {v: k for k, v in reversed(list(VK.items()))}
NAME[0x6B] = "add"   # "num +" would clash with the "+" between keys in a combo
MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def reserved(combo: str) -> bool:
    """F12 on its own: Windows keeps it for debuggers, so RegisterHotKey always says
    another program has it, even with nothing else running. Such a key is watched
    instead (`Hotkeys`: a key-state check every POLL_MS, still no hook)."""
    return parse(combo) == (0, 0x7B)


POLL_MS = 20   # how often a watched key (reserved, or another program's) is checked
PROBE_ID = 0xBFFF   # hotkey id for _probe, far above the ids register hands out
# why a hotkey can't work (Hotkeys.failed_changed): no key on a keyboard sends it, or
# Windows keeps it for itself
UNREADABLE, WINDOWS = "unreadable", "windows"


def _probe(mods: int, vk: int) -> bool:
    """False if another program owns this combo (RegisterHotKey says no): then raw input
    never shows it, and it has to be watched. It's let go at once."""
    if not user32.RegisterHotKey(None, PROBE_ID, mods | MOD_NOREPEAT, vk):
        return False
    user32.UnregisterHotKey(None, PROBE_ID)
    return True


def parse(combo: str) -> tuple[int, int] | None:
    """'ctrl+alt+s' -> (modifier flags, vk). None if it can't be parsed."""
    mods, vk = 0, None
    combo = combo.lower().replace("num +", "add")   # saved by older versions
    parts = combo.split("+")
    if len(parts) >= 2 and parts[-1] == "" and parts[-2] == "":
        parts = parts[:-2] + ["+"]   # "ctrl++" = ctrl and the + key
    for raw in parts:
        p = raw.strip()
        if not p:
            return None
        p = MOD_ALIASES.get(p, p)
        if p in MODS:
            mods |= MODS[p]
            continue
        p = ALIASES.get(p, p)
        if p in VK:
            vk = VK[p]
        elif p.startswith("vk") and p[2:]:
            try:
                vk = int(p[2:], 16)
            except ValueError:
                return None
        else:
            return None
    return (mods, vk) if vk is not None else None


MAX_COMBO = 80   # "ctrl+alt+shift+windows+play/pause media" is 39; a MIDI pad's name fits too
MOUSE_VKS = {0x01, 0x02, 0x04, 0x05, 0x06}


def _split(combo: str) -> list[str]:
    """'ctrl+alt+s' -> ['ctrl', 'alt', 's'], as parse() reads it ('ctrl++' = ctrl and +)."""
    parts = [p.strip() for p in combo.lower().replace("num +", "add").split("+")]
    if len(parts) >= 2 and parts[-1] == "" and parts[-2] == "":
        parts = parts[:-2] + ["+"]
    return parts


def from_device(combo: str) -> bool:
    """A MIDI pad's or a gamepad's hotkey: not keys on a keyboard."""
    return midi.is_midi(combo) or pads.is_pad(combo)


def check(combo: str) -> tuple[str, str]:
    """Can `combo` ever fire? (the combo as saved, "") if so, else ("", why) with the
    reason in plain words (HTML-escaped, for a toast). One key plus any of Ctrl, Alt,
    Shift and Windows, each once; or a MIDI pad or gamepad button.
    Everywhere a hotkey is set goes through this, so text no keyboard can send is never
    saved and shown as working."""
    combo = combo if isinstance(combo, str) else ""
    if midi.is_midi(combo):
        if len(combo) <= MAX_COMBO and midi.parse(combo) is not None:
            return combo, ""
        return "", _("That MIDI pad can't be read: hit the pad again to set it.")
    if pads.is_pad(combo):
        if pads.parse(combo) is not None:
            return combo, ""
        return "", _("That gamepad button can't be read: press it again to set it.")
    if not combo.strip():
        return "", _("A hotkey needs a key, like F1 or Ctrl+1.")
    if len(combo) > MAX_COMBO:
        return "", _("That's too long for a hotkey: one key, plus Ctrl, Alt, Shift or "
                     "Windows if you like.")
    mods, keys = [], []
    for p in _split(combo):
        if not p:
            return "", _("A hotkey needs a key, like F1 or Ctrl+1.")
        name = MOD_ALIASES.get(p, p)
        if name in MODS:
            if name in mods:
                return "", _("{mod} is in that hotkey twice: use it once, like {mod}+1.",
                             mod=name.title())
            mods.append(name)
            continue
        name = ALIASES.get(name, name)
        vk = VK.get(name)
        if vk is None and name.startswith("vk") and len(name) <= 4:
            try:
                vk = int(name[2:], 16)
            except ValueError:
                vk = None
            if vk is not None and (not 0 < vk < 0xFF or vk in MODIFIER_VKS or vk in MOUSE_VKS):
                vk = None
        if vk is None:
            key = p if len(p) <= 20 else p[:20] + "…"
            return "", _("“{key}” isn't a key on a keyboard, so that hotkey could never be "
                         "pressed.", key=html.escape(key))
        keys.append(p)
    if not keys:
        return "", _("{mod} alone can't be a hotkey: add a key, like {mod}+1.",
                     mod="+".join(m.title() for m in mods))
    if len(keys) > 1:
        return "", _("A hotkey has one key, plus Ctrl, Alt, Shift or Windows if you like: "
                     "this one has {keys}.",
                     keys=html.escape(" + ".join(k.upper() if len(k) == 1 else k.title()
                                                 for k in keys)))
    parsed = parse(combo)
    if parsed is None:   # can't happen after the checks above, but never save one
        return "", _("A hotkey needs a key, like F1 or Ctrl+1.")
    if windows_only(*parsed):
        return "", _("Windows keeps {key} for itself and never passes it to an app, so "
                     "that hotkey could never play: pick another key.",
                     key=html.escape(_title(combo_name(*parsed))))
    return combo_name(*parsed), ""


def windows_only(mods: int, vk: int) -> bool:
    """Win+L (lock) and Ctrl+Alt+Del (the security screen): Windows acts on them itself
    and no app ever gets them, whatever RegisterHotKey says."""
    if vk == 0x4C and mods == MOD_WIN:
        return True
    return vk == 0x2E and bool(mods & MOD_CONTROL) and bool(mods & MOD_ALT)


def never_fires(combo: str) -> str:
    """Why `combo` could never fire, whatever else runs (UNREADABLE or WINDOWS), or "".
    New hotkeys go through check(); this is for one an older version saved."""
    parsed = parse(combo)
    if parsed is None:
        return UNREADABLE
    mods, vk = parsed
    if not 0 < vk < 0xFF or vk in MODIFIER_VKS or vk in MOUSE_VKS:
        return UNREADABLE
    return WINDOWS if windows_only(mods, vk) else ""


# keys every app already uses: they fire as our hotkey, but then they stop doing their own
# job (copy, paste, switching windows...) in every other app while the board runs
EVERYDAY = {(MOD_CONTROL, 0x43), (MOD_CONTROL, 0x56), (MOD_CONTROL, 0x58),
            (MOD_CONTROL, 0x5A), (MOD_CONTROL, 0x59), (MOD_CONTROL, 0x41), (MOD_CONTROL, 0x53),
            (MOD_ALT, 0x09), (MOD_ALT, 0x73), (MOD_WIN, 0x44)}


def everyday(combo: str) -> bool:
    """Is `combo` a key other apps already use (Ctrl+C, Alt+Tab, Win+D...)?"""
    return not from_device(combo) and parse(combo) in EVERYDAY


def _title(name: str) -> str:
    """'ctrl+alt+delete' -> 'Ctrl+Alt+Delete' (settings.pretty_key, without its import)."""
    return "+".join(p.upper() if len(p) == 1 else p.title() for p in _split(name))


def combo_name(mods: int, vk: int) -> str:
    parts = [n for n, f in (("ctrl", MOD_CONTROL), ("alt", MOD_ALT), ("shift", MOD_SHIFT),
                            ("windows", MOD_WIN)) if mods & f]
    parts.append(NAME.get(vk, f"vk{vk:02x}"))
    return "+".join(parts)


def is_typing_key(vk: int) -> bool:
    """Letters, digits, punctuation, Space, Enter, Tab, Backspace, arrows: keys people
    type with. F-keys, the numpad, Insert/Home/…, media keys are fine bare."""
    return (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A or 0xBA <= vk <= 0xC0
            or 0xDB <= vk <= 0xDF or 0x25 <= vk <= 0x28
            or vk in (0x08, 0x09, 0x0D, 0x20, 0xE2))   # 0xE2: the extra key of ISO keyboards


# ---------------------------------------------------------------- raw input (shared keys)

RIM_TYPEKEYBOARD, RID_INPUT = 1, 0x10000003
RIDEV_REMOVE, RIDEV_INPUTSINK = 0x1, 0x100
RI_KEY_BREAK, RI_KEY_E0 = 0x1, 0x2
HWND_MESSAGE = -3
# the numpad's keys by scan code (no E0 prefix): with Num Lock on they're the digits
NUMPAD_SCANS = {0x52: 0x60, 0x4F: 0x61, 0x50: 0x62, 0x51: 0x63, 0x4B: 0x64, 0x4C: 0x65,
                0x4D: 0x66, 0x47: 0x67, 0x48: 0x68, 0x49: 0x69, 0x53: 0x6E}


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD),
                ("hwndTarget", wt.HWND)]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD), ("hDevice", wt.HANDLE),
                ("wParam", wt.WPARAM)]


class _RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wt.USHORT), ("Flags", wt.USHORT), ("Reserved", wt.USHORT),
                ("VKey", wt.USHORT), ("Message", wt.UINT), ("ExtraInformation", wt.ULONG)]


class _RAWINPUT(ctypes.Structure):
    _fields_ = [("header", _RAWINPUTHEADER), ("keyboard", _RAWKEYBOARD)]


user32.RegisterRawInputDevices.argtypes = (ctypes.POINTER(_RAWINPUTDEVICE), wt.UINT, wt.UINT)
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.GetRawInputData.argtypes = (wt.HANDLE, wt.UINT, ctypes.c_void_p,
                                   ctypes.POINTER(wt.UINT), wt.UINT)
user32.GetRawInputData.restype = wt.UINT
user32.CreateWindowExW.argtypes = (wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND,
                                   wt.HMENU, wt.HINSTANCE, wt.LPVOID)
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = (wt.HWND,)
user32.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
user32.GetKeyState.argtypes = (ctypes.c_int,)
user32.GetKeyState.restype = ctypes.c_short


def raw_vk(vkey: int, scan: int, flags: int, numlock: bool) -> int:
    """A raw key press's key, named the way RegisterHotKey names it: with Num Lock on,
    the numpad's keys are its digits (Num 1, not End)."""
    if (numlock and not flags & RI_KEY_E0 and scan in NUMPAD_SCANS
            and not 0x60 <= vkey <= 0x6F):
        return NUMPAD_SCANS[scan]
    return vkey


def held_mods() -> int:
    """The modifier flags (MOD_*) held down right now."""
    return ((MOD_CONTROL if is_down(0x11) else 0) | (MOD_ALT if is_down(0x12) else 0)
            | (MOD_SHIFT if is_down(0x10) else 0)
            | (MOD_WIN if is_down(0x5B) or is_down(0x5C) else 0))


def own_window_in_front() -> bool:
    """Is one of this app's windows the one in front (where keys type)?"""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value == os.getpid()


def typing_combos(mapping, share: bool, grab=()) -> frozenset[tuple[int, int]]:
    """The shared combos held with Ctrl, Alt or Windows, as (mods, vk): their key still
    reaches the board, where Windows can make a character of it (Hotkeys.eventFilter).
    None when keys aren't shared: RegisterHotKey takes them, nothing reaches the board."""
    if not share:
        return frozenset()
    out = set()
    for c in mapping:
        p = parse(c) if c and not from_device(c) and c not in grab else None
        if p and p[0] & (MOD_CONTROL | MOD_ALT | MOD_WIN):
            out.add(p)
    return frozenset(out)


def takes_text(obj) -> bool:
    """Is this focused widget a text box keys type into (search, rename, a number box)?
    A read-only one, a button or a pad isn't."""
    from PySide6.QtWidgets import QAbstractSpinBox, QLineEdit, QPlainTextEdit, QTextEdit
    if isinstance(obj, (QLineEdit, QTextEdit, QPlainTextEdit)):
        return not obj.isReadOnly()
    return isinstance(obj, QAbstractSpinBox) and not obj.isReadOnly()


user32.SetTimer.argtypes = (wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = (wt.HWND, ctypes.c_size_t)


user32.MsgWaitForMultipleObjectsEx.argtypes = (wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD,
                                               wt.DWORD)
user32.MsgWaitForMultipleObjectsEx.restype = wt.DWORD
QS_ALLINPUT, MWMO_INPUTAVAILABLE, PM_REMOVE = 0x04FF, 0x0004, 0x0001
WAIT_FAILED = 0xFFFFFFFF
WAIT_MS = 1000   # the longest wait for a message once GetMessage failed (_next_message)


def rewritten(fn) -> bool:
    """Does this Windows function start with a jump in our memory? Then a program that
    loads itself into others (an overlay, a security suite) put its own code in front."""
    try:
        at = ctypes.cast(fn, ctypes.c_void_p).value
        start = ctypes.string_at(at, 2) if at else b""
    except (ctypes.ArgumentError, TypeError, OSError):
        return False
    return start[:1] in (b"\xe9", b"\xeb") or start in (b"\xff\x25", b"\x48\xb8", b"\x49\xbb")


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT), ("wParam", wt.WPARAM),
                ("lParam", wt.LPARAM), ("time", wt.DWORD), ("pt", wt.POINT)]


class Hotkeys(QObject):
    """RegisterHotKey on a private thread; emits `fired(action)` on the Qt thread, and
    `released(action)` when that key (or MIDI pad) is let go again, for hold-to-play.

    With `share` on (set it before `register`), keys are read from raw input instead,
    so the game in front still gets them; the combos in `grab` are always taken.

    Combos starting `midi:` are MIDI pads (soundboard.control.hotkeys.midi), handled by `self.midi`,
    and `pad:` ones gamepad buttons (soundboard.control.hotkeys.pads), by `self.pads`.

    `failed_changed(dict)` is emitted (on the Qt thread) after every `register` with
    every combo in it: "" for one that works, else why it can't (UNREADABLE, WINDOWS).
    One another program owns works too: it's watched.

    The hotkey thread starts again by itself if it ever ends while the app runs, with
    the last keys put back: at once up to `RESTARTS` times, then every RETRY_MS. `broken`
    is emitted once when the quick tries didn't help, so the user hears hotkeys are gone
    instead of them just not firing. A thread that ran for STEADY_S starts the count anew."""
    fired = Signal(str)
    released = Signal(str)
    failed_changed = Signal(object)
    broken = Signal()
    _died = Signal(str)   # from the hotkey thread as it ends: why (see _loop)
    RESTARTS = 3
    RETRY_MS = 30_000
    UP_S = 2.0         # how long the window waits for the thread to come up
    STEADY_S = 60.0
    _typing_combos: frozenset[tuple[int, int]] = frozenset()   # (set in __init__)
    _typing_box = None

    def __init__(self, midi_in: midi.MidiIn | None = None,
                 pads_in: pads.PadIn | None = None):
        super().__init__()
        self.midi = midi_in or midi.MidiIn()
        self._midi_map: dict[str, str] = {}
        self.midi.pressed.connect(self._midi_pressed)
        self.midi.released.connect(self._midi_released)
        self.pads = pads_in or pads.PadIn()
        self.pads.pressed.connect(self._pad_pressed)
        self.pads.released.connect(self._pad_released)
        self._pad_match = pads.Matcher()
        self.holds: set[str] = set()     # actions that last while held (set before register)
        self.pads_fast = False           # the overlay is being driven with a pad (likewise)
        self.from_pad = False            # `fired` is being told of a gamepad's button
        self._pending: tuple[dict[str, str], bool, set[str]] | None = None
        self.share = False               # the game gets the keys too (see the module doc)
        self.grab: set[str] = set()      # ...except these, kept from it (the overlay's)
        self.text_focus = False          # a text box in the board has the cursor
        # shared combos held with Ctrl, Alt or Windows, as (mods, vk): Windows makes a
        # character for Ctrl+Alt+<key> (AltGr: a number pad digit, "ś" on a Polish
        # keyboard), and a shared key still reaches the board, so it typed into the
        # focused text box while its hotkey fired (eventFilter)
        self._typing_combos: frozenset[tuple[int, int]] = frozenset()
        self._typing_box = None          # the text box eventFilter is on (_watch)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.focusObjectChanged.connect(self._focus_changed)
        self._lock = threading.Lock()
        self._ready = threading.Event()   # the thread is up, or it ended
        self._ready.set()                 # (none is on its way)
        self._tid = 0
        self._last: tuple[dict[str, str], bool, set[str]] | None = None   # put back on a restart
        self._stopping = False
        self._restarts = 0
        self._broken = False
        self._post_retry = False   # a retry of a refused post is waiting
        self._start_retry = False  # a slow restart is waiting (_try_again)
        self._since = 0.0          # when the thread last started (time.monotonic)
        self._died.connect(self._revive)   # queued: emitted on the hotkey thread
        if not self._start():
            if self._ready.is_set():
                log.error("hotkey thread didn't start; global hotkeys won't work this session")
            else:
                log.warning("hotkey thread isn't up yet: it takes the keys when it is")

    def _start(self) -> bool:
        """Start the hotkey thread and wait (UP_S at most) for its message queue. One still
        on its way up (Windows can take long to let a new thread run) is never joined by a
        second: it takes the last keys itself."""
        if not self._ready.is_set():
            return False
        self._ready.clear()
        self._since = time.monotonic()
        try:
            threading.Thread(target=self._loop, daemon=True, name="hotkeys").start()
        except RuntimeError as e:   # "can't start new thread": Windows has no room for one
            log.warning("no hotkey thread: %s", e)
            self._ready.set()
            return False
        return self._ready.wait(self.UP_S) and self._tid != 0

    def _revive(self, why: str = "") -> bool:
        """The hotkey thread is gone while the app still runs: start it again and put
        the last keys back. True if it runs. After RESTARTS quick tries (a thread that
        keeps dying would spin) `broken` is emitted once, and it's tried every RETRY_MS."""
        if self._tid or self._stopping or not self._ready.is_set():
            return bool(self._tid)
        if time.monotonic() - self._since > self.STEADY_S:
            self._restarts, self._broken = 0, False   # it worked: this is a new problem
        if not self._broken and self._restarts < self.RESTARTS:
            self._restarts += 1
            log.warning("hotkey thread ended (%s): starting it again (try %d)",
                        why or "unknown", self._restarts)
            if self._start():
                self._put_back()
                return True
            if not self._ready.is_set():   # on its way: nothing is broken
                return False
        if not self._broken:
            self._broken = True
            log.error("hotkey thread couldn't be started again; trying every %d s",
                      self.RETRY_MS // 1000)
            self.broken.emit()
        if not self._start_retry:
            self._start_retry = True
            QTimer.singleShot(self.RETRY_MS, self, self._try_again)
        return False

    def _try_again(self):
        """A slow try, RETRY_MS after the last: if it ends too, _revive asks for the next."""
        self._start_retry = False
        if self._tid or self._stopping:
            return
        if self._start():
            log.info("hotkey thread started again")
            self._put_back()
        else:
            self._revive("didn't start")

    def _put_back(self):
        """Give a new thread the last keys."""
        with self._lock:
            if self._pending is None:
                self._pending = self._last
        if not user32.PostThreadMessageW(self._tid, WM_APP, 0, 0) and not self._post_retry:
            self._post_retry = True
            QTimer.singleShot(50, self, self._retry_post)

    def _retry_post(self):
        self._post_retry = False
        if self._tid and not user32.PostThreadMessageW(self._tid, WM_APP, 0, 0):
            log.error("hotkey thread still isn't taking messages (error %d)",
                      ctypes.get_last_error())

    def _focus_changed(self, obj):
        self.text_focus = takes_text(obj)   # read on the hotkey thread: a plain bool
        self._watch(obj)

    def _set_typing(self, combos: frozenset[tuple[int, int]]):
        """The combos eventFilter guards. The filter goes on the focused text box only, and
        only while there are some: on the whole app it ran Python for every event the app
        had (paints, timers, mouse moves), and freeze reports from PCs short of memory
        kept landing in it."""
        self._typing_combos = combos
        app = QGuiApplication.instance()
        self._watch(app.focusObject() if isinstance(app, QGuiApplication) else None)

    def _watch(self, obj):
        """Put eventFilter on `obj` (the new focus) if it's a text box and there are combos
        to guard, off the one it was on. A key press goes to the focused widget first."""
        want = obj if self._typing_combos and takes_text(obj) else None
        if want is self._typing_box:
            return
        if self._typing_box is not None:
            try:
                self._typing_box.removeEventFilter(self)
            except RuntimeError:   # the box is gone already, and its filter with it
                pass
        self._typing_box = want
        if want is not None:
            want.installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:
        """A shared hotkey with Ctrl, Alt or Windows, pressed in one of the board's text
        boxes: its hotkey fires (raw input), and the character Windows made for it isn't
        typed into the box too. Only a press that would type a printable character, and
        only an exact hotkey: AltGr characters people type (@ on a German keyboard) still
        type, and Ctrl+C / Ctrl+V still copy and paste."""
        # (the class first: this sees every event the box gets, and ev.type() builds a
        # Python enum each time)
        if not isinstance(ev, QKeyEvent):
            return False
        if (ev.type() == QEvent.Type.KeyPress and self._typing_combos
                and ev.text() and ev.text().isprintable() and takes_text(obj)):
            if (held_mods(), ev.nativeVirtualKey()) in self._typing_combos:
                return True
        return False

    @property
    def alive(self) -> bool:
        return self._tid != 0

    def register(self, mapping: dict[str, str]):
        """mapping: combo -> action. Replaces all current hotkeys."""
        self._midi_map = {c: a for c, a in mapping.items() if midi.is_midi(c)}
        self.midi.want({p[2] for p in map(midi.parse, self._midi_map) if p})
        pad_map = {c: a for c, a in mapping.items() if pads.is_pad(c)}
        self._pad_match.set(pad_map, self.holds)
        self.pads.want(bool(pad_map), self.pads_fast)
        self._set_typing(typing_combos(mapping, bool(self.share), self.grab))
        with self._lock:
            self._pending = self._last = (
                {c: a for c, a in mapping.items() if not from_device(c)},
                bool(self.share), set(self.grab))
        if not self._tid:
            self._revive("gone at register")   # posts the keys just set itself
        elif not user32.PostThreadMessageW(self._tid, WM_APP, 0, 0):
            # the thread runs but its queue said no (full while it was busy): the keys
            # wait in _pending, so one more nudge a moment later applies the newest
            log.warning("hotkey thread didn't take the new keys (error %d): trying again",
                        ctypes.get_last_error())
            if not self._post_retry:
                self._post_retry = True
                QTimer.singleShot(500, self._retry_post)

    def pause(self):
        """Release every hotkey (while capturing a new one)."""
        self.register({})

    def stop(self):
        self._stopping = True
        self._set_typing(frozenset())
        self.midi.close_all()
        self.pads.close_all()
        user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    def _midi_pressed(self, combo: str):
        act = self._midi_map.get(combo)
        if act:
            if not act.startswith("__"):   # a sound, not Stop all and the like
                achievements.bump("midi_plays")
            self.fired.emit(act)

    def _midi_released(self, combo: str):
        act = self._midi_map.get(combo)
        if act:
            self.released.emit(act)

    def _pad_pressed(self, button: str):
        self._pad_fire(self._pad_match.press(button))

    def _pad_released(self, button: str):
        late, gone = self._pad_match.release(button)
        self._pad_fire(late)
        for act in gone:
            self.released.emit(act)

    def _pad_fire(self, acts: list[str]):
        for act in acts:
            self.from_pad = True
            try:
                self.fired.emit(act)
            finally:
                self.from_pad = False

    def _next_message(self, msg) -> bool:
        """The next message without GetMessage (_loop): wait for one, then PeekMessage, as
        Qt does. False when the app is closing."""
        while not self._stopping:
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                return True
            if user32.MsgWaitForMultipleObjectsEx(0, None, WAIT_MS, QS_ALLINPUT,
                                                  MWMO_INPUTAVAILABLE) == WAIT_FAILED:
                time.sleep(POLL_MS / 1000)   # no waiting either: look every POLL_MS
        return False

    def _get_failed(self, msg) -> bool:
        """GetMessage said no. On a few PCs it does so for every message of every thread
        from some moment on, while the app's window (PeekMessage) keeps working: then this
        thread goes on that way. False if that doesn't work either."""
        code = ctypes.get_last_error()
        log.warning("hotkey thread: GetMessage failed (error %d)", code,
                    extra={"why": "rewritten" if rewritten(user32.GetMessageW) else "refused",
                           "code": code})
        # a message of our own must come through; it also applies keys set meanwhile
        if (user32.PostThreadMessageW(self._tid, WM_APP, 0, 0)
                and user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE)):
            return True
        code = ctypes.get_last_error()
        log.warning("hotkey thread: no messages without it either (error %d)", code,
                    extra={"why": "no-queue", "code": code})
        return False

    def _loop(self):
        actions: dict[int, tuple[str, int]] = {}   # hotkey id -> (action, vk)
        self._held: dict[int, str] = {}            # vk -> action, until let go
        self._timer = 0
        self._watched: dict[tuple[int, int], str] = {}   # (mods, vk) -> action (_poll_watched)
        self._watch_seen: set[int] = set()         # watched keys down at the last check
        self._watch_down: dict[int, str] = {}      # ... of those, the ones that fired
        self._watch_timer = 0
        self._shared: dict[tuple[int, int], str] = {}   # (mods, vk) -> action, raw input
        self._raw_hwnd = 0                         # the raw input's message-only window
        self._raw_on = False
        why, peek = "exception", False   # peek: GetMessage failed, _next_message instead
        try:
            msg = _MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)   # create the queue
            self._tid = kernel32.GetCurrentThreadId()
            self._ready.set()
            if self._stopping:   # stop() came before this thread did
                return
            with self._lock:   # up late: nobody could post it the keys (_start gave up)
                if self._pending is None:
                    self._pending = self._last
                if self._pending is not None:
                    user32.PostThreadMessageW(self._tid, WM_APP, 0, 0)
            while True:
                if peek:
                    got = self._next_message(msg) and msg.message != WM_QUIT
                else:
                    got = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if got < 0:
                        if not self._get_failed(msg):
                            why = "no messages"
                            break
                        peek = True
                        got = msg.message != WM_QUIT
                if not got:
                    why = "quit message"
                    if not self._stopping:   # stop() posts the only one we send
                        log.warning("hotkey thread got a quit message it didn't ask for")
                    break
                try:
                    self._handle(msg, actions)
                except Exception:  # noqa: BLE001 - one bad message mustn't end hotkeys
                    log.exception("hotkey thread: handling message 0x%x failed", msg.message)
        except BaseException:  # noqa: BLE001 - even SystemExit: reported, then revived
            from soundboard.core.diagnostics import applog
            applog.report(where="hotkey thread")
        finally:
            # let go of everything before `alive` turns False: a restarted thread
            # registers the same keys, and Windows refuses them while this one has them
            try:
                for hid in actions:
                    user32.UnregisterHotKey(None, hid)
                self._set_raw(False)
                if self._raw_hwnd:
                    user32.DestroyWindow(self._raw_hwnd)
            except OSError:
                pass
            self._tid = 0            # `alive` now tells the truth
            self._ready.set()        # never leave __init__ waiting on a thread that died
            if not self._stopping:
                try:
                    self._died.emit(why)   # the Qt thread starts it again (_revive)
                except RuntimeError:       # the Hotkeys object is already gone
                    pass

    def _set_raw(self, on: bool) -> bool:
        """Start (or stop) getting a copy of every key press. False if Windows says no."""
        if on == self._raw_on:
            return True
        try:
            if on and not self._raw_hwnd:
                self._raw_hwnd = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0,
                                                        HWND_MESSAGE, None, None, None) or 0
                if not self._raw_hwnd:
                    raise OSError(f"CreateWindowEx: error {ctypes.get_last_error()}")
            dev = _RAWINPUTDEVICE(1, 6, RIDEV_INPUTSINK if on else RIDEV_REMOVE,
                                  self._raw_hwnd if on else None)
            if not user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev)):
                raise OSError(f"RegisterRawInputDevices: error {ctypes.get_last_error()}")
        except OSError as e:
            log.warning("can't read keys without taking them (%s): hotkeys take them", e)
            return False
        self._raw_on = on
        return True

    def _on_raw(self, handle: int):
        """A WM_INPUT: one key going down or up somewhere on the PC."""
        size = wt.UINT(ctypes.sizeof(_RAWINPUT) + 16)
        buf = ctypes.create_string_buffer(size.value)
        got = user32.GetRawInputData(handle, RID_INPUT, buf, ctypes.byref(size),
                                     ctypes.sizeof(_RAWINPUTHEADER))
        if got == 0xFFFFFFFF or got < ctypes.sizeof(_RAWINPUT):
            return
        ri = _RAWINPUT.from_buffer_copy(buf.raw[:ctypes.sizeof(_RAWINPUT)])
        if ri.header.dwType != RIM_TYPEKEYBOARD:
            return
        kb = ri.keyboard
        if kb.Flags & RI_KEY_BREAK:
            return   # let go: the held-key timer sees that, as for RegisterHotKey's keys
        self._key_down(raw_vk(kb.VKey, kb.MakeCode, kb.Flags,
                              bool(user32.GetKeyState(0x90) & 1)))

    def _key_down(self, vk: int):
        """A key went down (a held key repeats: once only). Fire its shared hotkey."""
        if vk in MODIFIER_VKS or vk in self._held or not 0 < vk < 0xFF:
            return
        mods = held_mods()
        act = self._shared.get((mods, vk))
        if act is None:
            return
        if self._types_here(mods, vk):
            return
        self.fired.emit(act)
        self._held[vk] = act
        if not self._timer:
            self._timer = user32.SetTimer(None, 0, HELD_POLL_MS, None)

    def _types_here(self, mods: int, vk: int) -> bool:
        """Typing in one of the board's text boxes (search, rename): a bare letter types,
        it doesn't play. Anywhere else in the board (a pad, a tab) it plays."""
        return (is_typing_key(vk) and not mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)
                and self.text_focus and own_window_in_front())

    def _handle(self, msg, actions: dict[int, tuple[str, int]]):
        if msg.message == WM_INPUT:
            self._on_raw(msg.lParam)
            user32.DefWindowProcW(msg.hwnd, msg.message, msg.wParam, msg.lParam)   # cleans up
        elif msg.message == WM_HOTKEY:
            hit = actions.get(msg.wParam)
            if hit:
                act, vk = hit
                self.fired.emit(act)
                # WM_HOTKEY has no key-up: watch the key until it's let go
                self._held[vk] = act
                if not self._timer:
                    self._timer = user32.SetTimer(None, 0, HELD_POLL_MS, None)
        elif msg.message == WM_TIMER and self._watch_timer and msg.wParam == self._watch_timer:
            self._poll_watched()
        elif msg.message == WM_TIMER:
            for vk, act in list(self._held.items()):
                if not is_down(vk):
                    del self._held[vk]
                    self.released.emit(act)
            if not self._held and self._timer:
                user32.KillTimer(None, self._timer)
                self._timer = 0
        elif msg.message == WM_APP:
            with self._lock:
                pending, self._pending = self._pending, None
            if pending is None:
                return
            mapping, share, grab = pending
            for hid in actions:
                user32.UnregisterHotKey(None, hid)
            actions.clear()
            for act in self._watch_down.values():   # a watched key held through the change
                self.released.emit(act)
            self._watched.clear()
            self._watch_down.clear()
            self._watch_seen.clear()
            self._shared.clear()
            shared = {c for c in mapping if share and c and c not in grab}
            share = bool(shared) and self._set_raw(True)
            if not share:
                self._set_raw(False)
            results: dict[str, str] = {}   # combo -> why it can't work, "" if it does
            # keys this thread takes below. Two spellings of one key ("shift+ctrl+a",
            # "Ctrl+Shift+A") are one key: the second RegisterHotKey fails because WE
            # hold it, and that's not "another program". The first one keeps it (as the
            # mapping's setdefault order does)
            taken: set[tuple[int, int]] = set()
            # a shared key that's also a kept (grab) one: the probe would find it ours
            grabbed = {p for c in mapping if c and c not in shared and (p := parse(c))}
            for i, (combo, act) in enumerate(mapping.items(), start=1):
                if not combo:
                    continue
                results[combo] = never_fires(combo)
                parsed = parse(combo)
                if results[combo] or parsed is None:
                    continue   # said to be not working, not silently dropped
                mods, vk = parsed
                if share and combo in shared:
                    if reserved(combo) or parsed in grabbed or _probe(mods, vk):
                        self._shared.setdefault(parsed, act)
                    else:
                        self._watched.setdefault(parsed, act)
                elif reserved(combo):
                    self._watched.setdefault(parsed, act)
                elif parsed in taken:
                    log.debug("hotkey %s is already ours under another spelling", combo)
                elif user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                    actions[i] = (act, vk)
                    taken.add(parsed)
                else:   # another program's (the game doesn't get it from that one either)
                    self._watched.setdefault(parsed, act)
            # a key already down now (just picked in the hotkey box) isn't a press
            self._watch_seen = {vk for _m, vk in self._watched if is_down(vk)}
            if self._watched and not self._watch_timer:
                self._watch_timer = user32.SetTimer(None, 0, POLL_MS, None)
            elif not self._watched and self._watch_timer:
                user32.KillTimer(None, self._watch_timer)
                self._watch_timer = 0
            self.failed_changed.emit(results)

    def _poll_watched(self):
        """A watched key went down (with exactly its modifiers: Ctrl+F12 is its own hotkey)
        or back up. A key nobody took (F12) still reaches the game too."""
        for vk in {vk for _m, vk in self._watched}:
            down = is_down(vk)
            if down and vk not in self._watch_seen:
                self._watch_seen.add(vk)
                mods = held_mods()
                act = self._watched.get((mods, vk))
                if act is not None and not self._types_here(mods, vk):
                    self._watch_down[vk] = act
                    self.fired.emit(act)
            elif not down and vk in self._watch_seen:
                self._watch_seen.discard(vk)
                if vk in self._watch_down:
                    self.released.emit(self._watch_down.pop(vk))


# ---------------------------------------------------------------- key presses (PTT)
# SendInput (the supported API; keybd_event has been a compatibility shim since XP).
# Modifiers and the key go in one call, so a game can't observe them half-pressed.

KEYEVENTF_KEYUP, KEYEVENTF_EXTENDEDKEY = 0x2, 0x1
INPUT_KEYBOARD = 1
# the E0-prefixed keys: Page Up/Down, End, Home, arrows, Insert, Delete, Print Screen,
# Win, Menu, numpad /, Num Lock, right Ctrl / Alt
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
             0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5}


INPUT_MOUSE = 0
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP = 0x80, 0x100


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
user32.SendInput.restype = wt.UINT


def key_char(vk: int) -> str:
    """What the key with virtual-key code `vk` types on the current keyboard layout
    ("" if nothing): VK_OEM_3 is ` on a US keyboard but ' on a UK one and ö on a
    German one."""
    code = user32.MapVirtualKeyW(vk, 2) & 0x7FFF   # MAPVK_VK_TO_CHAR; top bit = dead key
    return chr(code) if 32 < code < 0xD800 else ""


def key_input(vk: int, up: bool) -> _INPUT:
    """One keyboard INPUT record (exposed for tests; nothing is sent)."""
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki.wVk = vk
    inp.ki.wScan = user32.MapVirtualKeyW(vk, 0)
    ext = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0
    inp.ki.dwFlags = (KEYEVENTF_KEYUP if up else 0) | ext
    return inp


def key_sequence(combo: str, up: bool) -> list[tuple[int, bool]] | None:
    """The (vk, up) events that press (or release) a combo, in order: modifiers
    down before the key, and released after it. None if the combo can't be parsed."""
    parsed = parse(combo)
    if not parsed:
        return None
    mods, vk = parsed
    mod_vks = [mvk for flag, mvk in ((MOD_CONTROL, 0x11), (MOD_ALT, 0x12),
                                     (MOD_SHIFT, 0x10), (MOD_WIN, 0x5B)) if mods & flag]
    if up:
        return [(vk, True)] + [(m, True) for m in reversed(mod_vks)]
    return [(m, False) for m in mod_vks] + [(vk, False)]


_send_warned_err: int | None = None


def _send_all(events: list[tuple[int, bool]]) -> bool:
    global _send_warned_err
    arr = (_INPUT * len(events))(*[key_input(vk, up) for vk, up in events])
    sent = user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    if sent != len(events):
        err = ctypes.get_last_error()
        if _send_warned_err != err:
            _send_warned_err = err
            log.warning("SendInput sent %d of %d events (error %d)", sent, len(events), err)
        else:
            log.debug("SendInput sent %d of %d events (error %d)", sent, len(events), err)
        return False
    _send_warned_err = None
    return True


def press(combo: str) -> bool:
    """Hold a key (with its modifiers) down (test scripts only: the app sends no keys)."""
    events = key_sequence(combo, up=False)
    return events is not None and _send_all(events)


def release(combo: str) -> bool:
    events = key_sequence(combo, up=True)
    return events is not None and _send_all(events)


# ---------------------------------------------------------------- overlay helpers

user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short


def is_down(vk: int) -> bool:
    """Is this key physically held right now? (A plain state query: no hook.)"""
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


QUNS_RUNNING_D3D_FULL_SCREEN = 3
FULLSCREEN_WAIT_S = 0.5
_fullscreen_ask: threading.Thread | None = None   # the last question, maybe unanswered


def exclusive_fullscreen() -> bool:
    """True while a game owns the screen in exclusive (D3D) fullscreen, where no
    other window can be drawn on top of it. Borderless 'fullscreen' reports False.

    The answer comes from Windows' shell, which can take seconds on a busy PC, and the
    window asks as the overlay opens: waited for FULLSCREEN_WAIT_S at most, then False."""
    global _fullscreen_ask
    if _fullscreen_ask is not None and _fullscreen_ask.is_alive():
        return False   # still waiting for the last one: don't pile up more
    answer: list[bool] = []
    _fullscreen_ask = threading.Thread(target=lambda: answer.append(_ask_fullscreen()),
                                       name="fullscreen-ask", daemon=True)
    _fullscreen_ask.start()
    _fullscreen_ask.join(FULLSCREEN_WAIT_S)
    if not answer:
        log.info("Windows didn't say in time if a game is in exclusive fullscreen")
        return False
    return answer[0]


def _ask_fullscreen() -> bool:
    state = ctypes.c_int(0)
    try:
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    except (AttributeError, OSError):
        return False
    return hr == 0 and state.value == QUNS_RUNNING_D3D_FULL_SCREEN


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD), ("szDevice", wt.WCHAR * 32)]


user32.GetForegroundWindow.restype = wt.HWND
user32.MonitorFromWindow.argtypes = (wt.HWND, wt.DWORD)
user32.MonitorFromWindow.restype = wt.HANDLE
user32.GetMonitorInfoW.argtypes = (wt.HANDLE, ctypes.POINTER(_MONITORINFOEXW))


def foreground_monitor_info() -> tuple[str, tuple[int, int, int, int] | None]:
    r"""The monitor the active window (the game) is on: its GDI device name
    ('\\.\DISPLAY2') and its rectangle in native pixels (left, top, width, height),
    or ('', None) if it can't be told.

    Qt 5's QScreen.name() was this device name; Qt 6 reports the monitor's friendly
    name instead, so callers match on the rectangle (overlay.pick_screen)."""
    mon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 2)   # NEAREST
    info = _MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(info)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return "", None
    r = info.rcMonitor
    return info.szDevice, (r.left, r.top, r.right - r.left, r.bottom - r.top)


def foreground_monitor() -> str:
    r"""Device name ('\\.\DISPLAY2') of the monitor the active window is on, or ''.
    Not QScreen.name() under Qt 6; see foreground_monitor_info()."""
    return foreground_monitor_info()[0]


GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = 0x20, 0x80, 0x8
WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x80000, 0x8000000
_GetLong = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_SetLong = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_GetLong.argtypes = (wt.HWND, ctypes.c_int)
_GetLong.restype = ctypes.c_ssize_t
_SetLong.argtypes = (wt.HWND, ctypes.c_int, ctypes.c_ssize_t)
_SetLong.restype = ctypes.c_ssize_t
user32.SetWindowPos.argtypes = (wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wt.UINT)
HWND_TOPMOST = wt.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40


def make_overlay(hwnd: int):
    """Turn a window into a HUD: never takes focus, even when clicked (the game keeps
    the keyboard), not in the taskbar or alt-tab."""
    h = wt.HWND(hwnd)
    ex = _GetLong(h, GWL_EXSTYLE)
    _SetLong(h, GWL_EXSTYLE, (ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED
                              | WS_EX_TOPMOST) & ~WS_EX_TRANSPARENT)


def set_click_through(hwnd: int, on: bool):
    """Let clicks pass through the window to whatever is under it (the preview: it's
    only to look at, and under the modal Settings window a click on it just dinged)."""
    h = wt.HWND(hwnd)
    ex = _GetLong(h, GWL_EXSTYLE)
    _SetLong(h, GWL_EXSTYLE, ex | WS_EX_TRANSPARENT if on else ex & ~WS_EX_TRANSPARENT)


def front_window() -> int:
    """The window that has the keyboard now (0: none), to give it back later."""
    return int(user32.GetForegroundWindow() or 0)


WM_NULL, SMTO_ABORTIFHUNG = 0x0, 0x2
ANSWER_MS = 200
user32.SendMessageTimeoutW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT,
                                       wt.UINT, ctypes.c_void_p)
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t


def _answers(hwnd: int) -> bool:
    """Does the window's program take messages now? ANSWER_MS at most."""
    return bool(user32.SendMessageTimeoutW(wt.HWND(hwnd), WM_NULL, 0, 0, SMTO_ABORTIFHUNG,
                                           ANSWER_MS, None))


def to_front(hwnd: int) -> bool:
    """Bring the window to the front with the keyboard. Windows only lets the app the
    user is in hand over focus, so a window coming back from Bun mode (whose own
    window never takes focus) joins that app's input for a moment while it asks. Never
    one that isn't answering: joined to it, we'd wait for as long as it hangs.
    True when it's in front."""
    h = wt.HWND(hwnd)
    if user32.GetForegroundWindow() == hwnd:
        return True
    if user32.SetForegroundWindow(h):
        return True
    k32 = ctypes.WinDLL("kernel32")
    front = user32.GetForegroundWindow()
    other = user32.GetWindowThreadProcessId(wt.HWND(front), None)
    mine = k32.GetCurrentThreadId()
    joined = (bool(other) and other != mine and _answers(front)
              and user32.AttachThreadInput(mine, other, True))
    try:
        user32.BringWindowToTop(h)
        return bool(user32.SetForegroundWindow(h))
    finally:
        if joined:
            user32.AttachThreadInput(mine, other, False)


def raise_topmost(hwnd: int):
    """Put the window back on top without activating it (games that make themselves
    topmost can otherwise end up above it)."""
    user32.SetWindowPos(wt.HWND(hwnd), HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
