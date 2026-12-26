"""pollthread: a timer's repeated look-up runs on one thread kept for it, never a new
thread each time (the UI thread waited in Thread.start: 2.0.4's freezes)."""
import _thread
import threading

import pytest

from engine.mic import voicesdk
from soundboard.core.runtime import pollthread
from soundboard.core.runtime.pollthread import PollThread
from soundboard.online.services.micreport import _spawn as mic_spawn   # (conftest's is a no-op)
from soundboard.ui.kit import worker


def test_every_job_runs_in_order_on_one_thread():
    poll, done, ran = PollThread("test-poll"), threading.Event(), []
    for i in range(5):
        poll.run(lambda i=i: ran.append((i, threading.current_thread())))
    poll.run(done.set)
    assert done.wait(5)
    assert [i for i, _t in ran] == [0, 1, 2, 3, 4]
    threads = {t for _i, t in ran}
    assert len(threads) == 1 and threading.main_thread() not in threads
    assert next(iter(threads)).name == "test-poll"
    poll.stop()


def test_a_failing_job_never_stops_the_next(caplog):
    poll, done = PollThread("test-poll"), threading.Event()
    poll.run(lambda: 1 / 0)
    poll.run(done.set)
    assert done.wait(5)
    assert "test-poll failed" in caplog.text
    poll.stop()


def test_once_stopped_its_thread_ends_and_new_jobs_are_dropped():
    poll, done, ran = PollThread("test-poll"), threading.Event(), []
    poll.run(done.set)
    assert done.wait(5)
    thread = poll._thread
    assert thread is not None
    poll.stop()
    thread.join(5)
    assert not thread.is_alive()
    poll.run(lambda: ran.append(1))
    assert poll._thread is thread and not ran


def test_the_first_start_never_waits_for_the_thread_to_get_going(monkeypatch):
    """A freeze report: the window stuck 30 s to 2 min in the device thread's first
    start, from a UI tick, on a PC short of memory. Thread.start waits with no limit
    for the new thread to run; the app's long-lived threads start without waiting."""
    import time

    from engine.playback import devicelist
    from engine.playback.engineparts import DeviceWorker

    def stuck(self):
        time.sleep(3)
        raise AssertionError("Thread.start was used")
    monkeypatch.setattr(threading.Thread, "start", stuck)
    ran, done = [], threading.Event()
    t0 = time.monotonic()
    poll = PollThread("test-poll")
    poll.run(lambda: ran.append("poll"))
    devices = DeviceWorker("test-devices")
    devices.run(lambda: ran.append("devices") or 1, lambda _r: done.set())
    answered, value = devicelist._Asker().ask(lambda: "list")
    assert time.monotonic() - t0 < 2
    assert answered and value == "list"
    assert done.wait(5) and "devices" in ran
    poll.stop()
    poll._thread.join(5)
    assert "poll" in ran and not poll._thread.is_alive()


@pytest.fixture
def no_memory(monkeypatch):
    """Windows refuses the next `left[0]` new threads, as when its memory has run out."""
    from soundboard.core.diagnostics import applog
    left, said, real = [1], [], _thread.start_new_thread

    def start(*a):
        if left[0] > 0:
            left[0] -= 1
            raise RuntimeError("can't start new thread")
        return real(*a)
    monkeypatch.setattr(_thread, "start_new_thread", start)
    monkeypatch.setattr(applog, "report", lambda e, where="": said.append((str(e), where)))
    monkeypatch.setattr(pollthread, "_waiting", [], raising=False)
    left.append(said)
    return left


def test_a_refused_thread_does_its_job_once_there_is_memory_again(no_memory):
    """Two PCs: "can't start new thread" for a second, from the window's timers. The timer
    had noted "being asked" and never asked again: what others hear stayed on the cable
    after the mic effect came back, until the app restarted."""
    from engine.playback.engineparts import DeviceWorker
    no_memory[0] = 3
    ran, done, got = [], threading.Event(), threading.Event()
    poll, devices = PollThread("test-poll"), DeviceWorker("test-devices")
    poll.run(lambda: ran.append(1))
    poll.run(done.set)
    devices.run(lambda: "opened", lambda r: r == "opened" and got.set())
    assert no_memory[1] == [("can't start new thread", "background task 'test-poll'")] * 2 + [
        ("can't start new thread", "background task 'test-devices'")]
    assert not done.wait(0.05)
    pollthread.try_again()   # (the window's tick)
    assert done.wait(5) and got.wait(5) and ran == [1]
    first = poll._thread
    pollthread.try_again()   # nothing waits any more
    assert poll._thread is first and pollthread._waiting == []
    poll.stop()
    devices.stop()


def test_still_no_memory_at_the_next_tick_is_tried_again(no_memory):
    no_memory[0] = 3
    poll, done = PollThread("test-poll"), threading.Event()
    poll.run(done.set)
    pollthread.try_again()
    pollthread.try_again()
    assert not done.wait(0.05) and len(pollthread._waiting) == 1
    pollthread.try_again()
    assert done.wait(5)
    poll.stop()


def test_the_device_list_is_asked_again_after_a_refused_thread(no_memory):
    """Its one open question was never answered, so every later one got the old list."""
    from engine.playback import devicelist
    asker = devicelist._Asker()
    assert asker.ask(lambda: "list") == (False, None)
    pollthread.try_again()
    assert asker._open.wait(5)
    assert asker.ask(lambda: "list") == (True, "list")


def test_a_window_action_that_got_no_thread_hears_that_it_failed(qapp, no_memory):
    """worker.run promises its busy button is always let go."""
    from conftest import process_events
    from PySide6.QtCore import QObject, Signal

    from soundboard.ui.kit import worker

    class Asker(QObject):
        got = Signal(str)
    a, got = Asker(), []
    a.got.connect(got.append)
    job = worker.run(lambda: "ok", a.got, "test-job", error="failed")
    assert process_events(qapp, lambda: got) and got == ["failed"] and not job.is_alive()


def test_a_thread_that_is_over_leaves_nothing_in_python():
    """Python 3.12 (from source) kept a stand-in Thread, and its Windows handle, for every
    background job that was over: one more for each sound played."""
    import time

    class Look(voicesdk._Kept):
        IDLE_EXIT_S = 0.01

        def _look_bg(self, want):
            want()
    for what, go in {"start": lambda f: pollthread.start(f, "test-over"),
                     "worker": lambda f: worker._spawn(f, (), {}, "test-over"),
                     "mic-log": mic_spawn,
                     "voicesdk": lambda f: Look()._kick(f)}.items():
        seen, ran = [], threading.Semaphore(0)

        def job(seen=seen, ran=ran):
            seen.append(threading.current_thread())   # (what each line in the log does)
            ran.release()
        for _ in range(5):
            go(job)
            assert ran.acquire(timeout=5), what
        end = time.monotonic() + 5
        while set(seen) & set(threading.enumerate()) and time.monotonic() < end:
            time.sleep(0.01)
        assert not set(seen) & set(threading.enumerate()), what
