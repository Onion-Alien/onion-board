"""One sound device whose driver takes 10 s to open, at the start of the app or as one is
picked: the others play meanwhile, a sound pressed is heard on them, and the app says which
device it's still waiting for (engine/playback/reopens.py, each)."""
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent

from conftest import devices_done, process_events
from engine.mic import directmic
from engine.playback import engine as eng
from engine.playback import enginedevices, nativeengine, reopens
from engine.playback.engineparts import SR, DeviceWorker
from soundboard.control.hotkeys import winkeys
from soundboard.features.routing import devicecontrol
from soundboard.features.routing.devicecontrol import DeviceControl
from soundboard.sounds.library import Config
from soundboard.ui.window import mainwindow as main
from test_one_stuck_device import Driver, drv, e  # noqa: F401  (the fake slow driver)

LANES = nativeengine.LANES
CABLE = "CABLE Input (VB-Audio Virtual Cable)"
INS = ["Desk Mic", "Other Mic", "CABLE Output (VB-Audio Virtual Cable)"]
OUTS = ["Headset", "Speakers", CABLE, "Capture", "Mixer"]
PLAN = {"mic": "Mic", "main": "Cable", "mon": "Headset", "obs": "Stream",
        "copies": ["Copy A", "Copy B"], "vm": None}
SOON = 6.0   # by when the healthy ones play (the slow one takes 10 s)


def soon(until, secs=SOON):
    end = time.monotonic() + secs
    while not until() and time.monotonic() < end:
        time.sleep(0.01)
    return until()


# ------------------------------------------------------------------ the opening itself

@pytest.mark.parametrize("slow", ["mic", "main", "mon", "obs", "copy 1", "copy 2"])
def test_a_stuck_device_holds_up_no_other(e, drv, slow):  # noqa: F811
    """Whichever it is, first or last in line."""
    first = nativeengine.LANE_COPY
    every = {"mic": "mic", "main": LANES["main"], "mon": LANES["mon"], "obs": LANES["obs"],
             "copy 1": first, "copy 2": first + 1}
    e.close_streams()
    drv.opened.clear()
    drv.stuck = ("open", every[slow])
    mw = SimpleNamespace(engine=e, micctl=SimpleNamespace(_cable_ends=lambda main, vm: ["end"]))
    got = []
    assert e.devices.claim()
    e.devices.run(lambda: DeviceControl._open_devices(SimpleNamespace(mw=mw), PLAN),
                  lambda r: (got.append(r), e.devices.release()), "open")
    others = {v for k, v in every.items() if k != slow}
    if slow.startswith("copy"):   # (a copy takes the next lane that's free)
        assert soon(lambda: len(drv.opened) == 5)
    else:
        assert soon(lambda: others <= set(drv.opened))
    assert drv.entered.is_set() and not drv.go.is_set() and got == []
    assert e.devices.busy   # nobody else gets the devices till the slow one is done
    drv.go.set()
    assert e.devices.wait(5) and got == [["end"]]
    assert len(drv.opened) == 6 and e.errors == {} and e.copies_down() == []


def test_two_stuck_ones_hold_up_no_other_either(monkeypatch):
    monkeypatch.setattr(reopens, "STUCK_S", 0.1)
    r = reopens.Reopens(DeviceWorker("test-devices"))
    go, done = threading.Event(), []

    def slow(k):
        go.wait(8)
        done.append(k)
    t = threading.Thread(target=lambda: r.each(
        [("a", lambda: slow("a")), ("b", lambda: slow("b")), ("c", lambda: done.append("c"))]),
        daemon=True)
    t.start()
    assert soon(lambda: done == ["c"], 3)
    assert r.waiting() == ["a", "b"] and r.opened() == ["c"] and r.opened() == []
    assert t.is_alive()
    go.set()
    t.join(5)
    assert not t.is_alive() and sorted(done) == ["a", "b", "c"] and r.waiting() == []
    for w in r._beside:
        assert w.wait(5)
        w.stop()


