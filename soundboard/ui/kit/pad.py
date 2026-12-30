"""One sound's pad: the hand-painted button on the board, its sizes and colours."""
from __future__ import annotations

import math
import time
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QMimeData, QObject,
                            QPoint, QPointF, QRectF, Qt, QVariantAnimation, Signal)
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPen,
                           QLinearGradient, QPixmap)
from PySide6.QtWidgets import QAbstractButton, QApplication, QToolTip, QWidget
from shiboken6 import isValid as qt_valid

from soundboard.sounds import library
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit.appearance import theme
from soundboard.control.hotkeys import midi, pads
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.controls.hotkeypick import pretty_key
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit import dragging, lite, padlook
from soundboard.i18n import _
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.controls.seek import fmt_len
from soundboard.ui.kit.plaintext import plain_tip


@lru_cache(maxsize=32)
def _pad_fonts(base: QFont):
    name = QFont(base)
    name.setBold(True)
    name.setPointSizeF(10.5)
    foot = QFont(base)
    foot.setWeight(QFont.Weight.Normal)
    foot.setPointSizeF(8.5)
    return name, QFontMetrics(name), foot, QFontMetrics(foot)


PAD_MIME = "application/x-soundboard-pad"


MINI_PAD_MIN_W = 96   # the mini player's two-a-row pads get no smaller than this


SLIM_PAD_H = 30      # a pad as a one-line row: the mini player when it's too small for cards


# the Sounds tab's list view, by its row size (Config.list_rows): how tall a row is,
# and how wide at least (as many a line as fit)
LIST_ROW_H = {"small": 28, "medium": 34, "large": 38}


LIST_ROW_W = {"small": 220, "medium": 260, "large": 300}


ROW_MAX_H = max(LIST_ROW_H.values())   # a pad this short or shorter is drawn as a row


def pad_height(width: int) -> int:
    return int((width - 2 * padlook.EDGE) * padlook.CARD_RATIO) + 2 * padlook.EDGE


PAD_RADIUS = 12      # a pad card's rounded corners


HOVER_LIFT = 2.0     # how far a card rises under the mouse (it has 2 px spare above)


HOVER_MS = 120       # ...and how quickly: short, so moving across the board feels light


PAD_SHRINK = 0.8     # a row takes one more pad when that shrinks them by a fifth at most


_PAD_COLOURS = ("card", "card_hi", "border", "border_hi", "accent", "on_accent", "text_hi",
                "muted", "error_text", "badge", "badge_text")


_pad_palette: list = [None, {}]   # (the theme's values, QColor for each) - see pad_colours


# a picture on a pad is darkened towards the bottom so the text reads on it:
# (where 0..1, black's alpha), lighter while the mouse is over it
PIC_SHADE = ((0.0, 100), (0.55, 150), (1.0, 205))


PIC_SHADE_HOVER = ((0.0, 70), (0.55, 120), (1.0, 205))


_SHADOW, _WHITE = QColor(0, 0, 0, 200), QColor("#ffffff")   # text on a picture


_WHITE_DIM, _WHITE_MUTED = QColor(255, 255, 255, 170), QColor(255, 255, 255, 200)


_ERROR_ON_PIC = QColor("#ff6b6b")
# a pad's words keep to their side, in Arabic too (Qt would swap the two)
_LEFT, _RIGHT = (side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
                 for side in (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight))


SIDE = 10            # a card's words start and end this far in from its sides...


NAME_TOP = 12        # ...its name this far down


FOOT_UP = 15         # ...and its last line's middle this far up


LINK_PX = 12         # the linked-file mark: the footer text's height


STOP_PX = 12         # the ✕ on an effects render in progress...


STOP_HIT_PX = 24     # ...and where a click on it counts (WCAG 2.2 target size)


_link_pm: dict = {}  # (icon, colour, real pixels) -> its pixmap


def _link_pixmap(colour: QColor, dpr: float, name: str = "link",
                 size: int = LINK_PX) -> QPixmap:
    px = round(size * dpr)
    key = (name, colour.rgba(), px)
    pm = _link_pm.get(key)
    if pm is None:
        pm = _link_pm[key] = icons.pixmap(name, px, colour.name(QColor.NameFormat.HexArgb))
        pm.setDevicePixelRatio(dpr)
    return pm


def pad_colours() -> dict[str, QColor]:
    """The theme colours a pad paints with, as QColors made once per theme (a few
    hundred pads each made a dozen every paint)."""
    key = tuple(theme.T[k] for k in _PAD_COLOURS)
    if key != _pad_palette[0]:
        _pad_palette[0] = key
        _pad_palette[1] = {k: QColor(v) for k, v in zip(_PAD_COLOURS, key)}
    return _pad_palette[1]


PAUSE_W = 7   # the painted pause sign's width: two 3 px bars, 1 px apart


def _paint_pause(p: QPainter, right: float, cy: float, h: float, colour: QColor):
    """Two bars ending at `right`, `h` tall around `cy`, on whole pixels (sharp).
    Painted, not the ❚❚ text: some fonts spaced those bars a word apart."""
    x, top, h = round(right) - PAUSE_W, round(cy - h / 2), round(h)
    p.fillRect(QRectF(x, top, 3, h), colour)
    p.fillRect(QRectF(x + 4, top, 3, h), colour)


def _hover_mix(lo: QColor, hi: QColor, k: float) -> QColor:
    """`lo` blended `k` of the way to `hi` (a pad's hover fade)."""
    return QColor.fromRgbF(lo.redF() + (hi.redF() - lo.redF()) * k,
                           lo.greenF() + (hi.greenF() - lo.greenF()) * k,
                           lo.blueF() + (hi.blueF() - lo.blueF()) * k)


