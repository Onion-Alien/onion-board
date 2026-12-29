"""Which side a label's or a text box's words sit on when the app reads right to left (Arabic)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QWidget

from soundboard.ui.kit.wheelguard import on_polish

_A = Qt.AlignmentFlag
_SET = _A.AlignAbsolute | _A.AlignHCenter | _A.AlignJustify


def right_to_left(app: QApplication) -> None:
    """Mirror the whole app, labels and text boxes in Latin letters too."""
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    on_polish(keep_side)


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