def test_devices_that_get_on_open_one_after_another():
    """On this thread, in order: beside each other only past a stuck one."""
    r = reopens.Reopens(DeviceWorker("test-devices"))
    ran = []
    r.each([(k, lambda k=k: ran.append((k, threading.current_thread()))) for k in "abc"])
    assert ran == [(k, threading.current_thread()) for k in "abc"] and r.opened() == []
    for w in r._beside:
        assert w.wait(5)
        w.stop()


def test_one_that_raises_leaves_the_others_open():
    r = reopens.Reopens(DeviceWorker("test-devices"))
    ran = []

    def bad():
        raise OSError("gone")
    with pytest.raises(OSError):
        r.each([("a", bad), ("b", lambda: ran.append("b"))])
    assert ran == ["b"] and r.waiting() == [] and r.free("a")
    for w in r._beside:
        assert w.wait(5)
        w.stop()


# ------------------------------------------------------------------ in the app

@pytest.fixture
def start(qapp, app_dir, drv, monkeypatch):  # noqa: F811
    """start(): the app's window on the fake driver, with a mic, the cable, headphones, a
    stream output and a copy picked."""
    class Mic:
        active = True

        def __init__(self, **kw):
            self.device = kw["device"]
            drv.hang("open", "mic")

        def start(self):
            drv.opened.append("mic")

        def stop(self):
            pass

        close = abort = stop
    names = [*OUTS, *INS]

    def list_devices(kind):
        return [{"index": names.index(n), "name": n} for n in (INS if kind == "input" else OUTS)]
    monkeypatch.setattr(eng, "list_devices", list_devices)
    monkeypatch.setattr(eng, "find_device", lambda kind, n: names.index(n) if n in names else None)
    monkeypatch.setattr(eng, "default_device_name", lambda kind: None)
    monkeypatch.setattr(eng, "endpoint_of", lambda i: None)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda i: {
        "name": names[i], "max_output_channels": 2, "max_input_channels": 1,
        "default_samplerate": 48000.0})
    monkeypatch.setattr(enginedevices, "open_input", lambda **kw: Mic(**kw))
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(reopens, "STUCK_S", 0.3)
    monkeypatch.setattr(devicecontrol, "START_WAIT_S", 0.5)
    real = eng.Engine.__init__

    def init(self, *a, **kw):
        real(self, *a, **kw)
        self.native = nativeengine.NativeEngine((drv, drv))
    monkeypatch.setattr(eng.Engine, "__init__", init)
    windows = []

    def go(route="cable"):
        Config(route=route, main_device=CABLE, mon_device="Headset", mic_device="Desk Mic",
               obs_device="Capture", also_send=["Mixer"], setup_done=True,
               mic_first=True).save()
        windows.append(main.MainWindow())
        return windows[-1]
    yield go
    drv.go.set()
    for w in windows:
        w.soundctl._load_thread.join(15)
        w.engine.devices.wait(5)
        w.close()
        w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def song():
    t = np.arange(SR) / SR
    return np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1).astype(np.float32) * 0.3


def press(w):
    """A sound pressed now, and the outputs it plays on."""
    v = w.engine.play("a", song(), 1.0)
    return {k for k in v.data if k not in v.done}


@pytest.mark.parametrize("slow, name", [
    ("mic", "Desk Mic"), ("main", CABLE), ("mon", "Headset"), ("obs", "Capture")])
