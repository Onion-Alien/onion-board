"""A frozen UI thread gets its stack logged, once per freeze."""
import logging
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent

from soundboard.core.diagnostics.hangwatch import HangWatch
from conftest import process_events, real_pc_timing

# Long enough that a busy machine (the full suite on every core) or another test's
# leftover events can't pass for a freeze; the freeze below is twice as long.
HANG_S = 1.0


def frozen_in_a_long_wait(hw, seconds, cap=10.0, reports=1):
    """Block the UI thread for `seconds`, and on past that until the watch has
    reported (a loaded CI runner can starve its thread well past the freeze):
    `reports` in all, so 2 for a test's second freeze."""
    time.sleep(seconds)
    end = time.monotonic() + cap
    while hw.reports < reports and time.monotonic() < end:
        time.sleep(0.05)


def settle(qapp):
    """Run what earlier tests left queued (deletes, timers) before the watch starts:
    tearing down a big widget can keep the UI thread busy long enough to count."""
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()


def beat_for(qapp, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.05)


def test_a_frozen_window_logs_what_it_was_doing_once(qapp, caplog, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    caplog.set_level(logging.WARNING, logger="soundboard.core.diagnostics.hangwatch")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)      # the UI thread blocks: no beats
        assert hw.reports == 1
        assert "frozen_in_a_long_wait" in caplog.text
        assert hw.saved.parent == tmp_path / applog.REPORTS_DIR
        assert "froze for" in hw.saved.read_text(encoding="utf-8")
        assert "frozen_in_a_long_wait" in hw.saved.read_text(encoding="utf-8")
        assert "Lasted:   still frozen" in hw.saved.read_text(encoding="utf-8")
        beat_for(qapp, HANG_S)                     # beating again: no new report
        assert hw.reports == 1
        # ...and the report says how long it lasted in all
        assert re.search(r"^Lasted:   \d+ s$", hw.saved.read_text(encoding="utf-8"), re.M)
    finally:
        hw.stop()


@pytest.fixture
def app_switch():
    """Python's lock handed over as often as in the app (app.SWITCH_S, on its 1 ms
    timer): there, a thread running Python can't keep it from the watch for long, so a
    watch kept waiting means a native call held it."""
    from soundboard.core import app
    old = sys.getswitchinterval()
    sys.setswitchinterval(app.SWITCH_S)
    on = app.fine_timer()
    yield
    sys.setswitchinterval(old)
    if on:
        import ctypes
        ctypes.windll.winmm.timeEndPeriod(1)


@pytest.fixture
def spinning_switch(app_switch):
    """Python's lock handed over every 0.5 ms (the app's was, once): under Windows' 1 ms
    wait, a thread waiting for the lock spins a core."""
    sys.setswitchinterval(0.0005)
    yield


@pytest.mark.skipif(sys.platform != "win32", reason="thread CPU times are read on Windows")
def test_a_freeze_report_says_how_busy_each_thread_was(qapp, tmp_path, monkeypatch,
                                                       app_switch):
    """A window asleep (waiting) uses no CPU; a thread spinning uses a whole core, and
    as it runs its own Python, it isn't taken for one waiting for Python's lock."""
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    go = threading.Event()

    def spinning_worker():
        while not go.is_set():
            sum(range(1000))
    worker = threading.Thread(target=spinning_worker, name="spinner", daemon=True)
    worker.start()
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
        assert int(re.search(r"^Window CPU: (\d+)%", text, re.M).group(1)) < 30
        assert int(re.search(r'^Thread "spinner" \(\d+\), (\d+)% CPU:', text,
                             re.M).group(1)) >= 30
        assert "Python's lock" not in text   # running its own Python: not waiting
    finally:
        hw.stop()
        go.set()
        worker.join()


