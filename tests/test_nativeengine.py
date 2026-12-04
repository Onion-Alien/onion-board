"""The native playback engine (native/engine/obengine.cpp, soundboard/audio/nativeengine.py).

The DLL's mix is checked offline (ob_eng_render, no device) and on miniaudio's null
backend (a timer, no sound card): these need the DLL built (scripts/buildtools/
build_engine.py) and skip elsewhere. The engine's routing (which sounds go native, and
when one goes back to Python) is checked everywhere with a stand-in."""
from __future__ import annotations

import time

import numpy as np
import pytest

from soundboard.audio import nativeengine
from soundboard.audio.engine import SR, Engine
from soundboard.audio.engineparts import loop_xf, span

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
needs_dll = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")


def tone(seconds=0.5, f=440.0, amp=0.5):
    t = np.arange(int(seconds * SR)) / SR
    return (np.stack([np.sin(2 * np.pi * f * t)] * 2, 1) * amp).astype(np.float32)


@pytest.fixture
def nat():
    """The DLL with no device open (its mix runs on the test's thread), cleared after."""
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.device = "offline"   # takes plays; render() mixes them
    yield n
    n.close()


def settle(n):
    """A block so queued commands are applied."""
    return n.render(1)


# ------------------------------------------------------------------- the switch

def test_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv(nativeengine.ENV, raising=False)
    assert nativeengine.get() is None
    assert Engine().native is None
    monkeypatch.setenv(nativeengine.ENV, "0")
    assert nativeengine.get() is None


def test_a_missing_dll_leaves_python_playing(tmp_path):
    assert nativeengine.load(tmp_path / "nothing.dll") is None


def test_playable_only_takes_what_it_can_read_in_place():
    assert nativeengine.playable(tone())
    assert nativeengine.playable((tone() * 30000).astype(np.int16))
    assert not nativeengine.playable(tone()[:, 0])                  # mono
    assert not nativeengine.playable(tone().astype(np.float64))
    assert not nativeengine.playable(np.asfortranarray(tone()))
    assert not nativeengine.playable(tone()[::2])                   # not contiguous
    assert not nativeengine.playable(np.zeros((0, 2), np.float32))


# ------------------------------------------------------------------- the mix

@needs_dll
def test_plays_a_sound_as_it_is(nat):
    x = tone()
    assert nat.play(x, 0.5)
    y = nat.render(4800)
    np.testing.assert_allclose(y, x[:4800] * 0.5, atol=1e-6)
    assert nat.voices() == 1
    assert nat.peak() == pytest.approx(float(np.abs(y).max()))


@needs_dll
def test_int16_is_scaled_like_the_python_render(nat):
    x = (tone() * 32767).astype(np.int16)
    nat.play(x, 1.0)
    y = nat.render(480)
    np.testing.assert_allclose(y, x[:480].astype(np.float32) / 32767.0, atol=1e-6)


@needs_dll
def test_a_one_shot_ends_and_lets_go(nat):
    x = tone(0.05)
    nat.play(x, 1.0)
    y = nat.render(len(x) + 480)
    np.testing.assert_allclose(y[:len(x)], x, atol=1e-6)
    assert not y[len(x):].any()
    assert nat.voices() == 0


@needs_dll
def test_a_loop_wraps_like_the_python_render(nat):
    x = tone(0.1, f=333.0)
    nat.play(x, 1.0, loop=True)
    n = 3 * len(x) + 123
    y = nat.render(n)
    want = span(x, 0, n, True, loop_xf(len(x), SR))
    np.testing.assert_allclose(y, want, atol=1e-5)


