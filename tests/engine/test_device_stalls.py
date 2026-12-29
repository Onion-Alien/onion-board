"""A sound device that stops: told apart from the whole app (or PC) standing still, from a
driver that's slow to start, and from a lane that says it plays but doesn't; brought back
without a loop, and the report says which of them it was."""
import logging
import sys
import threading
import time

import pytest

from engine.playback import engine as eng
from engine.playback import enginedevices, engineparts, nativeengine
from engine.playback.engine import Engine
from engine.playback.enginedevices import LaneOut
from engine.playback.engineparts import RETRY_S, STALL_S, DeviceWorker
from soundboard.core.reports import usage
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen

HEAR = nativeengine.LANE_HEAR
SET_MIC = Engine.set_mic_device


class FakeMic:
    active = True

    def __init__(self, start_s=0.0, **kw):
        self.start_s = start_s

    def start(self):
        time.sleep(self.start_s)

    def stop(self):
        pass

    close = abort = stop


@pytest.fixture
def e(tmp_path, monkeypatch):
    from soundboard.core.startup import bootmark
    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    e = Engine()
    e.reopened = []
    yield e
    e.devices.wait(5)


def with_mic(e):
    e.mic_stream, e.names["mic"] = FakeMic(), "Mic"
    e.set_mic_device = lambda name: e.reopened.append(name)
    e._last_cb["mic"] = time.monotonic()
    return e


def tick(e):
    """What the window's timer does (tickcontrol), and the check it may start."""
    e.check_direct()
    e.check_streams()
    assert e.devices.wait(5)


def hold(e, seconds, asleep=0.0):
    """The app stood still this long, `asleep` of it because the PC slept."""
    e._tick_seen -= seconds
    e._tick_awake -= seconds - asleep
    e._last_cb = {k: t - seconds for k, t in e._last_cb.items()}


def words(caplog):
    return [(r.lane, r.why, r.after) for r in caplog.records if hasattr(r, "lane")]


# ------------------------------------------------- the PC slept, or the app stood still
@pytest.mark.parametrize("asleep", [0.0, 600.0])
def test_streams_that_go_on_after_a_hold_are_left_alone(e, asleep):
    with_mic(e)
    tick(e)
    hold(e, 600.0, asleep)
    tick(e)                                  # the app runs again before the mic called back
    assert e.reopened == []
    e._last_cb["mic"] = time.monotonic()     # ...and here it is
    tick(e)
    assert e.reopened == [] and e.stalls == 0


@pytest.mark.parametrize("asleep, after", [(0.0, "held"), (600.0, "slept")])
def test_a_stream_dead_after_a_hold_is_reopened_and_the_report_says_so(e, caplog, asleep, after):
    with_mic(e)
    tick(e)
    hold(e, 600.0, asleep)
    tick(e)
    assert e.reopened == []
    e._held_at -= STALL_S + 0.1              # STALL_S later, still nothing
    tick(e)
    assert e.reopened == ["Mic"]
    assert words(caplog) == [("mic", "silent", after)]


def test_a_plain_stall_says_whether_the_driver_ended_it(e, caplog):
    with_mic(e)
    tick(e)
    e.mic_stream.active = False
    e._last_cb["mic"] -= STALL_S + 0.1
    tick(e)
    assert e.reopened == ["Mic"] and words(caplog) == [("mic", "stopped", "")]


class Copy:
    """An Also play on copy, its last block `quiet` seconds ago."""
    playing, name = True, "Cable"

    def __init__(self, quiet):
        self.last_cb = time.monotonic() - quiet

    def close(self):
        pass


@pytest.mark.parametrize("copy, mon, others", [
    (None, None, "none"), (0.01, None, "playing"), (STALL_S - 0.1, None, "silent"),
    (STALL_S - 0.1, 0.01, "playing"), (None, STALL_S - 0.1, "silent")])
def test_a_silent_mic_says_what_the_other_devices_did(e, caplog, monkeypatch, copy, mon, others):
    """One device's own fault, or Windows' audio stuck (every stream open, none called)."""
    with_mic(e)
    if mon is not None:
        with_lane(e, monkeypatch)[0] = mon
    if copy is not None:
        e.copies, e.copy_names = (Copy(copy),), ("Cable",)
    e._last_cb["mic"] -= STALL_S + 0.1
    e._watch(time.monotonic())
    assert [(r.lane, r.why, r.others) for r in caplog.records if hasattr(r, "lane")] == [
        ("mic", "silent", others)]


