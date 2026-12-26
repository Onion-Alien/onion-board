"""Two outputs Windows calls the same (two monitors of one model, a second cable, a headset
listed twice while it comes back): the engine got only the name, refused to guess, and
whichever was picked stayed silent."""
import logging

import pytest

from engine.capture import appaudio
from engine.playback import engine as eng
from engine.playback import devicelist, nativeengine, openwhy
from conftest import devices_done
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen
from test_open_fails import Lib

NAME = "Monitor (NVIDIA High Definition Audio)"
A, B, C = (f"{{{c * 8}-0000-0000-0000-000000000000}}" for c in "abc")
SET_MON = eng.Engine.set_mon_device   # (the window's fixture opens nothing)
MAIN, HEAR = nativeengine.LANES["main"], nativeengine.LANES["mon"]


class Pc(Lib):
    """Windows and the engine's DLL. `live`: [(id, name)], the outputs there are right now;
    `listed`: the ones PortAudio read at its last scan. The DLL's side is ob_eng_open's own
    rules (obengine.cpp)."""

    def __init__(self, monkeypatch, *live):
        super().__init__()
        self.live, self.on, self.ids_work = list(live), {}, True
        self.default = 0
        monkeypatch.setattr(devicelist, "_ids", {}, raising=False)
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(eng, "endpoint_of", lambda i: self.listed[i][0]
                            if self.ids_work else None)
        self.scan()

    def scan(self):
        self.listed = list(self.live)
        devs = [{"name": n, "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2,
                 "default_samplerate": 48000.0} for _g, n in self.listed]
        api = {"name": "Windows WASAPI", "default_input_device": -1,
               "default_output_device": self.default}
        self.monkeypatch.setattr(eng.sd, "query_hostapis",
                                 lambda i=None: [api] if i is None else api)
        self.monkeypatch.setattr(eng.sd, "query_devices",
                                 lambda i=None: devs if i is None else devs[i])
        self.monkeypatch.setattr(devicelist, "_listing", None)
        devicelist._listed()   # (as rescan() does: the list is kept)

    def ob_eng_params(self, *_a):
        return 1

    def ob_eng_close(self, lane):
        self.on.pop(lane, None)

    def ob_eng_open(self, lane, name, *how):
        name = name.decode()
        endpoint, only = (how[0].decode(), how[1]) if len(how) == 5 else ("", 0)
        self.on.pop(lane, None)
        hits = [g for g, _n in self.live if g == endpoint]
        if not hits and endpoint and only:
            return -2
        hits = hits or [g for g, n in self.live if n == name]
        if len(hits) > 1:
            return -4
        if not hits:
            return -2
        self.on[lane] = hits[0]
        return 0


@pytest.fixture
def pc(monkeypatch):
    return Pc(monkeypatch, (A, NAME), (B, NAME))


@pytest.fixture
def board(pc):
    e = eng.Engine()
    e.native = nativeengine.NativeEngine((pc, pc))
    yield e
    e.shutdown()


@pytest.mark.parametrize("key, lane", [("main", MAIN), ("mon", HEAR),
                                       ("obs", nativeengine.LANES["obs"])])
def test_each_of_two_plays_when_picked(pc, board, key, lane):
    assert [d["name"] for d in eng.list_devices("output")] == [NAME, NAME + " #2"]
    for name, want in ((NAME, A), (NAME + " #2", B), (NAME, A)):
        getattr(board, f"set_{key}_device")(name)
        assert pc.on.get(lane) == want and not board.errors


def test_also_play_on_reaches_the_second_one(pc, board):
    board.set_copy_devices((NAME, NAME + " #2"))
    assert not board.copies_down()
    assert {t.name: pc.on[t.lane] for t in board.copies} == {NAME: A, NAME + " #2": B}


def test_a_device_listed_twice_for_a_moment_plays_on(pc, board):
    """A headset that comes back: Windows has its old and its new entry at once, then only
    the new one. The app's own list is from before."""
    pc.live = [(A, NAME)]
    pc.scan()
    board.set_mon_device(NAME)
    pc.live = [(A, NAME), (B, NAME)]
    board.set_mon_device(NAME)      # (the watchdog's reopen)
    assert pc.on[HEAR] == A and not board.errors
    pc.live = [(B, NAME)]
    board.set_mon_device(NAME)
    assert pc.on[HEAR] == B and not board.errors


def test_a_scan_in_that_moment_doesnt_tie_the_app_to_the_old_entry(pc, board):
    board.set_mon_device(NAME)
    pc.live = [(B, NAME)]
    board.set_mon_device(NAME)      # known to be two: not the other one by itself
    assert HEAR not in pc.on and board.whys["mon"] == openwhy.UNPLUGGED
    pc.scan()                       # (_recover_devices: Windows lists that name)
    board.set_mon_device(NAME)
    assert pc.on[HEAR] == B and not board.errors


