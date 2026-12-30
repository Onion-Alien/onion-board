"""Theme selection cards and responsive grid shared by Settings and Setup."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QDate, QLocale, QPointF, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import QGridLayout, QLayout, QPushButton, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals.pixels import snap_to_pixels


_tiles: dict[str, QBrush | None] = {}


def _tile(name: str) -> QBrush | None:
    """A theme's texture as a brush for its preview card (None: the theme has none)."""
    if name not in _tiles:
        tk = theme.THEMES[name]
        kind = tk.get("texture", "")
        bar_kind = f"{kind}_bar"
        if bar_kind in theme.TEXTURES:
            img = theme.texture_image(bar_kind, {**tk, "texture_strength": "1.6"}, size=150)
            _tiles[name] = QBrush(QPixmap.fromImage(img))
        elif kind in theme.TEXTURES:
            _tiles[name] = QBrush(QPixmap.fromImage(theme.texture_image(kind, tk)))
        else:
            _tiles[name] = None
    return _tiles[name]


_buns: dict[tuple[str, float], QPixmap] = {}
BUN_H = 58   # Bun's height on a theme card


def _bun(name: str, dpr: float) -> QPixmap:
    """Bun as he looks in theme `name` (its headphones, outfit and look), for its card,
    with room above and beside him (bunny.bunny_image) so nothing on him is cut off."""
    key = (name, dpr)
    if key not in _buns:
        from soundboard.ui.bun.draw.bunny import bunny_pixmap
        with theme.previewing(name):
            _buns[key] = bunny_pixmap(BUN_H, dpr=dpr)
    return _buns[key]


def release() -> None:
    """Let the cards' textures and Buns go (one of each per theme, ~5 MB once all have
    been scrolled past): drawn again when a card is next painted."""
    _tiles.clear()
    _buns.clear()


WAVE_S = 1.7   # his hello when the mouse comes onto a card, seconds


def wave_pose(t: float) -> dict | None:
    """Bun's hello `t` seconds after the mouse came onto his card (None: done): a little
    hop, then three waves of his paw with a happy face."""
    if not 0 <= t < WAVE_S:
        return None
    k = min(1.0, t / 0.2, (WAVE_S - t) / 0.2)   # (the paw swings in and out softly)
    happy = 0.35 <= t < 1.3
    return {"hop": 3.5 * math.sin(math.pi * t / 0.3) if t < 0.3 else 0.0,
            "wave": k * math.sin(2 * math.pi * 1.9 * (t - 0.15)),
            "blink": 1.0 if happy else 0.0, "mouth": 0.4 if happy else 0.0}


def limited_tip(name: str) -> str:
    """A limited-edition theme card's tooltip: until when it can be had, that it's kept,
    or (once its run has ended) that you unlocked it and others can't get it anymore."""
    if name in theme.kept and not theme.on_offer(name):
        return _("Unlocked limited edition: others can't get this anymore. You unlocked it "
                 "by using it during its limited period.")
    if name in theme.kept:
        return _("Limited edition: this one's yours to keep.")
    last = theme.LIMITED[name]
    day = QLocale().toString(QDate(last.year, last.month, last.day), "d MMMM")
    return _("Limited edition: use it by {date} and it's yours to keep. After that it's "
             "gone for good.", date=day)


