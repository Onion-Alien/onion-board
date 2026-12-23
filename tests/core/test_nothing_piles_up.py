"""What each test leaves behind goes with it (tests/leftovers.py). Windows, engines and their
threads used to stay for the whole run: gigabytes in each worker, and late in a full run
a test that only loaded a library hit its time limit."""
import gc
import threading
import weakref

import leftovers
from conftest import process_events
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer

from engine.playback.engineparts import DeviceWorker
from soundboard.sounds import library


class Thing:
    pass


def test_a_call_waiting_for_a_deleted_owner_is_let_go(qapp):
    import tests.conftest  # noqa: F401 - conftest's second copy, as in a full run: nothing doubles
    owner, thing = QObject(), Thing()
    ref = weakref.ref(thing)
    QTimer.singleShot(0, owner, lambda thing=thing: None)
    del thing
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(owner, QEvent.Type.DeferredDelete.value)
    leftovers.let_go_of_posted()
    gc.collect()
    assert ref() is None


def test_a_call_whose_owner_is_there_still_runs_once(qapp):
    owner, ran = QObject(), []
    QTimer.singleShot(0, owner, lambda: ran.append(1))
    leftovers.let_go_of_posted()   # (not its owner's end: kept)
    assert process_events(qapp, lambda: ran)
    qapp.processEvents()
    assert ran == [1]


def test_a_stopped_device_thread_does_its_jobs_then_ends():
    w, ran = DeviceWorker("test-devices"), []
    w.run(lambda: ran.append(1))
    w.stop()
    assert w._thread is not None
    w._thread.join(5)
    assert not w._thread.is_alive() and ran == [1]


def test_a_stopped_saver_writes_first_and_a_later_save_still_works(app_dir):
    done = []
    s = library.Saver(library.Config(), done=done.append)
    s.save()
    thread = s._thread
    assert thread is not None
    s.stop()
    thread.join(5)
    assert not thread.is_alive() and done == [True]
    s.save()
    assert s.flush()
    s.stop()
    if (thread := s._thread) is not None:
        thread.join(5)
    assert done == [True, True]


def test_a_pile_is_noticed_and_said_once(monkeypatch):
    monkeypatch.setattr(leftovers, "left", [])
    keep = [Thing() for _ in range(leftovers.LEFT_MOST + 1)]
    leftovers.left.extend((weakref.ref(t), "Thing", "test_x") for t in keep)
    said = leftovers.left_behind()
    assert "Thing" in said and "test_x" in said
    assert leftovers.left_behind() == ""
    go = threading.Event()
    threads = [threading.Thread(target=go.wait, daemon=True)
               for _ in range(leftovers.THREADS_MOST)]
    for t in threads:
        t.start()
    try:
        assert "threads still running" in leftovers.left_behind()
    finally:
        go.set()
        for t in threads:
            t.join(5)
