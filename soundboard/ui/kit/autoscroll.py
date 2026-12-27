"""Middle-click scrolling, as browsers do it: press the wheel over anything that scrolls
and move the mouse away from the mark; the further, the faster. Let go without moving and
it stays on until the next click, Esc or a turn of the wheel; hold and move, and it ends
when the button is let go.

It listens to the windows (QWindow) rather than the application, which would run Python
for every event of every object (wheelguard.py). A window hands its mouse events on from
there, so it works over pads and buttons that keep a middle press to themselves too.
"""
from __future__ import annotations

import logging
import time

import shiboken6

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QPlainTextEdit, QWidget

from soundboard.core.reports import usage
from soundboard.ui.kit.appearance import theme

log = logging.getLogger(__name__)

STILL = 12       # px round the mark where nothing moves
TICK_MS = 10
MARK = 30        # px, the mark's size


def speed(distance: float) -> float:
    """Pixels a second at `distance` px from the mark: slow to read by close to it, a
    long list's end in a moment far away."""
    far = abs(distance) - STILL
    if far <= 0:
        return 0.0
    return (4 * far + 0.045 * far * far) * (1 if distance > 0 else -1)


class _Mark(QWidget):
    """The round mark where the wheel was pressed, with the ways it can scroll."""

    def __init__(self, window: QWidget, at: QPoint, down: bool, across: bool):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ways = ([(0, -1), (0, 1)] if down else []) + ([(-1, 0), (1, 0)] if across else [])
        self.setGeometry(at.x() - MARK // 2, at.y() - MARK // 2, MARK, MARK)
        self.show()
        self.raise_()

    def paintEvent(self, _e):
        tk = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(tk["text"]), 1.5))
        p.setBrush(QColor(tk["card"]))
        p.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(tk["text"]))
        c = QPointF(MARK / 2, MARK / 2)
        p.drawEllipse(c, 2, 2)
        for x, y in self.ways:
            tip, foot = c + QPointF(x, y) * 10, c + QPointF(x, y) * 6
            side = QPointF(y, x) * 4
            p.drawPolygon(QPolygonF([tip, foot + side, foot - side]))
        p.end()


class _Axis:
    """One scroll bar on the move. It keeps its own place: a bar only takes whole steps,
    and the board behind a playing sound's picture snaps to whole rows."""

    def __init__(self, bar, px: float):
        self.bar, self.px = bar, px   # px: how many pixels one step of the bar is
        self.at = float(bar.value())
        self.seen = bar.value()

    def move(self, pixels: float):
        bar = self.bar
        if bar.value() != self.seen:   # something else scrolled it
            self.at = float(bar.value())
        self.at = min(max(self.at + pixels / self.px, bar.minimum()), bar.maximum())
        bar.setValue(round(self.at))
        self.seen = bar.value()


def _can(bar, policy) -> bool:
    return (bar.maximum() > bar.minimum() and bar.isEnabled()
            and policy != Qt.ScrollBarPolicy.ScrollBarAlwaysOff)


def _area_at(window: QWidget, at: QPoint) -> QAbstractScrollArea | None:
    """The innermost thing that can scroll under `at`. None when a widget there has its
    own use for the middle button (`takes_middle`: the sound editor's zoomed wave)."""
    w = window.childAt(at) or window
    while w is not None:
        takes = getattr(w, "takes_middle", None)
        if takes is not None and takes():
            return None
        if isinstance(w, QAbstractScrollArea) and w.isEnabled() and (
                _can(w.verticalScrollBar(), w.verticalScrollBarPolicy())
                or _can(w.horizontalScrollBar(), w.horizontalScrollBarPolicy())):
            return w
        if w is window:
            return None
        w = w.parentWidget()
    return None


