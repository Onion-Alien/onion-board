"""The player's seek row: the crisp slider, the click-to-seek slider, the sound name
beside it, and the time text."""
from __future__ import annotations

import math

from PySide6.QtCore import (QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer)
from PySide6.QtGui import (QColor, QFontMetricsF, QPainter, QPen)
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QSlider, QStyle, QStyleOptionSlider, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit.appearance import theme
from soundboard.i18n import _


class CrispSlider(QSlider):
    """Themed horizontal slider with a circle aligned to physical pixels."""
    tone = "muted"   # its fill's theme colour (the foot's and the card size: "accent_text")

    def paintEvent(self, e):
        if self.orientation() != Qt.Orientation.Horizontal:
            return super().paintEvent(e)
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        style = self.style()
        handle = style.subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                      QStyle.SubControl.SC_SliderHandle, self)
        self._knob_drawn = handle   # (SeekSlider: a move inside the same pixel isn't drawn)
        groove = QRectF(style.subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                            QStyle.SubControl.SC_SliderGroove, self))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["groove"]))
        radius = groove.height() / 2
        p.drawRoundedRect(groove, radius, radius)
        if self.isEnabled() and self.sliderPosition() > self.minimum():
            fill = QRectF(groove)
            if opt.upsideDown:
                fill.setLeft(handle.center().x())
            else:
                fill.setRight(handle.center().x())
            p.setBrush(QColor(theme.T[self.tone]))
            p.drawRoundedRect(fill, radius, radius)
        # A stylesheet's rounded box with a transparent border leaves a soft rim.
        # Paint one circle instead, with its bounds on physical pixel boundaries.
        transform = p.deviceTransform()
        scale = transform.m11()
        bounds = transform.mapRect(QRectF(handle))
        diameter = math.floor(min(bounds.width(), bounds.height()) + 0.5)
        x = math.floor(bounds.center().x() - diameter / 2 + 0.5)
        y = math.floor(bounds.center().y() - diameter / 2 + 0.5)
        circle = QRectF((x - transform.dx()) / scale, (y - transform.dy()) / scale,
                        diameter / scale, diameter / scale)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["text_hi" if self.isEnabled() else
                                 ("off" if self.objectName() == "seek" else "inset")]))
        p.drawEllipse(circle)
        hovered = opt.activeSubControls == QStyle.SubControl.SC_SliderHandle
        if self.isEnabled() and (self.hasFocus() or hovered or self.isSliderDown()):
            ring = self.hasFocus() or self.isSliderDown()   # Tab, or held by the mouse
            width = 2 if ring else 1
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.T["accent" if ring else "border_hi"]), width))
            p.drawEllipse(circle.adjusted(width / 2, width / 2, -width / 2, -width / 2))


class SeekSlider(CrispSlider):
    """Slider that jumps straight to where you click (then drags from there)."""
    tone = "accent_text"   # (the accent, as it reads on a panel in every theme)

    def __init__(self, *args):
        super().__init__(*args)
        self.setAccessibleName(_("Playback position"))   # a screen reader said nothing on it
        # at 0:00 Qt still paints a sliver of fill beside the handle (it looked a few
        # seconds in): the theme hides the fill while "atstart" is set
        self.setProperty("atstart", True)

    def sliderChange(self, change):
        at = self.value() <= self.minimum()
        if (change == QSlider.SliderChange.SliderValueChange
                and self.property("atstart") == at and self._knob_stays()):
            # Playback moves it 24 times a second in steps of a thousandth: most of
            # those leave the knob and the fill on the same pixel. Repainting it then
            # repainted the player card under it too, for nothing new on screen
            return
        super().sliderChange(change)
        if change not in (QSlider.SliderChange.SliderValueChange,
                          QSlider.SliderChange.SliderRangeChange):
            return
        # Playback blocks signals to avoid seeking on each tick. This virtual
        # callback still runs, so the fill follows both playback and user input.
        if self.property("atstart") != at:   # restyle only when it flips, not every tick
            self.setProperty("atstart", at)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def _knob_stays(self) -> bool:
        """The knob would be drawn where it was last drawn (and so would the fill,
        which ends at its centre)."""
        drawn = getattr(self, "_knob_drawn", None)
        if drawn is None or self.orientation() != Qt.Orientation.Horizontal:
            return False
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        return self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                           QStyle.SubControl.SC_SliderHandle, self) == drawn

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.setValue(QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(e.position().x()), self.width()))
        super().mousePressEvent(e)


# the longest a slider that sets a value gets: across a full-screen window it was a line
# with a dot lost on it, its number far from the hand
SLIDER_MAX_W = 360
# one in an editor, dragged more finely, its name and value over or beside it
EDIT_SLIDER_MAX_W = 520
# Edit sound's player: its name and seek slider together. The board's own player bar has no
# longest length: its seek slider and meter fill the window
PLAYER_MAX_W = 900


def capped(w: QWidget, most: int) -> QHBoxLayout:
    """`w` filling its row up to `most` px, then staying at the row's start (a widget with
    a maximum width alone in a column is centred by Qt)."""
    w.setMaximumWidth(most)
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(0)
    row.addWidget(w, 1)
    row.addStretch(0)
    return row


