"""QTimer.singleShot(0, owner, function) lets go of the function when the owner goes first.

PySide 6.11 keeps that function for good when `owner` is deleted before the call is due,
and with it everything it can reach: a card heading that lined itself up a moment later
left 13 headings of every closed Settings window behind, with their layouts and labels.
It's only the 0 ms call (Qt posts it to the owner, and PySide never hears that it was
thrown away); one with a delay is let go of. About 70 places in the app make one, most in
windows that can close at any moment, so it's put right in one place: `install()` gives
such a call a timer of its own on the owner, which goes when the owner does. It runs at
the same point, in the same order."""
from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QTimer


def install() -> None:
    """Once, before any window is made (uigc.from_start)."""
    native = QTimer.singleShot
    if getattr(native, "_lets_go", False):
        return

    def single_shot(ms, *args):
        if ms == 0 and len(args) == 2 and callable(args[1]):
            owner, call = args
            # (from another thread: a timer can't be made on the owner there)
            if isinstance(owner, QObject) and owner.thread() == QThread.currentThread():
                timer = QTimer(owner, singleShot=True)
                timer.timeout.connect(call)
                timer.timeout.connect(timer.deleteLater)
                timer.start(0)
                return
        native(ms, *args)
    single_shot._lets_go = True
    single_shot.__doc__ = native.__doc__
    QTimer.singleShot = staticmethod(single_shot)
