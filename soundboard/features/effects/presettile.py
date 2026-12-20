"""PresetTile: one of Live controls' built-in effect presets (liveknobs.PRESETS) as a
picture tile on the Sounds tab: its picture (assets/art/live-<name>.png) over its name.
Checkable like the plain preset button it stands in for, so the preset logic
(SoundPanel.light, its click) is the same; picked, it takes the accent tint, ring and
a tick (choicetile.ChoiceTile's look), and the keyboard's spot has a ring of its own.
Without its picture the tile still works: a painted wave stands in."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QPushButton, QSizePolicy

from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.choicetile import wrap
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.visuals import art

RADIUS = 12      # a tile's corners (DESIGN.md: cards)
INNER = 8        # the picture's corners (inner corners smaller than outer ones)
INSET = 4        # the picture inside the tile
PIC_H = 36       # the picture: a short banner, centre-cropped (the panel has to fit a
                 # laptop's height under the toolbar: full-height pictures made it scroll)
PAD = 6          # round the name
TICK = 14
MAX_LINES = 2
MIN_W = 100      # narrower than this, a row of tiles takes fewer


def art_key(name: str) -> str:
    """"Slowed + reverb" -> "live-slowed-reverb"."""
    return "live-" + art.slug(name)


class PresetTile(QPushButton):
    def __init__(self, name: str, text: str, parent=None):
        super().__init__(text, parent)
        self.key = art_key(name)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(text)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(MIN_W)
        self._keyboard = False   # the focus came from the keyboard: show its ring

    # --- the keyboard's ring only for the keyboard (a click shows no ring)
    def focusInEvent(self, ev):
        self._keyboard = ev.reason() in (Qt.FocusReason.TabFocusReason,
                                         Qt.FocusReason.BacktabFocusReason,
                                         Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(ev)

    def keyPressEvent(self, ev):
        self._keyboard = True
        super().keyPressEvent(ev)

    def mousePressEvent(self, ev):
        self._keyboard = False
        super().mousePressEvent(ev)

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold)   # the same picked or not: never rewraps
        return f

    def _pic_h(self, _width: int = 0) -> int:
        return PIC_H

    def _name_w(self, width: int) -> int:
        return width - 2 * PAD - 2

    def height_for(self, width: int) -> int:
        """How tall the tile is at `width`: its picture, then its name's lines."""
        self.ensurePolished()
        fm = QFontMetrics(self._font())
        lines = len(wrap(self.text(), fm, self._name_w(width), MAX_LINES)) or 1
        return self._pic_h(width) + INSET + PAD + lines * fm.lineSpacing() + PAD

    def sizeHint(self) -> QSize:
        w = max(MIN_W, 150)
        return QSize(w, self.height_for(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(MIN_W, self.height_for(MIN_W))

    def hitButton(self, pos) -> bool:   # picture and name: one target
        return self.rect().contains(pos)

    def paintEvent(self, _ev):
        t = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        on, hover = self.isChecked(), self.underMouse()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["btn_hover"] if hover and not on else t["card_hi"]))
        p.drawRoundedRect(r, RADIUS, RADIUS)
        if on:
            tint = QColor(t["accent"])
            tint.setAlpha(40)
            p.setBrush(tint)
            p.drawRoundedRect(r, RADIUS, RADIUS)

        # the picture, centre-cropped into its rounded box (or a painted wave)
        pic = QRectF(INSET + 1, INSET + 1, self.width() - 2 * INSET - 2,
                     self._pic_h(self.width()) - 2)
        path = QPainterPath()
        path.addRoundedRect(pic, INNER, INNER)
        img = art.image(self.key, self)
        if img is not None:
            p.save()
            p.setClipPath(path)
            dpr = self.devicePixelRatioF()
            scaled = img.scaled(round(pic.width() * dpr), round(pic.height() * dpr),
                                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation)
            sx = (scaled.width() - pic.width() * dpr) / 2
            sy = (scaled.height() - pic.height() * dpr) / 2
            p.drawImage(pic, scaled, QRectF(sx, sy, pic.width() * dpr, pic.height() * dpr))
            p.restore()
        else:
            p.setBrush(QColor(t["inset"]))
            p.drawPath(path)
            size = 28
            pm = icons.icon("wave", "accent" if on else "muted").pixmap(
                QSize(size, size), self.devicePixelRatioF())
            p.drawPixmap(round(pic.center().x() - size / 2),
                         round(pic.center().y() - size / 2), pm)

        # picked: a tick on the picture's corner, on an accent disc (beside the name it
        # took the room a name needs to stay on one line)
        if on:
            d = TICK + 6
            disc = QRectF(pic.right() - d - 3, pic.top() + 3, d, d)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["accent"]))
            p.drawEllipse(disc)
            pm = icons.icon("check", "on_accent").pixmap(QSize(TICK, TICK),
                                                         self.devicePixelRatioF())
            p.drawPixmap(round(disc.center().x() - TICK / 2),
                         round(disc.center().y() - TICK / 2), pm)
        # the name under it
        fm = QFontMetrics(self._font())
        p.setFont(self._font())
        lines = wrap(self.text(), fm, self._name_w(self.width()), MAX_LINES)
        y = pic.bottom() + 1 + PAD
        x = PAD + 2
        p.setPen(QColor(t["text_hi"] if on else t["text"]))
        for line in lines:
            p.drawText(QRectF(x, y, self.width() - x - PAD, fm.lineSpacing()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
            y += fm.lineSpacing()

        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        focus = self._keyboard and self.hasFocus()
        if focus:
            # the keyboard's spot: a ring of its own on the edge (solid: a dotted one
            # read as a stray dashed border, choicetile.py), the pick's ring inside it
            p.setPen(QPen(QColor(t["text_hi"]), 2))
            p.drawRoundedRect(edge, RADIUS, RADIUS)
        if on:   # picked: the accent ring
            inset = 3.5 if focus else 1.5
            p.setPen(QPen(QColor(t["accent"]), 2))
            p.drawRoundedRect(edge.adjusted(inset, inset, -inset, -inset),
                              RADIUS - inset, RADIUS - inset)
        p.end()
