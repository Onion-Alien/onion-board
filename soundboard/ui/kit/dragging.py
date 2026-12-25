"""Runs a drag (a pad, a program's card, a tile) so it can't take the app down.

QDrag.exec() only comes back once the mouse button is let go. The app goes on meanwhile:
a program that closes takes its card away, a board is filled again, the app is asked to
quit. Qt doesn't expect the dragged widget or its window to go in the middle of that: it
goes on using the QDrag that went with its widget, and tells a window that's gone that
the button was let go. Both ended the app with an access violation.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

from soundboard.core.diagnostics import hangwatch


class _CloseLater(QObject):
    """The dragged widget's window asked to close: the drag ends first, then it closes."""

    def __init__(self):
        super().__init__()
        self.asked = False

    def eventFilter(self, _window, event):
        if event.type() != QEvent.Type.Close:
            return False
        self.asked = True
        event.ignore()
        QDrag.cancel()
        return True


def run(drag: QDrag, source: QWidget) -> None:
    """Drag `drag` (made with `source`, which it's dragged from) to where it's dropped.
    `source` may be gone when this returns."""
    # not its widget's child any more: deleted with it, Windows' drag was left with nothing
    drag.setParent(QCoreApplication.instance())
    source.destroyed.connect(QDrag.cancel, Qt.ConnectionType.DirectConnection)
    window, later = source.window(), _CloseLater()
    window.installEventFilter(later)
    try:
        with hangwatch.dragging():   # a held drag isn't a freeze
            drag.exec(Qt.DropAction.MoveAction)
    finally:
        if qt_valid(source):
            source.destroyed.disconnect(QDrag.cancel)
        if qt_valid(window):
            window.removeEventFilter(later)
            if later.asked:
                QTimer.singleShot(0, window, window.close)
