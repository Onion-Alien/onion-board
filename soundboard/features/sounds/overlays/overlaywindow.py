"""The in-game overlay's window (`OverlayWindow`, overlay.py has how it works): clicks,
dragging it, fading in and out, following the game's monitor and repainting only what
changed. What it looks like is overlayface.py's."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QSize,
    QTimer,
    Qt,
)
from PySide6.QtGui import (
    QCursor,
    QGuiApplication,
)
from PySide6.QtWidgets import QWidget

from soundboard.control.hotkeys import winkeys
from soundboard.i18n import _
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit import lite, windowfade
from soundboard.features.sounds.overlays.overlayface import OverlayFace
from soundboard.features.sounds.overlays.overlaysettings import (
    DRAG_START_PX,
    MONITOR_CURSOR,
    MONITOR_GAME,
    MONITOR_PRIMARY,
    find_screen,
    pick_screen,
)

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay


def opens_on(monitor: str, shown: QWidget):
    """The screen a view's `monitor` setting means now, for the window `shown`."""
    if monitor == MONITOR_GAME:
        if QGuiApplication.platformName() == "windows":
            name, rect = winkeys.foreground_monitor_info()
            sc = pick_screen(QGuiApplication.screens(), name, rect)
            if sc is not None:
                return sc
        return fit.screen_of(shown) if shown.isVisible() else QGuiApplication.primaryScreen()
    if monitor == MONITOR_CURSOR:
        return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    if monitor != MONITOR_PRIMARY:
        sc = find_screen(QGuiApplication.screens(), monitor)
        if sc is not None:
            return sc
    return QGuiApplication.primaryScreen()   # also when that monitor is unplugged


class _AnyInput(QObject):
    """Calls `done` on the first click or key press anywhere in the app."""

    def __init__(self, done):
        super().__init__()
        self._done = done

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            QTimer.singleShot(0, self._done)   # not from inside the event's delivery
        return False


