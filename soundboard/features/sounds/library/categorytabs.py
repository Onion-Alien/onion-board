"""The row of category tabs and the sub-category chips under it: the two widgets
categorycontrol.py fills. A pad can be dragged onto either to go into that category."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QTabBar,
    QToolButton,
    QWidget,
)

from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.pad import PAD_MIME


class SnugTabBar(QTabBar):
    """A tab bar no wider than its tabs. Qt's minimum keeps room for the scroll
    arrows even with one short tab, which left a wide gap before the "+" after it."""

    def minimumSizeHint(self) -> QSize:
        m = super().minimumSizeHint()
        return QSize(min(max(m.width(), self.least), self.sizeHint().width()), m.height())

    least = 0   # the width it keeps (a few tabs) while the controls beside it can give way

    wheel_scrolls = True   # AppStyle's filter leaves the wheel to wheelEvent
    _wheel = 0             # how far it turned since the last step (touchpads send crumbs)

    def wheelEvent(self, e):
        """The wheel does what the < > arrows do: up = back, down = forward. The
        category showing stays. No arrows (every tab fits): the wheel isn't ours."""
        arrows = {b.objectName(): b for b in self.findChildren(QToolButton)}
        back, on = arrows.get("ScrollLeftButton"), arrows.get("ScrollRightButton")
        if back is None or on is None or back.isHidden():
            e.ignore()
            return
        e.accept()   # at either end too, or the page under it would start to move
        turn = e.angleDelta()
        d = turn.y() if abs(turn.y()) >= abs(turn.x()) else turn.x()
        if d * self._wheel < 0:
            self._wheel = 0   # turned round: what was left over doesn't count
        self._wheel += d
        steps = int(self._wheel / 120)
        self._wheel -= steps * 120
        for _i in range(abs(steps)):
            (back if steps > 0 else on).click()   # does nothing at the end (disabled)

    def childEvent(self, e):
        # A dragged tab is drawn twice: by the bar where it's being dragged to, and by
        # a picture of it Qt floats on top (a plain QWidget child). Our tabs have no
        # background, so the picture didn't hide the bar's copy: the name showed doubled.
        super().childEvent(e)
        w = e.child()
        if e.type() == QEvent.Type.ChildAdded and type(w) is QWidget:
            w.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.Paint and obj.parent() is self:
            return True   # the floating picture: the bar's own copy is enough
        return super().eventFilter(obj, e)

    # A pad dragged onto a category's tab puts it in that category (see
    # CategoryControl.move_to_category). All, and the tab already showing, take nothing.
    pad_dropped = Signal(str, str)   # sound id, category name

    def _drop_tab(self, e) -> int:
        """The tab a pad being dragged is over, -1 when it can't be dropped there."""
        if not e.mimeData().hasFormat(PAD_MIME):
            return -1
        i = self.tabAt(e.position().toPoint())
        name = self.tabData(i) if i > 0 else None
        return i if name and i != self.currentIndex() else -1

    def _hover(self, i: int):
        if i != getattr(self, "_drop_i", -1):
            self._drop_i = i
            self.update()

    def dragEnterEvent(self, e):
        self.dragMoveEvent(e)

    def dragMoveEvent(self, e):
        i = self._drop_tab(e)
        self._hover(i)
        if i >= 0:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._hover(-1)

    def dropEvent(self, e):
        i = self._drop_tab(e)
        self._hover(-1)
        if i >= 0:
            self.pad_dropped.emit(bytes(e.mimeData().data(PAD_MIME)).decode(), self.tabData(i))
            e.acceptProposedAction()

    def paintEvent(self, e):
        super().paintEvent(e)
        i = getattr(self, "_drop_i", -1)
        if 0 <= i < self.count():
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            col = QColor(theme.T["accent"])
            fill = QColor(col)
            fill.setAlpha(46)
            p.setBrush(fill)
            p.setPen(QPen(col, 1.5))
            p.drawRoundedRect(QRectF(self.tabRect(i)).adjusted(1, 2, -1, -2), 8, 8)


class SubChip(QPushButton):
    """A subcategory's chip under the tabs. A pad dragged onto it (in "My order", where
    pads drag) goes into that subcategory; the chip showing takes nothing.

    Its name, then how many sounds it has, smaller and lighter. text() is both, for
    screen readers."""

    pad_dropped = Signal(str)   # sound id
    PAD, GAP = 11, 7            # beside the words; between the name and the count

    def __init__(self, name: str, count: int):
        super().__init__(f"{name} {count}".replace("&", "&&"))
        self.name, self.count = name, str(count)
        self._over = False
        self.setAcceptDrops(True)

    def _fonts(self) -> tuple[QFont, QFont]:
        small = QFont(self.font())
        small.setPointSizeF(8.0)
        small.setWeight(QFont.Weight.Normal)
        return self.font(), small

    def _widths(self) -> tuple[int, int]:
        name, small = self._fonts()
        return (QFontMetrics(name).horizontalAdvance(self.name),
                QFontMetrics(small).horizontalAdvance(self.count))

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        a, b = self._widths()
        return QSize(2 * self.PAD + a + self.GAP + b, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _takes(self, e) -> bool:
        return e.mimeData().hasFormat(PAD_MIME) and not self.isChecked()

    def _hover(self, on: bool):
        if on != self._over:
            self._over = on
            self.update()

    def dragEnterEvent(self, e):
        self.dragMoveEvent(e)

    def dragMoveEvent(self, e):
        ok = self._takes(e)
        self._hover(ok)
        if ok:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._hover(False)

    def dropEvent(self, e):
        ok = self._takes(e)
        self._hover(False)
        if ok:
            self.pad_dropped.emit(bytes(e.mimeData().data(PAD_MIME)).decode())
            e.acceptProposedAction()

    def paintEvent(self, e):
        p = QPainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""   # the style sheet's fill and focus ring; the words are drawn here
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, opt, p, self)
        self._paint_words(p, bool(opt.state & QStyle.StateFlag.State_MouseOver))
        if self._over:   # the same mark a category tab shows under a dragged pad
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            col = QColor(theme.T["accent"])
            fill = QColor(col)
            fill.setAlpha(46)
            p.setBrush(fill)
            p.setPen(QPen(col, 1.5))
            r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
            p.drawRoundedRect(r, 8, 8)
        p.end()

    def _paint_words(self, p: QPainter, hover: bool):
        on = self.isChecked()
        name, small = self._fonts()
        a, b = self._widths()
        fm = QFontMetrics(name)
        base = (self.height() + fm.ascent() - fm.descent() + 1) // 2   # one line for both
        side = self.layoutDirection()
        for x, w, font, text, colour in (
                (self.PAD, a, name, self.name,
                 "text_hi" if on else "text" if hover or self._over else "muted"),
                (self.PAD + a + self.GAP, b, small, self.count, "text_hi" if on else "muted")):
            at = QStyle.visualRect(side, self.rect(), QRect(x, 0, w, self.height()))
            p.setFont(font)
            p.setPen(QColor(theme.T[colour]))
            p.drawText(at.x(), base, text)
