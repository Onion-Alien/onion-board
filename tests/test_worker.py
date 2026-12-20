"""ui/worker.run: a thread's answer always comes back, even when the work raises."""
import logging

import pytest
from PySide6.QtCore import QObject, Signal

from soundboard.ui.kit import worker
from tests.conftest import process_events


class _Owner(QObject):
    done = Signal(object, str)
    bare = Signal()


def _answers(owner):
    got = []
    owner.done.connect(lambda value, err: got.append((value, err)))
    return got


def test_the_result_comes_back(qapp):
    o = _Owner()
    got = _answers(o)
    worker.run(lambda: (3, ""), o.done, "t", error=(None, "x"), owner=o)
    assert process_events(qapp, lambda: got)
    assert got == [(3, "")]


def test_a_raising_worker_still_answers_and_logs(qapp, caplog):
    """The bug: a worker that raised never emitted, so the busy flag and button its
    slot clears stayed on until a restart."""
    o = _Owner()
    got = _answers(o)

    def boom():
        raise OSError("no room")
    with caplog.at_level(logging.ERROR, logger=worker.__name__):
        worker.run(boom, o.done, "t", error=lambda e: (None, str(e)), owner=o).join(5)
        assert process_events(qapp, lambda: got)
    assert got == [(None, "no room")]
    assert "t failed" in caplog.text and "no room" in caplog.text


def test_a_signal_without_arguments(qapp):
    o = _Owner()
    got = []
    o.bare.connect(lambda: got.append(1))

    def boom():
        raise ValueError
    worker.run(boom, o.bare, "t", error=(), owner=o)
    assert process_events(qapp, lambda: got)


def test_skip_and_a_deleted_owner_emit_nothing(qapp):
    o = _Owner()
    got = _answers(o)
    worker.run(lambda: worker.SKIP, o.done, "t", error=(None, "")).join(5)
    gone = _Owner()
    late = _answers(gone)
    t = worker.run(lambda: (1, ""), gone.done, "t", error=(None, ""), owner=o)
    t.join(5)
    worker.call(lambda: (2, ""), gone.done, "t", error=(None, ""), owner=_dead())
    process_events(qapp, lambda: False, timeout=0.3)
    assert got == [] and late == [(1, "")]


def _dead():
    o = QObject()
    import shiboken6
    shiboken6.delete(o)
    return o


def test_a_signal_needs_its_error_answer():
    with pytest.raises(TypeError):
        worker.run(lambda: 1, _Owner().done, "t")


def test_start_never_waits_for_the_thread_to_get_going(qapp, monkeypatch):
    """Thread.start waits, with no limit, for the new thread to run: with the whole app
    held up the window froze in it. worker.start hands the work over and goes on."""
    import threading
    import time

    def stuck(self):
        time.sleep(3)
        raise AssertionError("Thread.start was used")
    monkeypatch.setattr(threading.Thread, "start", stuck)
    o = _Owner()
    got = _answers(o)
    names = []
    t0 = time.monotonic()
    worker.start(lambda: names.append(threading.current_thread().name) or (3, ""),
                 o.done, "t-start", error=(None, "x"), owner=o)
    assert time.monotonic() - t0 < 0.5
    assert process_events(qapp, lambda: got)
    assert got == [(3, "")] and names == ["t-start"]


def test_start_answers_a_raise_and_needs_an_error_value(qapp):
    o = _Owner()
    got = _answers(o)

    def boom():
        raise OSError("no room")
    worker.start(boom, o.done, "t", error=lambda e: (None, str(e)), owner=o)
    assert process_events(qapp, lambda: got)
    assert got == [(None, "no room")]
    with pytest.raises(TypeError):
        worker.start(lambda: 1, o.done)


def test_run_never_waits_for_the_thread_to_get_going(qapp, monkeypatch):
    """The window froze 10-30 s in worker.run (the mic helper check, and 30 more): it
    started a Thread, and Thread.start waits with no limit for the new thread to run,
    long on a PC that's swapping. run hands the work over; its Job still joins."""
    import threading
    import time

    def stuck(self):
        time.sleep(3)
        raise AssertionError("Thread.start was used")
    monkeypatch.setattr(threading.Thread, "start", stuck)
    o = _Owner()
    got = _answers(o)
    gate = threading.Event()
    t0 = time.monotonic()
    job = worker.run(lambda: gate.wait(5) and (3, ""), o.done, "t-run",
                     error=(None, "x"), owner=o)
    assert time.monotonic() - t0 < 0.5
    assert job.is_alive()
    gate.set()
    job.join(5)
    assert not job.is_alive()
    assert process_events(qapp, lambda: got)
    assert got == [(3, "")]


def test_an_error_said_to_the_user_is_a_warning(qapp, caplog):
    """A download that failed offline, or a file that isn't a backup, isn't a bug."""
    from soundboard.core.userdata.backup import BackupError
    from soundboard.core.upkeep.updates import UpdateError
    for kind in (BackupError, UpdateError):
        def boom(kind=kind):
            raise kind("It isn't a backup.")
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=worker.__name__):
            worker.call(boom, None, "t")
        assert [r.levelno for r in caplog.records] == [logging.WARNING]