@needs_dll
def test_fade_in_starts_silent(nat):
    nat.play(np.full((SR, 2), 0.5, np.float32), 1.0, fade_in=0.1)
    y = nat.render(SR // 5)
    assert y[0, 0] < 0.001
    assert y[SR // 20, 0] == pytest.approx(0.25, abs=0.01)   # half way up
    assert y[-1, 0] == pytest.approx(0.5, abs=1e-5)


@needs_dll
def test_stop_fades_out_then_frees_the_voice(nat):
    h = nat.play(np.full((SR, 2), 0.5, np.float32), 1.0, loop=True)
    nat.render(480)
    nat.stop(h, 0.02)
    y = nat.render(SR // 10)
    assert y[0, 0] > 0.4 and not y[int(0.03 * SR):].any()
    assert nat.voices() == 0


@needs_dll
def test_stop_all_and_kill(nat):
    a = nat.play(tone(), 1.0, loop=True)
    nat.play(tone(f=550), 1.0, loop=True)
    settle(nat)
    assert nat.voices() == 2
    assert nat.kill(a)
    nat.render(SR // 20)
    assert nat.voices() == 1
    nat.stop_all()
    nat.render(SR // 20)
    assert nat.voices() == 0


@needs_dll
def test_pause_holds_its_place(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    h = nat.play(ramp, 1.0)
    nat.render(4800)
    nat.pause(h, True)
    nat.render(4800)                     # fades out over 10 ms, then holds
    assert not nat.render(480).any()
    nat.pause(h, False)
    y = nat.render(4800)
    # it went on from where it stopped: the block it paused in (as the Python render
    # does, so the two keep the same place), not from where it would be by now
    assert y[-1, 0] == pytest.approx(3 * 4800 / SR, abs=0.002)


@needs_dll
def test_seek_gain_and_speed(nat):
    ramp = np.repeat(np.linspace(0, 1, SR, dtype=np.float32)[:, None], 2, 1)
    h = nat.play(ramp, 1.0)
    settle(nat)
    nat.seek(h, 0.5)
    y = nat.render(960)
    assert y[-1, 0] == pytest.approx(0.5 + 960 / SR, abs=0.002)
    nat.gain(h, 0.5)
    y = nat.render(480)
    assert y[-1, 0] == pytest.approx(0.5 * (0.5 + 1441 / SR), abs=0.002)
    nat.speed(h, 2.0)
    a = nat.render(480)[-1, 0]
    b = nat.render(480)[-1, 0]
    assert (b - a) == pytest.approx(0.5 * 960 / SR, abs=1e-4)


@needs_dll
def test_master_volume_and_full_scale(nat):
    nat.play(np.full((SR, 2), 0.8, np.float32), 1.0)
    nat.master(0.5)
    y = nat.render(960)
    assert y[-1, 0] == pytest.approx(0.4, abs=1e-5)
    nat.master(4.0)
    y = nat.render(960)
    assert y[-1, 0] == 1.0                    # held inside full scale, never past it


@needs_dll
def test_bad_calls_are_refused(nat):
    x = tone()
    h = nat.hold
    assert not h.ob_eng_play(0, 0, 1.0, 0, 0, 0.0, 0.0, 1.0)          # handle 0
    assert not h.ob_eng_play(1, -1, 1.0, 0, 0, 0.0, 0.0, 1.0)         # no such sound
    assert not h.ob_eng_play(1, 0, float("nan"), 0, 0, 0.0, 0.0, 1.0)
    assert not h.ob_eng_play(1, 0, 1.0, 0, 0, 0.0, 0.0, 9.0)          # speed
    assert not h.ob_eng_play(1, 0, 1.0, 0, -5, 0.0, 0.0, 1.0)         # start
    assert h.ob_eng_load(None, 10, 0) == -1
    assert h.ob_eng_load(x.ctypes.data, 0, 0) == -1
    assert h.ob_eng_load(x.ctypes.data, 10, 7) == -1
    assert not h.ob_eng_seek(5, float("inf"))
    assert not h.ob_eng_kill(0)
    assert h.ob_eng_state(5000) == -1
    nat.master(float("nan"))                   # ignored
    assert not nat.render(480).any()


@needs_dll
def test_a_played_on_sound_is_let_go_of(nat, monkeypatch):
    x = tone(0.02)
    nat.play(x, 1.0)
    nat.render(SR // 10)
    assert nat.held() == 1
    monkeypatch.setattr(nativeengine, "IDLE_S", 0.0)
    nat._reaped = 0.0
    nat._reap()                    # asks the audio thread to unload it
    settle(nat)                    # ...which it does
    nat._reaped = 0.0
    nat._reap()
    assert nat.held() == 0


@needs_dll
def test_close_lets_go_of_everything(nat):
    nat.play(tone(), 1.0, loop=True)
    settle(nat)
    nat.close()
    assert nat.held() == 0 and nat.voices() == 0
    assert not nat.play(tone(), 1.0)          # closed: nothing taken


@needs_dll
def test_render_is_refused_while_a_device_plays():
    n = nativeengine.NativeEngine(LIBS)
    try:
        assert n.open(None, null=True)
        with pytest.raises(RuntimeError):
            n.render(480)
    finally:
        n.close()


@needs_dll
def test_plays_on_the_null_backend_and_survives_closing_mid_sound():
    n = nativeengine.NativeEngine(LIBS)
    try:
        for _ in range(3):
            assert n.open(None, null=True) and n.alive()
            epoch = n.epoch
            for k in range(8):
                assert n.play(tone(f=200 + 50 * k), 0.2, loop=k % 2 == 0)
            t = time.monotonic() + 5
            while n.stats()[0] < 20 and time.monotonic() < t:
                time.sleep(0.01)
            assert n.stats()[0] >= 20      # its own thread is mixing
            n.close()                      # sounds still playing
            assert not n.alive() and n.held() == 0 and n.epoch != epoch
    finally:
        n.close()


@needs_dll
def test_an_unknown_device_is_refused():
    n = nativeengine.NativeEngine(LIBS)
    try:
        assert not n.open("no such device anywhere 1234567890")
        assert n.device is None and not n.play(tone(), 1.0)
    finally:
        n.close()


# ------------------------------------------------------------------- the routing

class FakeNative:
    """Stands in for NativeEngine: notes what the engine asks of it."""

    def __init__(self):
        self.device = "fake mon"
        self.epoch = 1
        self.live = True
        self.calls: list[tuple] = []
        self.n = 0

    def play(self, data, gain, **kw):
        self.n += 1
        self.calls.append(("play", self.n, gain, kw))
        return self.n

    def alive(self):
        return self.live

    def __getattr__(self, name):
        def call(*a):
            self.calls.append((name, *a))
            return True
        return call

    def did(self, name):
        return [c for c in self.calls if c[0] == name]


class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


def engine_native():
    e = Engine()
    e.send_mono = e.limiter_on = False
    for o in ("main", "mon"):
        setattr(e, f"{o}_stream", FakeStream())
        e.names[o] = f"fake {o}"
    e.native = FakeNative()
    return e


def test_pad_sounds_go_native_in_the_headphones_only():
    e = engine_native()
    v = e.play("pad", tone(), 0.7)
    assert v is not None and v.native == 1 and v.outs == {"main", "mon"}
    assert e.native.did("play")[0][2] == 0.7
    # previews, the app's own sounds and anything at another rate stay in Python
    assert not e.play("p", tone(), 1.0, preview=True).native
    assert not e.play("__cue", tone(), 1.0).native
    assert not e.play("r", tone(), 1.0, src_rate=44100).native
    assert not e.play("l", tone(), 1.0, line=((0.0, 1.0), (1.0, 0.5))).native


@pytest.mark.parametrize("setting", [
    ("sound_speed", 1.5), ("sound_pitch", 2.0), ("sound_fx", {"echo": 1}),
    ("mic_check", True), ("voice_test", True), ("monitor_sounds", False),
])
def test_anything_it_cant_do_stays_in_python(setting):
    e = engine_native()
    setattr(e, *setting)
    assert not e.play("pad", tone(), 1.0).native
    assert not e.native.did("play")


def test_the_python_headphones_go_silent_for_it_but_keep_its_place():
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    out = np.zeros((480, 2), np.float32)
    e._mon(out, 480)
    assert not out.any() and v.pos["mon"] == 480
    e._main(np.zeros((480, 2), np.float32), 480)   # others still hear it from Python
    assert v.pos["main"] == 480


def test_it_goes_back_to_python_mid_play():
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    out = np.zeros((480, 2), np.float32)
    e._mon(out, 480)
    e.sound_speed = 1.25                 # live speed moved: the engine can't do that yet
    e._mon(out, 480)
    assert v.native == 0 and e.native.did("kill") == [("kill", 1)]
    assert out.any()                     # Python plays it from here


def test_a_stopped_stream_hands_it_back():
    e = engine_native()
    v = e.play("pad", tone(), 1.0)
    e.native.live = False
    out = np.zeros((480, 2), np.float32)
    e._mon(out, 480)
    assert v.native == 0 and out.any()
    v = e.play("pad2", tone(), 1.0)
    e.native.epoch = 2                   # reopened: its old voices are gone
    e.native.live = True
    e._mon(out, 480)
    assert v.native == 0


def test_controls_reach_the_engine():
    e = engine_native()
    v = e.play("pad", tone(), 1.0, fade_out=0.2)
    e.set_gain("pad", 0.3)
    e.set_paused("pad", True)
    e.set_paused("pad", False)
    e.seek("pad", 0.5)
    assert e.native.did("gain") == [("gain", 1, 0.3)]
    assert e.native.did("pause") == [("pause", 1, True), ("pause", 1, False)]
    assert e.native.did("seek") == [("seek", 1, 0.5)]
    e.stop("pad")
    assert e.native.did("stop") == [("stop", 1, 0.2)]
    assert v.stopping
    e.play("pad", tone(), 1.0)
    e.play("pad", tone(), 1.0)           # restart: the one before stops
    assert len(e.native.did("stop")) == 2
    e.stop_all()
    assert e.native.did("stop_all") == [("stop_all", 0.0)]


def test_headphone_volume_and_meter_follow():
    e = engine_native()
    e.mon_vol = 0.4
    e._mon(np.zeros((480, 2), np.float32), 480)
    assert ("master", 0.4) in e.native.calls


def test_opening_and_closing_the_headphones_takes_it_along(monkeypatch):
    e = engine_native()
    e.native_follow("fake mon")
    e.native_follow(None)
    assert e.native.did("open") == [("open", "fake mon")]
    assert e.native.did("close") == [("close",)]
    e._close("mon_stream")
    assert len(e.native.did("close")) == 2


@needs_dll
def test_switched_on_the_headphones_hear_the_pad_from_the_dll():
    """With the switch on, the Python headphones are silent for the pad and the DLL plays
    it, at the headphones' volume."""
    x = tone(0.3)
    e = Engine()
    e.send_mono = e.limiter_on = False
    e.mon_stream = FakeStream()
    e.names["mon"] = "fake"
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.device = "offline"
    n.alive = lambda: True
    e.native = n
    e.mon_vol = 0.7
    try:
        v = e.play("pad", x, 0.5)
        assert v.native
        py, dll = [], []
        for _ in range(10):
            out = np.zeros((480, 2), np.float32)
            e._mon(out, 480)
            py.append(out)
            dll.append(n.render(480))
        assert not np.concatenate(py).any()
        # (the first block glides from full volume to the headphones')
        np.testing.assert_allclose(np.concatenate(dll)[480:], x[480:4800] * 0.5 * 0.7,
                                   atol=1e-5)
        assert v.pos["mon"] == 4800
    finally:
        n.close()
