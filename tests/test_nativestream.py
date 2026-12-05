"""Long sounds read from their files (sounds.stream) played by the native engine: the lane
reads the decoder's seconds in place (a paged sound), silence where one isn't decoded yet,
and a second let go of is freed only once no lane can still be reading it. Needs the DLL
built (scripts/buildtools/build_engine.py); skips elsewhere."""
import numpy as np
import pytest
import soundfile as sf

from soundboard.audio import nativeengine
from soundboard.audio.engine import SR, Engine
from soundboard.sounds import stream
from soundboard.sounds.config import SoundMeta

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
HEAR = nativeengine.LANE_HEAR
B = 480
P = stream.PIECE


class FakeStream:
    active = True
    latency = 0.01

    def close(self):
        pass

    stop = abort = close


def song(path, seconds=40.0):
    n = int(seconds * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(7)
    x = 0.3 * np.sin(2 * np.pi * 440 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.3 * t))
    x = (x[:, None] + 0.05 * rng.standard_normal((n, 2))).astype(np.float32)
    sf.write(path, x, SR, subtype="FLOAT")
    return path


@pytest.fixture
def s(tmp_path):
    p = song(tmp_path / "s.wav")
    st = stream.open_stream(SoundMeta(id="s1", name="Song", file=str(p), fx={}, duration=40.0))
    assert st is not None
    yield st
    st._core.tidy(1e12)   # (all its seconds let go of)


@pytest.fixture
def nat():
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.pull(HEAR)
    n.active(HEAR, True)
    n.render(HEAR, B)
    yield n
    n.close()


def test_a_stream_plays_from_its_decoded_seconds(nat, s):
    for k in range(3):
        s._core.decode(k)
    assert nativeengine.playable(s)
    assert nat.play(HEAR, s, 0.5)
    y = np.concatenate([nat.render(HEAR, B) for _ in range(2 * P // B)])
    np.testing.assert_allclose(y, s.frames(0, 2 * P) * 0.5, atol=1e-7)


def test_a_second_not_decoded_yet_is_silence_and_counted(nat, s):
    s._core.decode(0)
    m0 = nat.page_misses()
    assert nat.play(HEAR, s, 1.0)
    a = np.concatenate([nat.render(HEAR, B) for _ in range(P // B)])
    assert np.abs(a).max() > 0.05
    b = np.concatenate([nat.render(HEAR, B) for _ in range(10)])   # second 1: not in
    assert np.abs(b).max() == 0.0 and nat.page_misses() > m0
    s._core.decode(1)   # it comes in: heard from there
    c = nat.render(HEAR, B)
    np.testing.assert_allclose(c, s.frames(P + 10 * B, P + 11 * B), atol=1e-7)


def test_a_slice_and_a_seek_read_the_right_seconds(nat, s):
    part = s[3 * P + 100:30 * P]
    for k in range(3, 6):
        s._core.decode(k)
    assert nat.play(HEAR, part, 1.0, start=P)   # (4 s + 100 frames into the stream)
    y = np.concatenate([nat.render(HEAR, B) for _ in range(50)])
    np.testing.assert_allclose(y, part.frames(P, P + 50 * B), atol=1e-7)


def test_a_second_let_go_of_is_kept_until_no_lane_can_read_it(nat, s):
    for k in range(3):
        s._core.decode(k)
    assert nat.play(HEAR, s, 1.0)
    nat.render(HEAR, B)
    old = s._core.pieces[2]
    s._core._take(2)
    held = [x for x, _snap in nat._retired]
    assert any(x is old for x in held) or not nat._retired   # (freed at once if no lane mixed)
    nat.render(HEAR, B)   # a lane mixed since: now it can go
    with nat._page_lock:
        nat._retire()
    assert not any(x is old for x, _snap in nat._retired)


def test_a_mix_in_progress_keeps_it(nat, monkeypatch):
    """Taken back while a lane is inside its mix (its count odd): held until that mix is
    over; a lane out of its mix then can't be reading it."""
    counts = [[0, 0, 0, 0, 0, 0, 0]]
    counts[0][HEAR] = 7   # the headphones' lane mixing
    monkeypatch.setattr(nat, "_mixing", lambda: list(counts[0]))
    nat._retired.append((np.zeros((1, 2), np.float32), nat._mixing()))
    with nat._page_lock:
        nat._retire()
    assert len(nat._retired) == 1   # still in that same mix
    counts[0][HEAR] = 8   # it ended
    with nat._page_lock:
        nat._retire()
    assert not nat._retired


def test_forgetting_a_stream_tells_it_no_more(nat, s):
    s._core.decode(0)
    assert nat.play(HEAR, s, 1.0)
    assert nat._on_piece in s._core.listeners
    nat.close()   # (every lane closed: everything let go of)
    nat._reap(force=True)
    assert nat._on_piece not in s._core.listeners and not nat._paged


@pytest.mark.parametrize("speed", [0.5, 1.0, 1.7])
def test_a_streamed_song_through_the_engine_is_the_python_one(s, speed, reference_mixers):
    """The whole headphones output with a long song read from its file, at the live speed,
    against EngineBus making it."""
    e = Engine()
    e.mon_stream = FakeStream()
    e.names["mon"] = "fake mon"
    e.sound_speed = speed
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        n.pull(HEAR)
        n.active(HEAR, True)
        n.render(HEAR, B)
        e.native = n
        for k in range(4):
            s._core.decode(k)
        v = e.play("song", s, 0.9)
        assert v is not None and v.nat.get("mon")
        py, nv = [], []
        for _ in range(int(1.2 * SR) // B):
            assert e._native_ok("mon")
            o = np.zeros((B, 2), np.float32)
            e._mon(o, B)
            py.append(o)
            nv.append(n.render(HEAR, B))
        a, b = np.concatenate(nv)[4 * B:], np.concatenate(py)[4 * B:]
        assert np.abs(b).max() > 0.05
        np.testing.assert_allclose(a, b, atol=1e-4)
    finally:
        n.close()