def test_the_others_play_while_one_is_stuck_at_the_start(start, drv, qapp, slow, name):  # noqa: F811
    drv.stuck = ("open", "mic" if slow == "mic" else LANES[slow])
    w = start()
    every = {"mic", LANES["main"], LANES["mon"], LANES["obs"], nativeengine.LANE_COPY}
    assert process_events(qapp, lambda: every - {drv.stuck[1]} <= set(drv.opened), SOON)
    assert not drv.go.is_set() and drv.stuck[1] not in drv.opened
    healthy = {"main", "mon", "obs"} - {slow}
    assert w.engine.active_outputs() == healthy and healthy <= press(w)
    # ...and the app says which one it waits for, and no error
    said = w.mic_reason if slow == "main" else w.dev_hint   # (on that device's card)
    assert process_events(qapp, lambda: f"Still waiting for <b>{name}" in said.text(), 3)
    assert not said.isHidden() and name in w.statusctl._audio_said
    if slow == "main":
        assert w.mic_line.text() == "Starting…" == w.mic_pill.text()
    drv.go.set()
    devices_done(w)
    assert process_events(qapp, lambda: "waiting" not in said.text(), 3)
    assert w.statusctl._audio_said == "" and w.engine.errors == {}
    assert w.engine.active_outputs() == {"main", "mon", "obs"}
    assert len(drv.opened) == 5   # (nothing opened twice)
    assert drv.overlap == []


@pytest.mark.parametrize("slow", ["mon", "main"])
def test_a_picked_device_that_s_stuck_holds_up_no_other(start, drv, qapp, slow):  # noqa: F811
    """Your headphones moved to what others heard before, and those to another device: two
    are opened for one click. Whichever is stuck, the other plays."""
    w = start()
    devices_done(w)
    drv.opened.clear()
    drv.stuck = ("open", LANES[slow])
    w.cfg.route, w.cfg.main_device = "device", "Speakers"   # (opened with the next pick)
    w.cb_mon.setCurrentIndex(w.cb_mon.findData("Mixer"))
    w.cfg.also_send = []
    w.routectl.on_device(w.cb_mon, "mon_device")
    other = {"mon": "main", "main": "mon"}[slow]
    assert process_events(qapp, lambda: LANES[other] in drv.opened, SOON)
    assert not drv.go.is_set()
    assert other in press(w) and slow not in press(w)
    picked = {"mon": "Mixer", "main": "Speakers"}[slow]
    said = w.mic_reason if slow == "main" else w.dev_hint
    assert process_events(qapp, lambda: f"Still waiting for <b>{picked}" in said.text(), 3)
    drv.go.set()
    devices_done(w)
    assert w.engine.names["mon"] == "Mixer" and w.engine.names["main"] == "Speakers"
    assert process_events(qapp, lambda: "waiting" not in said.text(), 3)


def test_straight_into_the_mic_that_s_slow_offers_no_repair(start, drv, qapp, monkeypatch):  # noqa: F811
    """It's still starting: "Can't reach it" with a Repair button would send people to fix
    what isn't broken."""
    monkeypatch.setattr(directmic, "status", lambda mic: "ok")
    monkeypatch.setattr(directmic, "works", lambda s: s == "ok")
    monkeypatch.setattr(directmic, "needs_repair", lambda s: False)

    def slow(self, callback):
        drv.go.wait(10)
        raise RuntimeError("no effect here")
    monkeypatch.setattr(eng.Engine, "_open_direct", slow)
    w = start(route="mic")
    assert process_events(qapp, lambda: "Still waiting for <b>Desk Mic" in w.mic_reason.text(),
                          SOON)
    assert w.mic_line.text() == "Starting…" == w.mic_pill.text() and w.btn_install.isHidden()
    assert w.engine.active_outputs() == {"mon", "obs"}


def test_a_quit_while_one_is_stuck_leaves_nothing_open(start, drv, qapp):  # noqa: F811
    drv.stuck = ("open", LANES["main"])
    w = start()
    assert process_events(qapp, lambda: LANES["mon"] in drv.opened, SOON)
    w._shut_down = True
    t0 = time.monotonic()
    w.engine.shutdown(wait_s=0.2)
    assert time.monotonic() - t0 < 1.5
    drv.go.set()
    assert soon(lambda: not drv.on and w.engine.mic_stream is None)
    w._shut_down = False   # (the fixture closes it)
