"""Toasts: short notices that float over a window's bottom corner for a few seconds.

``show(window, "✓ Added 3 sounds", "ok")`` puts a card in the bottom-right corner of
the window (bottom-left in right-to-left languages), above its player bar, or of the
dialog in front. ``busy.toast`` is the same call; most code uses that.

- **Kinds**: "" (a plain notice), "ok", "warn", "error" and "busy" (working on it). Each
  has its own icon and a coloured stripe; the text itself stays the normal colour.
  A leading "✓ " in the text is dropped: the tick icon says it now.
- **Stacking**: up to ``MAX_SHOWN`` at once, the newest nearest the corner. The same
  text again shows "×2" on the card that's there instead of a second card.
- **Working → done**: a "busy" card (or text ending in "…") is replaced by the next
  notice in the same window, so "Adding 3 sounds…" becomes "Added 3 sounds" in place.
  ``key`` does the same for a named card: a later toast with that key updates it.
- **Buttons**: ``action=(label, callback)`` adds one (Undo, See why); ✕ closes.
- **Picture**: ``picture=`` (a QPixmap, e.g. Bun) stands in the icon's place: a bigger
  card for something that runs a while (a big import).
  ``on_close`` runs when the card goes without its button clicked: timed out, closed,
  pushed out by newer cards or replaced (an Undo card's "too late now").
- **Timing**: hovering pauses the countdown. Errors stay until closed, as does a card
  shown with ``ms=0``; a newer card pushes out the oldest of the others first.
- **Too small to read**: the host's ``toast_mode()`` says "icons" (the mini player
  with pads) or "hidden" (its smallest); cards that don't all fit above the floor are
  icons too. Icons sit in the window's top corner: hovering shows the words, clicking
  makes the window big enough to read them (the host's ``toast_expand``) and closes
  nothing. Hidden or not, they time out as cards do; errors wait for the window to grow.

Child widgets of the window, never their own windows, so they never take focus from a
game. Animations are skipped when Windows' "Animation effects" setting is off, and in
lite mode (ui/kit/lite.py).
"""
from __future__ import annotations

import logging
import re
import sys
import time
from collections.abc import Callable

import shiboken6

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject, QPoint,
                            QPointF, QPropertyAnimation, QRect, QRectF, Qt, QTimer)
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QGraphicsDropShadowEffect,
                               QGraphicsOpacityEffect, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from soundboard.ui.kit.appearance import theme
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit import copying, lite
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.layout.steadyscroll import sided

log = logging.getLogger(__name__)

TOAST_MS = 4000
BUSY_MS = 5 * 60 * 1000   # a "busy" card nobody finished goes eventually
MAX_SHOWN = 3
UNDER = 28                # where the text starts: past the icon (18) and a gap (10)
ACTION_INLINE = 110       # a button wider than this goes under the text
WIDTH = 380               # at most; narrower windows get their width less 32
MARGIN = 16               # from the window's side
ANIM_MS = 180
DOT = 28                  # a card shrunk to its icon: the window's too small to read cards
DOT_MARGIN = 8            # the icons' gap from the window's top corner
LINE = 26                 # the row's height: icon, first text line, buttons
ANIMATE: bool | None = None   # None: follow Windows' setting (off when offscreen)

# kind -> (icon name, colour token for the icon and stripe)
KINDS = {
    "": ("info", "accent"),
    "ok": ("check", "ok_text"),
    "warn": ("warn", "warn_text"),
    "error": ("alert", "error_text"),
    "busy": ("", "accent"),   # a spinner instead of an icon
}


def animations_on() -> bool:
    if lite.on():   # Settings > General > Lite mode: never
        return False
    if ANIMATE is not None:
        return ANIMATE
    app = QApplication.instance()
    if not isinstance(app, QApplication) or app.platformName() in ("offscreen", "minimal"):
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            on = ctypes.c_int(1)
            # SPI_GETCLIENTAREAANIMATION: Settings > Accessibility > Animation effects
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0):
                return bool(on.value)
        except (AttributeError, OSError):
            pass
    return True


