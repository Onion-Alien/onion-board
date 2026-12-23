"""The overlay editor's Position tab (`Stage`): your monitor with the overlay where it
opens, drawn by the code that draws the real one (overlayface.py). Drag it to where it should
be; it lines up with the monitor's middle and its edges on the way."""
from __future__ import annotations

import logging

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import QSizePolicy, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme
from soundboard.features.sounds.overlays.overlayface import OverlayFace
from soundboard.features.sounds.overlays.overlaysettings import find_screen

log = logging.getLogger(__name__)

STEP, BIG_STEP = 10, 50   # an arrow key moves the overlay this far on the monitor (+ Shift)
SNAP = 7             # how near (px in the picture) it's pulled onto a line


class StageFace(OverlayFace):
    """The overlay's picture on the stage, `zoom` times its size on the monitor."""

    def __init__(self, stage: Stage):
        super().__init__(stage.ov, stage)
        self.stage = stage
        self.zoom = 1.0
        self._grab: QPoint | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAccessibleName(_("Overlay"))
        self.setAccessibleDescription(_("The arrow keys move it."))

    def _k(self) -> float:
        return super()._k() * self.zoom

    # ---- dragged (or moved with the arrow keys) to where it should open
    def mousePressEvent(self, e):  # noqa: N802 - Qt
        if e.button() == Qt.MouseButton.LeftButton:
            self._grab = e.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):  # noqa: N802 - Qt
        if self._grab is not None:
            free = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self.stage.drag_to(self.mapToParent(e.position().toPoint()) - self._grab, free)

    def mouseReleaseEvent(self, e):  # noqa: N802 - Qt
        if self._grab is not None and e.button() == Qt.MouseButton.LeftButton:
            self._grab = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.stage.dropped()

    def keyPressEvent(self, e):  # noqa: N802 - Qt
        way = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1),
               Qt.Key.Key_Down: (0, 1)}.get(Qt.Key(e.key()))
        if way is None:
            super().keyPressEvent(e)
            return
        step = BIG_STEP if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else STEP
        self.stage.nudge(way[0] * step, way[1] * step)

    def paintEvent(self, e):  # noqa: N802 - Qt
        super().paintEvent(e)
        if self.hasFocus() or self._grab is not None:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(theme.T["accent"]), 2))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
            p.end()


