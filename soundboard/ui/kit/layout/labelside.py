"""Which side a label's or a text box's words sit on when the app reads right to left (Arabic),
and which way the names in a dropdown, a list, a table or a menu are read."""
from __future__ import annotations

import unicodedata

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QHeaderView, QLabel,
                               QLineEdit, QMenu, QPlainTextEdit, QStyle, QStyledItemDelegate,
                               QStyleOption, QStyleOptionMenuItem, QStylePainter, QWidget,
                               QWidgetAction)

from soundboard.ui.kit import copying
from soundboard.ui.kit.controls.cutcombo import CutCombo, paint_box
from soundboard.ui.kit.plaintext import isolated
from soundboard.ui.kit.wheelguard import on_polish

_A = Qt.AlignmentFlag
DOT = "  ·  "   # between a row's name and its details
_SET = _A.AlignAbsolute | _A.AlignHCenter | _A.AlignJustify


def right_to_left(app: QApplication) -> None:
    """Mirror the whole app, labels and text boxes in Latin letters too. A name in a
    dropdown, a list, a table or a menu is still read its own way."""
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    on_polish(keep_side)
    on_polish(keep_names)
    copying.leave_marks_out()


def keep_side(w: QWidget) -> None:
    """Qt puts a label's or a text box's words on the side their own letters are read from,
    so in Arabic a title or a typed name in Latin letters ("Twitch") sat on the left, away
    from its icon on the right (an empty box's cursor too, away from its hint). This puts
    label or box `w`'s on the app's side whatever they're written in; the words themselves
    are still read, typed and selected their own way. A second call changes nothing."""
    if not isinstance(w, (QLabel, QLineEdit, QPlainTextEdit)) or not w.isRightToLeft():
        return
    if isinstance(w, QPlainTextEdit):
        _keep_long_text(w)
    elif not (at := w.alignment()) & _SET:
        side = _A.AlignLeft if at & _A.AlignRight else _A.AlignRight
        w.setAlignment((at & _A.AlignVertical_Mask) | side | _A.AlignAbsolute)


def _keep_long_text(w: QPlainTextEdit) -> None:
    """Its lines have no side of their own in Qt: always the left, Arabic too. (Lines that
    never wrap, a log of addresses, stay there: they run past the box's edge.)"""
    doc = w.document()
    option = doc.defaultTextOption()
    if w.lineWrapMode() != w.LineWrapMode.NoWrap and not option.alignment() & _A.AlignRight:
        option.setAlignment(_A.AlignRight)
        doc.setDefaultTextOption(option)


def keep_names(w: QWidget) -> None:
    """Qt reads all of a dropdown's, a list's, a table's or a menu's words right to left in
    Arabic, a typed name in Latin letters too: "Boo (loud)!" was "!Boo (loud)". This has `w`
    read each name its own way. Only what's painted changes, never the row's own text. A list
    that paints its own rows does it there (plaintext.painted). A second call changes nothing."""
    if isinstance(w, QComboBox):
        if not isinstance(w, CutCombo):   # (paints itself, with paint_box too)
            w.installEventFilter(_names_filter())   # once: Qt doesn't add it twice
    elif isinstance(w, QMenu):
        w.installEventFilter(_names_filter())
    elif isinstance(w, QAbstractItemView) and not isinstance(w, QHeaderView):
        if _box_of(w) is not None:
            w.installEventFilter(_names_filter())
        elif type(w.itemDelegate()) is QStyledItemDelegate:   # (Qt's own: no painter given)
            w.setItemDelegate(_RowNames(w))


def _box_of(view: QWidget) -> QComboBox | None:
    """The dropdown `view` is the open list of."""
    frame = view.parent()   # (between them: the list's own little window)
    box = frame.parent() if frame is not None else None
    return box if isinstance(box, QComboBox) else None


