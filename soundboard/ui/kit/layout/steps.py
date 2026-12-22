"""A widget made a piece at a time: its making is a generator that yields between pieces,
so whoever drives it can let the window paint in between (a tab's first open,
TabControl.load_tab: its loading circle keeps turning). Driven all at once, it's the
same as a plain constructor. A piece that yields WAITING has nothing to do until
something on its way comes in (a thread's answer, a timer's steps): the driver comes back
a little later instead of asking again at once."""
from __future__ import annotations

import time
from collections.abc import Generator
from typing import Any

from PySide6.QtWidgets import QWidget
from shiboken6 import isValid as qt_valid


WAITING = object()


def run_for(gen: Generator, seconds: float) -> object:
    """Run pieces of `gen` for about `seconds`: True once it's all made, WAITING when
    there's nothing to do until something comes in, False when there's more to do."""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        try:
            if next(gen) is WAITING:
                return WAITING
        except StopIteration:
            return True
    return False


def finish[T](gen: Generator[Any, Any, T]) -> T:
    """Run `gen` to its end now; what it returns."""
    while True:
        try:
            next(gen)
        except StopIteration as done:
            return done.value


def finish_making(gen: Generator) -> None:
    """Run `gen` now up to where it would wait (WAITING) or its end, then let it go:
    what's waited for isn't needed now (a tab wanted at once: it comes on as it is)."""
    while True:
        try:
            if next(gen) is WAITING:
                gen.close()
                return
        except StopIteration:
            return


def polish_steps(top: QWidget) -> Generator[None]:
    """Style `top` and everything in it now, one widget a piece, the innermost first (Qt
    does it all in one go the first time it's shown). The app runs on between pieces:
    a widget freed meanwhile (a list on the page filled again drops its old rows) is
    passed over, it needs no styling; touching it raised "already deleted". One added
    meanwhile is styled when it's shown."""
    for w in reversed(top.findChildren(QWidget)):
        if qt_valid(w):
            w.ensurePolished()
        yield
    top.ensurePolished()