def _badge_text(hotkey: str) -> str:
    """A hotkey as its badge shows it ("" for none)."""
    if pads.is_pad(hotkey):
        return pads.short(hotkey)
    return hotkey and (midi.short(hotkey) if midi.is_midi(hotkey) else pretty_key(hotkey))


class Pad(QAbstractButton):
    """One sound's button, painted by hand. It's a QAbstractButton so screen readers
    see a button with the sound's name, and it works from the keyboard: Tab / arrows
    to move, Enter or Space to play, Ctrl+Space to pick, the Menu key for its menu,
    F2 to rename it, Alt+Enter to edit it (Delete removes it: padbatch.py)."""
    activated = Signal(str)     # play it (a double-click, Enter, a screen reader's press)
    rename = Signal(str)        # F2: ask for a new name
    edit = Signal(str)          # Alt+Enter: the Edit window
    chosen = Signal(str)        # a single click: select it (transport bar) without playing
    pick = Signal(str, bool)    # Ctrl+click / Ctrl+Space (False) or Shift+click (True)
    space = Signal(str)         # Space: pause / resume it if it's playing, else play it
    menu = Signal(str, QPoint)
    step = Signal(object, int, int)   # arrow key: this pad, columns, rows to move focus
    nudge = Signal(str, int)    # Ctrl+wheel: its volume this many steps up (+) or down (-)
    stop_render = Signal(str)   # the ✕ on its effects render: stop it, keep the old effects
    seen = Signal(str)          # a new sound's card had the mouse over it (newsounds.py)
    relay: PadSignals | None = None   # the board's one copy of these signals (see _send)
    single_click = True         # Settings: a click plays it (activated) instead of selecting
    drag_to_reorder = True      # only in "My order": a sorted board's pads don't drag

    def __init__(self, meta: SoundMeta, width: int):
        super().__init__()
        # Space pauses / plays this pad (ui/window/spacekey.py)
        self.setProperty("own_space", True)
        self.meta = meta
        self.progress: float | None = None     # None = not playing
        self.paused = False
        self.wash = 0.0          # 0..1, its colour over the card (a lit Stream Deck key)
        self._cards: tuple[QPixmap, QPixmap, float] | None = None   # see _save_cards
        self._saving_cards = False
        self.selected = False    # the sound in the transport bar
        self.picked = False      # one of several picked for a batch change (ui.padbatch)
        self.number = 0          # typed with a key held, it plays (numberkeys.py); 0 = none
        self.fresh = False       # new on the board, not looked at yet: it glows
        self.state = "loading"   # loading | rendering | ready | error
        self.error = ""
        self.saving = False      # its file is being changed (LockControl): it can't play
        self.render_frac: float | None = None   # rendering: how far, 0..1 (EditControl)
        self.can_stop = False    # rendering: its ✕ shows (there are old effects to go back to)
        self._stop_rect: QRectF | None = None   # where the ✕ was painted
        self.hover = False
        self._hover_k = 0.0      # 0..1, eased in and out (the card lights up smoothly)
        self._down = False       # pressed: the card sinks a little
        self.name_cut = False    # the name is cut short with "…" (_fit_name)
        self._press = None
        self._last_click = -1e9   # when a plain left click was let go (ms): see _second_click
        self._kbd_focus = False  # focus came from the keyboard: draw the focus ring
        self._described = None
        self._name_fit = None    # (what it was fitted to, how) - see _fit_name
        self._font_key = self.font().key()
        self._accent: tuple[str | None, QColor] = (None, QColor())   # (meta.color, its QColor)
        # (what the footer shows, its font, text and badge)
        self._foot: tuple[tuple | None, tuple[QFont, str, tuple[str, int] | None] | None] = \
            (None, None)
        self._linked = (None, "")     # (meta.file, its path when outside the library)
        self._link_rect: QRectF | None = None   # where the linked-file mark was painted
        self._wheel = 0               # Ctrl+wheel turned less than a notch (touchpads)
        self.setFixedSize(width, pad_height(width))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda: self._send("activated", self.meta.id))   # keyboard / a11y
        self.describe()

    def _send(self, name: str, *args):
        """Emit one of the signals above, on this pad and on its `relay`. The window
        listens to the relay, once for the whole board, instead of to each of the
        hundreds of pads it keeps all session."""
        getattr(self, name).emit(*args)
        if self.relay is not None:
            getattr(self.relay, name).emit(*args)

    def set_fresh(self, on: bool):
        if on != self.fresh:
            self.fresh = on
            self.update()

    def set_number(self, n: int):
        if n != self.number:
            self.number = n
            self.describe()
            self.update()

    def set_saving(self, on: bool):
        if on != self.saving:
            self.saving = on
            self.describe()
            self.update()

    @property
    def look(self) -> str:
        """What the pad shows: its state, or "saving" while its file is being changed."""
        return "saving" if self.saving else self.state

    def set_picked(self, on: bool):
        self.picked = on
        self.describe()
        self.update()

    def describe(self):
        """Keep what a screen reader says in step with the pad (only when it changes)."""
        m = self.meta
        bits = []
        if self.progress is not None:
            bits.append(_("paused") if self.paused else _("playing"))
        if self.picked:
            bits.append(_("selected"))
        if self.look == "rendering" and self.render_frac is not None:
            bits.append(_("applying effects… {pct}%", pct=int(self.render_frac * 100)))
        elif self.look in ("loading", "rendering"):
            bits.append(_("loading"))
        elif self.look == "saving":
            bits.append(_("saving…"))
        elif self.look == "error":
            bits.append(_("can't load the file"))
        else:
            bits.append(_("{s} seconds", s=f"{m.duration:.1f}"))
        if self.number:
            bits.append(f"#{self.number}")
        if m.hotkey:
            bits.append(_("hotkey {key}", key=pretty_key(m.hotkey)))
        if m.loop:
            bits.append(_("loops"))
        if m.mode in ("overlap", "toggle"):
            bits.append({"overlap": _("presses overlap"),
                         "toggle": _("press again stops")}[m.mode])
        if m.hold:
            bits.append(_("plays while its hotkey is held"))
        if m.fx:
            bits.append(_("effects"))
        if m.tags:
            bits.append(_("in {categories}", categories=", ".join(
                t if "/" not in t else t.replace(" / ", " › ") for t in m.tags
                if not any(o.startswith(t + " / ") for o in m.tags))))
        if self.linked_file():
            bits.append(_("Plays from: {path}", path=self.linked_file()))
        desc = ", ".join(bits)
        if (m.name, desc) != self._described:
            self._described = (m.name, desc)
            self.setText(m.name.replace("&", "&&"))   # else "R&B" claims Alt+B
            self.setAccessibleName(m.name)
            self.setAccessibleDescription(desc)

    def linked_file(self) -> str:
        """The sound's file on the disk when the library didn't copy it in ("Copy into
        library" is off: the pad plays the original), else ""."""
        f = self.meta.file
        if self._linked[0] != f:
            self._linked = (f, str(Path(f)) if f and not library.owns(f) else "")
        return self._linked[1]

    def event(self, e):
        """The linked-file mark's tooltip shows over the mark only; elsewhere on the pad,
        the whole name when it's cut short."""
        if e.type() == QEvent.Type.ToolTip:
            box = self._link_rect
            hit = box.adjusted(-4, -4, 4, 4) if box is not None else None
            stop = self._stop_hit(QPointF(e.pos()))
            if stop is not None:
                QToolTip.showText(e.globalPos(), _("Stop, keep the old effects"), self,
                                  stop.toAlignedRect())
            elif hit is not None and hit.contains(QPointF(e.pos())) and self.linked_file():
                QToolTip.showText(e.globalPos(), plain_tip(_("Plays from: {path}",
                                                             path=self.linked_file())),
                                  self, hit.toAlignedRect())
            elif self.name_cut:   # (names come from the web and other boards)
                QToolTip.showText(e.globalPos(), plain_tip(self.meta.name), self)
            else:
                QToolTip.hideText()
                e.ignore()
            return True
        return super().event(e)

    def focusInEvent(self, e):
        self._kbd_focus = e.reason() in (Qt.FocusReason.TabFocusReason,
                                         Qt.FocusReason.BacktabFocusReason,
                                         Qt.FocusReason.ShortcutFocusReason,
                                         Qt.FocusReason.OtherFocusReason)
        super().focusInEvent(e)
        from soundboard.ui.kit.padgrid import PadGrid   # (it imports this module)
        grid = self.parentWidget()
        if isinstance(grid, PadGrid) and e.reason() in (Qt.FocusReason.TabFocusReason,
                                                        Qt.FocusReason.BacktabFocusReason):
            grid.reveal(self)   # (Shift+Tab lands on the last pad, maybe far down)

    def focusOutEvent(self, e):
        self._kbd_focus = False
        super().focusOutEvent(e)

    def focusNextPrevChild(self, next):
        """Tab leaves the pads in one press (the arrows move between them): one Tab per
        sound stood between the pads and the rest of the window."""
        from soundboard.ui.kit.padgrid import PadGrid   # (it imports this module)
        grid = self.parentWidget()
        if isinstance(grid, PadGrid) and grid.tab_out(next):
            return True
        return super().focusNextPrevChild(next)

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers()
        arrows = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1),
                  Qt.Key.Key_Down: (0, 1)}
        if k == Qt.Key.Key_Space and mods & Qt.KeyboardModifier.ControlModifier:
            self._send("pick", self.meta.id, False)
        elif k == Qt.Key.Key_Space and not mods:
            if not e.isAutoRepeat():
                self._send("space", self.meta.id)
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and mods & Qt.KeyboardModifier.AltModifier:
            self._send("edit", self.meta.id)
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._send("activated", self.meta.id)
        elif k == Qt.Key.Key_F2 and not mods:
            self._send("rename", self.meta.id)
        elif k == Qt.Key.Key_Menu or (k == Qt.Key.Key_F10
                                      and mods & Qt.KeyboardModifier.ShiftModifier):
            self._send("menu", self.meta.id, self.mapToGlobal(self.rect().center()))
        elif k in arrows and not mods & (Qt.KeyboardModifier.ControlModifier
                                         | Qt.KeyboardModifier.AltModifier):
            self._send("step", self, *arrows[k])
        else:
            super().keyPressEvent(e)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.FontChange:
            self._font_key = self.font().key()
        super().changeEvent(e)

    def _fit_name(self, room: QRectF) -> tuple[QFont, Qt.AlignmentFlag, str]:
        """The name's font, flags and text: one line from the top, cut short with "…"
        when it doesn't fit (hovering the pad shows all of it). Wrapping it, or a size
        smaller, changed with the pad's width: a resize made names jump between one
        line and two."""
        key = (self.meta.name, room.width(), self._font_key)
        if self._name_fit is None or self._name_fit[0] != key:
            name = self.meta.name
            f, fm = _pad_fonts(self.font())[:2]
            text = fm.elidedText(name, Qt.TextElideMode.ElideRight, room.toRect().width())
            self._name_fit = (key, (f, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                                    | Qt.AlignmentFlag.AlignTop,
                                    text))
            self.name_cut = text != name
        return self._name_fit[1]

    def _accent_colour(self) -> QColor:
        if self._accent[0] != self.meta.color:
            self._accent = (self.meta.color, QColor(self.meta.color))
        return self._accent[1]

    def _footer(self) -> tuple[QFont, str, tuple[str, int] | None]:
        """(font, the length and its flags, the hotkey badge's (text, width) or None):
        only worked out again when something it shows changes."""
        m = self.meta
        key = (bool(m.fx), m.loop, m.mode, m.hold, m.duration, m.hotkey, self.paused,
               self._font_key)
        if self._foot[0] != key:
            f, fm = _pad_fonts(self.font())[2:]
            flags = ("FX " if m.fx else "") + ("⟳ " if m.loop else "") + \
                {"overlap": "⧉ ", "toggle": "⏯ "}.get(m.mode, "") + \
                (_("hold") + " " if m.hold else "")
            text = _("paused") if self.paused else flags + fmt_len(m.duration)
            hk = _badge_text(m.hotkey)
            badge = (hk, fm.horizontalAdvance(hk) + 12) if hk else None
            self._foot = (key, (f, text, badge))
        out = self._foot[1]
        assert out is not None   # made above
        return out

    def _progress_x(self, progress: float) -> float:
        """Where the progress line has got to, in the pad."""
        return padlook.EDGE + (self.width() - 2 * padlook.EDGE) * progress

    def set_playing(self, progress: float | None, paused: bool = False):
        """Where the sound has got to (None: not playing). Only what changed is drawn
        again: the strip the progress moved over, and only once it has moved a pixel, so
        a playing pad costs next to nothing between those."""
        was = self.progress
        if (progress is None) != (was is None) or paused != self.paused:
            self.progress, self.paused = progress, paused
            self._cards = None
            self.update()
            return
        if progress == was or progress is None or was is None:
            return
        self.progress = progress
        a, b = int(self._progress_x(was)), int(self._progress_x(progress))
        if a != b:   # (a pressed or slim pad's edge is a pixel or two off: the margin)
            if self._cards is None and not self.visibleRegion().isEmpty():
                self._save_cards()
            self.update(min(a, b) - 3, 0, abs(a - b) + 7, self.height())

    def _save_cards(self):
        """The whole pad as it looks at the start and at the end of the sound. Painting
        all of it for each strip was most of what a short sound cost: the line moves on
        every tick. A strip is now a piece of each (_paint_strip). Any full repaint drops
        them (something changed), and the next strip saves them again."""
        dpr = self.devicePixelRatioF()
        progress, cards = self.progress, []
        self._saving_cards = True
        try:
            for at in (0.0, 1.0):
                pm = QPixmap(self.size() * dpr)
                pm.setDevicePixelRatio(dpr)
                pm.fill(Qt.GlobalColor.transparent)
                self.progress = at
                self.render(pm, renderFlags=QWidget.RenderFlag(0))
                cards.append(pm)
        finally:
            self.progress = progress
            self._saving_cards = False
        self._cards = (cards[0], cards[1], dpr)

    def _paint_strip(self, cards: tuple[QPixmap, QPixmap, float]):
        """The saved end picture up to where the sound has got, the start picture after
        it, split on a whole screen pixel. (Qt clips this to the strip.)"""
        start, end, dpr = cards
        w, h = start.width(), start.height()
        x = round(self._progress_x(self.progress or 0.0) * dpr)
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.drawPixmap(QRectF(0, 0, x / dpr, h / dpr), end, QRectF(0, 0, x, h))
            p.drawPixmap(QRectF(x / dpr, 0, (w - x) / dpr, h / dpr), start,
                         QRectF(x, 0, w - x, h))
        finally:
            p.end()

    def _on_hover_k(self, v):
        self._hover_k = float(v)
        self.update()

    def _fade_hover(self, on: bool):
        self.hover = on
        fades = HoverFades.get()
        if lite.on():   # (Lite mode: lit or not, no fade)
            fades.stop(self)
            self._on_hover_k(1.0 if on else 0.0)
            return
        fades.fade(self, 1.0 if on else 0.0)

    def enterEvent(self, e):
        self._fade_hover(True)
        if self.fresh:   # looked at: not new any more
            self.set_fresh(False)
            self._send("seen", self.meta.id)

    def leaveEvent(self, e):
        self._down = False
        self._fade_hover(False)

    def _second_click(self, e) -> bool:
        """A second plain left click soon after the first, anywhere on the pad. Qt only
        counts a double-click when both land a few pixels apart, so top-left then
        bottom-right was two single clicks (and a drag if the mouse was still moving)."""
        return (not Pad.single_click and e.button() == Qt.MouseButton.LeftButton
                and not e.modifiers() & (Qt.KeyboardModifier.ShiftModifier
                                         | Qt.KeyboardModifier.ControlModifier)
                and time.monotonic() * 1000 - self._last_click
                <= QApplication.doubleClickInterval())

    def mousePressEvent(self, e):
        if self._second_click(e):
            self._last_click = -1e9   # a third click starts over
            self._press = None        # no drag, no select on release
            self._down = True
            self.update()
            self._send("activated", self.meta.id)
        elif e.button() == Qt.MouseButton.LeftButton:
            self._press = e.position().toPoint()
            self._down = True
            self.update()
        elif e.button() == Qt.MouseButton.RightButton:
            self._send("menu", self.meta.id, e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        moved = self._press is not None and \
            (e.position().toPoint() - self._press).manhattanLength() > 12
        if moved:
            self._press = None
            self._down = False
            self.update()
            if not Pad.drag_to_reorder:   # sorted: no drag, and letting go doesn't play it
                return
            drag = QDrag(self)
            md = QMimeData()
            md.setData(PAD_MIME, self.meta.id.encode())
            drag.setMimeData(md)
            # half the pad's size on screen: grab() is in real pixels, so scaling it to
            # half the logical size made a 40 % preview on a 125 % screen
            shot = self.grab()
            dpr = shot.devicePixelRatio()
            half = shot.scaled(round(self.width() / 2 * dpr), round(self.height() / 2 * dpr),
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            half.setDevicePixelRatio(dpr)
            drag.setPixmap(half)
            dragging.run(drag, self)

    def mouseReleaseEvent(self, e):
        if self._down:
            self._down = False
            self.update()
        if e.button() == Qt.MouseButton.LeftButton and self._press is not None:
            self._press = None
            mods = e.modifiers()
            if self._stop_hit(e.position()) is not None:
                self._send("stop_render", self.meta.id)
                return
            if self.look in ("rendering", "saving") and not mods & (
                    Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
                self._send("activated", self.meta.id)   # it says why it can't play yet
                return
            if not mods & (Qt.KeyboardModifier.ShiftModifier
                           | Qt.KeyboardModifier.ControlModifier):
                self._last_click = time.monotonic() * 1000
            if mods & Qt.KeyboardModifier.ShiftModifier:
                self._send("pick", self.meta.id, True)
            elif mods & Qt.KeyboardModifier.ControlModifier:
                self._send("pick", self.meta.id, False)
            elif Pad.single_click:
                self._send("activated", self.meta.id)
            else:
                self._send("chosen", self.meta.id)

    def wheelEvent(self, e):
        """Ctrl+wheel: the sound's volume. A plain wheel still scrolls the pads."""
        if not e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            e.ignore()
            return
        self._wheel += e.angleDelta().y()
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            self._send("nudge", self.meta.id, steps)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        # Qt sends this in place of the second press: the same as a press (it plays when
        # it's a second click: _second_click; a quick second click is just another click
        # when one click plays)
        self.mousePressEvent(e)

    def paintEvent(self, e):
        if not self._saving_cards:
            if self._cards is not None and e.rect() != self.rect():
                if self._cards[2] == self.devicePixelRatioF():
                    self._paint_strip(self._cards)
                    return
            self._cards = None
        self.describe()
        if self.height() <= ROW_MAX_H:
            self._paint_slim()
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            self._paint_card(p)
        finally:
            p.end()

    def _names_own_way(self, p: QPainter):
        """In Arabic a pad keeps its arrangement (name on the left, length on the right), but
        its words are read the way their own letters are: "Boo!", not "!Boo"."""
        if self.isRightToLeft():
            p.setLayoutDirection(Qt.LayoutDirection.LayoutDirectionAuto)

    def _paint_card(self, p: QPainter):
        snap_to_pixels(p)
        self._names_own_way(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(padlook.EDGE, padlook.EDGE, -padlook.EDGE,
                                         -padlook.EDGE)
        accent = self._accent_colour()
        C = pad_colours()
        lo, hi, k = C["card"], C["card_hi"], self._hover_k
        playing = self.progress is not None
        if self._down:
            r.adjust(1.5, 1.5, -1.5, -1.5)
        elif k > 0.0:   # the mouse over it: it lifts off a soft shadow
            p.setPen(Qt.PenStyle.NoPen)
            for grow, alpha in ((0.0, 60), (1.0, 30), (2.0, 14)):   # a blur, cheaply
                p.setBrush(QColor(0, 0, 0, int(alpha * k)))
                p.drawRoundedRect(r.adjusted(-grow, HOVER_LIFT - grow + 0.5,
                                             grow, HOVER_LIFT + grow),
                                  PAD_RADIUS + grow, PAD_RADIUS + grow)
            r.translate(0, -HOVER_LIFT * k)
        base = lo if k <= 0.0 else hi if k >= 1.0 else _hover_mix(lo, hi, k)
        if self._down:
            base = base.darker(108)
        path = QPainterPath()
        path.addRoundedRect(r, PAD_RADIUS, PAD_RADIUS)
        p.fillPath(path, base)
        pic = self._picture(r)
        if pic is not None:   # already the pad's size, shade and corners: a plain copy
            p.drawPixmap(r.topLeft(), pic)
        else:   # its colour as a soft wash from the top, not a stripe
            tint = QLinearGradient(0, r.top(), 0, r.bottom())
            top, clear = QColor(accent), QColor(accent)
            top.setAlphaF(padlook.WASH)
            clear.setAlpha(0)
            tint.setColorAt(0.0, top)
            tint.setColorAt(0.75, clear)
            p.fillPath(path, tint)
        if playing:
            p.save()
            p.setClipPath(path)
            done = QColor(accent)   # how far it's got: the card fills from the left
            done.setAlpha(34)
            x = r.width() * (self.progress or 0.0)   # (playing: set)
            p.fillRect(QRectF(r.left(), r.top(), x, r.height()), done)
            if self.wash > 0 and not lite.on():
                wash = QColor(accent)
                wash.setAlpha(int(90 * self.wash))
                p.fillPath(path, wash)
            p.fillRect(QRectF(r.left(), r.bottom() - 3, x, 3), accent)   # a line at its foot
            p.restore()
        self._paint_edge(p, path, accent, playing)
        if self.picked:   # a tick in the corner, so it reads as picked while playing too
            self._paint_tick(p, r)
        if self.hasFocus() and self._kbd_focus:
            p.setPen(QPen(C["text_hi"], 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(3, 3, -3, -3), 10, 10)
        self._paint_words(p, r, pic is not None)

    @staticmethod
    def _baseline(fm: QFontMetrics, mid: float) -> float:
        """The baseline that centres a line's capitals on `mid`."""
        return round(mid + fm.capHeight() / 2)

    @staticmethod
    def _draw_line(p: QPainter, room: QRectF, base: float, text: str):
        """One line of text on the baseline `base`, kept inside `room`. Never in a box as
        tall as the font: letters it hasn't got (Japanese, Thai, an emoji) come from a
        taller one, which Qt moved down in the box and cut off at its edge."""
        p.save()
        p.setClipRect(room.adjusted(-2, 0, 2, 0), Qt.ClipOperation.IntersectClip)
        for gap in "\n\u2028\t":   # (a box draws them as a space; a bare line doesn't)
            text = text.replace(gap, " ")
        p.drawText(QPointF(room.left(), base), text)
        p.restore()

    def _paint_edge(self, p: QPainter, path: QPainterPath, accent: QColor, playing: bool):
        C = pad_colours()
        if playing:
            glow = QColor(accent)
            glow.setAlpha(60 if self.paused else 105)
            p.strokePath(path, QPen(glow, 6))
            ink = QColor(accent)
            if self.paused:   # paused: the same line, faded
                ink.setAlpha(110)
            p.strokePath(path, QPen(ink, 2.2))
        elif self.picked:
            p.strokePath(path, QPen(C["accent"], 2.4))
        elif self.fresh:   # new: a soft glow of the highlight colour inside its edge
            p.save()
            p.setClipPath(path)
            for width, alpha in ((12, 40), (7, 70)):
                halo = QColor(C["accent"])
                halo.setAlpha(alpha)
                p.strokePath(path, QPen(halo, width))
            p.restore()
            p.strokePath(path, QPen(C["accent"], 2.2))
        elif self.selected:   # the sound in the player
            p.strokePath(path, QPen(C["border_hi"], 1.6))
        # (at rest: no outline, the card's own shade is enough)

    @staticmethod
    def _paint_tick(p: QPainter, r: QRectF):
        C = pad_colours()
        c = QRectF(r.right() - 24, r.top() + 6, 18, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(C["accent"])
        p.drawEllipse(c)
        tick = QPen(C["on_accent"], 2.2)   # white vanished on yellow accents
        tick.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(tick)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline([QPointF(c.left() + 5, c.center().y()),
                        QPointF(c.left() + 8, c.bottom() - 5),
                        QPointF(c.right() - 4, c.top() + 5)])

    def _paint_words(self, p: QPainter, r: QRectF, on_pic: bool):
        look, C = padlook.look(self.meta.color), pad_colours()
        left, right = r.left() + SIDE, r.right() - SIDE
        ready = self.look == "ready"
        f, _flags, name = self._fit_name(   # (picked: short of the tick)
            QRectF(left, 0, right - left - (18 if self.picked else 0), 1))
        _name, name_fm, _foot, fm = _pad_fonts(self.font())
        mid = r.bottom() - FOOT_UP
        base_y = self._baseline(fm, mid)
        foot = QRectF(left, base_y - fm.ascent(), right - left, fm.height())
        room = QRectF(left, r.top(), right - left, foot.top() - r.top())   # over the last line
        at = round(r.top() + NAME_TOP + name_fm.ascent())
        p.setFont(f)
        if on_pic:   # a soft shadow keeps it readable on any picture
            p.setPen(_SHADOW)
            self._draw_line(p, room.translated(1, 1), at + 1, name)
            p.setPen(_WHITE if ready else _WHITE_DIM)
        else:
            p.setPen(look.name if ready else look.sub)
        self._draw_line(p, room, at, name)
        # the last line: the hotkey and the length, or what the pad is waiting for
        sub = _WHITE_MUTED if on_pic else look.sub
        f, words, badge = self._footer()
        p.setFont(f)
        self._link_rect = None
        self._stop_rect = None
        if self.look == "rendering" and self.render_frac is not None:
            self._paint_render(p, foot, QRectF(left, r.bottom() - 4.5, right - left, 3),
                               sub, _("applying… {pct}%", pct=int(self.render_frac * 100)))
            return
        foot_room = foot.adjusted(0, -4, 0, 4)   # (a taller font's letters)
        if not ready:
            error = self.look == "error"
            p.setPen(sub if not error else _ERROR_ON_PIC if on_pic else look.error)
            words = (_("can't load file") if error
                     else _("applying effects…") if self.look == "rendering"
                     else _("saving…") if self.look == "saving" else _("loading…"))
            self._draw_line(p, foot_room, base_y, fm.elidedText(
                words, Qt.TextElideMode.ElideRight, int(foot.width())))
            return
        p.setPen(sub)
        x = right - fm.horizontalAdvance(words)
        foot_room.setLeft(x)
        self._draw_line(p, foot_room, base_y, words)
        if self.paused:
            _paint_pause(p, x - 4, mid, fm.capHeight(), sub)
            x -= PAUSE_W + 4
        start = left   # where the room before the length starts
        if self.number:   # its number, outlined: a hotkey's badge is filled
            num = f"#{self.number}"
            w = fm.horizontalAdvance(num) + 10
            if left + w + 4 <= x:
                box = QRectF(left, mid - 8, w, 16)
                self._paint_number(p, box, num, _WHITE if on_pic else look.name)
                start = box.right() + 5
        # a cut-off key ("Ctrl+Al…") says nothing: no badge on a pad too narrow for it
        if badge is not None and start + badge[1] + 4 <= x:
            hk, w = badge
            box = QRectF(start, mid - 8, w, 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(C["badge"])
            p.drawRoundedRect(box, 5, 5)
            p.setPen(C["badge_text"])
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, hk)
            start = box.right() + 6
        # a small chain link just before the length, while the mouse is on the pad
        # only: on every pad it was noise ("is it a web link?")
        if self.hover and self.linked_file() and x - 5 - LINK_PX >= start:
            box = QRectF(x - 5 - LINK_PX, mid - LINK_PX / 2, LINK_PX, LINK_PX)
            p.drawPixmap(box.topLeft(), _link_pixmap(sub, self.devicePixelRatioF()))
            self._link_rect = box

    @staticmethod
    def _paint_number(p: QPainter, box: QRectF, num: str, ink: QColor):
        """The sound's number ("#56") in an outline of its own colour."""
        edge = QColor(ink)
        edge.setAlpha(120)
        p.setPen(QPen(edge, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)
        p.setPen(ink)
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, num)

    def _picture(self, r: QRectF):
        """The pad's picture fitted to `r` in real pixels with its shade drawn on, or
        None. thumbs.fitted caches it by picture, size, screen and shade, so nothing is
        scaled on an ordinary paint. None (the plain card) while the file is still being
        read, or when it's gone."""
        if not self.meta.image:
            return None
        dpr = self.devicePixelRatioF()
        return thumbs.fitted(self.meta.image, math.ceil(r.width() * dpr),
                             math.ceil(r.height() * dpr), dpr,
                             PIC_SHADE_HOVER if self.hover else PIC_SHADE, PAD_RADIUS,
                             waiter=self)   # read off the UI thread: repainted when in

    def _paint_slim(self):
        """A one-line row: accent dot, name, duration; progress along the bottom."""
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            self._paint_slim_body(p)
        finally:
            p.end()

    def _paint_slim_body(self, p: QPainter):
        self._names_own_way(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        C = pad_colours()
        look, accent = padlook.look(self.meta.color), self._accent_colour()
        base = _hover_mix(C["card"], C["card_hi"], self._hover_k)
        if self._down:
            base = base.darker(108)
        path = QPainterPath()
        path.addRoundedRect(r, 7, 7)
        p.fillPath(path, base)
        playing = self.progress is not None
        if playing:
            p.save()
            p.setClipPath(path)
            p.fillPath(path, look.fill_on)
            p.fillRect(QRectF(r.left(), r.bottom() - 2, r.width() * (self.progress or 0.0), 2),
                       look.active)
            p.restore()
            ink = QColor(look.active)
            if self.paused:   # paused: the same line, faded
                ink.setAlpha(110)
            pen = QPen(ink, 1.8)
        elif self.picked or self.fresh:   # (new: its glow, as a line)
            pen = QPen(C["accent"], 2)
        elif self.selected:
            pen = QPen(C["border_hi"], 1.4)
        else:
            pen = Qt.PenStyle.NoPen
        p.setPen(pen)
        p.drawPath(path)
        if self.hasFocus() and self._kbd_focus:
            p.setPen(QPen(C["text_hi"], 1.2))
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 5, 5)
        p.setPen(Qt.PenStyle.NoPen)
        dot = QRectF(r.left() + 9, r.center().y() - 4, 8, 8)
        p.setBrush(C["accent"] if self.picked else accent)
        p.drawEllipse(dot)
        f = QFont(self.font())
        h = self.height()   # bigger rows (the list's row size), bigger text
        f.setPointSizeF(8.5 if h <= SLIM_PAD_H else 10)
        p.setFont(f)
        fm = p.fontMetrics()
        self._stop_rect = None
        rendering = self.look == "rendering" and self.render_frac is not None
        if rendering:
            right = _("applying… {pct}%", pct=int((self.render_frac or 0.0) * 100))
            rc = C["muted"]
        elif self.look in ("loading", "rendering", "saving"):
            right = (_("applying…") if self.look == "rendering"
                     else _("saving…") if self.look == "saving" else _("loading…"))
            rc = C["muted"]
        elif self.look == "error":
            right, rc = _("can't load"), look.error
        else:
            m = self.meta
            flags = ("⟳ " if m.loop else "") + \
                {"overlap": "⧉ ", "toggle": "⏯ "}.get(m.mode, "")
            right = "" if self.paused else flags + fmt_len(m.duration)
            rc = C["muted"]
        rw = (PAUSE_W if right == "" else fm.horizontalAdvance(right)) + 4
        self._link_rect = None
        if self.look == "ready" and self.hover and self.linked_file() and r.width() >= 160:
            box = QRectF(r.right() - 9 - rw - 2 - LINK_PX, r.center().y() - LINK_PX / 2,
                         LINK_PX, LINK_PX)
            p.drawPixmap(box.topLeft(), _link_pixmap(C["muted"], self.devicePixelRatioF()))
            self._link_rect = box
            rw += LINK_PX + 6
        if rendering:   # the ✕ at the end, the bar along the bottom
            text_end = r.right() - 9
            if self.can_stop:
                text_end -= STOP_PX + 8
                rw += STOP_PX + 8
            self._paint_render(p, QRectF(r.left(), r.top(), r.right() - 9 - r.left(),
                                         r.height()),
                               QRectF(r.left() + 9, r.bottom() - 3, r.width() - 18, 2),
                               rc, None)
            p.setPen(rc)
            p.drawText(QRectF(r.left(), r.top(), text_end - r.left(), r.height()),
                       _RIGHT, right)
        else:
            p.setPen(rc)
            p.drawText(r.adjusted(0, 0, -9, 0), _RIGHT, right)
            if right == "":
                _paint_pause(p, r.right() - 9, r.center().y(), fm.capHeight(), rc)
        hk = _badge_text(self.meta.hotkey)
        if hk and r.width() >= 200:   # the key as a badge left of the length, room allowing
            bw = fm.horizontalAdvance(hk) + 10
            if bw <= r.width() * 0.4:
                box = QRectF(r.right() - 9 - rw - 4 - bw, r.center().y() - 9, bw, 18)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(C["badge"])
                p.drawRoundedRect(box, 5, 5)
                p.setPen(C["badge_text"])
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, hk)
                rw += bw + 8
        words = 24.0   # where the name starts
        if self.number:   # before it, in a column of its own: the names stay in line
            num = f"#{self.number}"
            w = max(fm.horizontalAdvance(num), fm.horizontalAdvance("#000"))
            p.setPen(C["muted"])
            p.drawText(QRectF(r.left() + words, r.top(), w, r.height()),
                       _LEFT, num)
            words += w + 6
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        text_r = r.adjusted(words, 0, -14 - rw, 0)
        p.setPen(C["text_hi"] if self.look == "ready" else C["muted"])
        p.drawText(text_r, _LEFT,
                   p.fontMetrics().elidedText(self.meta.name, Qt.TextElideMode.ElideRight,
                                              int(text_r.width())))

    def _stop_hit(self, pos: QPointF) -> QRectF | None:
        """The ✕'s target (grown to a finger's size) when `pos` is on it."""
        box = self._stop_rect
        if box is None or self.look != "rendering" or not self.can_stop:
            return None
        grow = max(0.0, (STOP_HIT_PX - box.width()) / 2)
        hit = box.adjusted(-grow, -grow, grow, grow)
        return hit if hit.contains(pos) else None

    def _paint_render(self, p: QPainter, row: QRectF, bar: QRectF, ink: QColor,
                      text: str | None):
        """An effects render in progress: `text` on the left of `row` (None: the caller
        writes it), its ✕ at the right end (when it can be stopped) and the bar."""
        x_w = STOP_PX if self.can_stop else 0
        hi = QColor(theme.T.get("text_hi", "#ffffff"))
        if text is not None:
            p.setPen(ink)
            tr = row.adjusted(0, 0, -(x_w + 6) if x_w else 0, 0)
            fm = p.fontMetrics()   # (`row` is as tall as the font: a taller one's letters fit)
            self._draw_line(p, tr.adjusted(0, -4, 0, 4), tr.top() + fm.ascent(),
                            fm.elidedText(text, Qt.TextElideMode.ElideRight, int(tr.width())))
        if x_w:
            c = QPointF(row.right() - x_w / 2, row.center().y())
            box = QRectF(c.x() - x_w / 2, c.y() - x_w / 2, x_w, x_w)
            self._stop_rect = box
            if self.hover:   # a soft disc behind it while the mouse is on the pad
                disc = QColor(hi)
                disc.setAlpha(40)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(disc)
                p.drawEllipse(box.adjusted(-3, -3, 3, 3))
            pen = QPen(hi if self.hover else ink, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            k = x_w * 0.3
            p.drawLine(QPointF(c.x() - k, c.y() - k), QPointF(c.x() + k, c.y() + k))
            p.drawLine(QPointF(c.x() - k, c.y() + k), QPointF(c.x() + k, c.y() - k))
        rad = bar.height() / 2
        groove = QColor(theme.T.get("groove", "#343849"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(groove)
        p.drawRoundedRect(bar, rad, rad)
        frac = min(1.0, max(0.0, self.render_frac or 0.0))
        if frac > 0:
            p.setBrush(QColor(theme.T.get("accent", "#7c5cff")))
            p.drawRoundedRect(QRectF(bar.left(), bar.top(),
                                     max(bar.height(), bar.width() * frac), bar.height()),
                              rad, rad)


class _Fade(QVariantAnimation):
    """One of HoverFades' animations, and the pad it's lent to."""
    pad: Pad | None = None


class HoverFades(QObject):
    """The hover fades of every pad, shared. A board keeps one Pad per sound all session,
    and only the one under the mouse (plus the one it just left, still fading out) has
    anything to animate, so a pad doesn't own an animation: it borrows one from here
    while it fades. Made on the first hover; a fade that has finished hands its
    animation back for the next one (a quick sweep across the board runs a handful)."""
    _the: HoverFades | None = None
    SPARE = 4   # idle animations kept for the next fades

    @classmethod
    def get(cls) -> HoverFades:
        f = cls._the
        if f is None or not qt_valid(f):
            f = cls._the = HoverFades(QApplication.instance())
        return f

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy: dict[Pad, _Fade] = {}   # pad -> its running fade
        self._free: list[_Fade] = []

    def running(self, pad: Pad) -> bool:
        a = self._busy.get(pad)
        return a is not None and a.state() == QAbstractAnimation.State.Running

    def fade(self, pad: Pad, to: float):
        """Fade `pad`'s hover glow from where it is now to `to`, as one pad's own
        animation did (HOVER_MS, OutCubic, a fade going the other way picks up from
        wherever it had got to)."""
        if pad._hover_k == to:   # already there (a Leave on a pad that never lit up)
            self.stop(pad)
            return
        a = self._busy.get(pad)
        if a is None:
            a = self._free.pop() if self._free else self._make()
            self._busy[pad] = a
        a.stop()
        a.pad = pad
        a.setStartValue(pad._hover_k)
        a.setEndValue(to)
        a.start()

    def stop(self, pad: Pad):
        a = self._busy.pop(pad, None)
        if a is not None:
            a.stop()
            a.pad = None
            if len(self._free) < self.SPARE:
                self._free.append(a)
            else:   # (a burst of fades is over: don't keep them all)
                a.deleteLater()

    def _make(self) -> _Fade:
        a = _Fade(self)
        a.setDuration(HOVER_MS)
        a.setEasingCurve(QEasingCurve.Type.OutCubic)   # quick up, soft landing
        a.valueChanged.connect(lambda v, a=a: self._tick(a, v))
        a.finished.connect(lambda a=a: self._done(a))
        return a

    def _tick(self, a: _Fade, v):
        pad = a.pad
        if pad is None:
            return
        if not qt_valid(pad):   # (the pad was deleted mid-fade: its sound went)
            self.stop(pad)
            return
        pad._on_hover_k(v)

    def _done(self, a: _Fade):
        if a.pad is not None:
            self.stop(a.pad)


class PadSignals(QObject):
    """A pad's signals, once for a whole board: every pad with this as its `relay`
    sends on it too (Pad._send), so the window connects 11 signals once, not per pad."""
    activated = Signal(str)
    rename = Signal(str)
    edit = Signal(str)
    chosen = Signal(str)
    pick = Signal(str, bool)
    space = Signal(str)
    menu = Signal(str, QPoint)
    step = Signal(object, int, int)
    nudge = Signal(str, int)
    stop_render = Signal(str)
    seen = Signal(str)