def test_a_reopen_that_waits_for_windows_does_not_hide_that_all_were_silent(
        e, caplog, monkeypatch):
    """Windows' audio stuck: the first reopen comes back once it runs again, and by then the
    mic does too, so only the headphones were reported, as if only they had stopped."""
    with_mic(e)
    with_lane(e, monkeypatch)[0] = STALL_S + 0.1
    e._last_cb["mic"] -= STALL_S + 0.1
    e.set_mon_device = lambda name: e._last_cb.update(mic=time.monotonic())
    e._watch(time.monotonic())
    assert [(r.lane, r.others) for r in caplog.records if hasattr(r, "lane")] == [
        ("mon", "silent")]


# --------------------------------------------------------- a driver that's slow to start
def mic_driver(monkeypatch, start_s):
    made = []

    def make(**kw):
        made.append(FakeMic(start_s))
        return made[-1]
    monkeypatch.setattr(eng, "find_device", lambda kind, name: 3)
    monkeypatch.setattr(eng.sd, "query_devices", lambda idx=None: {
        "default_samplerate": 48000, "max_input_channels": 1, "name": "x"})
    monkeypatch.setattr(eng.sd, "InputStream", make)
    return made


def test_a_mic_slow_to_start_is_not_closed_before_its_first_sound(e, monkeypatch):
    """A wireless headset can take seconds to its first block: closing it made it start over."""
    made = mic_driver(monkeypatch, start_s=0.4)
    monkeypatch.setattr(enginedevices, "STALL_S", 0.2)
    SET_MIC(e, "Mic")
    tick(e)
    assert len(made) == 1                    # the start itself took longer than a stall
    e._last_cb["mic"] -= 1.0
    e._no_block["mic"] -= 1.0
    tick(e)
    assert len(made) == 1
    e._last_cb["mic"] -= RETRY_S             # nothing at all for longer than that: again
    e._no_block["mic"] -= RETRY_S
    tick(e)
    assert len(made) == 2


# ------------------------------------------------------------ an output's lane
def with_lane(e, monkeypatch):
    """The headphones on a lane whose device says it plays; since() is the test's."""
    nat = e.native
    if nat is None:
        pytest.skip("no native engine")
    assert nat.open(HEAR, None, null=True)
    e.mon_stream, e.names["mon"] = LaneOut(), "Headphones"
    e._last_try["mon"] = time.monotonic() - 60
    quiet = [0.01]
    monkeypatch.setattr(nat, "since", lambda lane: quiet[0])
    e.set_mon_device = lambda name: (e.reopened.append(name),
                                     e._last_try.update(mon=time.monotonic()))
    return quiet


def test_a_lane_that_says_it_plays_but_does_not_is_reopened_without_a_loop(
        e, monkeypatch, caplog):
    quiet = with_lane(e, monkeypatch)
    tick(e)
    assert e.reopened == []
    quiet[0] = STALL_S + 0.5
    tick(e)
    assert e.reopened == ["Headphones"] and words(caplog) == [("mon", "silent", "")]
    for _i in range(5):                      # still silent: it waits longer each time
        tick(e)
    assert e.reopened == ["Headphones"]


def test_a_lane_is_not_reopened_right_after_a_hold(e, monkeypatch):
    quiet = with_lane(e, monkeypatch)
    tick(e)
    hold(e, 600.0, 600.0)
    quiet[0] = 600.0
    tick(e)
    assert e.reopened == []
    quiet[0] = 0.01
    e._held_at -= STALL_S + 0.1
    tick(e)
    assert e.reopened == []


def test_how_long_a_device_was_gone_is_counted(e, monkeypatch):
    got = []
    e.device_back = lambda s, **w: got.append((round(s), w))
    quiet = with_lane(e, monkeypatch)
    quiet[0] = 4.0
    tick(e)
    assert e.reopened and got == []
    e.errors["mon"] = "gone"                 # opening it again failed at first
    s, e.mon_stream = e.mon_stream, None
    e._last_try["mon"] = time.monotonic()
    tick(e)
    e.errors.clear()
    e.mon_stream, quiet[0] = s, 0.01
    tick(e)
    tick(e)
    assert got == [(4, {"lane": "mon", "why": "silent", "back": "later"})]


def test_a_night_asleep_is_not_time_without_sound(e, monkeypatch):
    got = []
    e.device_back = lambda s, **w: got.append(round(s))
    quiet = with_lane(e, monkeypatch)
    tick(e)
    hold(e, 30000.0, 30000.0)
    quiet[0] = 30000.0
    tick(e)
    e._held_at -= 2.0
    tick(e)
    assert e.reopened == ["Headphones"]
    quiet[0] = 0.01
    tick(e)
    assert got == [2]