class _Spinner(QWidget):
    """The "busy" card's icon: an arc going round (still when animations are off).
    `ring` is the circle's width: 13 on a toast, bigger on a tab still loading
    (taboff.TabLoading). `always`: it goes round with Windows' animation effects off
    too (only Lite mode stops it): a still circle on a page that's loading looks like
    the app has hung."""

    def __init__(self, parent=None, ring: int = 13, always: bool = False):
        super().__init__(parent)
        self._ring = ring
        self._always = always
        if ring == 13:
            self.setFixedSize(18, LINE)
        else:
            self.setFixedSize(ring + 6, ring + 6)
        self._angle = 0
        # (PySide takes properties and signals as keywords; the stubs don't know)
        self._timer = QTimer(self, interval=33, timeout=self._step)   # pyright: ignore[reportCallIssue]

    def _step(self):
        # by the clock, not a step a tick: on a busy PC ticks come late, and the arc
        # still goes round at its pace (about once a second)
        self._angle = int(time.monotonic() * 360) % 360
        self.update()

    def showEvent(self, ev):
        if animations_on() or (self._always and not lite.on()):
            self._timer.start()
        super().showEvent(ev)

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def paintEvent(self, ev):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        d = self._ring
        r = QRectF((self.width() - d) / 2 if d != 13 else 2.5, (self.height() - d) / 2, d, d)
        ring = QColor(theme.T.get("border_hi", "#888"))
        if d != 13:   # a page's: the ring faint, so the arc stands out in every theme
            ring.setAlpha(70)
        pen = QPen(ring, 2.2 if d == 13 else d / 10)
        p.setPen(pen)
        p.drawEllipse(r)
        pen.setColor(QColor(theme.T.get("accent", "#7c5cff")))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(r, -self._angle * 16, 100 * 16)
        p.end()


