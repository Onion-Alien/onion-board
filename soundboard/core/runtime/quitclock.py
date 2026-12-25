"""One time limit for everything a quit waits for only to be polite.

Each closing step (Tor, the radio, a sound device, the add-ons...) has a limit of its own
for something that doesn't answer. One after another they added up to well over a minute
with the window already gone, and people ended the app in Task Manager. While a quit runs
(`running`), those limits come out of one shared QUIT_S: `left(5.0)` is 5 s as always, but
during a quit never more than what's left of it. Once it's used up each step still gets a
moment (`least`), so the ones that do answer finish properly.

A quit Task Manager asked for (`hurry`) has none of it: an app still there about 0.4 s
after End task is paused for seconds while Windows writes a report on it, and it's still in
the list meanwhile, to be ended for good. So each wait only gets its moment.

Not for waits that keep the user's files or settings whole (a file being replaced, sounds
on their way to the bin, config.json): those take as long as they need."""
from __future__ import annotations

import contextlib
import time

QUIT_S = 3.0     # all the polite waits of one quit together
LEAST_S = 0.05   # what a wait still gets once that's used up

_end: float | None = None   # when it's used up (time.monotonic), None: not quitting
_hurry = False


def hurry():
    """The next quit has no time to wait for anything (before `running`)."""
    global _hurry
    _hurry = True


def hurried() -> bool:
    return _hurry


@contextlib.contextmanager
def running():
    """The app is quitting, for as long as this is open."""
    global _end, _hurry
    _end = time.monotonic() + (0.0 if _hurry else QUIT_S)
    try:
        yield
    finally:
        _end, _hurry = None, False


def quitting() -> bool:
    return _end is not None


def left(most: float, least: float = LEAST_S) -> float:
    """How long to wait for something that normally gets up to `most` seconds."""
    end = _end
    if end is None:
        return most
    return min(most, max(least, end - time.monotonic()))
