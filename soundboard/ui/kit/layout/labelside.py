"""Which side a label's or a text box's words sit on when the app reads right to left (Arabic),
and which way the names in a dropdown are read."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QLabel, QLineEdit,
                               QPlainTextEdit, QStyle, QStyledItemDelegate, QStyleOption, QWidget)

from soundboard.ui.kit.controls.cutcombo import CutCombo, paint_box
from soundboard.ui.kit.plaintext import isolated
from soundboard.ui.kit.wheelguard import on_polish

_A = Qt.AlignmentFlag
_SET = _A.AlignAbsolute | _A.AlignHCenter | _A.AlignJustify


def right_to_left(app: QApplication) -> None:
    """Mirror the whole app, labels and text boxes in Latin letters too. A name in a
    dropdown is still read its own way."""
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    on_polish(keep_side)
    on_polish(keep_names)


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
    """Qt reads all of a dropdown's words right to left in Arabic, a typed name in Latin
    letters too: "Boo (loud)!" was "!Boo (loud)", in the box and in its open list. This has
    dropdown `w`, or the list of one, read each name its own way. Only what's painted
    changes, never the choice's own text. A second call changes nothing."""
    if isinstance(w, QComboBox):
        if not isinstance(w, CutCombo):   # (paints itself, with paint_box too)
            w.installEventFilter(_names_filter())   # once: Qt doesn't add it twice
    elif isinstance(w, QAbstractItemView) and _box_of(w) is not None:
        w.installEventFilter(_names_filter())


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
        # as it opens: Qt gives a list its own row painter after the first polish, and
        # again with a new theme
        if t == QEvent.Type.Show and isinstance(obj, QAbstractItemView) \
                and not isinstance(obj.itemDelegate(), _ListNames):
            box = _box_of(obj)
            if box is not None:
                obj.setItemDelegate(box.findChild(_ListNames) or _ListNames(box))
        return False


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