class OverlayWindow(OverlayFace):
    """The HUD itself: frameless, see-through, always on top and never focused. It
    takes clicks (a tile plays, the footer buttons pause / stop), but clicking it
    never activates it, so the game keeps the keyboard."""

    def __init__(self, ov: Overlay):
        super().__init__(ov, None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(_("Onion Board overlay"))
        self.setMouseTracking(True)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._faded)
        self._styled = False
        self._press: QPoint | None = None     # where a press on an empty part was
        self._grab: QPoint | None = None      # while dragging: that point − window pos
        self._placed_on = None                # the screen present() put it on

    @property
    def view(self) -> str:   # pyright: ignore[reportIncompatibleVariableOverride]
        return self.ov.view

    # ------------------------------------------------------------------ mouse
    def mouseMoveEvent(self, e):
        self.ov.keep_preview()
        self.ov._touch()   # the mouse is on it: don't auto-hide from under it
        if self._press is not None and e.buttons() & Qt.MouseButton.LeftButton:
            at = e.globalPosition().toPoint()
            if self._grab is None and (at - self._press).manhattanLength() >= DRAG_START_PX:
                self._grab = self._press - self.pos()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._grab is not None:
                self.move(self._clamped(at - self._grab, at))
                self.ov._touch()
            return
        hit = self._hit(e.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit
                           else Qt.CursorShape.OpenHandCursor)
            self.update()

    def _clamped(self, top_left: QPoint, cursor: QPoint, size: QSize | None = None) -> QPoint:
        """Keep the whole window on the monitor under the mouse."""
        size = size or self.size()
        sc = QGuiApplication.screenAt(cursor) or fit.screen_of(self)
        if sc is None:
            return top_left
        g = sc.geometry()
        return QPoint(min(max(top_left.x(), g.left()), g.left() + g.width() - size.width()),
                      min(max(top_left.y(), g.top()), g.top() + g.height() - size.height()))

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        dragged, self._grab, self._press = self._grab is not None, None, None
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._hover
                       else Qt.CursorShape.OpenHandCursor)
        if dragged:
            geo = self.geometry()
            sc = QGuiApplication.screenAt(geo.center()) or fit.screen_of(self)
            if sc is not None:
                self.ov.dropped(geo, sc, self._placed_on)

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.unsetCursor()
            self.update()

    def mousePressEvent(self, e):
        hit = self._hit(e.position()) if e.button() == Qt.MouseButton.LeftButton else None
        if hit:
            self.ov.click("preset" if hit == "preset-name" else hit)
            self.update()
        elif e.button() == Qt.MouseButton.LeftButton:     # anywhere else grabs it, to move it
            self._press = e.globalPosition().toPoint()

    def _screen(self):
        return opens_on(self.ov.look(self.view).monitor, self)

    def _place(self, on):
        sc = on or self._screen()
        if sc is None:
            self.resize(self.sizeHint())
            return
        self._placed_on = sc
        self.setGeometry(self.placed(sc))

    def refit(self):
        """What shows changed (a page, a category, a switch): with parts hidden that can
        change the size too. Then it's put in place again, on the same monitor, and one
        next to the mouse stays where it opened."""
        sc = self._placed_on
        if self.isVisible() and self.sizeHint() != self.size() and sc is not None:
            at = self.placed(sc)
            if self.ov.look(self.view).position == "cursor":
                at.moveTopLeft(self._clamped(self.pos(), self.pos(), at.size()))
            self.setGeometry(at)
        self.update()

    # ------------------------------------------------------------------ show / hide
    def present(self, on=None):
        """Show it, on the monitor `on` (None: the one its view opens on)."""
        self._place(on)
        if not self.isVisible():
            windowfade.set_opacity(self, 0.0)
            self.show()
            if not self._styled and QGuiApplication.platformName() == "windows":
                winkeys.make_overlay(int(self.winId()))
                self._styled = True
        if QGuiApplication.platformName() == "windows":
            winkeys.raise_topmost(int(self.winId()))
        self._animate(1.0, 120)
        self.update()

    def dismiss(self):
        if self.isVisible():
            self._animate(0.0, 140)

    def _animate(self, to: float, ms: int):
        self._fade.stop()
        if lite.on() or not windowfade.can_fade():   # (there or gone at once)
            windowfade.set_opacity(self, to)
            if to == 0.0:
                self.hide()
            return
        self._fade.setDuration(ms)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(to)
        self._fade.start()

    def _faded(self):
        if self._fade.endValue() == 0.0:
            self.hide()

    def _by_pad(self) -> bool:
        return self.ov.pad.active

    def set_playing(self, playing: dict):
        """Called ~30x/s while open. Repaints only what changed: a tile whose bar moved
        a pixel or more, or that started, stopped or was paused, and the footer when
        its buttons light up or flip to Resume. A paused sound's bar doesn't move, so it
        costs nothing. (Repainting all of it every tick took ~2 ms a frame.)"""
        if not (playing or self.playing or self.ov.flash):
            if self._static_key() != self._cache_key:
                self.refit()   # a switch flipped somewhere else (its hotkey, the app)
            return
        old, self.playing = self.playing, dict(playing)
        if self.ov.flash or self._static_key() != self._cache_key:
            self.refit()   # a pick's flash, the footer, a page flip, a sound loaded …
            return
        px = self.tile_size()[0] * self._k()
        rects = self._tile_rects()
        for i, meta in enumerate(self.ov.tiles()):
            if meta is None or i >= len(rects):   # (the tiles can be hidden)
                continue
            was, now = old.get(meta.id), self.playing.get(meta.id)
            if was == now:
                continue
            if was is not None and now is not None and was[1] == now[1] \
                    and abs(was[0] - now[0]) * px < 1:
                self.playing[meta.id] = was   # under a pixel: keep what's drawn
                continue
            self.update(self._scaled(rects[i]))
