"""One sound device whose driver takes 10 s to open or close, while another one stopped too:
the healthy one is reopened meanwhile (engine/playback/reopens.py), and nothing else that uses
the devices (a re-scan, a device picked in the window) gets in between."""
import threading
import time

import pytest

from engine.playback import engine as eng
from engine.playback import enginedevices, nativeengine, reopens
from engine.playback.engine import Engine
from engine.playback.enginedevices import LaneOut
from engine.playback.enginenative import NativeCopy
from engine.playback.engineparts import RETRY_S, STALL_S
from engine.playback.reopens import Reopens

STUCK = 10.0   # how long the slow driver takes, unless the test lets it go
SOON = 5.0   # by when the healthy one is back
LANES = nativeengine.LANES
OUTS = {"main": "Cable", "mon": "Headset", "obs": "Stream"}


class Driver:
    """The engine's DLL and PortAudio with one slow device: `stuck` is (what, which), a
    lane's number or "mic", and it hangs till `go`."""

    def __init__(self):
        self.stuck, self.go = (), threading.Event()
        self.on = set()        # the lanes that play
        self.opened = []       # each open that worked, in order
        self.entered = threading.Event()   # the slow one is in its driver
        self.inside, self.overlap = [], []

    def hang(self, *what):
        if what == self.stuck:
            self.entered.set()
            self.go.wait(STUCK)

    def ob_eng_open(self, lane, *_a):
        self.inside.append(lane)
        if self.inside.count(lane) > 1:
            self.overlap.append(lane)
        self.hang("open", lane)
        self.inside.remove(lane)
        self.on.add(lane)
        self.opened.append(lane)
        return 0

    def ob_eng_close(self, lane):
        self.hang("close", lane)
        self.on.discard(lane)

    def ob_eng_running(self, lane):
        return int(lane in self.on)

    def ob_eng_since(self, lane):
        return 0.01 if lane in self.on else 60.0

    def ob_eng_device_rate(self, _lane):
        return 48000

    def ob_eng_params(self, *_a):
        return 1

    def ob_eng_open_ways(self, buf, _n):
        buf.value = b"as asked|a bigger buffer|the default device"
        return 1

    def __getattr__(self, _name):
        return lambda *_a: 0


@pytest.fixture
def drv():
    return Driver()


@pytest.fixture
def e(monkeypatch, tmp_path, drv):
    """An Engine whose mic, cable, headphones, stream output and one copy all play."""
    from soundboard.core.startup import bootmark

    class Mic:
        active = True

        def __init__(self, **_kw):
            drv.hang("open", "mic")

        def start(self):
            drv.opened.append("mic")

        def stop(self):
            drv.hang("close", "mic")

        close = abort = stop

    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(reopens, "STUCK_S", 0.3)
    names = [*OUTS.values(), "Copy A", "Copy B", "Mic"]
    monkeypatch.setattr(eng, "find_device", lambda kind, name: names.index(name))
    monkeypatch.setattr(eng, "list_devices", lambda kind: [
        {"index": i, "name": n} for i, n in enumerate(names)])
    monkeypatch.setattr(eng, "endpoint_of", lambda i: None)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda i: {
        "name": names[i], "max_output_channels": 2, "max_input_channels": 1,
        "default_samplerate": 48000.0})
    monkeypatch.setattr(enginedevices, "open_input", lambda **kw: Mic(**kw))
    e = Engine()
    e.native = nativeengine.NativeEngine((drv, drv))
    e.set_mic_device("Mic")
    for key, name in OUTS.items():
        getattr(e, f"set_{key}_device")(name)
    e.set_copy_devices(["Copy A", "Copy B"])
    assert e.errors == {} and len(e.copies) == 2
    drv.opened.clear()
    yield e
    drv.go.set()
    assert e.devices.wait(5)
    assert drv.overlap == []
    e.shutdown()


def stop(e, drv, *devices):
    """These devices stopped a while ago, as when a headset is switched off."""
    for d in devices:
        if d == "mic":
            e._last_cb["mic"] = time.monotonic() - STALL_S - 1
        elif d in LANES:
            drv.on.discard(LANES[d])
            e._lane_down[d] = time.monotonic() - STALL_S - 1
        else:
            t = next(t for t in e.copies if t.name == d)
            drv.on.discard(t.lane)
            t._down_since = time.monotonic() - STALL_S - 1


def ticks(e, until, secs=SOON):
    """The window's timer till until(), and whether that came in time."""
    end = time.monotonic() + secs
    while time.monotonic() < end:
        t0 = time.monotonic()
        e.check_direct()
        e.check_streams()
        assert time.monotonic() - t0 < 0.5   # never the window's thread
        if until():
            return True
        time.sleep(0.02)
    return False


def lane(e, device):
    return LANES[device] if device in LANES else next(
        t.lane for t in e.copies if t.name == device)


@pytest.mark.parametrize("how", ["open", "close"])
@pytest.mark.parametrize("slow, healthy", [
    ("main", "mon"), ("mon", "mic"), ("mon", "obs"), ("mic", "mon"), ("mic", "main"),
    ("Copy A", "mon"), ("Copy A", "Copy B"), ("mic", "Copy A")])
def test_a_healthy_device_comes_back_while_another_is_stuck(e, drv, how, slow, healthy):
    want = "mic" if healthy == "mic" else lane(e, healthy)
    drv.stuck = (how, "mic" if slow == "mic" else lane(e, slow))
    stop(e, drv, slow, healthy)
    # (both: one check looks at the copies, the outputs, then the mic: a healthy one before the
    # slow one can be back before that one hangs)
    assert ticks(e, lambda: drv.entered.is_set() and (want in drv.opened or (
        healthy.startswith("Copy") and any(t.name == healthy and t.playing for t in e.copies))))
    assert not drv.go.is_set()   # (the slow one still hangs)


