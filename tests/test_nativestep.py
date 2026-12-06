"""A sound at another rate the lanes play without a 48 kHz copy (a long speech clip's first
press: its copy is made on a thread for next time), read as it is at a step, as
EngineRender._render reads it; and a 48 kHz sound on disk the lanes play while every output
runs at another rate (the read-ahead keeps its pages in). Needs the DLL built
(scripts/buildtools/build_engine.py); skips elsewhere."""
import numpy as np
import pytest

from soundboard.audio import enginenative, nativeengine
from soundboard.audio.engine import SR, Engine
from soundboard.audio.engineparts import Voice
from tests.test_nativeengine import LINE, LIBS, engine_for, heard

pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
HEAR, SEND = nativeengine.LANE_HEAR, nativeengine.LANE_SEND
B = 480


def clip(rate, seconds=enginenative.NOW_S + 5, seed=3, highs=True):
    """Something long at `rate`, with highs near its top: a step's interpolation shows."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * rate)) / rate
    x = 0.3 * np.sin(2 * np.pi * 220 * t)
    if highs:
        x = x + 0.1 * np.sin(2 * np.pi * 0.4 * rate * t) + 0.02 * rng.standard_normal(len(t))
    return np.stack([x, -x], 1).astype(np.float32)


@pytest.fixture(autouse=True)
def no_copies(monkeypatch):
    """(its 48 kHz copy would come on a thread: not here, so this press is the first)"""
    monkeypatch.setattr(Engine, "_resample_soon", lambda *a, **k: None)


PLANS = {
    "as it plays": dict(),
    "at the live speed": dict(speed=1.37),
    "slowed": dict(speed=0.7),
    "near its end, with a fade-out": dict(start=0.99, fade_out=0.3),
    "near its end, with a volume line": dict(start=0.99, line=LINE),
    "looped over its end": dict(start=0.99, loop=True),
}


def lane_out(e, n, frames):
    """The headphones' lane, block by block, as its output's callback has it play."""
    out = []
    for _ in range(frames // B):
        assert e._native_ok("mon")
        e._cb_out("mon", np.zeros((B, 2), np.float32), B, None)
        out.append(n.render(HEAR, B))
    return np.concatenate(out)[4 * B:]


def hz(y):
    return np.count_nonzero(np.diff(np.sign(y[:, 0])) != 0) / 2 / (len(y) / SR)


@pytest.mark.parametrize("rate", [24000, 44100])
@pytest.mark.parametrize("plan", list(PLANS))
def test_a_long_sound_at_another_rate_plays_on_the_lane(rate, plan):
    cfg = PLANS[plan]
    e = engine_for(("mon",))
    e.sound_speed = cfg.get("speed", 1.0)
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        data = clip(rate)
        v = e.play("talk", data, 0.8, src_rate=rate, start=cfg.get("start", 0.0),
                   loop=cfg.get("loop", False), line=cfg.get("line"),
                   fade_out=cfg.get("fade_out", 0.0))
        assert v is not None and v.nat.get("mon"), "not on the lane"
        assert v.nat_src is data and v.nat_rate == rate
        a = lane_out(e, n, int(1.0 * SR))
        assert np.all(np.isfinite(a)) and np.abs(a).max() > 0.05
    finally:
        n.close()


def test_one_too_slow_or_above_48k_gets_a_copy_now():
    """Below the lanes' slowest step, or above 48 kHz (it would need its own lowpass): a
    48 kHz copy made as it's pressed, so the lane still plays it."""
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        for rate in (8000, 96000):
            data = clip(rate, seed=rate)
            v = e.play(f"c{rate}", data, 0.8, src_rate=rate)
            assert v is not None and v.nat.get("mon")
            assert v.nat_rate == nativeengine.RATE
            assert abs(len(v.nat_src) - len(data) * nativeengine.RATE / rate) < 4
    finally:
        n.close()


def test_a_lane_reopened_takes_it_back_at_its_step():
    """A voice at a step its lane lost (the stream reopened under it): started again there
    at that step (its 220 Hz stays 220 Hz: at the wrong step it would be 440)."""
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        v = e.play("talk", clip(24000, highs=False), 0.8, src_rate=24000, start=0.5)
        assert v is not None
        lane_out(e, n, int(0.2 * SR))
        n.close(HEAR)
        heard(n, HEAR)
        a = lane_out(e, n, int(0.5 * SR))
        assert v.nat.get("mon") and v.nat_rate == 24000
        assert 210 < hz(a) < 230, hz(a)
    finally:
        n.close()


def test_the_read_ahead_covers_the_lanes_own_copy():
    """Every output at another rate plays its own copy: the lanes' 48 kHz array is read
    ahead too, at the same share of the way through."""
    src = np.zeros((48000 * 10, 2), np.float32)
    copy = np.zeros((44100 * 10, 2), np.float32)
    v = Voice("s", {"mon": copy, "main": copy}, 1.0, False)
    v.pos = {"mon": 44100 * 5, "main": 44100 * 5}
    v.nat_src = src
    items = Engine._ahead_items(v)
    assert [d is copy for d, _ in items] == [True, True, False]
    assert items[2][0] is src and items[2][1] == pytest.approx(48000 * 5)
    v.nat_src = copy   # (the lanes play one an output plays: nothing more)
    assert len(Engine._ahead_items(v)) == 2


def test_a_48k_sound_on_disk_plays_on_the_lane_when_no_output_reads_it(monkeypatch):
    """The lanes read a sound on disk at 48 kHz in place even when each output plays a
    copy at its own rate (the read-ahead keeps its pages in)."""
    from soundboard.audio import mapped
    e = engine_for(("mon",))
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        heard(n, HEAR)
        e.native = n
        data = clip(48000, seconds=2.0)
        monkeypatch.setattr(mapped, "on_disk", lambda d: d is data)
        e.rates["mon"] = 44100
        copy = clip(44100, seconds=2.0)
        monkeypatch.setattr(e, "_cached", lambda sid, d, rate, src: copy if rate == 44100 else None)
        followed = []
        monkeypatch.setattr(e, "_follow", lambda: followed.append(1))
        v = e.play("song", data, 0.8)
        assert v is not None and v.data["mon"] is copy
        assert v.nat.get("mon") and v.nat_src is data
        assert followed, "the read-ahead wasn't woken for it"
    finally:
        n.close()