class Stage(QWidget):
    """The picture: `show_view(view)`. `placed(rect, monitor)`: the overlay was moved to
    `rect` on the monitor at `monitor`; `named(position)`: onto one of the usual places."""
    placed = Signal(QRect, QRect)
    named = Signal(str)

    def __init__(self, ov):
        super().__init__()
        self.ov = ov
        self.screen_at = QRect()       # the monitor on the stage
        self._scene: tuple | None = None   # (what it was drawn for, the pixmap)
        self._lines: list[tuple[bool, int, str]] = []   # (upright, where, its place's name)
        self.face = StageFace(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(120, 100)
        self.show_view("")

    # ------------------------------------------------------------------ what it shows
    def show_view(self, view: str):
        self.face.view = view
        self._lay_out()

    def monitor(self):
        """The monitor in the picture: the one picked, or the main one for "the one the
        game is on"."""
        return find_screen(QGuiApplication.screens(), self.ov.look(self.face.view).monitor) \
            or QGuiApplication.primaryScreen()

    def _tall(self) -> float:
        sc = self.monitor()
        return sc.geometry().height() / max(1, sc.geometry().width()) if sc else 9 / 16

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(640, 360)

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        try:
            self._lay_out()
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("overlay picture: resize")

    def _lay_out(self):
        # as big as fits
        f, w = self.face, max(1, min(self.width(), round(self.height() / self._tall())))
        h = min(self.height(), round(w * self._tall()))
        self.screen_at = QRect((self.width() - w) // 2, 0, w, h)
        if (sc := self.monitor()) is not None:
            f.zoom = 1.0
            geo, at = sc.geometry(), f.placed(sc, sc.geometry().center())
            self._margin = round(f.MARGIN * f._k())   # (as `place` keeps it off the edges)
            f.zoom = z = w / max(1, geo.width())
            size = f.sizeHint()
            f.setGeometry(QRect(self.screen_at.topLeft() + QPoint(
                self._along(at.left() - geo.left(), geo.width() - at.width(), w - size.width()),
                self._along(at.top() - geo.top(), geo.height() - at.height(),
                            self.screen_at.height() - size.height())), size))
            self._real, self._geo, self._z = at, geo, z
        f.update()
        self.update()

    @staticmethod
    def _along(at: int, room: int, to_room: int) -> int:
        """`at` of `room` px, as px of `to_room`: exact at both ends."""
        return round(at / room * to_room) if room > 0 else 0

    # ------------------------------------------------------------------ moving it
    def drag_to(self, to: QPoint, free: bool = False):
        """Put the face's top left at `to`, on the monitor; pulled onto its middle and the
        lines the usual places keep to, unless `free` (Ctrl)."""
        f, room = self.face, self.screen_at
        self._lines, out = [], []
        for upright, now, low, high, size, names in (
                (True, to.x(), room.left(), room.right() + 1, f.width(), ("left", "", "right")),
                (False, to.y(), room.top(), room.bottom() + 1, f.height(),
                 ("top", "", "bottom"))):
            now = max(low, min(now, high - size))
            m = round(self._margin * self._z)
            spots = [(low + m, low + m, names[0]), ((low + high - size) // 2, (low + high) // 2,
                                                    names[1]),
                     (high - m - size, high - m, names[2])]
            spot, line, name = min(spots, key=lambda s: abs(s[0] - now))
            if not free and abs(spot - now) <= SNAP and low <= spot <= high - size:
                now = spot
                self._lines.append((upright, line, name))
            out.append(now)
        f.move(*out)
        self.update()

    def dropped(self):
        """The face was dragged somewhere in the picture."""
        lines, self._lines = self._lines, []
        if len(lines) == 2:   # on two lines: a place with a name
            col, row = (name for __, __, name in lines)
            self.update()
            self.named.emit("-".join(filter(None, (row, col))) or "center")
            return
        f, real, geo = self.face, self._real, self._geo
        at = f.pos() - self.screen_at.topLeft()
        x = self._along(at.x(), self.screen_at.width() - f.width(), geo.width() - real.width())
        y = self._along(at.y(), self.screen_at.height() - f.height(),
                        geo.height() - real.height())
        self.placed.emit(QRect(geo.topLeft() + QPoint(x, y), real.size()), geo)

    def nudge(self, dx: int, dy: int):
        """Move it by this much on the monitor, never off it."""
        real, geo = self._real, self._geo
        x = max(geo.left(), min(real.left() + dx, geo.left() + geo.width() - real.width()))
        y = max(geo.top(), min(real.top() + dy, geo.top() + geo.height() - real.height()))
        self.placed.emit(QRect(QPoint(x, y), real.size()), geo)

    def pin_here(self):
        """Keep it exactly where it opens now."""
        self.nudge(0, 0)

    # ------------------------------------------------------------------ paint
    def _draw_scene(self, size: QSize) -> QPixmap:
        """A stand-in game behind the overlay, in the theme's colours, to judge how well it
        reads, how see-through it is and what it would cover."""
        dpr, T = self.devicePixelRatioF(), theme.T
        pm = QPixmap(round(size.width() * dpr), round(size.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = size.width(), size.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 10, 10)
        p.setClipPath(clip)
        tint = theme.mix(T["accent"], "#5a6b8c", 0.55)   # (a loud accent stays a quiet sky)
        night, dusk = theme.mix(tint, "#000000", 0.8), theme.mix(tint, "#ffffff", 0.35)
        sky = QLinearGradient(0, 0, 0, h * 0.75)
        sky.setColorAt(0, QColor(night))
        sky.setColorAt(0.55, QColor(theme.mix(night, dusk, 0.38)))
        sky.setColorAt(1, QColor(theme.mix(night, dusk, 0.8)))
        p.fillRect(QRectF(0, 0, w, h), sky)
        p.setPen(Qt.PenStyle.NoPen)
        sun = QPointF(w * 0.71, h * 0.47)
        glow = QRadialGradient(sun, h * 0.62)
        for at, alpha in ((0, 190), (0.12, 105), (1, 0)):
            c = QColor(theme.mix(tint, "#ffffff", 0.75))
            c.setAlpha(alpha)
            glow.setColorAt(at, c)
        p.setBrush(glow)
        p.drawEllipse(sun, h * 0.62, h * 0.62)
        p.setBrush(QColor(theme.mix(tint, "#ffffff", 0.85)))
        p.drawEllipse(sun, h * 0.045, h * 0.045)
        for i in range(26):   # stars, always the same ones
            p.setBrush(QColor(255, 255, 255, 40 + i * 37 % 90))
            p.drawEllipse(QPointF(w * (i * 0.381 % 1), h * 0.36 * (i * 0.617 % 1)), 0.8, 0.8)
        # hills, the far ones in the haze
        ridges = ((0.62, (0.60, 0.50, 0.57, 0.46, 0.56, 0.52, 0.58, 0.49)),
                  (0.32, (0.68, 0.72, 0.60, 0.70, 0.66, 0.73, 0.62, 0.69)),
                  (0.08, (0.80, 0.76, 0.84, 0.79, 0.87, 0.80, 0.76, 0.82)))
        for haze, tops in ridges:
            step, hill = w / (len(tops) - 1), QPainterPath(QPointF(0, h))
            hill.lineTo(0, h * tops[0])
            for i, (a, b) in enumerate(zip(tops, tops[1:])):
                hill.cubicTo(QPointF((i + 0.5) * step, h * a), QPointF((i + 0.5) * step, h * b),
                             QPointF((i + 1) * step, h * b))
            hill.lineTo(w, h)
            shade = QLinearGradient(0, h * min(tops), 0, h)
            shade.setColorAt(0, QColor(theme.mix(night, dusk, haze)))
            shade.setColorAt(1, QColor(theme.mix(night, dusk, haze * 0.5)))
            p.setBrush(shade)
            p.drawPath(hill)
        self._draw_hud(p, w, h)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(T["border"]), 1))
        p.drawPath(clip)
        p.end()
        return pm

    @staticmethod
    def _draw_hud(p: QPainter, w: int, h: int):
        """What most games have on the screen: a map, health, a hotbar, a crosshair."""
        line, fill = QColor(255, 255, 255, 105), QColor(0, 0, 0, 80)
        u = h / 100
        p.setPen(QPen(line, max(1.0, u * 0.35)))
        p.setBrush(fill)
        p.drawEllipse(QPointF(w - 14 * u, 14 * u), 9 * u, 9 * u)
        p.drawLine(QPointF(w - 14 * u, 11.5 * u), QPointF(w - 14 * u, 16.5 * u))
        p.drawLine(QPointF(w - 16.5 * u, 14 * u), QPointF(w - 11.5 * u, 14 * u))
        for i in range(6):
            p.drawRoundedRect(QRectF(w / 2 + (i - 3) * 8 * u + 0.6 * u, h - 11 * u, 6.8 * u,
                                     6.8 * u), u, u)
        for i, full in enumerate((0.8, 0.55)):
            bar = QRectF(5 * u, h - (12 - i * 4) * u, 34 * u, 2.4 * u)
            p.drawRoundedRect(bar, u, u)
            p.fillRect(bar.adjusted(u * 0.4, u * 0.4, -bar.width() * (1 - full), -u * 0.4), line)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            p.drawLine(QPointF(w / 2 + dx * 1.2 * u, h / 2 + dy * 1.2 * u),
                       QPointF(w / 2 + dx * 3 * u, h / 2 + dy * 3 * u))

    def paintEvent(self, e):  # noqa: N802 - Qt
        size = self.screen_at.size()
        key = (size, self.devicePixelRatioF(), theme.T["accent"], theme.T["border"])
        if self._scene is None or self._scene[0] != key:
            self._scene = key, self._draw_scene(size)
        p = QPainter(self)
        p.drawPixmap(self.screen_at.topLeft(), self._scene[1])
        for upright, at, __ in self._lines:
            r = self.screen_at
            line = ((at, r.top(), at, r.bottom()) if upright else (r.left(), at, r.right(), at))
            p.setPen(QPen(QColor(0, 0, 0, 120), 3))   # (it shows on any sky)
            p.drawLine(*line)
            p.setPen(QPen(QColor(255, 255, 255), 1))
            p.drawLine(*line)
        p.end()
