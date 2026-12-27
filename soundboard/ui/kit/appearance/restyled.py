"""Sizes worked out from a widget's text, worked out again when its style or font
changes. The window is built with the app's style sheet off (theme.styled_after) and
gets its fonts and padding at the end, so a width or height measured while it's built
would be the plain font's; a theme switch changes them too."""
from __future__ import annotations

import weakref
from collections.abc import Callable, Sequence
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid

_AGAIN = (QEvent.Type.StyleChange, QEvent.Type.FontChange)
# weak: a tab that's turned off takes its measurements with it (each is its widget's
# child, kept alive by it)
_all: weakref.WeakSet[_Again] = weakref.WeakSet()


class _Again(QObject):
    def __init__(self, w: QWidget, fn: Callable[[], None]):
        super().__init__(w)
        self._fn = fn
        self._busy = False   # fn itself may set a font (steady_number): no loop
        w.installEventFilter(self)
        _all.add(self)

    def run(self):
        if not self._busy:
            self._busy = True
            try:
                self._fn()
            finally:
                self._busy = False

    def eventFilter(self, obj, ev):   # noqa: N802 - Qt API
        if ev.type() in _AGAIN:
            self.run()
        return False


def on_restyle(w: QWidget, fn: Callable[[], None]) -> None:
    """Call `fn` again whenever `w`'s style or font changes (not now)."""
    _Again(w, fn)


def again() -> None:
    """Every measurement again, now. After a whole app's sheet goes on: a widget hears
    StyleChange while Qt is still restyling, and some sizes (a label's padding) are
    only right once it has finished."""
    for a in list(_all):
        if qt_valid(a):
            a.run()


# inside held(): (widget, property) -> (its new value, the widgets it restyles)
_waiting: dict[tuple[QWidget, str], tuple[object, Sequence[QWidget]]] | None = None


def look(w: QWidget, name: str, value: object, on: Sequence[QWidget] = ()) -> None:
    """Set a property the style sheet reads on `w` and restyle what follows it (`on`, else
    `w` itself), only if it changes. For a look that never moves anything: inside held()
    it waits until the end."""
    if _waiting is not None:
        _waiting[w, name] = (value, on)
    elif w.property(name) != value:
        w.setProperty(name, value)
        _polish(on or (w,))


def _polish(widgets: Sequence[QWidget]) -> None:
    for w in widgets:
        style = w.style()
        style.unpolish(w)
        style.polish(w)


@contextmanager
def held():
    """Every look() in here takes hold once, at the end, and only where it ended up
    different. The window tries what fits by switching parts back and forth, and restyling
    twenty of the rail's buttons for each try took half of every resize."""
    global _waiting
    if _waiting is not None:   # (the outer one ends it)
        yield
        return
    _waiting = {}
    try:
        yield
    finally:
        waiting, _waiting = _waiting, None
        changed: dict[QWidget, None] = {}   # (each once, in order)
        for (w, name), (value, on) in waiting.items():
            if qt_valid(w) and w.property(name) != value:
                w.setProperty(name, value)
                changed.update(dict.fromkeys(on or (w,)))
        _polish([w for w in changed if qt_valid(w)])


def measured(w: QWidget, fn: Callable[[], None]) -> None:
    """`fn` now, and again whenever `w`'s style or font changes."""
    fn()
    _Again(w, fn)