class _Card(QFrame):
    """The visible card: stripe, icon, text (with ×N), an optional button and ✕."""

    def __init__(self, toast: _Toast):
        super().__init__(toast)
        self.setObjectName("toast")
        self._tone = "accent"
        self.progress: tuple[int, int] | None = None
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 80))
        self.setGraphicsEffect(shadow)

        # every part of the row is LINE tall and centred in it, the text's first line
        # too (set_line), so icon, words, ×N, the button, copy and ✕ share one middle
        outer = QVBoxLayout(self)
        outer.setContentsMargins(sided(self, 18, 10, 6, 10))   # 18: room for the stripe
        outer.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        outer.addLayout(row)
        self._row = row
        # a long button goes on a line of its own under the text (set_action_place),
        # so it doesn't squeeze the words into a thin column
        self._under = QHBoxLayout()
        outer.addLayout(self._under)
        self.icon = QLabel()
        self.icon.setFixedSize(18, LINE)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spinner = _Spinner()
        self.spinner.hide()
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignTop)

        self.label = QLabel()
        self.label.setObjectName("toasttext")
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setOpenExternalLinks(False)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        row.addWidget(self.label, 1, Qt.AlignmentFlag.AlignTop)

        self.action = QPushButton()
        self.action.setObjectName("toastaction")
        self.action.setFixedHeight(LINE)
        self.action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action.hide()
        row.addWidget(self.action, 0, Qt.AlignmentFlag.AlignTop)

        self.btn_copy = self._icon_button("copy", 13, _("Copy"))
        self.btn_copy.hide()
        row.addWidget(self.btn_copy, 0, Qt.AlignmentFlag.AlignTop)
        self.btn_close = self._icon_button("close", 16, _("Dismiss"))
        row.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignTop)

    @staticmethod
    def _icon_button(name: str, size: int, words: str) -> QPushButton:
        b = QPushButton()
        b.setObjectName("toastclose")
        b.setFixedSize(LINE, LINE)
        b.setAccessibleName(words)   # no tooltip: copy and ✕ say it
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        icons.set_icon(b, name, "muted", size=size)
        return b

    def set_action_place(self):
        """A short button (Undo, See why) sits on the text's line; a long one goes on a
        line of its own under the text."""
        self.action.ensurePolished()
        wide = self.action.sizeHint().width() > ACTION_INLINE
        self._row.removeWidget(self.action)
        while self._under.count():   # the button and its stretch, if it was under
            take_out(self._under)
        if wide:
            # the button's words start where the text does: past the icon, less the
            # button's own padding
            inset = (self.action.sizeHint().width()
                     - self.action.fontMetrics().horizontalAdvance(self.action.text())) // 2
            self._under.setContentsMargins(sided(self, max(0, UNDER - inset), 0, 0, 0))
            self._under.addWidget(self.action)
            self._under.addStretch(1)
        else:
            self._row.insertWidget(self._row.indexOf(self.btn_copy), self.action, 0,
                                   Qt.AlignmentFlag.AlignTop)

    def set_line(self):
        """Pad the text so its first line sits in the middle of the LINE-tall row."""
        self.label.ensurePolished()
        pad = max(0, (LINE - self.label.fontMetrics().height()) // 2)
        self.label.setContentsMargins(0, pad, 0, pad)

    def set_picture(self, pm: QPixmap | None):
        """A picture (Bun) in the icon's place, or back to the kind's icon."""
        if pm is None:
            self.icon.setFixedSize(18, LINE)
            return
        self.spinner.hide()
        self.icon.show()
        dpr = pm.devicePixelRatio() or 1.0
        self.icon.setFixedSize(round(pm.width() / dpr), round(pm.height() / dpr))
        self.icon.setPixmap(pm)

    def set_kind(self, kind: str):
        name, self._tone = KINDS.get(kind, KINDS[""])
        busy = kind == "busy"
        self.spinner.setVisible(busy)
        self.icon.setVisible(not busy)
        if name:
            icons.set_label_icon(self.icon, name, self._tone, 18)
        self.update()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        tone = QColor(theme.T.get(self._tone, theme.T.get("accent", "#7c5cff")))
        x = 6 if not self.isRightToLeft() else self.width() - 10
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tone)
        p.drawRoundedRect(QRectF(x, 10, 4, self.height() - 20), 2, 2)
        if self.progress is not None:
            done, total = self.progress
            left = 18
            track = QRectF(left, self.height() - 6, self.width() - left - 14, 3)
            p.setBrush(QColor(theme.T.get("groove", "#444")))
            p.drawRoundedRect(track, 1.5, 1.5)
            if total > 0 and done > 0:
                fill = QRectF(track)
                fill.setWidth(track.width() * min(1.0, done / total))
                if self.isRightToLeft():
                    fill.moveRight(track.right())
                p.setBrush(QColor(theme.T.get("accent", "#7c5cff")))
                p.drawRoundedRect(fill, 1.5, 1.5)
        p.end()