@real_pc_timing
@pytest.mark.skipif(sys.platform != "win32", reason="thread CPU times are read on Windows")
def test_a_thread_spinning_for_pythons_lock_is_not_blamed(qapp, tmp_path, monkeypatch,
                                                          spinning_switch):
    """One thread keeps Python's lock in native calls (as the window does stuck in Qt or
    a page fault); another, a mic-feed-like loop, only waits for it and spins a core
    doing so. The report marks it as waiting and the count doesn't blame its line.
    The window sleeps till the report is there: waking now and then, it spun for the lock
    too (only at this switch interval, not at the app's), and a slower PC, whose report
    takes longer than the freeze, said the window was busy."""
    import ctypes

    from soundboard.core.diagnostics import applog
    from soundboard.core.reports import usagereports
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    go, reported = threading.Event(), threading.Event()
    keeps_lock = ctypes.PyDLL("kernel32").Sleep   # PyDLL: the call keeps the GIL

    def holder():
        while not go.is_set():
            keeps_lock(40)
            time.sleep(0.002)

    def feed():
        while not go.is_set():
            time.sleep(0.0005)
            if hw.reports:
                reported.set()
    workers = [threading.Thread(target=holder, name="holder", daemon=True),
               threading.Thread(target=feed, name="feed", daemon=True)]
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    for w in workers:
        w.start()
    try:
        assert reported.wait(20)
        text = hw.saved.read_text(encoding="utf-8")
        assert re.search(r"^Watch waited for Python's lock: \d+ ms a time$", text, re.M)
        head = re.search(r'^Thread "feed" .*$', text, re.M).group(0)
        assert head.endswith("likely waiting for Python's lock:"), head
        window, _, others = text.partition("\nOther threads\n")
        assert usagereports._busy(window, others) == "busy-waiting"
    finally:
        hw.stop()
        go.set()
        for w in workers:
            w.join()


def waiting_in_a_worker(go):
    go.wait()


class Dialog:
    """Stands in for a modal dialog: exec() runs native code with no Python frame."""
    exec = staticmethod(time.sleep)


def test_a_freeze_report_shows_the_other_threads_too(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    go = threading.Event()
    worker = threading.Thread(target=waiting_in_a_worker, args=(go,), name="busy-worker",
                              daemon=True)
    worker.start()
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
        assert text.index("frozen_in_a_long_wait") < text.index("Other threads")
        assert "busy-worker" in text and "waiting_in_a_worker" in text
        assert 'Thread "hangwatch"' not in text                        # not itself
        assert "window's own event loop" not in text
        assert str(Path.home()).lower() not in text.lower()          # scrubbed throughout
    finally:
        hw.stop()
        go.set()
        worker.join()


def test_a_freeze_inside_a_dialogs_exec_says_so(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        Dialog.exec(HANG_S * 2)
        frozen_in_a_long_wait(hw, 0)
        text = hw.saved.read_text(encoding="utf-8")
        assert "it was inside a window's own event loop" in text
    finally:
        hw.stop()


def test_a_responsive_window_logs_nothing(qapp, caplog):
    caplog.set_level(logging.WARNING, logger="soundboard.core.diagnostics.hangwatch")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        beat_for(qapp, HANG_S * 1.5)
        assert hw.reports == 0 and not caplog.text
    finally:
        hw.stop()


class SleepingPC:
    """An awake-time clock: it stands still while `asleep` (the PC sleeping with the
    app open: every thread stopped, the window too)."""

    def __init__(self):
        self.asleep, self._held, self._at = False, 0.0, None

    def __call__(self) -> float:
        now = time.monotonic()
        if self.asleep:
            if self._at is None:
                self._at = now
            return self._at - self._held
        if self._at is not None:
            self._held += now - self._at
            self._at = None
        return now - self._held


def test_time_the_pc_slept_is_no_freeze(qapp, tmp_path, monkeypatch):
    """2.0.4 counted every sleep with the app open as a freeze of the whole sleep,
    stuck wherever the window happened to be."""
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    pc = SleepingPC()
    hw = HangWatch(hang_s=HANG_S, clock=pc)
    try:
        pc.asleep = True
        time.sleep(HANG_S * 3)          # asleep: no beats, but no awake time either
        pc.asleep = False
        beat_for(qapp, HANG_S)
        assert hw.reports == 0
        frozen_in_a_long_wait(hw, HANG_S * 2)      # a real freeze still counts
        assert hw.reports == 1
    finally:
        hw.stop()


def test_stuck_uses_the_watchs_own_clock(qapp):
    """The exit black box read time.monotonic() - beat: on the awake clock that was the
    PC's whole sleep time since boot, so every unclean exit after a sleep came in as
    unclean-exit/…/frozen with no freeze report behind it."""
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S, clock=lambda: time.monotonic() - 3600)   # slept 1 h
    try:
        beat_for(qapp, 0.3)
        assert hw.stuck() < HANG_S
    finally:
        hw.stop()


def test_the_awake_clock_moves_with_time():
    from soundboard.core.diagnostics.hangwatch import awake_clock
    clock = awake_clock()
    a = clock()
    time.sleep(0.2)
    assert 0.1 < clock() - a < 5


@pytest.mark.skipif(sys.platform != "win32", reason="Sleep without letting go of the GIL")
def test_a_freeze_that_held_every_thread_says_so(qapp, tmp_path, monkeypatch):
    """One thread keeping Python's lock while it waits stops the watch too: the report
    tells that apart from the window alone being stuck."""
    import ctypes

    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500))   # holds the GIL throughout
        frozen_in_a_long_wait(hw, 0)
        assert hangwatch.ALL_HELD_NOTE in hw.saved.read_text(encoding="utf-8")
        beat_for(qapp, HANG_S)
        frozen_in_a_long_wait(hw, HANG_S * 2, reports=2)   # the window alone: no such note
        assert hw.reports == 2
        assert hangwatch.ALL_HELD_NOTE not in hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()