class _NamesFilter(QObject):
    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.Paint and isinstance(obj, QComboBox):
            if obj.isEditable() or not obj.isRightToLeft():
                return False
            paint_box(obj)
            return True
        if t == QEvent.Type.Paint and isinstance(obj, QMenu):
            if not obj.isRightToLeft():
                return False
            obj.event(ev)   # (Qt's own painting, then the names over it)
            _paint_names(obj)
            return True
        # as it opens: Qt gives a list its own row painter after the first polish, and
        # again with a new theme
        if t == QEvent.Type.Show and isinstance(obj, QAbstractItemView) \
                and not isinstance(obj.itemDelegate(), _ListNames):
            box = _box_of(obj)
            if box is not None:
                obj.setItemDelegate(box.findChild(_ListNames) or _ListNames(box))
        return False


def _paint_names(menu: QMenu) -> None:
    """The rows of `menu` that Qt read the wrong way, painted again."""
    p = QStylePainter(menu)
    style = menu.style()
    p.setClipRect(_rows_room(menu))
    for act in menu.actions():
        if act.isSeparator() or not act.isVisible() or isinstance(act, QWidgetAction) \
                or _reads_rtl(act.text()):
            continue
        rect = menu.actionGeometry(act)
        if not rect.intersects(menu.rect()):
            continue
        p.save()
        p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        back = QStyleOption()
        back.initFrom(menu)
        p.fillRect(rect, back.palette.window())
        p.drawPrimitive(QStyle.PrimitiveElement.PE_PanelMenu, back)
        row = QStyleOptionMenuItem()
        menu.initStyleOption(row, act)
        row.rect = rect
        name, tab, key = row.text.partition("\t")
        row.text = isolated(name) + tab + key
        style.drawControl(QStyle.ControlElement.CE_MenuItem, row, p, menu)
        p.restore()


def _rows_room(menu: QMenu) -> QRect:
    """Where `menu`'s rows show: not under the arrows of one that scrolls."""
    room, style = menu.rect(), menu.style()
    rows = [menu.actionGeometry(a) for a in menu.actions() if a.isVisible()]
    size = QStyle.PixelMetric
    arrow = sum(style.pixelMetric(m, None, menu) for m in (
        size.PM_MenuPanelWidth, size.PM_MenuVMargin, size.PM_MenuScrollerHeight))
    pad = menu.contentsMargins()
    if rows and rows[0].top() < 0:
        room.setTop(pad.top() + arrow)
    if rows and max(r.bottom() for r in rows) > room.bottom():
        room.setBottom(menu.height() - pad.bottom() - arrow - 1)
    return room


def _reads_rtl(text: str) -> bool:
    """`text`'s first letter is one that reads right to left: Qt has it right already."""
    ways = (unicodedata.bidirectional(c) for c in text)
    return next((w for w in ways if w in ("L", "R", "AL")), "L") != "L"


class _RowNames(QStyledItemDelegate):
    """The rows of a list or a table with no painter of its own. A name and what's after
    it ("Boo!  ·  Fun") are each read their own way, the name still first, on the right."""

    def displayText(self, value, locale):
        text = super().displayText(value, locale)
        return DOT.join(isolated(part) for part in text.split(DOT)) if text else text


class _ListNames(QStyledItemDelegate):
    """An open dropdown's rows. The combo's own child: made for its list, which only Qt
    holds, it was forgotten with the list's Python side."""

    def __init__(self, box: QComboBox):
        super().__init__(box)
        self._box = box

    def displayText(self, value, locale):
        text = super().displayText(value, locale)
        return isolated(text) if text else text

    def paint(self, painter, option, index):
        if not _is_line(index):
            super().paint(painter, option, index)
            return
        rect = QRect(option.rect)   # (between groups: as Qt's own delegate for dropdowns)
        if isinstance(option.widget, QAbstractItemView):
            rect.setWidth(option.widget.viewport().width())
        line = QStyleOption()
        line.rect = rect
        box = self._box
        box.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorToolBarSeparator, line,
                                  painter, box)

    def sizeHint(self, option, index):
        if not _is_line(index):
            return super().sizeHint(option, index)
        box = self._box
        px = box.style().pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, None, box)
        return QSize(px, px)


def _is_line(index) -> bool:
    return index.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "separator"


_filter: _NamesFilter | None = None


def _names_filter() -> _NamesFilter:
    global _filter
    if _filter is None:
        _filter = _NamesFilter()
    return _filter