class _Toast(QWidget):
    """One notice. A transparent frame around the card, with room for its shadow."""
    # room for the card's shadow: at the sides, above and below (it falls downwards).
    # Cards are placed so this see-through edge never lies over anything else (it would
    # take the clicks meant for the player bar under it); TOP + BOTTOM is the gap
    # between two cards, BOTTOM the one above the player
    PAD = 8
    TOP, BOTTOM = 4, 8

    def __init__(self, host: QWidget, stack: _Stack):
        super().__init__(host)
        self._stack = stack
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAccessibleName(_("Notice"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.PAD, self.TOP, self.PAD, self.BOTTOM)
        self.card = _Card(self)
        lay.addWidget(self.card)
        self.card.btn_close.clicked.connect(self.dismiss)
        self.card.btn_copy.clicked.connect(self.copy)
        self.card.action.clicked.connect(self._act)
        self.kind = ""
        self.key: str | None = None
        self._text = ""
        self._n = 1
        self._callback: Callable[[], None] | None = None
        self._on_close: Callable[[], None] | None = None
        self._timer = QTimer(self, singleShot=True, timeout=self.dismiss)   # pyright: ignore[reportCallIssue]  # as _Spinner's
        self._left = 0          # ms left when the countdown was paused by hovering
        self._leaving = False
        self._squeezed = False   # hidden while the window shows icons (_Stack.place)
        self._anims: list[QPropertyAnimation] = []
        self.hide()

    # -- what it says
    def text(self) -> str:
        return self._text

    def words(self) -> str:
        """What it says, as plain words (no markup, entities read)."""
        return _strip_tags(self._text)

    def set_content(self, text: str, kind: str, ms: int, action, progress, on_close=None,
                    picture: QPixmap | None = None):
        self._closed()   # what it said before is gone now
        self._on_close = on_close
        self._text, self.kind = text, kind
        self.setProperty("tone", kind)
        self.card.set_kind(kind)
        self.card.set_picture(picture)
        self.card.label.setText(text)
        self.card.set_line()
        self.card.label.setAccessibleName(_strip_tags(text))
        # what went wrong can be copied (to search it, or to send it to us): the
        # button copies it all, and the text can be selected for a part of it
        problem = kind in ("warn", "error")
        self.card.btn_copy.setVisible(problem)
        self.card.label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse if problem
            else Qt.TextInteractionFlag.NoTextInteraction)
        self.card.label.setCursor(Qt.CursorShape.IBeamCursor if problem
                                  else Qt.CursorShape.ArrowCursor)
        if action:
            label, self._callback = action
            self.card.action.setText(label)
            self.card.set_action_place()
            self.card.action.show()
        else:
            self._callback = None
            self.card.action.hide()
        self.card.progress = progress
        lay = self.card.layout()
        assert lay is not None   # made with the card
        if progress is not None:   # the bar sits under the text
            lay.setContentsMargins(sided(self.card, 18, 10, 6, 14))
        else:
            lay.setContentsMargins(sided(self.card, 18, 10, 6, 10))
        self._n = 1
        self.restart(ms)
        self.card.update()

    def bump(self, ms: int):
        """The same notice again: count it rather than show a second card."""
        self._n += 1
        # right after the words it counts (wrapping with them), in the muted colour
        self.card.label.setText(
            f'{self._text}&nbsp;&nbsp;<span style="color:{theme.T.get("muted", "gray")};'
            f' font-weight:600">×{self._n}</span>')
        self.restart(ms)

    def stays(self) -> bool:
        """Shown until it's closed: an error, or a card shown with no time limit."""
        return self.kind == "error" or (self._ms <= 0 and self.kind != "busy")

    def restart(self, ms: int):
        self._timer.stop()
        self._left = 0
        sticky = self.kind == "error" or ms <= 0
        if not sticky:
            self._timer.start(ms)
        elif self.kind == "busy":
            self._timer.start(BUSY_MS)
        self._ms = ms

    # -- hover pauses the countdown
    def enterEvent(self, ev):
        if self._timer.isActive():
            self._left = max(self._timer.remainingTime(), 0)
            self._timer.stop()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        if self._left and not self._leaving:
            self._timer.start(max(self._left, 1500))   # time to move the mouse away and read
            self._left = 0
        super().leaveEvent(ev)

    def copy(self):
        copying.copy_text(_strip_tags(self._text), self,
                          lambda: self._copy_said("check", "ok_text", _("✓ Copied")),
                          failed=self._copy_failed)

    def _copy_failed(self):
        self._copy_said("warn", "warn_text", copying.why_not())
        copying.say_failed(self)

    def _copy_said(self, icon: str, colour: str, name: str):
        """How the copy went, on its button for a moment."""
        btn = self.card.btn_copy
        icons.set_icon(btn, icon, colour, size=13)
        btn.setAccessibleName(name)
        QTimer.singleShot(1500, btn, lambda: (icons.set_icon(btn, "copy", "muted", size=13),
                                              btn.setAccessibleName(_("Copy"))))

    def _act(self):
        cb = self._callback
        self._on_close = None   # it was acted on
        self.dismiss()
        if cb is not None:
            cb()

    def dismiss(self):
        if self._leaving:
            return
        self._leaving = True
        self._timer.stop()
        self._stack.forget(self)
        self._closed()
        if not animations_on() or not self.isVisible():
            self._gone()
            return
        fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(fx)
        a = QPropertyAnimation(fx, b"opacity", self)
        a.setDuration(ANIM_MS)
        # not 1.0: at full opacity Qt paints the toast straight onto a surface already being
        # painted, its card's shadow effect can't open a painter there, and the toast blinks
        # off for a frame before the fade starts
        a.setStartValue(0.999)
        a.setEndValue(0.0)
        a.finished.connect(self._gone)
        self._anims.append(a)
        a.start()

    def _closed(self):
        cb, self._on_close = self._on_close, None
        if cb is not None:
            cb()

    def _gone(self):
        self.hide()
        self.deleteLater()

    def fade_in(self):
        if not animations_on():
            return
        fx = QGraphicsOpacityEffect(self)
        fx.setOpacity(0.0)
        self.setGraphicsEffect(fx)
        a = QPropertyAnimation(fx, b"opacity", self)
        a.setDuration(ANIM_MS)
        a.setStartValue(0.0)
        a.setEndValue(1.0)
        # the card's own shadow draws again once the fade is over
        a.finished.connect(lambda: shiboken6.isValid(self)
                           and self.setGraphicsEffect(None))   # pyright: ignore[reportArgumentType]  # None clears it
        self._anims.append(a)
        a.start()

    def glide_to(self, pos: QPoint, from_below: bool = False):
        for a in self._anims:
            if a.propertyName() == b"pos":
                a.stop()
        if not animations_on() or (not from_below and self.pos() == pos):
            self.move(pos)
            return
        a = QPropertyAnimation(self, b"pos", self)
        a.setDuration(ANIM_MS + 40)
        a.setEasingCurve(QEasingCurve.Type.OutCubic)
        a.setStartValue(pos + QPoint(0, 14) if from_below else self.pos())
        a.setEndValue(pos)
        self._anims = [x for x in self._anims if x.state() == QAbstractAnimation.State.Running]
        self._anims.append(a)
        a.start()


