"""A sound device that won't open: each reason faked, what the engine does about it, and what
its log line says (a warning only when something is wrong; the reason as a fixed word)."""
import logging
import time

import pytest

from engine.playback import engine as eng
from engine.playback import enginedevices, nativeengine, openwhy
from engine.playback.engineparts import RETRY_S
from soundboard.core.reports import usagelog

HEAR, SPEAKERS = nativeengine.LANE_HEAR, "Speakers"


class Lib:
    """The engine's DLL, its answers to an open picked by the test."""

    def __init__(self):
        self.result, self.err, self.way = 0, 0, 0

    def ob_eng_open(self, *_a):
        return self.result

    def ob_eng_open_err(self, _lane):
        return self.err

    def ob_eng_open_way(self, _lane):
        return self.way

    def ob_eng_open_ways(self, buf, _n):
        buf.value = b"as asked|a bigger buffer|DirectSound|the default device"
        return 1

    def ob_eng_device_rate(self, _lane):
        return 48000

    def ob_eng_running(self, _lane):
        return 1

    def __getattr__(self, _name):
        return lambda *_a: 0


@pytest.fixture
def lib():
    return Lib()


@pytest.fixture
def board(monkeypatch, lib):
    """An Engine whose headphones are "Speakers", on the faked DLL."""
    e = eng.Engine()
    nat = nativeengine.NativeEngine((lib, lib))
    nat.fault_level = e._fault_level
    e.native = nat
    monkeypatch.setattr(eng, "find_device", lambda kind, name: 0)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda *_a: {
        "name": SPEAKERS, "max_output_channels": 2, "max_input_channels": 1,
        "default_samplerate": 48000.0})
    yield e
    e.shutdown()


def lines(caplog, level=logging.WARNING):
    return [r for r in caplog.records if r.levelno >= level and hasattr(r, "why")]


REASONS = [(-3, -19, "in-use"), (-3, -6, "not-allowed"), (-3, -200, "format"),
           (-3, -202, "exclusive"), (-3, -47, "no-service"), (-3, -22, "changed"),
           (-3, -401, "driver"), (-3, -1, "other"), (-4, 0, "same-name")]


@pytest.mark.parametrize("result, err, why", REASONS)
def test_a_device_that_wont_open_says_why_and_is_tried_again(board, lib, caplog, result, err, why):
    lib.result, lib.err = result, err
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
        board.set_mon_device(SPEAKERS)
    said = lines(caplog)
    assert len(said) == 2   # (the lane's line and the engine's, once each, not every try)
    for r in said:
        sent, _ = usagelog._read(r)
        assert (sent["why"], sent["dev"], sent.get("code", 0)) == (why, "headphones", err)
        assert SPEAKERS not in str(sent)
    assert "mon" in board.errors and board.mon_stream is None   # the window says so
    lib.result = lib.err = 0
    board._last_try["mon"] = time.monotonic() - RETRY_S * 2 - 0.1
    board._watch(time.monotonic())
    assert "mon" not in board.errors and board.native.is_open(HEAR)


def test_an_unplugged_device_is_no_warning(board, lib, caplog, monkeypatch):
    """Gone from Windows' list, or never there at the start: nothing is wrong."""
    with caplog.at_level(logging.DEBUG):
        lib.result = -2
        board.set_mon_device(SPEAKERS)
        monkeypatch.setattr(eng, "find_device", lambda kind, name: None)
        board.set_mon_device("Headset")
        board.set_mic_device("Headset mic")
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert {r.why for r in lines(caplog, logging.INFO)} == {"unplugged"}
    assert set(board.errors) == {"mon", "mic"}   # ...but the window still says it


def test_plugged_in_again_but_in_use_is_still_a_warning(board, lib, caplog):
    lib.result = -2
    board.set_mon_device(SPEAKERS)
    lib.result, lib.err = -3, -19
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
    assert {r.why for r in lines(caplog)} == {"in-use"}


