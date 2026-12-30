"""The list beside the canvas in the overlay editor's Layout tab: everything that can be on the
overlay, with a tick on what is. Click one to add it (or drag it onto the overlay), and its
tick to take it off again."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.ui.kit.panels.panellayouts import LIST_GAP
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.features.sounds.overlays.overlaylayout import EXTRAS, PLACED, TILES

NAMES = {
    TILES: _("Sound tiles"), "switcher": _("Preset name and arrows"),
    "page": _("Category and page"), "flip": _("Page keys"), "bars": _("Colour bars"),
    "badges": _("Key numbers"), "names": _("Sound names"), "pictures": _("Sound pictures"),
    "empty": _("Empty tiles"), "pause": _("Pause"), "stop": _("Stop all"),
    "category": _("Category key"), "close": _("How to close it"), "live": _("Live"),
    "mic": _("Mic"), "voice": _("Voice"), "background": _("Background"),
    **{part: words for part, (__, words, __, __) in EXTRAS.items()}}
ICONS = {TILES: "sounds", "switcher": "layers", "page": "tag", "flip": "keyboard",
         "bars": "palette", "badges": "keyboard", "names": "rename", "pictures": "image",
         "empty": "empty_tile", "pause": "pause", "stop": "stop_all", "category": "keyboard",
         "close": "info", "live": "live", "mic": "mic", "voice": "voice",
         "background": "layers", **{part: icon for part, (icon, *__) in EXTRAS.items()}}
GROUPS = ((_("Buttons"), ("pause", "stop", "live", "mic", "voice", *EXTRAS)),
          (_("Sounds"), (TILES, "names", "pictures", "badges", "bars", "empty")),
          (_("The rest"), ("background", "switcher", "page", "flip", "category", "close")))
MOVED = (TILES, *PLACED, *EXTRAS)      # what can be picked on the canvas
ROW_H = 32


class Piece(QCheckBox):
    """One row: icon, name, and a tick (on the overlay) or a plus (not)."""
    pressed_on = Signal(str)          # clicked: pick it, or add it
    pulled = Signal(str, QPointF)     # dragged off the list, to here on the screen
    let_go = Signal(QPointF)

    def __init__(self, part: str):
        super().__init__()
        self.part, self.picked = part, False
        self._press: QPoint | None = None
        self._pulling = False
        self.setAccessibleName(NAMES[part])
        self.setFixedHeight(ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(170, ROW_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(110, ROW_H)

    def hitButton(self, pos) -> bool:  # noqa: N802 - Qt
        return self.rect().contains(pos)

    def nextCheckState(self):  # noqa: N802 - Qt: the card ticks it, once it's so
        pass

    def _on_tick(self, at: QPoint) -> bool:
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        return at.x() < 34 if rtl else at.x() > self.width() - 34

    # a click on a row that's on picks it on the canvas; its tick (or Space) takes it off
    def mousePressEvent(self, e):  # noqa: N802 - Qt
        super().mousePressEvent(e)
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.position().toPoint()

    def mouseMoveEvent(self, e):  # noqa: N802 - Qt
        if self._press is not None and self.part in MOVED and not self.isChecked() \
                and (self._pulling or (e.position().toPoint()
                                       - self._press).manhattanLength() > 8):
            self._pulling = True
            self.setDown(False)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.pulled.emit(self.part, e.globalPosition())
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802 - Qt
        press, self._press = self._press, None
        if self._pulling:
            self._pulling = False
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setDown(False)
            self.let_go.emit(e.globalPosition())
            return
        if press is not None and self.rect().contains(e.position().toPoint()) \
                and self.isChecked() and self.part in MOVED and not self._on_tick(press):
            self.setDown(False)
            self.pressed_on.emit(self.part)
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):  # noqa: N802 - Qt
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.part in MOVED:
            self.pressed_on.emit(self.part)
            return
        super().keyPressEvent(e)

    def paintEvent(self, e):  # noqa: N802 - Qt
        T, on = theme.T, self.isChecked()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        if self.picked:
            wash = QColor(T["accent"])
            wash.setAlpha(46)
            p.setBrush(wash)
            p.drawRoundedRect(r, 7, 7)
        # (Qt can go on saying a row is under the mouse once the list has moved)
        elif self.underMouse() and self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            p.setBrush(QColor(T["btn_hover"]))
            p.drawRoundedRect(r, 7, 7)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft

        def at(x: float, w: float) -> QRectF:
            return QRectF(self.width() - x - w if rtl else x, 0, w, self.height())
        dpr, mid = self.devicePixelRatioF(), self.height() / 2
        pic = at(9, 16)
        pm = icons.pixmap(ICONS[self.part], round(16 * dpr), T["text" if on else "muted"])
        p.drawPixmap(QRectF(pic.x(), mid - 8, 16, 16), pm, QRectF(pm.rect()))
        words = at(33, self.width() - 33 - 32)
        p.setFont(self.font())
        p.setPen(QColor(T["text_hi" if on else "text"]))
        # (left: Qt mirrors it itself)
        p.drawText(words, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(NAMES[self.part], Qt.TextElideMode.ElideRight,
                                              int(words.width())))
        tick = at(self.width() - 27, 18)
        tick = QRectF(tick.x(), mid - 9, 18, 18)
        if on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["accent"]))
            p.drawEllipse(tick)
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor(T["on_accent"]), 1.9)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPolyline(QPolygonF([tick.topLeft() + QPointF(*q)
                                      for q in ((5.2, 9.3), (7.9, 12), (12.8, 6.4))]))
        else:
            pm = icons.pixmap("plus", round(16 * dpr), T["muted"])
            p.drawPixmap(tick.adjusted(1, 1, -1, -1), pm, QRectF(pm.rect()))
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(T["accent"]), 1.5))
            p.drawRoundedRect(r, 7, 7)
        p.end()

    def show_as(self, on: bool, picked: bool):
        if (on, picked) != (self.isChecked(), self.picked):
            self.setChecked(on)
            self.picked = picked
            self.update()


class Pieces(QFrame):
    """The whole list. `toggled(piece)`: add it or take it off."""
    toggled = Signal(str)
    chosen = Signal(str)
    pulled = Signal(str, QPointF)
    let_go = Signal(QPointF)

    def __init__(self):
        super().__init__()
        self.setObjectName("setcard")
        self.box = box = QVBoxLayout(self)
        box.setContentsMargins(8, 12, 8, 12)
        box.setSpacing(12)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(sided(page, 0, 0, LIST_GAP, 0))
        v.setSpacing(0)
        self.rows: dict[str, Piece] = {}
        self.heads: list[tuple[QWidget, tuple[str, ...]]] = []
        for i, (title, parts) in enumerate(GROUPS):
            head = hint_label(title)
            head.setContentsMargins(sided(head, 9, 10 if i else 2, 0, 4))
            v.addWidget(head)
            self.heads.append((head, parts))
            for part in parts:
                row = self.rows[part] = Piece(part)
                row.clicked.connect(lambda __=False, x=part: self.toggled.emit(x))
                row.pressed_on.connect(self.chosen)
                row.pulled.connect(self.pulled)
                row.let_go.connect(self.let_go)
                v.addWidget(row)
        v.addStretch(1)
        self.area.setWidget(page)
        box.addWidget(self.area)

    def add_head(self, head: QWidget):
        """Something over the list."""
        self.box.insertWidget(0, head)

    def add_foot(self, *buttons: QWidget):
        """Buttons under the list, sharing its width."""
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(8)
        for b in buttons:
            row.addWidget(b, 1)
        self.box.addLayout(row)

    def show_pieces(self, on: set[str], there: set[str], picked: str):
        """Tick `on`; only what's in `there` can show anything now (a page's keys need a
        second page), the others aren't listed."""
        for part, row in self.rows.items():
            row.setVisible(part in there)
            row.show_as(part in on, part == picked)

    def reveal(self, part: str):
        """Scroll to `part`'s row; for the sounds' cards to everything that's about them."""
        row = self.rows.get(part)
        if row is None or not row.isVisible() or row.underMouse():
            return   # (a row that was clicked stays under the mouse)
        self.box.activate()   # (what's over the list may just have got taller)
        if part == TILES:
            head, parts = next((h, p) for h, p in self.heads if TILES in p)
            self.area.ensureWidgetVisible([self.rows[p] for p in parts
                                           if self.rows[p].isVisible()][-1], 0, 0)
            self.area.ensureWidgetVisible(head, 0, 0)
            return
        self.area.ensureWidgetVisible(row, 0, ROW_H)