def _area(host: QWidget) -> QRect:
    """Where the cards may go in `host`: what its ``toast_area()`` says (a strip that
    covers none of its controls), else all of it, or a card window's panel, not the
    see-through room round it for its shadow (kit/modalframe.py add_shadow)."""
    own = getattr(host, "toast_area", None)
    if callable(own):
        a = own()
        if isinstance(a, QRect) and a.isValid():
            return a
    r = host.rect()
    lay = host.layout()
    if (isinstance(host, QDialog) and lay is not None
            and host.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)):
        r = r.marginsRemoved(lay.contentsMargins())
    return r


class _Stack(QObject):
    """A window's toasts: which are up, and where each goes."""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("toaststack")
        host.installEventFilter(self)
        foot = getattr(host, "foot", None)   # the player they stand on: it moves by itself
        if isinstance(foot, QWidget):
            foot.installEventFilter(self)
        self._start(host)

    def _start(self, host: QWidget):
        """Its Python side: also what _stack_for gives back a stack that lost it."""
        self.host = host
        self.toasts: list[_Toast] = []   # oldest first
        self.compact = False             # too small to read: icons (_Dot) instead
        self.dots: list[_Dot] = []
        self.mode = "cards"              # or "icons" / "hidden" (host.toast_mode)
        # held here too, not only by Qt's parent: with Qt alone holding it, its Python
        # side (the cards, the icons) could be freed while the window lives on
        key = id(self)
        _STACKS[key] = self
        self.destroyed.connect(lambda *_a: _STACKS.pop(key, None))

    def eventFilter(self, obj, ev):
        kinds = ((QEvent.Type.Resize,) if obj is self.host
                 else (QEvent.Type.Move, QEvent.Type.Resize))
        if ev.type() in kinds and self.toasts:
            self.place(animate=False)
        return False

    def forget(self, t: _Toast):
        if t in self.toasts:
            self.toasts.remove(t)
            self.place()

    def find(self, text: str, kind: str, key: str | None) -> _Toast | None:
        live = [t for t in self.toasts if not t._leaving]
        if key is not None:
            return next((t for t in live if t.key == key), None)
        return next((t for t in live if t.text() == text and t.kind == kind), None)

    def newest_busy(self) -> _Toast | None:
        return next((t for t in reversed(self.toasts)
                     if t.kind == "busy" and t.key is None and not t._leaving), None)

    def add(self, t: _Toast):
        self.toasts.append(t)
        while len(self.toasts) > MAX_SHOWN:
            # the oldest makes room (it forgets itself); one that stays until it's
            # closed (an error, damaged settings) only when every card does
            old = next((o for o in self.toasts if o is not t and not o.stays()),
                       self.toasts[0])
            old.dismiss()

    def _floor(self) -> int:
        """The y the cards stand on: above the player bar, or a dialog's buttons."""
        host = self.host
        floor = getattr(host, "toast_floor", None)
        if callable(floor):
            y = floor()
            if isinstance(y, int):   # (None: no say)
                return y
        area = _area(host)
        if callable(getattr(host, "toast_area", None)):
            return area.bottom() + 1   # (its own strip: the cards stand on its bottom)
        bottom = area.bottom() + 1 - 8
        if isinstance(host, QDialog):
            buttons = [b for b in host.findChildren(QPushButton)
                       if b.isVisible() and not _in_toast(b)]
            low = [b for b in buttons
                   if b.mapTo(host, QPointF(0, 0)).y() + b.height() >= area.bottom() + 1 - 70]
            if low:
                bottom = min(bottom, int(min(b.mapTo(host, QPointF(0, 0)).y() for b in low)) - 2)
        return bottom

    def place(self, animate: bool = True):
        host = self.host
        area = _area(host)
        w = min(WIDTH, max(200, area.width() - 2 * MARGIN)) + 2 * _Toast.PAD
        bottom = self._floor()
        rtl = host.isRightToLeft()
        x = (area.left() + MARGIN - _Toast.PAD if rtl
             else area.right() + 1 - w - MARGIN + _Toast.PAD)
        heights = {}
        for t in self.toasts:
            t.setFixedWidth(w)
            t.ensurePolished()
            t.card.ensurePolished()
            lay = t.layout()
            h = (lay.totalHeightForWidth(w) if lay is not None and lay.hasHeightForWidth()
                 else t.sizeHint().height())
            heights[t] = max(h, t.minimumSizeHint().height())
        # the host's say (the mini player: icons on top, or none at its smallest), else
        # cards; cards that can't all be read above the floor shrink to icons too
        mode = getattr(host, "toast_mode", None)
        mode = mode() if callable(mode) else "cards"
        if mode == "cards" and sum(heights.values()) > bottom - 4:
            mode = "icons"
        self.mode = mode
        self.compact = mode != "cards"
        self._place_dots(rtl)
        if self.compact:   # they keep counting down (errors wait for the window to grow)
            for t in self.toasts:
                t._squeezed = True
                t.hide()
            return
        for t in reversed(self.toasts):   # newest at the bottom, older ones above it
            h = heights[t]
            t.setFixedHeight(h)
            top = bottom - h
            pos = QPoint(max(0, x), max(area.top(), top))
            if animate and t.isVisible():
                t.glide_to(pos)
            else:
                t.move(pos)
            if t._squeezed and not t._leaving:
                t._squeezed = False
                t.show()   # the window grew: the card is back
            bottom = top
        for t in self.toasts:
            t.raise_()

    def _place_dots(self, rtl: bool):
        """One round icon per card in the window's top corner (newest in the corner),
        while the mode is "icons"."""
        want = len(self.toasts) if self.mode == "icons" else 0
        while len(self.dots) < want:
            self.dots.append(_Dot(self))
        for d in self.dots[want:]:
            d.hide()
        gap = 6
        for i, t in enumerate(list(reversed(self.toasts))[:want]):
            d = self.dots[i]
            d.show_for(t)
            step = DOT_MARGIN + i * (DOT + gap)
            d.move(step if rtl else self.host.width() - step - DOT, DOT_MARGIN)
            d.show()
            d.raise_()

    def expand(self):
        grow = getattr(self.host, "toast_expand", None)
        if callable(grow):
            grow()