def test_a_device_that_stops_while_another_is_stuck_comes_back_too(e, drv):
    drv.stuck = ("open", LANES["mon"])
    stop(e, drv, "mon")
    assert ticks(e, drv.entered.is_set)
    stop(e, drv, "obs")
    assert ticks(e, lambda: LANES["obs"] in drv.opened)
    stop(e, drv, "obs")                      # ...and again
    assert ticks(e, lambda: drv.opened.count(LANES["obs"]) == 2)
    drv.go.set()
    assert ticks(e, lambda: LANES["mon"] in drv.opened and not e.devices.busy)
    assert drv.opened.count(LANES["mon"]) == 1 and isinstance(e.mon_stream, LaneOut)


def test_a_reopen_that_gets_on_is_not_overtaken(e, drv, monkeypatch):
    """As before: one after another on the device thread."""
    monkeypatch.setattr(reopens, "STUCK_S", 60.0)
    drv.stuck = ("open", LANES["mon"])
    spare = list(e.reopens._beside)   # (from opening the copies)
    stop(e, drv, "mon", "obs")
    assert not ticks(e, lambda: LANES["obs"] in drv.opened, secs=0.8)
    drv.go.set()
    assert ticks(e, lambda: LANES["obs"] in drv.opened)
    assert e.reopens._beside == spare


def test_nobody_else_gets_the_devices_till_every_reopen_is_done(e, drv):
    """A re-scan frees PortAudio's list, and a picked device may be the one being opened."""
    drv.stuck = ("open", LANES["mon"])
    stop(e, drv, "mon", "obs")
    assert ticks(e, lambda: LANES["obs"] in drv.opened)
    time.sleep(0.1)
    assert e.devices.busy and not e.devices.claim()
    drv.go.set()
    assert e.devices.wait(5) and drv.on >= {LANES["mon"], LANES["obs"]}
    assert e.devices.claim()
    e.devices.release()


def test_two_slow_devices_never_keep_the_claim_between_them(monkeypatch):
    """Each due again as soon as it's done: a device picked by hand would wait for good."""
    monkeypatch.setattr(reopens, "STUCK_S", 0.05)
    worker = eng.DeviceWorker("test-devices")
    r = Reopens(worker)
    runs = []

    def check():
        for d in ("a", "b"):
            if r.take(d):
                runs.append(d)
                time.sleep(0.15)
                r.drop(d)
                return
    end = time.monotonic() + 3
    r.start(check, lambda _r: r.finished())
    while worker.busy and time.monotonic() < end:
        r.start(check, lambda _r: r.finished()) if worker.busy else None
        time.sleep(0.01)
    assert not worker.busy and runs == ["a", "b"]
    assert r.free("a") and r.free("b")       # (and the next check may have them again)
    worker.stop()


def test_quitting_while_one_is_stuck_leaves_nothing_open(e, drv):
    drv.stuck = ("open", LANES["mon"])
    stop(e, drv, "mon", "obs")
    assert ticks(e, lambda: LANES["obs"] in drv.opened)
    t0 = time.monotonic()
    e.shutdown(wait_s=0.2)
    assert time.monotonic() - t0 < 1.0       # the quit doesn't wait for the driver
    drv.go.set()
    end = time.monotonic() + 5
    while drv.on and time.monotonic() < end:
        time.sleep(0.02)
    assert drv.on == set() and e.mic_stream is None and e.copies == ()


@pytest.mark.parametrize("how", ["open", "close"])
def test_two_copies_at_once_never_get_one_lane(how):
    """The one still opening or closing hasn't said it's taken."""
    drv = Driver()
    nat = nativeengine.NativeEngine((drv, drv))
    first = nativeengine.LANE_COPY
    if how == "close":
        a = NativeCopy(nat, "A")
    drv.stuck = (how, first)
    t = threading.Thread(target=a.close if how == "close" else lambda: NativeCopy(nat, "A"),
                         daemon=True)
    t.start()
    assert drv.entered.wait(5)
    t0 = time.monotonic()
    assert NativeCopy(nat, "B").lane == first + 1 and time.monotonic() - t0 < 1.0
    drv.go.set()
    t.join(5)
    assert not NativeCopy._moving
    drv.stuck = ()
    if how == "close":
        assert NativeCopy(nat, "C").lane == first   # (free again)


def test_the_feed_into_the_mic_stops_while_the_headphones_are_stuck():
    """Reopening it stops the native pump first, which waited for every lane."""
    drv = Driver()
    nat = nativeengine.NativeEngine((drv, drv))
    nat.pull(LANES["main"])
    nat.mic_start(LANES["main"], 0, 0)
    drv.stuck = ("open", LANES["mon"])
    t = threading.Thread(target=lambda: nat.open(LANES["mon"], "Headset"), daemon=True)
    t.start()
    assert drv.entered.wait(5)
    t0 = time.monotonic()
    nat.mic_stop()
    assert time.monotonic() - t0 < 1.0
    drv.go.set()
    t.join(5)


def test_a_retry_that_hangs_holds_up_no_other_either(e, drv):
    """A headset that isn't there, tried every few seconds by a driver that takes its time."""
    e.set_mon_device(None)
    e.names["mon"], e.errors["mon"] = "Headset", "gone"
    e._last_try["mon"] = time.monotonic() - RETRY_S * 2
    drv.stuck = ("open", LANES["mon"])
    assert ticks(e, drv.entered.is_set)
    stop(e, drv, "mic")
    assert ticks(e, lambda: "mic" in drv.opened)
