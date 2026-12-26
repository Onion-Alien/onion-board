"""PortAudio's list that isn't there yet when the start picks the devices (a slow driver, a
busy PC): it picked from an empty one, and nothing looked again."""
import threading

import pytest

from conftest import devices_done
from engine.playback import devicelist
from soundboard import __version__
from soundboard.control.hotkeys import winkeys
from soundboard.features.routing import devicecontrol
from soundboard.sounds.config import Config
from test_route_freeze import CABLE, openers, start  # noqa: F401
from test_setupwizard import INS, OUTS


@pytest.fixture
def devices(monkeypatch):
    """(start's fake devices) PortAudio with these: it lists them once the event is set."""
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(devicelist, "_asker", devicelist._Asker())
    monkeypatch.setattr(devicelist, "_seen", {})
    monkeypatch.setattr(devicelist, "_listing", None)
    there = threading.Event()
    listed = [{"name": n, "hostapi": 0, "max_input_channels": 2 * (n in INS),
               "max_output_channels": 2 * (n in OUTS)} for n in INS + OUTS]

    def query_devices():
        there.wait(20)
        return listed
    monkeypatch.setattr(devicelist.sd, "query_devices", query_devices)
    monkeypatch.setattr(devicelist.sd, "query_hostapis", lambda: [
        {"name": "Windows WASAPI", "default_input_device": INS.index("Desk Mic"),
         "default_output_device": len(INS) + OUTS.index("Speakers")}])
    yield there
    there.set()


@pytest.fixture
def listed_after_the_pick(devices, monkeypatch):
    real = devicecontrol.DeviceControl._device_plan

    def plan(self):
        out = real(self)
        devices.set()
        return out
    monkeypatch.setattr(devicecontrol.DeviceControl, "_device_plan", plan)


def saved(**kw):
    Config(mic_first=True, stats_version=__version__, route="cable", **kw).save()


def check(w):
    devices_done(w)
    assert {k: w.engine.names[k] for k in ("main", "mic", "mon")} == {
        "main": CABLE, "mic": "Desk Mic", "mon": "Speakers"}
    assert (w.cb_mic.currentText(), w.cb_mic.count()) == ("Desk Mic", 2)   # (never the cable)
    assert w.cb_mon.currentText() == "Speakers"
    assert (w.cfg.route, w.cfg.main_device) == ("cable", CABLE)


def test_a_late_list_still_sends_the_sounds_into_the_cable(start, listed_after_the_pick,  # noqa: F811
                                                           monkeypatch):
    openers(monkeypatch)
    saved(main_device=CABLE, mic_device="Desk Mic", mon_device="Speakers")
    check(start())


def test_a_late_list_still_finds_the_first_mic_and_headphones(start, listed_after_the_pick,  # noqa: F811
                                                              monkeypatch):
    openers(monkeypatch)
    saved()
    check(start())


def test_a_list_in_time_is_picked_from_once(start, devices, monkeypatch):  # noqa: F811
    devices.set()
    picked, real = [], devicecontrol.DeviceControl._pick_devices
    monkeypatch.setattr(devicecontrol.DeviceControl, "_pick_devices",
                        lambda self: (picked.append(1), real(self))[1])
    openers(monkeypatch)
    saved(main_device=CABLE)
    check(start())
    assert picked == [1]
