"""Time the PC slept with the app stopped is no freeze, and a freeze report tells an app
nobody ran from one that held itself up (pcsleep.py, nativewhere.py)."""
import ctypes
import subprocess
import sys
import threading
import time

import pytest

from conftest import process_events
from soundboard.core.diagnostics import applog, hangwatch, nativewhere, pcsleep
from soundboard.core.diagnostics.hangwatch import HangWatch
from soundboard.core.reports import usagereports
from soundboard.win import screenkeep
from test_hangwatch import HANG_S, beat_for, frozen_in_a_long_wait, settle

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows stops the process")

# stops every thread of the process, as Windows does in Modern Standby, and lets it go on
STOPPER = """
import ctypes, sys, time
nt, k32 = ctypes.WinDLL("ntdll"), ctypes.WinDLL("kernel32")
k32.OpenProcess.restype = ctypes.c_void_p
h = ctypes.c_void_p(k32.OpenProcess(0x0800, False, int(sys.argv[1])))
print("ready", flush=True)
sys.stdin.readline()
nt.NtSuspendProcess(h)
time.sleep(float(sys.argv[2]))
nt.NtResumeProcess(h)
"""


@pytest.fixture
def watch(qapp, tmp_path, monkeypatch):
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    monkeypatch.setattr(pcsleep, "asleep", False)
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    yield hw
    hw.stop()


