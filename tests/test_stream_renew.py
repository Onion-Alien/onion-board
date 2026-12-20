"""Changing the audio block or latency with a sound playing: the streams change places and
the sound goes on (Lite mode's switch cut the song and made it jump)."""
from types import SimpleNamespace

import numpy as np
import pytest

from soundboard.audio import engine as eng
from soundboard.audio.engine import SR, Engine
from soundboard.features.routing.devicecontrol import DeviceControl


@pytest.fixture
def devices(monkeypatch):
    log = []
    streams = []
    refuse = SimpleNamespace(opens=0, start=False)   # how many opens to refuse, and starts

    class Stream:
        latency = 0.16

        def __init__(self, **kw):
            if refuse.opens > 0:
                refuse.opens -= 1
                raise eng.sd.PortAudioError("device busy")
            self.kw = kw
            self.n = len(streams)
            self.closed = False
            streams.append(self)
            log.append(("open", self.n))

        def start(self):
            if refuse.start:
                refuse.start = False
                raise eng.sd.PortAudioError("won't start")
            log.append(("start", self.n))

        def stop(self):
            log.append(("stop", self.n))

        def abort(self):
            log.append(("abort", self.n))

        def close(self):
            self.closed = True
            log.append(("close", self.n))

    monkeypatch.setattr(eng, "find_device", lambda kind, name: 7)
    monkeypatch.setattr(eng.sd, "query_devices",
                        lambda idx=None: {"name": "fake device", "default_samplerate": SR,
                                          "max_output_channels": 2, "max_input_channels": 1})
    monkeypatch.setattr(eng.sd, "OutputStream", Stream)
    monkeypatch.setattr(eng.sd, "InputStream", Stream)
    return SimpleNamespace(log=log, streams=streams, refuse=refuse)


def song(seconds=10.0):
    return np.zeros((int(seconds * SR), 2), np.float32)


def playing(devices, loop=False):
    """A sound two seconds in on the headphones, and the log from here on."""
    e = Engine()
    e.set_mon_device("headphones")
    v = e.play("a", song(), 1.0, loop=loop)
    v.pos["mon"] = 2 * SR
    v.gate["mon"] = 1.0
    devices.log.clear()
    return e, v


def test_straight_into_the_mic_is_left_alone(devices):
    """It takes neither the block nor the latency. Reopening it stopped what others hear."""
    e = Engine()
    direct = SimpleNamespace(stop=lambda: pytest.fail("stopped"),
                             close=lambda: pytest.fail("closed"))
    e.main_stream, e.main_direct, e.names["main"] = direct, True, eng.directmic.DEVICE
    e.change_block(0.02)
    assert e.main_stream is direct
    e.latency = "high"
    e.reopen_all()
    assert e.main_stream is direct


def test_the_mic_changes_over_the_same_way(devices):
    e = Engine()
    e.set_mic_device("mic")
    devices.log.clear()
    e.change_block(0.02)
    assert devices.log == [("open", 1), ("abort", 0), ("start", 1), ("close", 0)]
    assert e.mic_stream is devices.streams[1]
    assert e.mic_stream.kw["blocksize"] == round(e.rates["mic"] * 0.02)


def _opened_by(monkeypatch, engine, changed_only):
    plan = {"mic": "mic", "main": "cable", "mon": "phones", "obs": None,
            "copies": [], "vm": None}
    opened = []
    for name in ("mic", "main", "mon", "obs"):
        monkeypatch.setattr(engine, f"set_{name}_device",
                            lambda n, _k=name: opened.append(_k))
    monkeypatch.setattr(engine, "set_copy_devices", lambda n: None)
    mw = SimpleNamespace(engine=engine,
                         micctl=SimpleNamespace(_cable_ends=lambda main, vm: []))
    DeviceControl._open_devices(SimpleNamespace(mw=mw), plan, changed_only=changed_only)
    return opened


def test_closing_the_guide_with_nothing_changed_leaves_the_streams_open(monkeypatch):
    e = Engine()
    e.names.update(mic="mic", main="cable", mon="phones", obs=None)
    e.mic_stream = e.main_stream = e.mon_stream = object()
    assert _opened_by(monkeypatch, e, True) == ["obs"]   # (none wanted, none open: no cost)


def test_closing_the_guide_opens_what_changed_or_isnt_open(monkeypatch):
    e = Engine()
    e.names.update(mic="mic", main="other cable", mon="phones", obs=None)
    e.main_stream = e.mon_stream = object()   # (the mic isn't open)
    assert _opened_by(monkeypatch, e, True) == ["mic", "main", "obs"]


def test_a_recovery_still_reopens_everything(monkeypatch):
    e = Engine()
    e.names.update(mic="mic", main="cable", mon="phones", obs=None)
    e.mic_stream = e.main_stream = e.mon_stream = object()
    assert _opened_by(monkeypatch, e, False) == ["mic", "main", "mon", "obs"]