def paint_limited_tag(p: QPainter, x: float, y: float, font: QFont, max_w: float, *,
                      past: bool = False) -> None:
    """The limited-edition tag: a glowing pumpkin-to-purple "Limited edition" ribbon while
    on offer, or a gold "Unlocked" ribbon once the limited period has ended and only users
    who picked it in time still have it. Top-left at (x, y), no wider than `max_w`."""
    text = _("Unlocked") if past else _("Limited edition")
    f = QFont(font)
    f.setFamily(theme.FONT)
    f.setBold(True)
    f.setPointSizeF(6.8)
    fm = QFontMetricsF(f)
    star = 9.0
    pad = 6.0
    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, max_w - 2 * pad - star - 3)
    w = min(max_w, 2 * pad + star + 3 + fm.horizontalAdvance(text))
    h = 16.0
    tag = QRectF(x, y, w, h)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    glow = (245, 185, 66) if past else (255, 117, 24)
    for grow, alpha in ((3.0, 40), (1.5, 70)):   # its glow
        p.setBrush(QColor(*glow, alpha))
        p.drawRoundedRect(tag.adjusted(-grow, -grow, grow, grow), h / 2 + grow, h / 2 + grow)
    fill = QLinearGradient(tag.topLeft(), tag.topRight())
    if past:
        fill.setColorAt(0, QColor("#d49217"))
        fill.setColorAt(0.55, QColor("#a8650a"))
        fill.setColorAt(1, QColor("#7a4206"))
        border = QColor(255, 243, 176, 150)
    else:
        fill.setColorAt(0, QColor("#ff7518"))
        fill.setColorAt(0.55, QColor("#e0469a"))
        fill.setColorAt(1, QColor("#8f3ff0"))
        border = QColor(255, 255, 255, 120)
    p.setBrush(fill)
    p.setPen(QPen(border, 1))
    p.drawRoundedRect(tag, h / 2, h / 2)
    shine = QLinearGradient(tag.topLeft(), tag.bottomLeft())   # glossy top half
    shine.setColorAt(0, QColor(255, 255, 255, 90))
    shine.setColorAt(0.5, QColor(255, 255, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(shine)
    p.drawRoundedRect(tag.adjusted(1, 1, -1, -h / 2), h / 2 - 1, h / 2 - 1)
    cx, cy, r = x + pad + star / 2, y + h / 2, star / 2   # a four-point sparkle
    spark = QPainterPath(QPointF(cx, cy - r))
    for px, py in ((cx + r * 0.28, cy - r * 0.28), (cx + r, cy), (cx + r * 0.28, cy + r * 0.28),
                   (cx, cy + r), (cx - r * 0.28, cy + r * 0.28), (cx - r, cy),
                   (cx - r * 0.28, cy - r * 0.28), (cx, cy - r)):
        spark.lineTo(QPointF(px, py))
    p.setBrush(QColor("#fff3b0"))
    p.drawPath(spark)
    p.setFont(f)
    p.setPen(QColor(0, 0, 0, 90))   # a soft drop shadow under the white text
    text_at = QRectF(x + pad + star + 3, y, w, h)
    # the pill and sparkle are placed from the left in every language: without AlignAbsolute
    # AlignLeft means the right-hand side in Arabic, and the text hung out of the pill
    side = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
            | Qt.AlignmentFlag.AlignVCenter)
    p.drawText(text_at.translated(0, 1), side, text)
    p.setPen(QColor("#ffffff"))
    p.drawText(text_at, side, text)
    p.restore()


class ThemeCard(QPushButton):
    """A clickable mini-preview of a theme: its colours, and with Textured on, its
    pattern on the panels and its glow behind them, so the switch shows what it does.
    Bun stands in its corner dressed for the theme."""

    def __init__(self, name: str):
        super().__init__()
        self.name = name
        self.setObjectName("themecard")
        self.setAccessibleName(name)   # it draws its name: a screen reader had nothing to say
        if name in theme.LIMITED:
            self.setToolTip(limited_tip(name))
            self.setAccessibleDescription(limited_tip(name))   # until when, or kept
        self.setCheckable(True)
        self.setFixedSize(QSize(150, 112))   # (ThemeGrid widens it to fill its column)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hello = None   # when Bun started waving (time.monotonic), None: he isn't
        self._tick = QTimer(self)
        self._tick.setInterval(1000 // 24)
        self._tick.timeout.connect(self._step)
        self._back_key: tuple | None = None   # what _back's picture was drawn for
        self._back_pix: QPixmap | None = None

    def enterEvent(self, e):
        super().enterEvent(e)
        # Lite mode only, like Bun's other moves when stirred: Windows' Animation effects
        # (toast.animations_on) is off on many PCs, and there he never waved
        from soundboard.ui.kit import lite
        if self._hello is None and not lite.on():   # (once per visit: no restart)
            self._hello = time.monotonic()
            self._tick.start()

    def _step(self):
        if self._hello is not None and wave_pose(time.monotonic() - self._hello) is None:
            self._hello = None
            self._tick.stop()
        self.update()

    def _preview_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(8, 8, -8, -30)

    def _back(self, dpr: float) -> QPixmap:
        """The preview's window, side panel and pads, as one picture: this card repaints
        with whatever is around it, and in the setup guide's fade that's every frame, so
        drawn afresh, the nine cards were most of each frame's time (20 fps on a slower
        PC). They only change with the theme's colours, the texture and the card's size."""
        t = theme.THEMES[self.name]
        key = (self.width(), self.height(), dpr, theme.textures_on,
               t["bg"], t["panel"], t["card"])
        if self._back_key == key and self._back_pix is not None:
            return self._back_pix
        pix = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._preview_rect()
        win = QPainterPath()
        win.addRoundedRect(r, 8, 8)
        p.fillPath(win, QColor(t["bg"]))
        tile = _tile(self.name) if theme.textures_on else None
        if theme.textures_on:
            p.save()
            p.setClipPath(win)
            theme.paint_window_bg(p, r, r.topLeft(), r.width(), r.height(), tk=t)
            p.restore()
        # side panel, pads and a slider, in the theme's own colours
        p.setPen(Qt.PenStyle.NoPen)
        for brush in (QColor(t["panel"]), tile):
            if brush is not None:
                p.setBrush(brush)
                p.drawRoundedRect(QRectF(r.right() - 44, r.top() + 6, 38, r.height() - 12), 5, 5)
        # two columns of pads across what the side panel leaves (a wider card: wider pads)
        pw = max(40.0, (r.width() - 44 - 7 - 6 - 4) / 2)   # (40: the old fixed size)
        for i, col in enumerate(("#7c5cff", "#ff5c8a", "#1fb6ff", "#13ce66")):
            x = r.left() + 7 + (i % 2) * (pw + 4)
            y = r.top() + 7 + (i // 2) * 34
            for brush in (QColor(t["card"]), tile):
                if brush is not None:
                    p.setBrush(brush)
                    p.drawRoundedRect(QRectF(x, y, pw, 28), 5, 5)
            p.setBrush(QColor(col))
            p.drawRoundedRect(QRectF(x + 5, y + 5, 10, 3), 1.5, 1.5)
        p.end()
        self._back_key, self._back_pix = key, pix
        return pix

    def paintEvent(self, e):
        super().paintEvent(e)   # frame + checked border from the stylesheet
        t = theme.THEMES[self.name]
        dpr = self.devicePixelRatioF() or 1.0
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._preview_rect()
        p.drawPixmap(0, 0, self._back(dpr))
        # Bun on the side panel, standing at its foot: the theme's headphones, outfit
        # and look, so you can see who you'd get
        bun = _bun(self.name, dpr)
        bw, bh = bun.width() / bun.devicePixelRatio(), bun.height() / bun.devicePixelRatio()
        spot = QRectF(r.right() - 3 - bw, r.bottom() - 1 - BUN_H, bw, BUN_H)
        pose = wave_pose(time.monotonic() - self._hello) if self._hello is not None else None
        if pose is None:
            p.drawPixmap(QRectF(spot.left(), spot.bottom() - bh, bw, bh), bun, QRectF(bun.rect()))
        else:   # saying hello: drawn live in his theme
            from soundboard.ui.bun.draw.bunny import draw_bunny
            with theme.previewing(self.name):
                draw_bunny(p, spot.translated(0, -pose.pop("hop")), **pose)
        # name, in the theme's own font
        p.setPen(QColor(theme.T["text"]))
        f = QFont(self.font())
        f.setFamily(t.get("font", theme.FONT))
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(10, self.height() - 28, self.width() - 20, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.name)
        if self.name in theme.LIMITED:   # just inside the preview's top-left corner
            paint_limited_tag(p, r.left() + 5, r.top() + 5, self.font(), r.width() - 10,
                              past=not theme.on_offer(self.name))
        p.end()


class ThemeGrid(QWidget):
    """Keep previews their readable size, using as many columns as fit (at most
    `max_columns`: the setup guide's rows are picked to be three across)."""

    def __init__(self, cards, max_columns: int = 0):
        super().__init__()
        self.cards = cards
        self.max_columns = max_columns
        self.columns = 0
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(12)
        self.grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._reflow(1)

    def minimumSizeHint(self):
        return QSize(150, 112)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # as many columns as fit, even past this group's cards: every group then gets
        # the same columns and gaps and they line up (a short group spread its few
        # cards over the whole width, out of line with the groups above and below)
        columns = max(1, (self.width() + 12) // 162)
        if self.max_columns:
            columns = min(columns, self.max_columns)
        self._reflow(columns)
        # the cards widen to share the width left over, first on the left edge and a full
        # row's last on the right, with the same 12 px gap across as down (sharing it out
        # as gaps instead left ~70 px between cards beside 12 px between rows)
        width = max(150, (self.width() - 12 * (columns - 1)) // columns)
        for card in self.cards:
            card.setFixedWidth(width)
        self.grid.setHorizontalSpacing(12)

    def _reflow(self, columns):
        if columns == self.columns:
            return
        for col in range(self.columns + 1):
            self.grid.setColumnStretch(col, 0)
        from soundboard.ui.kit.widgets import take_out  # (it imports this module)
        while self.grid.count():
            take_out(self.grid)
        for i, card in enumerate(self.cards):
            self.grid.addWidget(card, i // columns, i % columns, Qt.AlignmentFlag.AlignLeft)
        self.grid.setColumnStretch(columns, 1)
        self.columns = columns
        self.updateGeometry()