class _Dot(QPushButton):
    """A card shrunk to its icon (the window's too small to read cards): hovering shows
    its words, clicking makes the window bigger. Clicking never closes it."""

    def __init__(self, stack: _Stack):
        super().__init__(stack.host)
        self.setObjectName("toastdot")
        self.setFixedSize(DOT, DOT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tone = "accent"
        self.clicked.connect(stack.expand)

    def show_for(self, t: _Toast):
        name, self._tone = KINDS.get(t.kind, KINDS[""])
        icons.set_icon(self, name or "info", self._tone, size=16)
        words = _strip_tags(t.text())
        self.setToolTip(words)
        self.setAccessibleName(words)
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        tone_key = getattr(self, "_tone", "accent")   # (see _stack_for)
        tone = QColor(theme.T.get(tone_key, theme.T.get("accent", "#7c5cff")))
        p.setPen(QPen(tone, 2))
        bg = QColor(theme.T.get("card_hi" if self.underMouse() else "card", "#232633"))
        p.setBrush(bg)
        p.drawEllipse(QRectF(1, 1, DOT - 2, DOT - 2))
        pm = self.icon().pixmap(16, 16)
        p.drawPixmap((DOT - 16) // 2, (DOT - 16) // 2, pm)
        p.end()


def _in_toast(w: QWidget | None) -> bool:
    while w is not None:
        if isinstance(w, _Toast):
            return True
        w = w.parentWidget()
    return False


def _strip_tags(text: str) -> str:
    from PySide6.QtGui import QTextDocumentFragment
    return QTextDocumentFragment.fromHtml(text).toPlainText().replace(BREAK, "")


_STACKS: dict[int, _Stack] = {}


def _stack_for(host: QWidget) -> _Stack:
    s = host.findChild(_Stack, "toaststack", Qt.FindChildOption.FindDirectChildrenOnly)
    if s is None:
        return _Stack(host)
    if "toasts" not in vars(s):
        # Qt kept the stack but its Python side is gone (no list of cards): start it
        # again, and take down the cards and icons it showed (nothing tracks them now),
        # rather than fail on every notice
        for w in host.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if isinstance(w, (_Toast, _Dot)):
                w.hide()
                w.deleteLater()
        s._start(host)
    return s


def _announce(t: _Toast, text: str):
    """Screen readers say new notices out loud."""
    try:
        from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
        if QAccessible.isActive():
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(t, _strip_tags(text)))
    except (ImportError, AttributeError, TypeError):
        pass


def prewarm(window: QWidget):
    """Behind the loading screen: pay the first notice's one-time cost now, so the first
    pad press (which says what's playing) doesn't. That's building a card's widgets and
    style, the screen-reader classes PySide makes on first use, and the rich text → plain
    words step. Builds a card that's never shown or added to the window's stack, then
    drops it."""
    try:
        from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
        QAccessible.isActive()
        del QAccessibleAnnouncementEvent   # imported is enough: PySide builds it then
        QAccessible.Event.Alert, QAccessible.Role.Notification   # noqa: B018 - their enums
    except (ImportError, AttributeError, TypeError):
        pass
    host = window.window()
    t = _Toast(host, _stack_for(host))
    t.set_content(f"<b>{_('Notice')}</b>", "ok", TOAST_MS, None, None)
    for w in (*t.findChildren(QWidget), t):
        w.ensurePolished()
    t.adjustSize()
    t._timer.stop()
    t.deleteLater()


# a word too long for the card's line (a folder path, a file name) may wrap after these
# (a zero-width space; Copy and screen readers leave it out)
BREAK = "​"
_LONG_WORD = re.compile(r"\S{24,}")


def breakable(text: str) -> str:
    return _LONG_WORD.sub(lambda m: re.sub(r"([\\/._-])", r"\1" + BREAK, m.group()), text)


def titled(title: str, text: str) -> str:
    """A message box's title and plain words (lines kept) as a toast's rich text."""
    import html
    body = breakable(html.escape(text, quote=False)).replace("\n", "<br>")
    return f"<b>{html.escape(title, quote=False)}</b><br>{body}" if title else body


def show(window: QWidget | None, text: str, kind: str = "", ms: int = TOAST_MS, *,
         action: tuple[str, Callable[[], None]] | None = None, key: str | None = None,
         progress: tuple[int, int] | None = None,
         on_close: Callable[[], None] | None = None,
         picture: QPixmap | None = None, on_window: bool = False) -> _Toast | None:
    """Show ``text`` (rich text) on ``window``, or the dialog in front of it. Returns the
    card, or None with no window. `on_window`: on ``window`` whatever's in front, for a
    job running behind (an import's card covered a small box's buttons)."""
    host = window if on_window else QApplication.activeModalWidget() or window
    if host is None or not shiboken6.isValid(host):   # (closed while a job ran)
        return None
    host = host.window()
    if text.startswith("✓ "):
        text = text[2:]
        kind = kind or "ok"
    if kind == "" and text.rstrip().endswith("…"):
        kind = "busy"
    seen = getattr(getattr(host, "bunctl", None), "toast_seen", None)   # Bun says it too
    if callable(seen):
        seen(text, kind)
    stack = _stack_for(host)
    t = stack.find(text, kind, key)
    if (t is not None and key is None and progress is None and not action and not on_close
            and picture is None):
        t.bump(ms)
        _remeasure(t)   # "×2" can wrap the words onto another line
        stack.place()
        return t
    if t is None and kind != "busy" and key is None:
        t = stack.newest_busy()   # "working…" becomes its result, in place
    new = t is None
    if new:
        t = _Toast(host, stack)
    t.key = key
    t.set_content(text, kind, ms, action, progress, on_close, picture)
    if new:
        stack.add(t)
        stack.place(animate=False)
        if not stack.compact:
            t.show()
            t.raise_()
            t.fade_in()
            t.glide_to(t.pos(), from_below=True)
            stack.place()   # the older cards make room
    else:
        _remeasure(t)
        stack.place()
    _announce(t, text)
    return t


def _remeasure(t: _Toast):
    """A card already up got new words: its layouts still hold the old text's height,
    so a longer one was cut off. Make them measure again (place() then sizes it)."""
    for w in (*t.findChildren(QWidget), t):
        w.updateGeometry()
        lay = w.layout()
        if lay is not None:
            lay.invalidate()


def close(window: QWidget | None, key: str):
    """Take down the card shown with ``key`` on ``window`` (or the dialog in front)."""
    # `window` may already be deleted (an Undo bar whose page closed before its card did)
    for host in {w.window() for w in (QApplication.activeModalWidget(), window)
                 if w is not None and shiboken6.isValid(w)}:
        s = host.findChild(_Stack, "toaststack", Qt.FindChildOption.FindDirectChildrenOnly)
        t = s.find("", "", key) if s is not None else None
        if t is not None:
            t.dismiss()


def relayout(window: QWidget):
    """The window changed how it shows cards (in or out of the mini player): place them
    again, as cards or icons."""
    s = window.window().findChild(_Stack, "toaststack", Qt.FindChildOption.FindDirectChildrenOnly)
    if s is not None and s.toasts:
        s.place(animate=False)


def shown(window: QWidget) -> list[_Toast]:
    """The cards up on ``window`` (or nothing), oldest first. For tests."""
    s = window.window().findChild(_Stack, "toaststack", Qt.FindChildOption.FindDirectChildrenOnly)
    return [t for t in s.toasts if not t._leaving] if s is not None else []
