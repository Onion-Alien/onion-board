"""What a test leaves behind, let go of or counted (tests/conftest.py's fixtures use this).
A module of its own: conftest.py is loaded twice in a run where a test file says
`from tests.conftest import ...`, and the second copy's lists would never be emptied."""
import collections
import gc
import itertools
import sys
import weakref
from pathlib import Path

_posted: dict = {}   # each singleShot(0, owner, fn) still to run: its number -> [owner's ref, fn]
_installed = False


def install():
    """PySide (6.11) never lets go of the function given to QTimer.singleShot(0, owner,
    fn) when the owner is deleted before it runs (any other delay is fine). A test's
    window is closed and deleted without going back to the event loop, so nearly every
    one had such a call waiting, and the function kept the whole window (up to 7-9 MB a
    test, with its engine and threads) for the rest of the run. Here Qt gets a stand-in,
    emptied once the owner is gone."""
    global _installed
    if _installed:
        return
    _installed = True
    from PySide6.QtCore import QTimer
    real, numbers = QTimer.singleShot, itertools.count()

    def single_shot(msec, *args):
        if msec != 0 or len(args) != 2 or not callable(args[1]):
            return real(msec, *args)
        n = next(numbers)
        _posted[n] = [weakref.ref(args[0]), args[1]]

        def run():
            if (call := _posted.pop(n, None)) is not None:
                call[1]()
        return real(0, args[0], run)
    QTimer.singleShot = staticmethod(single_shot)


def let_go_of_posted():
    from shiboken6 import isValid
    for n, (ref, _fn) in list(_posted.items()):
        owner = ref()
        if owner is None or not isValid(owner):
            _posted.pop(n, None)
    # ...and what waits for the event loop on an object of the whole process: a worker
    # thread's result for a window (busy.emit), dropdowns to fit again (wheelguard)
    from PySide6.QtCore import QCoreApplication, QEvent
    busy = sys.modules.get("soundboard.ui.kit.busy")
    if busy is not None and busy._carrier is not None and isValid(busy._carrier):
        QCoreApplication.sendPostedEvents(busy._carrier, QEvent.Type.MetaCall.value)
    wheelguard = sys.modules.get("soundboard.ui.kit.wheelguard")
    if wheelguard is not None:
        wheelguard._refit_pending()


def free_windows(windows):
    """Close and delete all of `windows`, also when closing one raises; the first such
    error is raised once they're gone. Stopping there left the main window alive with its
    timers running while its cards without a parent (Discord's, the custom voices) were
    deleted, so every later test failed on "Switch already deleted"."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from shiboken6 import isValid
    first = None
    for w in windows:
        if not isValid(w):   # already gone on the C++ side
            continue
        try:
            w.close()
        except Exception as e:  # noqa: BLE001 - raised below
            if isValid(w):
                first = first or e
        if isValid(w):
            w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    if first is not None:
        raise first


left: list[tuple] = []   # (weakref, class name, test) of what the tests so far made of these
LEFT_MOST, THREADS_MOST = 120, 60   # (a clean run stays well under both)


def left_behind() -> str:
    """What earlier tests in this process left alive or running, when that's a lot: ""
    for a few (the garbage collector comes round every dozen windows or so, and a timer
    may hold a tab's engine for a second or two)."""

    def alive():
        left[:] = [x for x in left if x[0]() is not None]
        return len(left)
    if alive() > LEFT_MOST:
        gc.collect()
        if alive() > LEFT_MOST // 2:
            kinds = collections.Counter(name for _ref, name, _test in left)
            tests = list(dict.fromkeys(test for _ref, _name, test in left))
            left.clear()   # (said once, not by every test after this one)
            return (f"never freed: {dict(kinds)}, from {len(tests)} tests: "
                    + ", ".join(tests[:8]))
    frames = sys._current_frames()
    if len(frames) > THREADS_MOST:
        where = collections.Counter(f"{Path(f.f_code.co_filename).name}:{f.f_code.co_name}"
                                    for f in frames.values())
        return f"{len(frames)} threads still running: {dict(where.most_common(6))}"
    return ""