class AutoScroll(QObject):
    def __init__(self, app: QApplication):
        super().__init__(app)
        self.area: QAbstractScrollArea | None = None   # what's scrolling, None = nothing
        self._window = None      # its QWindow
        self._mark: _Mark | None = None
        self._down: _Axis | None = None
        self._across: _Axis | None = None
        self._from = QPoint()    # where the wheel was pressed, on the screen
        self._held = False       # the button is still down
        self._eat = Qt.MouseButton.NoButton   # the click that ended it goes nowhere else
        self._keys: QWidget | None = None     # who has the keyboard: Esc is ours first
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        app.focusWindowChanged.connect(self._focus_moved)

    def watch(self, window):
        """Listen to this QWindow (Qt keeps one filter however often it's added)."""
        if window is not None:
            window.installEventFilter(self)

    def _focus_moved(self, window):
        if self.area is not None and window is not self._window:
            self.stop()
        self.watch(window)

    @staticmethod
    def _pos() -> QPoint:
        return QCursor.pos()

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, ev):   # noqa: N802 - Qt API
        t = ev.type()
        if t == QEvent.Type.MouseMove:
            # nothing lights up under the mouse meanwhile
            return self.area is not None and obj is self._window
        if t == QEvent.Type.MouseButtonPress:
            self._eat = Qt.MouseButton.NoButton
            if self.area is not None:
                self._eat = ev.button()
                self.stop()
                return True
            return ev.button() == Qt.MouseButton.MiddleButton and self._start(obj, ev)
        if t == QEvent.Type.MouseButtonRelease:
            if self.area is not None and ev.button() == Qt.MouseButton.MiddleButton:
                self._held = False
                moved = self._pos() - self._from
                if max(abs(moved.x()), abs(moved.y())) > STILL:
                    self.stop()
                return True
            return ev.button() == self._eat
        if t == QEvent.Type.MouseButtonDblClick:   # (follows its press)
            return self.area is not None or ev.button() == self._eat
        if t == QEvent.Type.ContextMenu:
            return self._eat == Qt.MouseButton.RightButton
        if self.area is None:
            return False
        if t == QEvent.Type.Wheel:
            self.stop()
        elif t == QEvent.Type.ShortcutOverride and ev.key() == Qt.Key.Key_Escape:
            ev.accept()   # not the page's own Esc
            return True
        elif t == QEvent.Type.KeyPress:
            self.stop()
            return ev.key() == Qt.Key.Key_Escape
        elif t in (QEvent.Type.Hide, QEvent.Type.Close) and obj is self._window:
            self.stop()
        return False

    # ------------------------------------------------------------------ on and off
    def _start(self, window, ev) -> bool:
        popup = QApplication.activePopupWidget()
        if popup is not None and popup.windowHandle() is not window:
            return False   # a click outside a menu closes it
        top = popup or next((w for w in QApplication.topLevelWidgets()
                             if w.windowHandle() is window), None)
        at = ev.position().toPoint()
        if top is None or not top.rect().contains(at):
            return False
        area = _area_at(top, at)
        if area is None:
            return False
        down, across = area.verticalScrollBar(), area.horizontalScrollBar()
        # (the plain text box counts in lines, everything else in pixels)
        line = area.fontMetrics().lineSpacing() if isinstance(area, QPlainTextEdit) else 1
        self._down = _Axis(down, line) if _can(down, area.verticalScrollBarPolicy()) else None
        self._across = (_Axis(across, 1)
                        if _can(across, area.horizontalScrollBarPolicy()) else None)
        self.area, self._window, self._held = area, window, True
        self._from = self._pos()
        self._mark = _Mark(top, at, self._down is not None, self._across is not None)
        shape = (Qt.CursorShape.SizeAllCursor if self._down and self._across
                 else Qt.CursorShape.SizeVerCursor if self._down
                 else Qt.CursorShape.SizeHorCursor)
        QApplication.setOverrideCursor(shape)
        self._keys = QApplication.focusWidget()
        if self._keys is not None:
            self._keys.installEventFilter(self)
        self._last = time.monotonic()
        self._timer.start()
        usage.used("middle-scroll")
        log.info("middle-click scroll in %s", area.objectName() or type(area).__name__)
        return True

    def stop(self):
        if self.area is None:
            return
        self.area = self._window = self._down = self._across = None
        self._held = False
        self._timer.stop()
        QApplication.restoreOverrideCursor()
        if self._keys is not None and shiboken6.isValid(self._keys):
            self._keys.removeEventFilter(self)
        self._keys = None
        if self._mark is not None and shiboken6.isValid(self._mark):
            self._mark.hide()
            self._mark.deleteLater()
        self._mark = None

    def _tick(self):
        area = self.area
        if area is None or not shiboken6.isValid(area) or not area.isVisible():
            self.stop()   # its page or pop-up went away
            return
        now = time.monotonic()
        dt, self._last = min(now - self._last, 0.1), now   # a hiccup is no leap
        off = self._pos() - self._from
        if self._down is not None:
            self._down.move(speed(off.y()) * dt)
        if self._across is not None:
            side = -1 if area.isRightToLeft() else 1   # (0 is the right end there)
            self._across.move(speed(off.x()) * dt * side)


_auto: AutoScroll | None = None


def install(app: QApplication) -> AutoScroll:
    """Every window from when it's first used, and every pop-up as it opens."""
    global _auto
    if _auto is None:
        _auto = AutoScroll(app)
        _auto.watch(app.focusWindow())
    return _auto


def watch_popup(popup: QWidget) -> None:
    """A pop-up is opening (wheelguard's pop-up filter): it never takes the window focus."""
    if _auto is not None:
        _auto.watch(popup.windowHandle())
