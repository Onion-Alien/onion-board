"""A delayed call whose owner is deleted first is let go of (soundboard.core.runtime.latercalls)."""
import gc
import threading
import time
import weakref

import pytest
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication

from soundboard.core.runtime import latercalls


class Held:
    """What a closed dialog has in it."""


class Owner(QObject):
    def __init__(self, ran):
        super().__init__()
        self.held, self.ran = Held(), ran

    def later(self):
        self.ran.append(threading.get_ident())


def _delete(o):
    o.deleteLater()
    QApplication.sendPostedEvents(o, QEvent.Type.DeferredDelete)


def _until(done):
    end = time.monotonic() + 10
    while not done() and time.monotonic() < end:
        QApplication.processEvents()


@pytest.mark.parametrize("kind", ["method", "lambda"])
@pytest.mark.parametrize("ms", [0, 30_000])   # (one with a delay never was kept)
def test_a_call_whose_owner_goes_first_is_let_go_of(qapp, kind, ms):
    """PySide keeps the function of QTimer.singleShot(ms, owner, function) for good when the
    owner is deleted before it's due, and with it all of a closed window it can reach."""
    ran = []
    o = Owner(ran)
    held = weakref.ref(o.held)
    QTimer.singleShot(ms, o, o.later if kind == "method" else (lambda o=o: o.later()))
    _delete(o)
    del o
    gc.collect()
    assert held() is None and ran == []


def test_a_call_still_runs_once_and_in_its_turn(qapp):
    ran, o = [], QObject()
    QTimer.singleShot(0, lambda: ran.append("before"))
    QTimer.singleShot(0, o, lambda: ran.append("owned"))
    QTimer.singleShot(0, lambda: ran.append("after"))
    QTimer.singleShot(5, o, lambda: ran.append("delayed"))
    _until(lambda: "delayed" in ran)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert ran == ["before", "owned", "after", "delayed"]
    assert o.findChildren(QTimer) == []   # nothing left on the owner


def test_a_call_from_another_thread_runs_on_the_owners(qapp):
    ran = []
    o = Owner(ran)
    t = threading.Thread(target=lambda: QTimer.singleShot(0, o, o.later))
    t.start()
    t.join()
    _until(lambda: bool(ran))
    assert ran == [threading.get_ident()]


def test_it_is_put_in_once(qapp):
    latercalls.install()
    first = QTimer.singleShot
    latercalls.install()
    assert QTimer.singleShot is first