def test_a_restart_of_windows_audio_is_no_warning_and_is_over_soon(board, lib, caplog):
    """The mic effect's set-up restarts Windows' audio: no device opens for some seconds.
    Expected, so no warning (the native engine's own line was one: most of all the reports
    of a device that won't open), and tried again at a steady pace, not a doubling one:
    the headphones stayed silent for seconds after Windows' audio was back."""
    lib.result, lib.err = -3, -200
    board.note_audio_restart()
    with caplog.at_level(logging.DEBUG):
        for _ in range(8):
            board.set_mon_device(SPEAKERS)
            assert board._retry_wait("mon") <= 2.0
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    caplog.clear()
    board._restart_until = 0.0   # over, and it still doesn't open: that's a fault
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
        board.set_mon_device(SPEAKERS)
    assert len(lines(caplog)) == 2
    assert board._retry_wait("mon") == RETRY_S * 2   # (counted from the restart's end)


def test_a_lane_that_stops_while_windows_audio_restarts_is_reopened(board, lib, monkeypatch):
    board.set_mon_device(SPEAKERS)
    lib.ob_eng_running = lambda _lane: 0
    board.note_audio_restart()
    board._lane_down["mon"] = time.monotonic() - 5.0
    opened = []
    monkeypatch.setattr(board, "set_mon_device", opened.append)
    assert board._watch(time.monotonic()) == ["mon"] and opened == [SPEAKERS]


def test_another_way_in_says_why_the_first_didnt_work(board, lib, caplog):
    lib.err, lib.way = -19, 2
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
    (r,) = lines(caplog)
    assert (r.why, r.dev, r.code) == ("in-use", "headphones", -19)
    assert "DirectSound" in r.getMessage() and board.native.is_open(HEAR)


@pytest.mark.parametrize("args, why, code", [
    (("x", -9999, (2, -2004287478, "")), "in-use", -2004287478),    # 0x8889000A, signed
    (("x", -9999, (2, 0x80070005, "")), "not-allowed", 0x80070005),
    (("x", -9999, (2, 0x88890010, "")), "no-service", 0x88890010),
    (("x", -9997), "format", -9997), (("x", -9985), "in-use", -9985),
    (("x", -1), "other", -1), (("x",), "other", 0), (("x", None), "other", 0)])
def test_the_mics_errors_have_the_same_words(args, why, code):
    assert openwhy.of(Exception(*args)) == (why, code)


def test_only_fixed_words_and_a_number_leave_the_pc():
    def read(**extra):
        r = logging.LogRecord("engine.playback.engine", logging.WARNING, "engine/x.py", 1,
                              "%s", ("Bob's Headset",), None)
        r.__dict__.update(extra)
        return usagelog._read(r)[0]
    good = read(why="in-use", dev="mic", code=-19)
    assert (good["why"], good["dev"], good["code"]) == ("in-use", "mic", -19)
    for bad in ({"why": "Bob's Headset"}, {"why": "in-use", "dev": "Bob's Headset"},
                {"why": "in-use", "code": "Bob's Headset"}, {"why": "in-use", "code": 1 << 40}):
        assert "Bob" not in str(read(**bad)) and "code" not in read(**bad)


def test_one_another_app_has_is_tried_every_few_seconds(board, lib):
    """Not 5, 10, 20, 40, 60 s apart: it's free the moment that app lets go."""
    lib.result, lib.err = -3, -19
    for _ in range(6):
        board.set_mon_device(SPEAKERS)
    assert board._retry_wait("mon") == RETRY_S and board.whys == {"mon": "in-use"}
    lib.err = -401
    for _ in range(3):
        board.set_mon_device(SPEAKERS)
    assert board._retry_wait("mon") > RETRY_S and board.whys == {"mon": "driver"}
    lib.result = 0
    board.set_mon_device(SPEAKERS)
    assert board.whys == {}
