"""A widget made a piece at a time: its making is a generator that yields between pieces,
so whoever drives it can let the window paint in between (a tab's first open,
TabControl.load_tab: its loading circle keeps turning). Driven all at once, it's the
same as a plain constructor."""
from __future__ import annotations

from collections.abc import Generator
from typing import Any


def finish[T](gen: Generator[Any, Any, T]) -> T:
    """Run `gen` to its end now; what it returns."""
    while True:
        try:
            next(gen)
        except StopIteration as done:
            return done.value