def test_the_memory_in_a_freeze_report_is_from_when_it_was_noticed(qapp, tmp_path, monkeypatch):
    """With the PC out of memory and its disk slow, the watch's own steps took minutes: by
    the time it read the memory the other program had let go, and the report said 75%."""
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    now = {"load": 97, "app": "App memory: 300 MB, 4 MB of it in RAM\n"}
    monkeypatch.setattr(hangwatch, "memory_load", lambda: now["load"])
    monkeypatch.setattr(hangwatch, "app_use", lambda: now["app"])
    sample = HangWatch._cpu_use

    def slow_sample(self):
        now.update(load=75, app="App memory: 300 MB, 250 MB of it in RAM\n")
        return sample(self)
    monkeypatch.setattr(HangWatch, "_cpu_use", slow_sample)
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()
    assert "PC memory in use: 97%" in text and "4 MB of it in RAM" in text


def test_the_windows_call_in_a_freeze_report_is_from_when_it_was_noticed(qapp, tmp_path,
                                                                        monkeypatch):
    """Read last, it was the call of a window that was free again: reports from the middle
    of a folder being deleted said the window was waiting for a click."""
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    now = {"call": "NtReadFile"}
    monkeypatch.setattr(hangwatch.nativewhere, "where", lambda tid: (["qt6core.dll"], now["call"]))
    sample = HangWatch._cpu_use

    def slow_sample(self):
        now["call"] = "NtUserMsgWaitForMultipleObjectsEx"
        return sample(self)
    monkeypatch.setattr(HangWatch, "_cpu_use", slow_sample)
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()
    assert "Window waits in: NtReadFile" in text


def test_a_freeze_report_says_how_full_the_pcs_memory_was(qapp, tmp_path, monkeypatch):
    """An idle window stuck at random lines for 10-30 s, over and over on one PC, looked
    like Windows swapping the app to disk: the report now says how full memory was and
    how fast the app page-faulted while it was stuck."""
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    faults = iter([1000, 1000 + 3000])   # before and after the half-second sample
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 93)
    monkeypatch.setattr(hangwatch, "page_faults", lambda: next(faults))
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
        assert re.search(r"^PC memory in use: 93%$", text, re.M)
        assert re.search(r"^Page faults: 6000/s$", text, re.M)
    finally:
        hw.stop()


