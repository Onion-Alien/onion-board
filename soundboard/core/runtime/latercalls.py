"""QTimer.singleShot(0, owner, function) lets go of the function when the owner goes first.

PySide 6.11 keeps that function for good when `owner` is deleted before the call is due,
and with it everything it can reach: a card heading that lined itself up a moment later
left 13 headings of every closed Settings window behind, with their layouts and labels.
It's only the 0 ms call (Qt posts it to the owner, and PySide never hears that it was
thrown away); one with a delay is let go of. About 70 places in the app make one, most in
windows that can close at any moment, so it's put right in one place: `install()` keeps
the function here instead, till it runs or its owner is deleted, and Qt gets only its
number. Qt still posts it, so it runs exactly when it did. (A timer on the owner did it
too, but ran after the owner's other events: lists were measured too late.)"""
from __future__ import annotations

import itertools
from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, QTimer

_waiting: dict[int, Callable[[], object]] = {}   # by number, till it runs or its owner goes
_numbers = itertools.count()


def install() -> None:
    """Once, before any window is made (uigc.from_start)."""
    native = QTimer.singleShot
    if getattr(native, "_lets_go", False):
        return

    def single_shot(ms, *args):
        if ms == 0 and len(args) == 2 and callable(args[1]):
            owner, call = args
            # (from another thread: Qt's own, the owner could go while it's noted down)
            if isinstance(owner, QObject) and owner.thread() == QThread.currentThread():
                n = next(_numbers)
                _waiting[n] = call
                gone = owner.destroyed.connect(lambda *_: _waiting.pop(n, None))

                def run():
                    QObject.disconnect(gone)
                    _waiting.pop(n)()
                native(0, owner, run)
                return
        native(ms, *args)
    single_shot._lets_go = True
    single_shot.__doc__ = native.__doc__
    QTimer.singleShot = staticmethod(single_shot)