def stop_the_app(qapp, seconds):
    """Every thread of this process stopped from outside, for `seconds`."""
    import os
    p = subprocess.Popen([sys.executable, "-c", STOPPER, str(os.getpid()), str(seconds)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    ready = threading.Event()
    threading.Thread(target=lambda: (p.stdout.readline(), ready.set()), daemon=True).start()
    assert process_events(qapp, ready.is_set, timeout=20)
    beat_for(qapp, 0.3)
    p.stdin.write("\n")
    p.stdin.flush()
    p.wait(seconds + 20)   # (the window is behind the watch on waking, as in the real app)


def attrs(hw):
    return usagereports._report_event(hw.saved)["attrs"]


@windows
def test_the_time_the_pc_slept_with_the_app_stopped_is_no_freeze(qapp, watch):
    """Modern Standby: the awake clock runs on while every thread is stopped. 156 PCs sent
    "freezes" of up to 13 hours, no CPU used, stuck wherever they happened to be."""
    pcsleep.note(pcsleep.PBT_APMSUSPEND)
    beat_for(qapp, HANG_S / 2)   # told, and still running for a moment
    stop_the_app(qapp, HANG_S * 2.5)
    time.sleep(HANG_S / 2)
    assert watch.reports == 0
    pcsleep.note(pcsleep.PBT_APMRESUMEAUTOMATIC)
    beat_for(qapp, HANG_S)
    assert watch.reports == 0
    frozen_in_a_long_wait(watch, HANG_S * 2)   # a real one, just after: still counts
    assert watch.reports == 1
    a = attrs(watch)
    assert a.get("just_woke") and not a.get("paused") and not a.get("all_held")


@windows
def test_an_app_stopped_from_outside_says_nothing_of_it_ran(qapp, watch):
    stop_the_app(qapp, HANG_S * 2.5)
    frozen_in_a_long_wait(watch, 0)
    a = attrs(watch)
    assert a.get("all_held") and a.get("no_cpu") and a.get("paused") and not a.get("just_woke")


@windows
def test_a_freeze_report_says_how_often_the_screens_changed_meanwhile(qapp, watch, monkeypatch):
    """Windows holds every window up while it changes the screens (8 s with the real app, the
    screens changing all the time), and that report looked like another program's doing."""
    beat_for(qapp, HANG_S / 2)
    now = time.monotonic()
    monkeypatch.setattr(screenkeep, "_changes", [now - 600, now, now + 0.01])
    frozen_in_a_long_wait(watch, HANG_S * 2)
    assert attrs(watch).get("screen_changes") == 2   # (not the one of ten minutes ago)


@windows
def test_windows_holding_every_window_up_is_not_the_whole_app(qapp, watch, monkeypatch):
    """Windows answers nobody about the mouse while it changes the screens. The watch asked
    it on its own thread: it stood still as long as the window, its report came only once
    that was over and said the whole app had (`all_held`)."""
    beat_for(qapp, HANG_S / 2)
    held = threading.Event()   # as Windows' own lock: whoever asks waits
    monkeypatch.setattr(hangwatch, "mouse_held", lambda: bool(held.wait(30)) and False)
    monkeypatch.setattr(screenkeep, "_changes", [])
    try:
        end = time.monotonic() + HANG_S * 4 + 10   # (a busy PC takes longer to report)
        time.sleep(HANG_S * 4)
        while not watch.reports and time.monotonic() < end:
            time.sleep(0.05)
        assert watch.reports == 1   # while the window is stuck, not after it
    finally:
        held.set()
    a = attrs(watch)
    assert a.get("windows_held") and not a.get("all_held") and "screen_changes" not in a
    # Windows tells the window of the change only now
    screenkeep._changes.append(time.monotonic())
    assert process_events(qapp, lambda: "lasted_s" in attrs(watch), timeout=20)
    assert attrs(watch).get("screen_changes") == 1


@windows
def test_a_freeze_windows_has_no_part_in_says_so(qapp, watch):
    beat_for(qapp, HANG_S / 2)
    frozen_in_a_long_wait(watch, HANG_S * 2)
    assert watch.reports == 1 and "windows_held" not in attrs(watch)


def test_a_mouse_question_left_unanswered_is_asked_once(monkeypatch):
    monkeypatch.setattr(hangwatch, "ASK_S", 0.1)
    ask, go = hangwatch.MouseAsk(), threading.Event()
    asked = []

    def question():
        asked.append(1)
        return go.wait(30)
    try:
        # (nothing new is made while the PC is stuck)
        monkeypatch.setattr(threading.Thread, "start", None)
        assert ask.ask(question) is None and ask.waits()
        assert ask.ask(question) is None and len(asked) == 1
        go.set()
        end = time.monotonic() + 20
        while (said := ask.ask(question)) is None and time.monotonic() < end:
            time.sleep(0.05)
        assert said is True and not ask.waits()
    finally:
        ask.stop()


def test_a_wait_that_ends_a_moment_early_still_counts(monkeypatch):
    """Windows may end a wait just before the clock shows its time is up. The question then
    didn't count as unanswered, and the freeze report left out that Windows held it."""
    ask, go = hangwatch.MouseAsk(), threading.Event()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(hangwatch, "ASK_S", 0.1)
            mp.setattr(hangwatch.time, "monotonic", lambda: 1000.0)   # not a tick further
            assert ask.ask(lambda: go.wait(30)) is None
            assert ask.waits()
    finally:
        go.set()
        ask.stop()


@windows
def test_a_freeze_without_a_screen_change_says_nothing_of_one(qapp, watch, monkeypatch):
    beat_for(qapp, HANG_S / 2)
    monkeypatch.setattr(screenkeep, "_changes", [time.monotonic() - 600])
    frozen_in_a_long_wait(watch, HANG_S * 2)
    assert "screen_changes" not in attrs(watch)


@windows
def test_a_call_that_keeps_pythons_lock_is_no_stopped_app(qapp, watch):
    """Looks the same from Python, but it's ours: Windows' own timer still ran."""
    ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500))
    frozen_in_a_long_wait(watch, 0)
    a = attrs(watch)
    assert a.get("all_held") and a.get("no_cpu") and not a.get("paused")