def test_a_freeze_report_says_how_much_memory_the_app_itself_used(qapp, tmp_path, monkeypatch):
    """"The PC was short of memory" says nothing of whose: a report now has the app's own
    memory then and once it had started (did it grow?), how much of it was in RAM, not
    out on disk, and its open handles and threads."""
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    monkeypatch.setattr(hangwatch, "SETTLED_S", 0.0)
    sizes = [hangwatch.OwnMemory(161 * 2**20, 150 * 2**20, 600)]
    monkeypatch.setattr(hangwatch, "own_memory", lambda: sizes[-1])
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        beat_for(qapp, HANG_S * 2)      # its size once started is noted
        sizes.append(hangwatch.OwnMemory(412 * 2**20, 95 * 2**20, 1234))
        frozen_in_a_long_wait(hw, HANG_S * 2)
        text = hw.saved.read_text(encoding="utf-8")
        assert re.search(r"^App memory: 412 MB, 95 MB of it in RAM$", text, re.M)
        assert re.search(r"^App memory once started: 161 MB$", text, re.M)
        assert (re.search(r"^Memory left on the PC: \d+ MB$", text, re.M)
                or sys.platform != "win32")
        assert re.search(r"^App handles: 1234, threads: [1-9]\d*, [1-9]\d* of them Python's$",
                         text, re.M)
    finally:
        hw.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own counters")
def test_own_memory_reads_this_process():
    from soundboard.core.diagnostics import hangwatch
    now = hangwatch.own_memory()
    assert now is not None and now.private > 10 * 2**20 and now.handles > 10
    assert now.in_ram is None or 0 < now.in_ram <= now.private * 1.1
    held = bytearray(64 * 2**20)
    after = hangwatch.own_memory()
    assert after is not None and after.private - now.private > 60 * 2**20
    del held


def test_a_freeze_report_lets_go_of_the_stuck_code_on_the_ui_thread(qapp, tmp_path, monkeypatch):
    """The watch kept every thread's stack frames, with all their variables, until the next
    freeze: a closed window's pictures and lists stayed in memory, and then went on the
    watch's own thread, where freeing a Qt object corrupts the heap."""
    from soundboard.core.diagnostics import applog
    from soundboard.core.runtime import uigc
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    gone = []

    class Held:
        def __del__(self):
            gone.append(threading.get_ident())

    def stuck_code(hw):
        held = Held()
        frozen_in_a_long_wait(hw, HANG_S * 2)
        assert held is not None

    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        stuck_code(hw)
        assert hw.reports == 1
        beat_for(qapp, HANG_S * 2)
        uigc.let_go()
        assert gone == [threading.get_ident()]
    finally:
        hw.stop()


def test_a_freeze_report_names_a_deep_garbage_sweep(monkeypatch):
    """A deep sweep that ended while the window was stuck held it (the stack names only
    app.exec() by the time the watch looks): the report says so, with how long it took;
    an older one doesn't count."""
    from soundboard.core.diagnostics import hangwatch
    from soundboard.core.runtime import uigc
    monkeypatch.setattr(uigc, "last_deep", (time.monotonic() - 3, 11.8))
    assert hangwatch.deep_sweep_within(12) == 11.8
    assert "11.8 s" in hangwatch.GC_SWEEP_NOTE.format(took=11.8)
    monkeypatch.setattr(uigc, "last_deep", (time.monotonic() - 60, 11.8))
    assert hangwatch.deep_sweep_within(12) is None
    monkeypatch.setattr(uigc, "last_deep", (0.0, 0.0))   # none yet
    assert hangwatch.deep_sweep_within(12) is None