def test_a_picked_one_is_kept_by_windows_id(pc, board):
    second = NAME + " #2"
    eng.remember_output(second)
    pc.live = [(B, NAME), (A, NAME)]     # listed the other way round
    pc.scan()
    assert [d["name"] for d in eng.list_devices("output")] == [second, NAME]
    board.set_mon_device(second)
    assert pc.on[HEAR] == B
    pc.live = [(B, NAME)]                # the first one unplugged: still the second
    pc.scan()
    assert [d["name"] for d in eng.list_devices("output")] == [second]
    board.set_mon_device(second)
    assert pc.on[HEAR] == B
    pc.live = [(A, NAME)]                # itself unplugged: never the other one instead
    pc.scan()
    board.set_mon_device(second)
    board.set_copy_devices((second,))
    assert not pc.on and board.whys["mon"] == openwhy.UNPLUGGED
    assert board.copies_down() == [second]
    assert eng.unplugged_twin(second, pc.live)
    pc.live = [(A, NAME), (C, NAME)]     # back under a new id (another port, a new driver)
    assert not eng.unplugged_twin(second, pc.live)
    pc.scan()
    board.set_mon_device(second)
    assert pc.on[HEAR] == C


def test_one_device_of_a_name_isnt_tied_to_its_id(pc, board):
    pc.live = [(A, NAME)]
    pc.scan()
    eng.remember_output(NAME)
    assert not devicelist._ids


def test_when_it_cant_tell_it_says_so(pc, board, caplog):
    pc.ids_work = False
    with caplog.at_level(logging.WARNING):
        board.set_mon_device(NAME + " #2")
    assert board.whys["mon"] == openwhy.SAME_NAME
    assert f"two devices called {NAME}," in board.errors["mon"]   # (as Windows shows them)
    assert "another app" not in board.errors["mon"]


def test_the_default_output_is_the_right_one_of_two(pc):
    assert devicelist.name_of_endpoint(NAME, B) == NAME + " #2"
    assert devicelist.name_of_endpoint(NAME, A) == NAME
    assert devicelist.name_of_endpoint(NAME, C) == NAME   # (not listed yet)


@pytest.fixture
def window(main_window, pc, monkeypatch):  # noqa: F811
    devicelist.use_output_ids(main_window.cfg.output_ids)
    main_window.engine.native = nativeengine.NativeEngine((pc, pc))
    monkeypatch.setattr(eng.Engine, "set_mon_device", SET_MON)
    main_window.engine.__dict__.pop("set_mon_device", None)
    main_window._default_timer.stop()
    monkeypatch.setattr(appaudio, "default_output_name", lambda: NAME)
    main_window.devctl._init_devices()
    return main_window


def test_a_pick_in_the_window_plays_and_is_saved(window, pc, caplog):
    second = NAME + " #2"
    with caplog.at_level(logging.DEBUG):
        window.cb_mon.setCurrentIndex(window.cb_mon.findData(second))
        window.routectl.on_device(window.cb_mon, "mon_device")
        devices_done(window)
    assert pc.on[HEAR] == B and window.cfg.mon_device == second
    assert window.cfg.output_ids == {NAME: A, second: B}
    assert B not in caplog.text and A not in caplog.text   # Windows' ids aren't logged


def test_the_headphones_follow_the_second_one_as_windows_default(window, pc, monkeypatch):
    window.cfg.mon_follows_default = True
    window._default_out = NAME   # (asked at the start, before the devices were listed)
    monkeypatch.setattr(appaudio, "default_output_name", lambda: NAME + " #2")
    window.devctl._init_devices()
    assert window.cfg.mon_device == NAME + " #2" and pc.on[HEAR] == B


def test_the_window_says_two_devices_share_the_name(window, pc):
    pc.ids_work = False
    window.engine.set_mon_device(NAME)
    window.statusctl._update_status()
    assert "two devices called" in window.dev_hint.text()
    assert "Plugged in?" not in window.dev_hint.text()


def test_a_narrow_box_still_says_which_of_the_two(qapp):
    from soundboard.ui.kit.controls.cutcombo import CutCombo
    box = CutCombo()
    room = box.fontMetrics().horizontalAdvance(NAME) - 1
    assert box._cut(NAME + " #2", room).endswith("… #2")
    assert box._cut(NAME, room).endswith("…")
    assert box._cut("Speakers #2", 1000) == "Speakers #2"


def test_no_rescans_while_only_the_other_one_is_there(window, pc, monkeypatch, qapp):
    """Each re-scan cuts every device's sound for a moment."""
    from test_idle_cpu import recover
    scans = []
    monkeypatch.setattr(window.devctl, "_refresh_off_ui",
                        lambda: scans.append(1) or window.engine.devices.release())
    monkeypatch.setattr(appaudio, "endpoint_names", lambda kind: {n for _g, n in pc.live})
    monkeypatch.setattr(appaudio, "endpoints", lambda kind: list(pc.live))
    second = NAME + " #2"
    eng.remember_output(second)
    pc.live = [(A, NAME)]
    pc.scan()
    window.engine.set_mon_device(second)
    assert "mon" in window.engine.errors
    recover(window, qapp)
    assert not scans
    pc.live = [(A, NAME), (B, NAME)]   # plugged in again
    recover(window, qapp)
    assert len(scans) == 1
