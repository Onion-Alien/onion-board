"""Driving the in-game overlay with a gamepad: `PadControl` has the outline that moves over
its tiles and buttons, which of the pad's buttons do what while it's open, and the tiles
that have a button of their own (a preset's "pads").

The pad's buttons move the outline only when a pad opened the overlay: opened with a key,
the game's own A and D-pad would play sounds. A tile's own button always works. The game
gets every button as well (see control/hotkeys/pads.py)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.control.hotkeys import pads
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

REPEAT_FIRST_MS, REPEAT_MS = 380, 130   # a direction held down: the wait, then each step
NAV = "nav:"
PLAY, CLOSE = "pad:a", "pad:b"          # until picked otherwise
# a pad whose layout isn't known: its second and third button, Cross and Circle on most
UNKNOWN = {PLAY: "pad:b2", CLOSE: "pad:b3"}
WAYS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def step(targets: dict[str, QRectF], at: str, way: str, free: bool = False) -> str:
    """The target next to `at` going `way`: the nearest one that way, one in line with it
    before one that's off to the side. `at` itself at the edge. `free`: they were put there
    by hand, so with nothing left in the row, left and right go to the nearest outside it
    (else some couldn't be reached)."""
    here, (dx, dy) = targets[at], WAYS[way]
    best, best_cost = at, 0.0
    beside, beside_cost = at, 0.0
    for name, r in targets.items():
        d = r.center() - here.center()
        ahead = d.x() * dx + d.y() * dy
        if name == at or ahead <= 1:
            continue
        # how far apart they are sideways: 0 while they overlap
        if dx:
            if (gap := max(r.top() - here.bottom(), here.top() - r.bottom())) >= 0:
                cost = ahead + 3 * gap
                if free and (beside == at or cost < beside_cost):
                    beside, beside_cost = name, cost
                continue   # (left and right stay in the row)
            aside, off = 0.0, abs(d.y())
        else:
            aside = max(r.left() - here.right(), here.left() - r.right(), 0.0)
            off = abs(d.x())
        cost = ahead + 3 * aside + off / 10
        if best == at or cost < best_cost:
            best, best_cost = name, cost
    return best if best != at else beside


def in_use(host) -> bool:
    """Is a gamepad plugged in (as far as it's been looked), or a button of one set?"""
    cfg, s = host.cfg, host.overlay.s
    return bool(host.hotkeys.pads.count or cfg.overlay_pad_hotkey
                or any(v.pad or pads.is_pad(v.key) for v in s.views)
                or (s.pad_play, s.pad_close) != (PLAY, CLOSE)
                or any(p.get("pads") for p in s.presets)
                or any(pads.is_pad(m.hotkey or "") for m in cfg.sounds)
                or any(pads.is_pad(c) for c in cfg.category_hotkeys.values()))


class PadWatch(QObject):
    """Shows Settings' gamepad parts (`only`) to the people they're for: with a gamepad
    plugged in or a button of one set, or when searched for. Looks for one while Settings is
    open. What has come up stays until Settings is opened again: one that falls asleep
    mustn't pull them away."""
    changed = Signal()

    def __init__(self, dlg, host):
        super().__init__(dlg)
        self.host, self.here = host, in_use(host)
        self._parts: list[QWidget] = []
        self._words: list[str] = []
        self._fresh = False   # just opened: what it says next counts, even if it's no
        self._pads = reader = host.hotkeys.pads
        reader.pads_changed.connect(self._look)
        dlg.installEventFilter(self)
        dlg.destroyed.connect(lambda *__: reader.watch(False))

    def eventFilter(self, _dlg, e):
        if e.type() == QEvent.Type.Show and not e.spontaneous():
            self._fresh = True
            known = self._pads.running
            self._pads.watch(True)
            if known or in_use(self.host):
                self._look()
        elif e.type() == QEvent.Type.Hide and not e.spontaneous():
            self._pads.watch(False)
        return False

    def only(self, part: QWidget | None):
        if part is not None:
            self._parts.append(part)
            self._show(part)

    def search(self, words: list[str]):
        self._words = words
        for part in self._parts:
            self._show(part)

    def _show(self, part: QWidget):
        if qt_valid(part):
            part.setVisible(self.here or any(
                n.startswith(w) and len(w) > len(n) / 2 for w in self._words
                for n in self.names().split()))

    @staticmethod
    def names() -> str:
        """What someone looking for these parts types ("game" alone isn't it)."""
        return _("Gamepad").lower() + " gamepad controller joystick xbox playstation"

    def _look(self, *__):
        """A gamepad came or went, or a button was set or cleared."""
        now = in_use(self.host) or (self.here and not self._fresh)
        self._fresh = False
        if now != self.here:
            self.here = now
            self.search(self._words)
            self.changed.emit()

    set_changed = _look


class PadControl:
    def __init__(self, ov: Overlay):
        self.ov = ov
        self.active = False     # a pad opened it: the outline shows and the buttons move it
        self.held = False       # ... in hold mode, by a button that's still down
        self.at: str | None = None       # what the outline is on, as OverlayWindow._hit says it
        self._way: str | None = None     # the direction held down
        self._repeat = QTimer()
        self._repeat.timeout.connect(self._again)

    # ------------------------------------------------------------------ open / close
    def opening(self, by_click: bool):
        """The overlay is about to open, or to show another view: was that a gamepad's
        button?"""
        self._stop()
        hotkeys = getattr(self.ov.host, "hotkeys", None)
        from_pad = bool(getattr(hotkeys, "from_pad", False))
        self.held = from_pad and not self.ov.toggling
        self.active = from_pad or (by_click and any(map(pads.is_pad, self._openers())))

    def closing(self):
        self.active = self.held = False
        self._stop()

    def let_go(self):
        """The button that opened it came up."""
        if self.held and self.ov.is_open:
            self.ov.close()

    def _openers(self) -> set[str]:
        """Every view's hotkey and button: they close the overlay again, or switch."""
        ov = self.ov
        return {c for v in ov.view_ids() for c in (ov.view_key(v), ov.view_pad(v)) if c}

    # ------------------------------------------------------------------ buttons
    @property
    def drives(self) -> bool:
        """Is there an outline to move?"""
        return self.active and self.ov.is_open

    def layer(self) -> dict[str, str]:
        """The pad's buttons while the overlay is open: combo -> action, as Overlay.layer."""
        ov, out = self.ov, {}
        if self.active:
            for combo, act in ((ov.s.pad_play, "go"), (ov.s.pad_close, "close")):
                for c in (combo, UNKNOWN.get(combo)):
                    if c:
                        out[c] = ov.PREFIX + act
            for way in WAYS:
                out[pads.make(way)] = out[f"{pads.PREFIX}l{way}"] = ov.PREFIX + NAV + way
            if ov.preset() is None and ov.pages() > 1:
                out["pad:lb"], out["pad:rb"] = ov.PREFIX + "prev", ov.PREFIX + "next"
        for i in range(len(ov.cells())):
            if combo := self.tile_button(i):
                out[combo] = f"{ov.PREFIX}slot:{i}"
        for opener in self._openers():
            out.pop(opener, None)
        return out

    def tile_button(self, tile: int) -> str:
        """The gamepad button of tile `tile`, "" for none."""
        p = self.ov.preset()
        if p is None or not p.get("pads"):
            return ""
        cells = self.ov.cells()
        return p["pads"].get(str(cells[tile][0]), "") if 0 <= tile < len(cells) else ""

    def reserved(self, combo: str) -> bool:
        """Does `combo` already do something in the open overlay?"""
        taken = {self.ov.s.pad_play, self.ov.s.pad_close, *self._openers(),
                 *(pads.make(w) for w in WAYS)}
        return bool(combo) and combo in taken

    def handle(self, what: str) -> bool:
        """An action of layer()'s own. True if it was one."""
        if what == "go":
            if self.drives and (at := self.where()):
                self.ov.click("preset" if at == "preset-name" else at)
                self._show()
            return True
        if not what.startswith(NAV):
            return False
        if self.drives:
            self._way = what[len(NAV):]
            self._move()
            self._repeat.start(REPEAT_FIRST_MS)
        return True

    def released(self, action: str):
        if self._way and action == self.ov.PREFIX + NAV + self._way:
            self._stop()

    def _stop(self):
        self._way = None
        self._repeat.stop()

    def _again(self):
        if not self.drives or self._way is None:
            self._stop()
            return
        self._move()
        self._repeat.setInterval(REPEAT_MS)

    # ------------------------------------------------------------------ the outline
    def targets(self) -> dict[str, QRectF]:
        """What the outline can be on: the tiles with a sound, the arrows by the preset's
        name and the buttons, the ones the view shows, where the window paints them."""
        w, out = self.ov.window, {}
        for i, (meta, r) in enumerate(zip(w._tiles(), w._tile_rects())):
            if meta is not None:
                out[f"slot:{i}"] = r
        out.update({k: r for k, r in w._switcher().items() if k != "preset-name"})
        out.update(w._buttons())
        return out

    def where(self) -> str | None:
        """What it's on now: where it was left, or the first sound."""
        targets = self.targets()
        if self.at not in targets:
            self.at = next(iter(targets), None)
        return self.at

    def _move(self):
        at = self.where()
        if at is not None and self._way is not None:
            self.at = step(self.targets(), at, self._way,
                           self.ov.look(self.ov.view).layout is not None)
        self._show()

    def _show(self):
        self.ov._touch()
        self.ov.window.update()

    def ring(self) -> str:
        """The outline's colour: the theme's accent where that shows on the panel, else its
        words' colour."""
        colours, accent = look(self.ov), theme.T["accent"]
        return accent if theme._contrast(accent, colours["panel"]) >= 3 \
            else colours["panel_text"]

    def paint(self, p: QPainter):
        """The outline, with a dark edge so it stands out over any game."""
        if not self.drives or (at := self.where()) is None:
            return
        # (with no background the tiles reach the window's edge: it stays inside)
        size = self.ov.window._drawn()
        r = self.targets()[at].adjusted(-2.5, -2.5, 2.5, 2.5).intersected(
            QRectF(3, 3, size.width() - 6, size.height() - 6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        radius = 11 if at.startswith("slot:") else 9
        for colour, width in ((QColor(0, 0, 0, 170), 6.0), (QColor(self.ring()), 3.5)):
            p.setPen(QPen(colour, width))
            p.drawRoundedRect(r, radius, radius)