def test_the_saved_report_has_the_deep_sweep_note(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog
    from soundboard.core.runtime import uigc
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        monkeypatch.setattr(uigc, "last_deep", (time.monotonic(), 9.0))   # held it
        frozen_in_a_long_wait(hw, HANG_S * 2)
        assert "garbage sweep over the whole app ran meanwhile: 9.0 s" in \
            hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own figures")
def test_the_memory_figures_read_on_windows():
    from soundboard.core.diagnostics import hangwatch
    load, faults = hangwatch.memory_load(), hangwatch.page_faults()
    assert 0 <= load <= 100 and faults > 0
    assert 0 < hangwatch.memory_left() < 2 ** 50   # (bytes)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own figures")
def test_the_memory_figure_looks_the_dll_up_once(monkeypatch):
    """The UI thread asks for it; the frozen app's WinDLL checks the disk for the file,
    and a stalled drive froze the window there for 30 s."""
    import ctypes

    from soundboard.core.diagnostics import hangwatch
    hangwatch.memory_load()
    calls = []
    real = ctypes.WinDLL
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: calls.append(a) or real(*a, **k))
    for _ in range(3):
        assert 0 <= hangwatch.memory_load() <= 100
    assert calls == []


def _no_source(text: str):
    """A function as an installed copy has them: no source file for the stack's lines."""
    scope: dict = {}
    exec(compile(text, "<installed>", "exec"), scope)
    return scope["run"]


class FileDialog:
    """Stands in for QFileDialog: getOpenFileNames runs native code with no Python frame."""
    getOpenFileNames = staticmethod(time.sleep)


def test_a_dialogs_exec_is_named_without_the_source(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        _no_source("def run(dlg, s):\n    dlg.exec(s)\n")(Dialog, HANG_S * 2)
        frozen_in_a_long_wait(hw, 0)
        assert hangwatch.IN_DIALOG_NOTE in hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()


def test_the_apps_own_event_loop_is_no_dialog(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        _no_source("def main(app, s):\n    app.exec(s)\nrun = main\n")(Dialog, HANG_S * 2)
        frozen_in_a_long_wait(hw, 0)
        assert hangwatch.IN_DIALOG_NOTE not in hw.saved.read_text(encoding="utf-8")
    finally:
        hw.stop()


def test_a_freeze_in_windows_file_window_is_reported_too(qapp, tmp_path, monkeypatch):
    """It was only logged once ("nothing of ours to fix"): app versions whose sound engine
    broke every file window on some PCs never told."""
    from soundboard.core.diagnostics import applog, exitwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    noted = []
    monkeypatch.setattr(exitwatch, "note_stuck", lambda *a: noted.append("stuck"))
    monkeypatch.setattr(exitwatch, "note_unstuck", lambda: noted.append("answered"))
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        _no_source("def run(q, s):\n    q.getOpenFileNames(s)\n")(FileDialog, HANG_S * 2.5)
        frozen_in_a_long_wait(hw, 0)
        assert hw.reports == 1 and hw.saved.is_file()
        # closed while stuck in it, the next start knows where; once it answers the note goes
        assert process_events(qapp, lambda: noted == ["stuck", "answered"], timeout=5)
    finally:
        hw.stop()


def test_a_freeze_nobody_used_the_cpu_in_says_so(qapp, tmp_path, monkeypatch):
    """Every thread held up and no CPU used: nothing of ours was busy holding them."""
    import ctypes

    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500))   # holds the GIL, uses no CPU
        frozen_in_a_long_wait(hw, 0)
        text = hw.saved.read_text(encoding="utf-8")
        assert hangwatch.ALL_HELD_NOTE in text and hangwatch.NO_CPU_NOTE in text
    finally:
        hw.stop()


def test_a_freeze_with_a_thread_on_the_cpu_doesnt_say_no_cpu(qapp, tmp_path, monkeypatch):
    import ctypes
    import itertools

    from soundboard.core.diagnostics import applog, hangwatch
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    seconds = itertools.count()   # a second of CPU between any two looks
    monkeypatch.setattr(hangwatch.time, "process_time", lambda: float(next(seconds)))
    hw = HangWatch(hang_s=HANG_S)
    try:
        ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500))
        frozen_in_a_long_wait(hw, 0)
        text = hw.saved.read_text(encoding="utf-8")
        assert hangwatch.ALL_HELD_NOTE in text and hangwatch.NO_CPU_NOTE not in text
    finally:
        hw.stop()


