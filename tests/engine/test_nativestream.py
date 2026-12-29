"""Long sounds read from their files (sounds.stream) played by the native engine: the lane
reads the decoder's seconds in place (a paged sound), waits for one that isn't decoded yet,
and a second let go of is freed only once no lane can still be reading it. Needs the DLL
built (tools/buildtools/build_engine.py); skips elsewhere."""
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from engine.playback import nativeengine
from engine.playback.engine import SR, Engine
from soundboard.sounds.decode import stream
from soundboard.sounds.config import SoundMeta

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
HEAR, SEND = nativeengine.LANE_HEAR, nativeengine.LANE_SEND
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
    for lane in (HEAR, SEND):
        n.pull(lane)
        n.active(lane, True)
        n.render(lane, B)
    yield n
    n.close()


def test_a_stream_plays_from_its_decoded_seconds(nat, s):
    for k in range(3):
        s._core.decode(k)
    assert nativeengine.playable(s)
    assert nat.play(HEAR, s, 0.5)
    y = np.concatenate([nat.render(HEAR, B) for _ in range(2 * P // B)])
    np.testing.assert_allclose(y, s.frames(0, 2 * P) * 0.5, atol=1e-7)


def blocks(nat, k, lane=HEAR):
    return np.concatenate([nat.render(lane, B) for _ in range(k)])


def heard(y):
    """What was played, the silence of a wait taken out (whole blocks of it)."""
    y = y.reshape(-1, B, 2)
    return y[np.abs(y).max(axis=(1, 2)) > 0].reshape(-1, 2)


def place(nat, h, n, lane=HEAR):
    return float(nat.where(lane, [h])[0]) * n


@pytest.mark.parametrize("lane", [HEAR, SEND])
def test_a_song_waits_for_a_second_not_decoded_yet(nat, s, lane):
    """A slow drive: it stands still, silent, and goes on from the same spot. Nothing of it
    is skipped, neither end clicks, and its place stands still with it."""
    s._core.decode(0)
    w0 = nat.page_waits()
    h = nat.play(lane, s, 1.0)
    assert h
    a = blocks(nat, P // B + 20, lane)
    at = place(nat, h, len(s), lane)
    assert P - 1200 < at <= P and not a[-10 * B:].any()   # at most a block or two early
    blocks(nat, 100, lane)
    assert place(nat, h, len(s), lane) == at
    assert nat.page_waits() - w0 >= 100 * B
    s._core.decode(1)
    b = blocks(nat, 50, lane)
    at, k = round(at), len(heard(a))
    want = s.frames(0, P + 50 * B)
    np.testing.assert_allclose(a[:at - B], want[:at - B], atol=1e-7)
    assert k == at
    assert np.abs(a[at - 8:at]).max() < 0.02 and np.abs(b[:8]).max() < 0.02   # no click
    np.testing.assert_allclose(b[B:], want[at + B:at + 50 * B], atol=1e-7)


def test_the_headphones_and_the_mic_go_on_together(nat, s):
    """Each lane gets there on its own thread, a few blocks apart: after a wait they're no
    further apart than before it, however often it happens."""
    s._core.decode(0)
    a = nat.play(HEAR, s, 1.0)
    blocks(nat, 7)
    b = nat.play(SEND, s, 1.0)
    n = len(s)
    for k in range(1, 6):
        for _ in range(P // B + 30):
            nat.render(SEND, B)
            nat.render(HEAR, B)
        assert abs(place(nat, a, n) - place(nat, b, n, SEND)) <= 2 * B
        s._core.decode(k)
    blocks(nat, 5), blocks(nat, 5, SEND)
    assert abs(place(nat, a, n) - place(nat, b, n, SEND)) <= 2 * B


@pytest.mark.parametrize("speed", [0.5, 1.7, 3.0])
def test_a_wait_at_another_speed_skips_nothing(nat, s, speed):
    """The same samples as with everything decoded in time, but for the fades."""
    for k in range(8):
        s._core.decode(k)
    want = None
    for late in (False, True):
        if late:
            for k in range(1, 8):
                s._core._take(k)
        h = nat.play(HEAR, s, 1.0, speed=speed)
        assert h
        got = []
        for k in range(1, 8):
            got.append(blocks(nat, int(P / speed) // B + 8))
            if late:
                s._core.decode(k)
        x = heard(np.concatenate(got))
        nat.stop(HEAR, h, 0.0)
        blocks(nat, 5)
        if want is None:
            want = x
    n = min(len(x), len(want), int(4 * P / speed))
    assert n > 3 * P / speed
    off = np.abs(x[:n] - want[:n]).max(axis=1) > 1e-3
    assert off.sum() <= 5 * 2 * (B + 4)   # (each wait: one block faded out, one in)


def test_a_loop_waits_for_its_start_too(nat, tmp_path):
    p = song(tmp_path / "l.wav", 32.0)
    st = stream.open_stream(SoundMeta(id="l", name="L", file=str(p), fx={}, duration=32.0))
    last = st._core.count - 1
    st._core.decode(last)
    h = nat.play(HEAR, st, 1.0, loop=True, start=last * P)
    blocks(nat, P // B + 60)
    at = place(nat, h, len(st))
    assert last * P < at < len(st)   # held before its end's blend into its start
    st._core.decode(0)
    blocks(nat, 20)
    assert 0 < place(nat, h, len(st)) < P
    st._core.tidy(1e12)


def test_the_end_is_still_found_after_a_wait(nat, s):
    last = s._core.count - 1
    s._core.decode(last - 1)
    h = nat.play(HEAR, s, 1.0, start=last * P - 10 * B)
    blocks(nat, 60)
    assert place(nat, h, len(s)) > 0   # (waiting, not over)
    s._core.decode(last)
    blocks(nat, P // B + 5)
    assert nat.where(HEAR, [h])[0] < 0


def test_stop_pause_and_seek_while_it_waits(nat, s):
    s._core.decode(0)
    h = nat.play(HEAR, s, 1.0)
    blocks(nat, P // B + 20)
    nat.seek(HEAR, h, 5 * P / len(s))   # to a second that isn't in: it waits there
    blocks(nat, 3)
    assert place(nat, h, len(s)) == pytest.approx(5 * P, abs=8)
    s._core.decode(5)
    assert np.abs(blocks(nat, 10)).max() > 0.05
    blocks(nat, P // B + 20)
    at = place(nat, h, len(s))
    nat.pause(HEAR, h, True)
    blocks(nat, 3)
    s._core.decode(6)   # it comes in while it's paused: not a sound
    assert not blocks(nat, 20).any() and place(nat, h, len(s)) == at
    nat.pause(HEAR, h, False)
    assert np.abs(blocks(nat, 10)).max() > 0.05
    blocks(nat, P // B + 20)
    nat.stop(HEAR, h, 0.5)   # waiting again: stopped at once, nothing to fade out
    blocks(nat, 1)
    assert nat.where(HEAR, [h])[0] < 0


def test_a_song_with_its_own_speed_and_pitch_waits_too(nat, s):
    """Edit sound's Speed & pitch, live on that one sound: its place stands still, and it's
    heard again from there."""
    s._core.decode(0)
    h = nat.play(HEAR, s, 1.0, staged=True)
    p = nativeengine.Params()
    p.stage[0].handle, p.stage[0].speed, p.stage[0].gain = h, 1.25, 1.0
    p.stage[0].pitch_st = 3.0
    assert nat.params(HEAR, p)
    y = blocks(nat, 60)
    at = place(nat, h, len(s))
    assert 60 * B < at <= 60 * B * 1.25 + 8 and np.abs(y).max() > 0.05
    blocks(nat, 60)
    at = place(nat, h, len(s))
    assert P - 2500 < at <= P and not blocks(nat, 50).any()
    assert place(nat, h, len(s)) == at
    s._core.decode(1)
    assert np.abs(blocks(nat, 20)).max() > 0.05
    assert place(nat, h, len(s)) == pytest.approx(at + 20 * B * 1.25, abs=8)


def test_a_short_sound_plays_on_while_a_song_waits(nat, s):
    s._core.decode(0)
    nat.play(HEAR, s, 1.0)
    blocks(nat, P // B + 20)
    x = np.full((4 * B, 2), 0.25, np.float32)
    assert nat.play(HEAR, x, 1.0)
    np.testing.assert_allclose(blocks(nat, 4), x, atol=1e-7)


def test_a_file_let_go_of_for_good_never_holds_a_song(nat, s):
    """Its file is about to be moved or deleted: what still plays it gets silence to the
    end, as it can't be read again, not a wait for ever."""
    s._core.decode(0)
    h = nat.play(HEAR, s, 1.0, start=P // 2)
    blocks(nat, 5)
    s._core.shut()
    s.want("v", P // 2)
    for _ in range(100):
        if 1 in s._core.pieces:
            break
        time.sleep(0.02)
    assert not s._core.pieces[1].any()
    with pytest.raises(OSError):   # (its waveform isn't worked out from that silence)
        s.read(P, P + 100)
    blocks(nat, 60)
    assert place(nat, h, len(s)) > P
    s.done("v")


def test_a_looped_part_of_a_song_wants_its_own_start(s):
    part = s[3 * P:20 * P]
    part.want("v", len(part) - P, loops=True)
    assert s._core.want['v', 'start'] == (3 * P, False) and 3 in s._core.keep()
    part.want("v", P, loops=True)
    assert len(s._core.want) == 1
    part.want("v", len(part) - P, loops=True)
    part.done("v")
    assert not s._core.want


@pytest.mark.parametrize("speed", [1.0, 1.7])
def test_a_slow_drive_never_skips_a_part_of_the_song(s, speed, monkeypatch):
    """The whole engine, its read-ahead and the real decoder, on a drive that stands still
    while it reads: headphones and mic, a real song."""
    gate = threading.Event()
    real = stream._Core.decode

    def slow(core, k):
        if k >= 2:
            gate.wait(10)
        real(core, k)
    monkeypatch.setattr(stream._Core, "decode", slow)
    e = Engine()
    e.mon_stream = e.main_stream = FakeStream()
    e.names["mon"], e.names["main"] = "fake mon", "fake main"
    e.sound_speed = speed
    n = nativeengine.NativeEngine(LIBS)
    try:
        n.close()
        for lane in (HEAR, SEND):
            n.pull(lane)
            n.active(lane, True)
            n.render(lane, B)
        e.native = n
        s._core.decode(0)
        v = e.play("song", s, 0.9)
        assert v is not None and v.nat.get("mon") and v.nat.get("main")

        def run(k):
            for _ in range(k):
                for out, lane in (("mon", HEAR), ("main", SEND)):
                    assert e._native_ok(out)
                    n.render(lane, B)
            e.native_places()
        for _ in range(100):
            if 1 in s._core.pieces:
                break
            time.sleep(0.02)
        run(400)   # 4 s: the drive gave it two
        for o in ("mon", "main"):
            assert 2 * P - 2500 < v.pos[o] <= 2 * P
        assert not v.finished and v.progress() == pytest.approx(2 * P / len(s), abs=0.002)
        gate.set()
        for _ in range(200):
            if 3 in s._core.pieces:
                break
            time.sleep(0.02)
        at = dict(v.pos)
        run(50)
        for o in ("mon", "main"):
            assert v.pos[o] - at[o] == pytest.approx(50 * B * speed, abs=B)
        assert abs(v.pos["mon"] - v.pos["main"]) <= 2 * B * speed
        e.stop_all()
    finally:
        gate.set()
        n.close()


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
def test_a_streamed_song_plays_through_the_engine(s, speed):
    """The whole headphones output with a long song read from its file, at the live
    speed: it plays, finite, and its place moves on at that speed."""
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
        nv = []
        for _ in range(int(1.2 * SR) // B):
            assert e._native_ok("mon")
            nv.append(n.render(HEAR, B))
            e.native_places()
        a = np.concatenate(nv)[4 * B:]
        assert np.all(np.isfinite(a)) and np.abs(a).max() > 0.05
        assert v.pos["mon"] == pytest.approx(speed * (len(nv) * B), rel=0.05, abs=2 * B)
    finally:
        n.close()