class EdgeMatch(QObject):
    """Trim the seek slider to the output meter's end when they are close.

    Only the manually placed slider gives up space. Changing a spacer in the
    meter's layout feeds back into that row's minimum width; at its limit the
    added space cannot shrink the meter, so matching again adds more space until
    MAX removes it and the cycle starts over.
    """

    MAX = 24

    def __init__(self, a: QWidget, pad_a, b: QWidget):
        super().__init__(a)
        self._bars = (a, b)
        self._set_pad = pad_a
        self._pad = 0
        self._queued = False
        for w in (a, b):
            w.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show,
                            QEvent.Type.Hide) and not self._queued:
            self._queued = True   # after the layouts have placed both
            QTimer.singleShot(0, self, self.match)
        return False

    def match(self):
        self._queued = False
        bars = self._bars
        if not all(qt_valid(w) for w in bars):
            return
        pad = 0
        win = bars[0].window()
        if (all(w.isVisible() and w.isLeftToRight() and w.window() is win for w in bars)):
            ends = [w.mapTo(win, QPoint(w.width(), 0)).x() for w in bars]
            give = ends[0] + self._pad - ends[1]
            if 0 <= give <= self.MAX:
                pad = give
        if pad != self._pad:
            self._pad = pad
            self._set_pad(pad)


class NameAndSeek(QWidget):
    """The player's sound name with its seek slider right after it: the name is only
    as wide as its text (up to ``max_name``) and the slider takes the rest. Placed by
    hand, so a new name never changes this widget's size hint: the name changes with
    every pad press, and a hint change would lay out the whole page again."""

    GAP = 10
    SEEK_MIN = 120   # the slider, at the least
    # the name, at the least: past that it's cut (the tooltip has it all). Room for a
    # short name ("Pick a sound", "Airhorn test") whole, so the window gives up other
    # things first
    NAME_MIN = 110

    def __init__(self, name: QLabel, seek: QWidget, max_name: int, parent=None):
        super().__init__(parent)
        self.name, self.seek, self.max_name = name, seek, max_name
        self.full = name.text()   # the whole name: the label shows it cut to fit, with "…"
        self.pad_right = 0   # room left after the slider (EdgeMatch)
        name.setParent(self)
        seek.setParent(self)
        name.installEventFilter(self)

    def sizeHint(self):
        return QSize(self.max_name + 120, max(self.name.height(), self.seek.sizeHint().height()))

    def minimumSizeHint(self):
        # honest, so the window's fitter hides other things (or the name) before the
        # slider gets too short to aim at. The same for every name: asking for a long
        # name's whole width took the Hear it myself box, the time and the volume away
        # for a few letters, and only on the next fit, so they came and went with the sound
        # (asked while the window closes too: nothing here may raise, overridepin.py)
        if not (qt_valid(self.name) and qt_valid(self.seek)):
            return QSize(self.SEEK_MIN, 0)
        name = 0 if self.name.isHidden() else self.GAP + self.NAME_MIN
        return QSize(self.SEEK_MIN + name, self.sizeHint().height())

    def set_text(self, text: str):
        """A new name: cut to the room it gets (relayout)."""
        self.full = text
        self.relayout()

    def relayout(self):
        h = self.height()
        self.name.ensurePolished()   # (its bold comes from a style sheet: measure in bold)
        # measured in fractions, rounded up: unhinted text (Windows at 125 % / 150 %) is
        # a part of a pixel wider than the whole-pixel width, and the cut below took
        # that for "too long": "Recording 1" showed as "Recording…", as if still recording
        fm = QFontMetricsF(self.name.font())
        need = math.ceil(fm.horizontalAdvance(self.full))
        w = 0 if self.name.isHidden() else min(
            self.max_name, need + 4, max(0, self.width() - self.SEEK_MIN - self.GAP))
        # cut where the label ends, with "…": squeezed by a narrow window, the label
        # cut a name cut for the widest room mid-letter
        # (not laid out yet: cut for the widest room, as the next resize lays it out)
        room = max(0, (w if self.isVisible() and not self.name.isHidden()
                       else self.max_name) - 4)
        self.name.setText(self.full if need <= room else
                          fm.elidedText(self.full, Qt.TextElideMode.ElideRight, room))
        self.name.setGeometry(0, 0, w, h)
        sh = self.seek.sizeHint().height()
        x = w + self.GAP if not self.name.isHidden() else 0
        self.seek.setGeometry(x, (h - sh) // 2,
                              max(0, self.width() - self.pad_right - x), sh)

    def set_pad_right(self, px: int):
        self.pad_right = px
        self.relayout()

    def eventFilter(self, obj, event):
        if obj is self.name and event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self.updateGeometry()   # the minimum has room for the name or not
            self.relayout()
        return super().eventFilter(obj, event)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def showEvent(self, e):
        super().showEvent(e)
        self.relayout()   # a name set while hidden was cut for the widest room

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.relayout()


# the widest time the player shows: an hour-plus song's "112:40 / 112:40" (the labels
# keep this width, measured in each theme's font: panellabels.steady_number)
TIME_WIDEST = "888:88 / 888:88"


# under this many seconds a length shows tenths ("4.2s"); from it on m:ss ("0:45"), on the
# pads, in the player and in the "Added" message alike
SHORT_S = 10


def fmt_time(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def fmt_len(s: float) -> str:
    """A sound's length on its pad: tenths of a second under ten seconds ("4.2s"),
    minutes and seconds from ten on ("0:45", "3:05"), the same as the player's time."""
    return f"{max(s, 0):.1f}s" if round(s, 1) < SHORT_S else fmt_time(round(s))


def fmt_pos(pos: float, total: float) -> str:
    if round(total, 1) < SHORT_S:  # short clips: tenths of a second are more useful
        return f"{max(pos, 0):.1f}s / {total:.1f}s"
    return f"{fmt_time(pos)} / {fmt_time(round(total))}"