def test_shutdown_stops_hangwatch_before_exitwatch_quitting(qapp, monkeypatch):
    """A slow disk write in exitwatch.quitting() during shutdown must not be sampled by
    hangwatch and left behind as a never-ended freeze after hangwatch.stop() runs."""
    from types import SimpleNamespace

    from soundboard.core.diagnostics import exitwatch
    from soundboard.ui.window.mainwindow import MainWindow

    order = []

    class _StopHere(Exception):
        pass

    class FakeWatch:
        def stop(self):
            order.append("hangwatch.stop")

    def fake_hide():
        order.append("hide")
        raise _StopHere

    monkeypatch.setattr(qapp, "hangwatch", FakeWatch(), raising=False)
    monkeypatch.setattr(exitwatch, "quitting", lambda: order.append("exitwatch.quitting"))
    stub = SimpleNamespace(_shut_down=False, hide=fake_hide,
                           _remember_window_bounds=lambda save: None)
    with pytest.raises(_StopHere):
        MainWindow.shutdown(stub)
    assert order == ["hangwatch.stop", "exitwatch.quitting", "hide"]


def test_stop_during_cpu_sample_does_not_save_never_ended_report(qapp, tmp_path, monkeypatch):
    """If shutdown stops hangwatch while it is sampling CPU for a stall, don't write a
    freeze report that can never see the window recover (never-ended)."""
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    done = threading.Event()
    hw = HangWatch(hang_s=0.1)

    def stop_mid_sample():
        hw.stop()
        done.set()
        return {}

    monkeypatch.setattr(hw, "_cpu_use", stop_mid_sample)
    try:
        time.sleep(0.35)
        assert done.wait(5.0)
        # Give the watcher thread a moment to finish its iteration after _cpu_use returns
        time.sleep(0.1)
        assert hw.reports == 0 and hw.saved is None
    finally:
        hw.stop()


def test_hangwatch_notifies_exitwatch_of_stuck_and_unstuck(qapp, tmp_path, monkeypatch):
    """HangWatch tells exitwatch where the UI froze and clears it once the window
    responds again."""
    from types import SimpleNamespace
    from soundboard.core.diagnostics import applog, exitwatch, hangwatch

    ui = [
        SimpleNamespace(filename=r"C:\app\soundboard\core\app.py", lineno=899, name="main"),
        SimpleNamespace(filename=r"C:\app\soundboard\ui\window\mainwindow.py", lineno=606,
                        name="play"),
        SimpleNamespace(filename=r"C:\Python313\Lib\threading.py", lineno=359, name="wait"),
    ]
    assert hangwatch._own_where(ui) == "soundboard/ui/window/mainwindow.py:606"
    assert hangwatch._own_stack(ui) == ["soundboard/core/app.py:899:main",
                                        "soundboard/ui/window/mainwindow.py:606:play"]
    assert hangwatch._own_where(None) == "" and hangwatch._own_stack(None) == []

    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    notes = []
    monkeypatch.setattr(exitwatch, "note_stuck", lambda *a: notes.append(("stuck", *a)))
    monkeypatch.setattr(exitwatch, "note_unstuck", lambda: notes.append(("unstuck",)))
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, HANG_S * 2)
        _stuck, where, _s, stack = next(n for n in notes if n[0] == "stuck")
        assert (stack[-1].rsplit(":", 1)[0] if stack else "") == where
        beat_for(qapp, HANG_S)
        deadline = time.monotonic() + 3.0
        while not any(n[0] == "unstuck" for n in notes) and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert any(n[0] == "unstuck" for n in notes)
    finally:
        hw.stop()



@pytest.mark.skipif(sys.platform != "win32", reason="timed on Windows' precise timer")
def test_a_wait_that_keeps_pythons_lock_is_timed():
    """The PC's own lateness, taken off the watch's: a precise 1 ms wait that keeps the lock."""
    from soundboard.core.diagnostics import hangwatch
    late = [hangwatch.held_wait_late() for _ in range(5)]
    assert all(x is not None and 0.0 <= x < 0.5 for x in late), late


