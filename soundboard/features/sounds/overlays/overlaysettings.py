"""The in-game overlay's settings and position (overlay.py): its keys, modes and
positions, `OverlaySettings`, a preset's tiles and keys, picking the monitor (the game's,
the main one, the mouse's or a named one) and
placing it on that screen. `overlay` re-exports it all."""
from __future__ import annotations

import math
import re
import uuid
from dataclasses import asdict, dataclass, field

from PySide6.QtCore import QPoint, QRect, QSize

from soundboard.control.hotkeys import pads
from soundboard.i18n import _, ngettext


SLOTS = 9
# key per tile, tiles in reading order (top-left first). The numpad's + and − go by
# their aliases: "num +" can't be written in a combo, where + joins the keys.
KEYSETS = {
    "digits": dict(slots=[str(i) for i in range(1, 10)],
                   prev="q", next="e", stop="0", pause=".", cat="r", preset="p"),
    "numpad": dict(slots=[f"num {i}" for i in (7, 8, 9, 4, 5, 6, 1, 2, 3)],
                   prev="subtract", next="add", stop="num 0", pause="num .", cat="multiply",
                   preset="num /"),
}
# the switches under the tiles; letters with either set of keys
SWITCH_KEYS = {"live": "l", "mic": "m", "voice": "v"}
MODES = [("toggle", _("Tap to open, tap again to close")),
         ("hold", _("Hold to show, let go to hide"))]
KEY_CHOICES = [("digits", _("Number row 1–9  (Q / E flip pages, R category)")),
               ("numpad", _("Numpad  (− / + flip pages, * category)"))]
POSITIONS = [("top-left", _("Top left")), ("top", _("Top middle")),
             ("top-right", _("Top right")), ("left", _("Middle left")),
             ("center", _("Middle")), ("right", _("Middle right")),
             ("bottom-left", _("Bottom left")), ("bottom", _("Bottom middle")),
             ("bottom-right", _("Bottom right")), ("cursor", _("Next to the mouse")),
             ("custom", _("Where I dragged it"))]
# which monitor: the one the game is on, the main one, the one the mouse is on, or one
# screen's screen_key()
MONITOR_GAME, MONITOR_PRIMARY, MONITOR_CURSOR = "game", "primary", "cursor"
DRAG_START_PX = 4       # how far a press has to move before it's a drag
AUTOHIDE = [(0, _("Never"))] + [(s, ngettext("{n} second", "{n} seconds", s))
                                 for s in (3, 4, 6, 10)]
CLOSE_DELAY_MS = 220    # after a pick, long enough to see the tile light up
FLASH_S = 0.25
HOLD_POLL_MS = 30
# presets: your own grids of sounds, that the overlay can show
# instead of the Sounds tab's category ("Follow Sounds", the default)
MAX_PRESETS = 30
PRESET_NAME_MAX = 40
COLOURS = ("bg", "tile")   # what can have its own colour: behind the tiles, the tiles
MAX_SIDE = 10           # a preset's grid: 1 to 10 columns, 1 to 10 rows
SCALE_MAX = 300         # the Size slider's top, %
OPACITY_MIN = 30        # the background never goes fainter than this, %


def tile_digit(keyset: dict, tile: int) -> int:
    """The number (1-9) on tile `tile`'s key: a preset keeps a sound on its number, so
    numpad 7 sits top left and the number row's 1 does."""
    return int(keyset["slots"][tile][-1])


def digit_key(keyset: dict, digit: int) -> str:
    """The key with number `digit` (1-9) on it in this keyset."""
    return next(k for i, k in enumerate(keyset["slots"]) if tile_digit(keyset, i) == digit)


def preset_cells(p: dict, keyset: dict) -> list[tuple[int, str | None]]:
    """A preset's tiles in reading order (top left first): (its slot, the key that plays
    it or None). Slot n holds the sound for number n + 1. A 3 × 3 grid sits in the keys'
    layout (numpad 7 top left); any other shape goes 1, 2, 3 … in reading order, and only
    its first nine tiles have a key (past those, a click plays them)."""
    if (p["cols"], p["rows"]) == (3, 3):
        return [(tile_digit(keyset, i) - 1, keyset["slots"][i]) for i in range(SLOTS)]
    return [(t, digit_key(keyset, t + 1) if t < SLOTS else None)
            for t in range(p["cols"] * p["rows"])]


def new_preset(name: str, presets: list[dict]) -> dict:
    """An empty preset with an id no other has."""
    ids = {p["id"] for p in presets}
    pid = uuid.uuid4().hex[:10]
    while pid in ids:
        pid = uuid.uuid4().hex[:10]
    return {"id": pid, "name": name[:PRESET_NAME_MAX], "cols": 3, "rows": 3,
            "slots": [None] * SLOTS}