@windows
def test_a_hold_before_the_watch_was_set_up_is_no_stopped_app(qapp, tmp_path, monkeypatch):
    """The timer was set only after it, and wasn't due when the watch looked: that said
    "nothing in the app could run", so a freeze of ours counted as Windows'."""
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    monkeypatch.setattr(pcsleep, "asleep", False)
    monkeypatch.setattr(pcsleep, "listen",
                        lambda: ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500)))
    settle(qapp)
    hw = HangWatch(hang_s=HANG_S)
    try:
        frozen_in_a_long_wait(hw, 0)
        a = attrs(hw)
        assert a.get("all_held") and a.get("no_cpu") and not a.get("paused")
    finally:
        hw.stop()


@windows
def test_a_timer_that_isnt_due_yet_says_nothing():
    runs = pcsleep.RunCheck(0.2)
    try:
        runs.arm()
        assert runs.ran() is None
        time.sleep(0.5)
        assert runs.ran() is True
    finally:
        runs.close()


@windows
def test_a_hold_of_ours_counts_even_if_the_pc_never_said_it_woke(qapp, watch):
    pcsleep.note(pcsleep.PBT_APMSUSPEND)
    beat_for(qapp, HANG_S)   # (the watch has seen the notice; no "awake again" follows)
    ctypes.PyDLL("kernel32").Sleep(int(HANG_S * 2500))
    frozen_in_a_long_wait(watch, 0)
    assert watch.reports == 1 and attrs(watch).get("all_held")


@windows
def test_windows_tells_the_app_when_the_pc_sleeps(monkeypatch):
    monkeypatch.setattr(pcsleep, "asleep", False)
    assert pcsleep.listen() and pcsleep.listen()   # (asked once)
    told, before = pcsleep._kept[0].callback, pcsleep.notices
    assert told(None, pcsleep.PBT_APMSUSPEND, None) == 0 and pcsleep.asleep
    told(None, 0x8013, None)   # another power change: nothing to do with sleep
    assert pcsleep.asleep and pcsleep.notices == before + 1
    told(None, pcsleep.PBT_APMRESUMEAUTOMATIC, None)
    assert not pcsleep.asleep and pcsleep.notices == before + 2
    assert pcsleep.modern_standby() in (True, False)


@windows
def test_a_report_names_the_windows_file_the_window_is_in():
    """Python's stack ends at app.exec(): the file says a driver from Explorer."""
    u32 = ctypes.WinDLL("user32")
    t = threading.Thread(target=lambda: u32.GetMessageW(ctypes.create_string_buffer(64),
                                                        None, 0, 0), daemon=True)
    t.start()
    time.sleep(0.3)
    try:
        files, call = nativewhere.where(t.native_id)
        assert "user32.dll" in files and len(files) <= nativewhere.MAX_MODULES
        assert call == "NtUserGetMessage"
        line = (hangwatch.NATIVE_NOTE.format(files=", ".join(files))
                + hangwatch.CALL_NOTE.format(call=call))
        assert usagereports._native("Window CPU: 0%\n" + line) == files
        assert usagereports._native_call("Window CPU: 0%\n" + line) == call
    finally:
        u32.PostThreadMessageW(t.native_id, 0x12, 0, 0)   # WM_QUIT
        t.join(5)
    assert not t.is_alive()


def test_only_the_apps_and_windows_own_files_are_named():
    ours = ("c:\\windows\\", "c:\\apps\\onionboard\\")
    said = nativewhere.said_name
    assert said("C:\\Windows\\System32\\DriverStore\\x\\nvwgf2umx.dll", ours) == "nvwgf2umx.dll"
    assert said("C:\\Apps\\OnionBoard\\PySide6\\Qt6Gui.dll", ours) == "qt6gui.dll"
    assert said("C:\\Program Files\\Some Overlay\\hook64.dll", ours) == "other"
    assert said("C:\\Windows\\Temp\\a name, with more.dll", ours) == "other"
    assert usagereports._native("Window is in: a.dll, D:\\Some Folder\\b.dll") is None