def test_pad_drag_does_not_trigger_freeze_report(qapp, tmp_path, monkeypatch):
    """On Windows QDrag.exec() runs OLE DoDragDrop, which blocks Qt's event loop and
    stops QTimer from beating while the mouse is still: holding a pad drag past hang_s
    must not be saved as a freeze report."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from soundboard.core.diagnostics import applog, hangwatch
    from soundboard.sounds.library import SoundMeta
    from soundboard.ui.kit import pad as padmod

    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    monkeypatch.setattr(qapp, "hangwatch", hw, raising=False)
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: True)
    stuck_during_drag = []

    class SlowDrag:
        def __init__(self, _owner):
            pass

        def setParent(self, _app):
            pass

        def setMimeData(self, _md):
            pass

        def setPixmap(self, _pm):
            pass

        def exec(self, _action):
            time.sleep(HANG_S * 2.5)
            stuck_during_drag.append(hw.stuck())

    monkeypatch.setattr(padmod, "QDrag", SlowDrag)
    monkeypatch.setattr(padmod.Pad, "drag_to_reorder", True)
    pad = padmod.Pad(SoundMeta(id="s1", name="Beep", file="beep.wav"), 140)
    try:
        press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(10, 10), QPointF(10, 10),
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier)
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(60, 10), QPointF(60, 10),
                           Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        pad.mousePressEvent(press)
        pad.mouseMoveEvent(move)
        assert stuck_during_drag == [0.0]
        assert hw.reports == 0 and hw.saved is None
        # After the drag ends, real freezes are still reported.
        frozen_in_a_long_wait(hw, HANG_S * 2)
        assert hw.reports == 1 and hw.saved is not None
    finally:
        pad.deleteLater()
        hw.stop()


def test_a_drag_stuck_after_the_button_is_let_go_is_reported(qapp, tmp_path, monkeypatch):
    """Only a held button excuses a drag: one that never ends once it's let go is a real
    freeze, also when the user then clicks on the stuck window."""
    from soundboard.core.diagnostics import applog, hangwatch

    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    monkeypatch.setattr(qapp, "hangwatch", hw, raising=False)
    down = [True]
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: down[0])
    try:
        with hangwatch.dragging():
            time.sleep(HANG_S * 2)
            assert hw.reports == 0 and hw.stuck() == 0.0
            down[0] = False                 # let go, but the drag doesn't end
            time.sleep(HANG_S)
            down[0] = True                  # a click on the stuck window
            time.sleep(HANG_S)
            assert hw.stuck() >= HANG_S
            deadline = time.monotonic() + 10
            while not hw.reports and time.monotonic() < deadline:
                time.sleep(0.05)
        assert hw.reports == 1 and hw.saved is not None
    finally:
        hw.stop()


class TitleButton:
    """What app.exec() is while the ✕ (or minimise, maximise) is held down: a loop of
    Windows' own that takes mouse messages only, so no timer beats."""
    exec = staticmethod(time.sleep)


def test_holding_a_title_bar_button_is_no_freeze(qapp, tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog, hangwatch

    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: True)
    monkeypatch.setattr(hangwatch, "has_mouse", lambda ident: True, raising=False)
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        TitleButton.exec(HANG_S * 3)
        assert hw.stuck() < HANG_S * 2
        assert hw.reports == 0 and hw.saved is None
        beat_for(qapp, HANG_S)
        assert hw.reports == 0
        frozen_in_a_long_wait(hw, HANG_S * 2)   # held too, but our own code has the window
        assert hw.reports == 1
    finally:
        hw.stop()