def clean_presets(raw) -> list[dict]:
    """Presets read back from the settings file, anything broken dropped: an id and a name
    each, its columns and rows (1 to MAX_SIDE; 3 × 3 unless set), and a slot per tile
    that is a sound's id or empty (None), in number order. Slots past a grid made smaller
    are kept, so making it bigger again brings their sounds back. A slot keeps a deleted
    sound's id too: the sound comes back with it from the bin."""
    out: list[dict] = []
    seen: set[str] = set()
    for p in raw if isinstance(raw, list) else ():
        if not isinstance(p, dict):
            continue
        pid, name, slots = p.get("id"), p.get("name"), p.get("slots")
        if not (isinstance(pid, str) and 0 < len(pid) <= 40 and pid not in seen
                and isinstance(name, str) and name.strip()):
            continue
        cols, rows = (_side(p.get("cols")), _side(p.get("rows")))
        slots = list(slots) if isinstance(slots, list) else []
        slots = slots[:MAX_SIDE * MAX_SIDE]
        slots = [s if isinstance(s, str) and 0 < len(s) <= 200 else None
                 for s in slots + [None] * max(0, cols * rows - len(slots))]
        seen.add(pid)
        out.append({"id": pid, "name": name.strip()[:PRESET_NAME_MAX], "cols": cols,
                    "rows": rows, "slots": slots})
        if buttons := clean_pads(p.get("pads"), len(slots)):   # its tiles' gamepad buttons
            out[-1]["pads"] = buttons
        scale = p.get("scale")
        if isinstance(scale, int) and 60 <= scale <= SCALE_MAX:
            out[-1]["scale"] = scale
        # its own look, when it has one (left out: the overlay's own)
        opacity = p.get("opacity")
        if isinstance(opacity, int) and OPACITY_MIN <= opacity <= 100:
            out[-1]["opacity"] = opacity
        out[-1].update({k: c for k in COLOURS if (c := clean_colour(p.get(k)))})
        if len(out) >= MAX_PRESETS:
            break
    return out


def clean_pads(raw, slots: int) -> dict[str, str]:
    """A preset's tile buttons read back from the settings file: {slot, as text: a gamepad
    button}, each button once."""
    out: dict[str, str] = {}
    for slot, combo in raw.items() if isinstance(raw, dict) else ():
        if (isinstance(slot, str) and slot.isdecimal() and int(slot) < slots
                and isinstance(combo, str) and pads.parse(combo) and combo not in out.values()):
            out[str(int(slot))] = combo
    return out


def clean_colour(v) -> str:
    """`v` as "#rrggbb", or "" (the theme's colour) for anything else."""
    return v.lower() if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v) else ""


