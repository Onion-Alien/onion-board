"""Hearing Windows sign out or shut down while there's only the tray icon.

Windows asks each program's top-level windows, and Qt passes it on (commitDataRequest,
then aboutToQuit) only for windows of its own. Opened into the tray, the app has none: the
main window gets a real one the first time it shows, and the tray icon's hidden helper
ignores the question. So Windows just ended the app: nothing was saved, a recording was cut
off, and the next start took it for a run something had killed. An installer closing the app
to update it asks the same way."""
from __future__ import annotations

from PySide6.QtGui import QWindow


def listen() -> QWindow:
    """A window that's never shown, for Windows to ask. Keep it for as long as the app runs."""
    w = QWindow()
    w.setTitle("Onion Board")
    w.create()   # (a real one now: a QWindow has none either until it's shown)
    return w