@pytest.mark.parametrize("held, captured", [(False, True), (True, False)])
def test_a_stuck_window_is_reported_whatever_the_mouse_does(qapp, tmp_path, monkeypatch,
                                                            held, captured):
    """The button let go, or held somewhere else: a freeze. Also when someone then clicks
    on the stuck window."""
    from soundboard.core.diagnostics import applog, hangwatch

    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    now = [held, captured]
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: now[0])
    monkeypatch.setattr(hangwatch, "has_mouse", lambda ident: now[1], raising=False)
    settle(qapp)
    # (long enough that the watch has looked, past the first second, before the click)
    hw = HangWatch(hang_s=HANG_S * 3)
    clicked = threading.Timer(HANG_S * 2.5, lambda: now.__setitem__(slice(None), (True, True)))
    clicked.start()
    try:
        TitleButton.exec(HANG_S * 4)
        deadline = time.monotonic() + 10
        while not hw.reports and time.monotonic() < deadline:
            TitleButton.exec(0.05)
        assert hw.reports == 1
    finally:
        clicked.cancel()
        hw.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own mouse capture")
def test_the_window_that_has_the_mouse_is_told_apart():
    import ctypes
    from ctypes import wintypes

    from soundboard.core.diagnostics import hangwatch
    u32 = ctypes.WinDLL("user32")
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, *[ctypes.c_int] * 4, wintypes.HWND,
                                    wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
    u32.SetCapture.argtypes = u32.DestroyWindow.argtypes = [wintypes.HWND]
    hwnd = u32.CreateWindowExW(0, "Static", "", 0, 0, 0, 10, 10, None, None, None, None)
    me = threading.get_ident()
    try:
        assert not hangwatch.has_mouse(me)
        u32.SetCapture(hwnd)
        assert hangwatch.has_mouse(me)
        u32.ReleaseCapture()
        assert not hangwatch.has_mouse(me)
    finally:
        u32.DestroyWindow(hwnd)


def test_a_drag_that_fails_is_over_and_needs_no_watch(qapp, monkeypatch):
    from soundboard.core.diagnostics import hangwatch

    monkeypatch.delattr(qapp, "hangwatch", raising=False)
    with hangwatch.dragging():
        pass                                # no watch running: nothing to do
    hw = HangWatch(hang_s=60)
    monkeypatch.setattr(qapp, "hangwatch", hw, raising=False)
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: True)
    try:
        with pytest.raises(RuntimeError), hangwatch.dragging():
            assert hw._held_in_drag()
            raise RuntimeError("boom")
        assert not hw._held_in_drag()
    finally:
        hw.stop()


def test_every_drag_in_the_app_is_told_to_the_watch():
    """A QDrag.exec() outside hangwatch.dragging() is counted as a freeze when held: they
    all go through ui/kit/dragging.run()."""
    import re
    from pathlib import Path

    import soundboard
    bare, told = [], []
    for path in Path(soundboard.__file__).parent.rglob("*.py"):
        lines = path.read_text(encoding="utf-8").splitlines()
        for n, line in enumerate(lines):
            if re.search(r"\bdrag\.exec\(", line):
                safe = path.name == "dragging.py" and "hangwatch.dragging()" in lines[n - 1]
                (told if safe else bare).append(f"{path.name}:{n + 1}")
    assert bare == [] and len(told) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own thread list")
def test_the_thread_count_has_the_threads_python_doesnt_know():
    """Qt, the radio's decoder and the sound drivers start their own: a pile of those was
    not in the report, which only had Python's."""
    import ctypes
    import threading

    from soundboard.core.diagnostics import hangwatch, procdetail
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateThread.restype = k32.GetModuleHandleW.restype = ctypes.c_void_p
    k32.GetProcAddress.restype = ctypes.c_void_p
    k32.GetProcAddress.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
    k32.CreateThread.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    sleep = k32.GetProcAddress(k32.GetModuleHandleW("kernel32.dll"), b"Sleep")
    before, py = procdetail.thread_count(), threading.active_count()
    for _ in range(40):   # (each ends by itself)
        k32.CloseHandle(k32.CreateThread(None, 0, sleep, 3000, 0, None))
    now = procdetail.thread_count()
    assert before and now and now >= before + 30 and threading.active_count() < py + 10
    said = re.search(r"threads: (\d+), (\d+) of them Python's$", hangwatch.app_use(), re.M)
    assert said and int(said[1]) >= int(said[2]) + 30