def _side(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_SIDE else 3


def key_label(key: str) -> str:
    k = key.replace("num ", "")
    return {"subtract": "−", "add": "+", "multiply": "*", "esc": "Esc"}.get(k, k.upper())


def pick_screen(screens, device_name: str, native_rect):
    """The QScreen for the monitor Windows describes as `device_name` (GDI, like
    '\\\\.\\DISPLAY2') at `native_rect` (left, top, width, height in physical pixels),
    or None.

    Qt 5 named screens by device, so the name matches. Qt 6 uses the monitor's
    friendly name, so the screen is found by its native geometry instead: Qt keeps
    each screen's native top-left as its logical position and scales only the size
    by devicePixelRatio. An exact position + size match wins; failing that, a size
    nobody else has is enough. Windows can hand Qt an empty slot while a monitor
    is being plugged in or out: that one is skipped."""
    screens = [sc for sc in screens if sc is not None]
    if device_name:
        for sc in screens:
            if sc.name() == device_name:
                return sc
    if not native_rect:
        return None
    x, y, w, h = native_rect
    same_size = []
    for sc in screens:
        g, k = sc.geometry(), sc.devicePixelRatio()
        if (round(g.width() * k), round(g.height() * k)) != (w, h):
            continue
        if (g.left(), g.top()) == (x, y):
            return sc
        same_size.append(sc)
    return same_size[0] if len(same_size) == 1 else None


def screen_key(sc) -> str:
    """How a monitor is remembered: its name plus its top-left, so two identical
    monitors (same name) are still told apart."""
    g = sc.geometry()
    return f"{sc.name()}@{g.left()},{g.top()}"


def find_screen(screens, key: str):
    """The screen saved as `key` (screen_key), or None. If the monitors were
    rearranged, a screen with the same name still counts, as long as only one has it."""
    screens = [sc for sc in screens if sc is not None]
    for sc in screens:
        if screen_key(sc) == key:
            return sc
    name = key.rpartition("@")[0]
    named = [sc for sc in screens if sc.name() == name]
    return named[0] if len(named) == 1 else None


def monitor_choices(screens, primary) -> list[tuple[str, str]]:
    """(value, label) for the Settings window's monitor list."""
    out = [(MONITOR_GAME, _("The one the game is on")), (MONITOR_PRIMARY, _("Main monitor")),
           (MONITOR_CURSOR, _("The one the mouse is on"))]
    for i, sc in enumerate(screens, 1):
        g, k = sc.geometry(), sc.devicePixelRatio()
        size = f"{round(g.width() * k)}×{round(g.height() * k)}"
        out.append((screen_key(sc),
                    _("Screen {n}: {name}  {size}  (main)", n=i, name=sc.name(), size=size)
                    if sc is primary else
                    _("Screen {n}: {name}  {size}", n=i, name=sc.name(), size=size)))
    return out


def place(geo: QRect, size: QSize, s: OverlaySettings, margin: int,
          cursor: QPoint | None = None) -> QPoint:
    """Top-left for a window of `size` on a monitor at `geo`, per the settings. "Next to
    the mouse" centres it on `cursor`, kept inside the monitor."""
    w, h = size.width(), size.height()
    if s.position == "cursor" and cursor is not None:
        x = min(max(cursor.x() - w // 2, geo.left() + margin),
                geo.left() + geo.width() - margin - w)
        y = min(max(cursor.y() - h // 2, geo.top() + margin),
                geo.top() + geo.height() - margin - h)
        return QPoint(max(geo.left(), x), max(geo.top(), y))
    if s.position == "custom":
        return QPoint(geo.left() + round(s.x * max(0, geo.width() - w)),
                      geo.top() + round(s.y * max(0, geo.height() - h)))
    pos = s.position
    col = "left" if pos.endswith("left") else "right" if pos.endswith("right") else ""
    row = "top" if pos.startswith("top") else "bottom" if pos.startswith("bottom") else ""
    x = {"left": geo.left() + margin, "right": geo.left() + geo.width() - margin - w}.get(
        col, geo.left() + (geo.width() - w) // 2)
    y = {"top": geo.top() + margin, "bottom": geo.top() + geo.height() - margin - h}.get(
        row, geo.top() + (geo.height() - h) // 2)
    return QPoint(x, y)


@dataclass
class OverlaySettings:
    mode: str = "toggle"            # toggle | hold
    keys: str = "digits"            # digits | numpad
    close_after_play: bool = True   # toggle mode: hide as soon as a sound is picked
    autohide: int = 4               # toggle mode: seconds untouched before it hides; 0 = never
    position: str = "top"           # one of POSITIONS; "custom" = at x, y
    monitor: str = MONITOR_GAME     # "game" | "primary" | "cursor" | a screen_key()
    x: float = 0.5                  # custom spot, as a fraction of the room the
    y: float = 0.0                  # monitor has around the window (0 = left / top)
    scale: int = 100                # tile size, %
    opacity: int = 85               # background, %
    bg: str = ""                    # colour behind the tiles, "#rrggbb"; "" = the theme's
    tile: str = ""                  # the tiles' colour, the same way
    presets: list = field(default_factory=list)   # [{id, name, cols, rows, slots: id|None}]
    preset: str = ""                # the preset showing; "" = follow the Sounds tab
    pad_play: str = "pad:a"         # a gamepad's button for the tile the outline is on
    pad_close: str = "pad:b"        # ... and the one that closes it

    @classmethod
    def from_dict(cls, d: dict | None) -> OverlaySettings:
        d, s = d or {}, cls()
        if d.get("mode") in dict(MODES):
            s.mode = d["mode"]
        if d.get("keys") in KEYSETS:
            s.keys = d["keys"]
        if isinstance(d.get("close_after_play"), bool):
            s.close_after_play = d["close_after_play"]
        if d.get("position") in dict(POSITIONS):
            s.position = d["position"]
        if isinstance(d.get("monitor"), str) and 0 < len(d["monitor"]) <= 300:
            s.monitor = d["monitor"]
        for name in ("pad_play", "pad_close"):
            if isinstance(d.get(name), str) and pads.parse(d[name]):
                setattr(s, name, d[name])
        if s.pad_play == s.pad_close:
            s.pad_play, s.pad_close = cls.pad_play, cls.pad_close
        for name in ("x", "y"):
            v = d.get(name)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                setattr(s, name, min(max(float(v), 0.0), 1.0))
        for name, lo, hi in (("autohide", 0, 60), ("scale", 60, SCALE_MAX),
                             ("opacity", OPACITY_MIN, 100)):
            v = d.get(name)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                setattr(s, name, int(min(max(v, lo), hi)))
        s.bg, s.tile = (clean_colour(d.get(k)) for k in COLOURS)
        s.presets = clean_presets(d.get("presets"))
        if isinstance(d.get("preset"), str) and d["preset"] in {p["id"] for p in s.presets}:
            s.preset = d["preset"]
        return s

    def to_dict(self) -> dict:
        return asdict(self)
