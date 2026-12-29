"""Which side a label's words sit on when the app reads right to left (Arabic)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from soundboard.ui.kit.wheelguard import on_polish

_A = Qt.AlignmentFlag
_SET = _A.AlignAbsolute | _A.AlignHCenter | _A.AlignJustify


def right_to_left(app: QApplication) -> None:
    """Mirror the whole app, labels in Latin letters too."""
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    on_polish(keep_side)


def keep_side(w: QWidget) -> None:
    """Qt puts a label's words on the side their own letters are read from, so in Arabic a
    title in Latin letters ("Twitch") sat on the left, away from its icon on the right.
    This puts label `w`'s on the app's side whatever they're written in; the words
    themselves are still read their own way. A second call changes nothing."""
    if isinstance(w, QLabel) and w.isRightToLeft() and not (at := w.alignment()) & _SET:
        side = _A.AlignLeft if at & _A.AlignRight else _A.AlignRight
        w.setAlignment((at & _A.AlignVertical_Mask) | side | _A.AlignAbsolute)