def test_a_device_switched_away_from_is_not_counted_as_back(e, monkeypatch):
    got = []
    e.device_back = lambda *a, **w: got.append(a)
    quiet = with_lane(e, monkeypatch)
    quiet[0] = 4.0
    tick(e)
    e.names["mon"], quiet[0] = "Speakers", 0.01
    tick(e)
    assert got == [] and e._gone == {}


# ------------------------------------------------------------------ the device thread
def test_the_device_thread_waking_first_after_a_hold_reopens_nothing(e):
    """The app stood still with a check already handed over: the device thread looked at the
    streams before the window had noticed, and reopened a mic that ran again by itself."""
    with_mic(e)
    e.check_direct()
    hold(e, 5.0)
    assert e._watch(time.monotonic()) == [] and e.reopened == []
    tick(e)                                  # the window ticks again: a hold, no stall
    assert e.reopened == []
    e._held_at -= STALL_S + 0.1              # ...and the mic really doesn't come back
    tick(e)
    assert e.reopened == ["Mic"]


def test_a_stuck_driver_holds_up_neither_the_window_nor_the_other_lanes(e, monkeypatch):
    if e.native is None:
        pytest.skip("no native engine")
    gate = threading.Event()
    with_mic(e)
    e.set_mic_device = lambda name: (e.reopened.append(name), gate.wait(10))
    assert e.native.open(HEAR, None, null=True)
    try:
        tick(e)
        e._last_cb["mic"] -= STALL_S + 0.1
        blocks = e.native.stats(HEAR)[0]
        t0 = time.monotonic()
        for _i in range(20):                 # the window's ticks go on...
            e.check_direct()
            e.check_streams()
            time.sleep(0.02)
        assert time.monotonic() - t0 < 2.0
        assert e.native.stats(HEAR)[0] > blocks + 5   # ...and so does the other lane
        assert e.reopened == ["Mic"]         # one try, not one per tick
    finally:
        gate.set()
        assert e.devices.wait(5)
        e.native.close(HEAR)


@pytest.mark.parametrize("asleep, slow", [(True, False), (False, True)])
def test_time_asleep_is_not_a_slow_driver(monkeypatch, caplog, asleep, slow):
    clock = [100.0]
    monkeypatch.setattr(engineparts, "awake_clock", lambda: lambda: clock[0])
    if asleep:                               # (the plain clock went on through the night)
        real = time.monotonic
        monkeypatch.setattr(engineparts.time, "monotonic",
                            lambda: real() + (3000.0 if job.is_set() else 0.0))
    job, done = threading.Event(), threading.Event()

    def work():
        job.set()
        if not asleep:
            clock[0] += 7.0
    w = DeviceWorker("test-devices")
    with caplog.at_level(logging.WARNING, logger="engine.playback.engine"):
        w.run(work, lambda _r: done.set(), "rescan")
        assert done.wait(5)
        w.stop()
    said = [(r.work, r.took) for r in caplog.records if hasattr(r, "work")]
    assert said == ([("rescan", "5-15s")] if slow else [])
    assert ("took" in caplog.text) == slow


@pytest.mark.parametrize("what, took, warns", [
    ("reopen", 3.0, False), ("reopen", 7.0, True), ("rescan", 3.0, True)])
def test_a_reopen_of_a_few_seconds_is_no_warning(monkeypatch, caplog, what, took, warns):
    clock, done = [100.0], threading.Event()
    monkeypatch.setattr(engineparts, "awake_clock", lambda: lambda: clock[0])
    w = DeviceWorker("test-devices")
    with caplog.at_level(logging.INFO, logger="engine.playback.engine"):
        w.run(lambda: clock.__setitem__(0, clock[0] + took), lambda _r: done.set(), what)
        assert done.wait(5)
        w.stop()
    (r,) = [r for r in caplog.records if hasattr(r, "work")]
    assert (r.levelno >= logging.WARNING) == warns


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' clocks")
def test_a_hold_is_told_from_sleep_by_the_awake_clock(e):
    tick(e)
    assert e._held_why == "" and e._tick_awake > 0
    hold(e, 30.0)
    e._note_tick(time.monotonic())
    assert e._held_why == "held"


def test_the_app_counts_a_song_that_waited(monkeypatch, request):
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    window = request.getfixturevalue("main_window")
    counted.clear()
    window.engine._write_gaps({}, 48000)
    assert counted == ["song-waited-for-drive"] and counted[0] in usage.FEATURES


def test_the_window_counts_a_device_that_came_back(monkeypatch, request):
    got = []
    monkeypatch.setattr(usage, "timed", lambda what, s, **w: got.append((what, s, w)))
    window = request.getfixturevalue("main_window")
    window.engine.device_back(3.0, lane="mon", why="silent", back="at-once")
    assert ("device-gone", 3.0, {"lane": "mon", "why": "silent", "back": "at-once"}) in got
