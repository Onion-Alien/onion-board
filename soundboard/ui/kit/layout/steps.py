"""A widget made a piece at a time: its making is a generator that yields between pieces,
so whoever drives it can let the window paint in between (a tab's first open,
TabControl.load_tab: its loading circle keeps turning). Driven all at once, it's the
same as a plain constructor. A piece that yields WAITING has nothing to do until
something on its way comes in (a thread's answer, a timer's steps): the driver comes back
a little later instead of asking again at once."""
from __future__ import annotations

from collections.abc import Generator
from typing import Any


WAITING = object()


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
