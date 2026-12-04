"""The native mic pump (obengine.cpp's ob_mp_*, nativeengine.NativeEngine.mic_*, the native
path of micring.DirectMicStream and enginenative's MicPumpLink).

No real mic and no real mic effect anywhere: a thread here stands in for the effect,
publishing clean mic into a ring file in a temp folder, as test_directmic does. Needs the
DLL built (scripts/buildtools/build_engine.py); skips elsewhere."""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from soundboard.audio import nativeengine
from soundboard.audio.engine import Engine
from soundboard.audio.enginenative import MicPumpLink
from soundboard.mic import micring as dm

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
needs_dll = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
SEND = nativeengine.LANE_SEND
B = dm.BLOCK
SR = dm.RATE
pytestmark = needs_dll


@pytest.fixture
def ring_file(tmp_path):
    p = tmp_path / "ring2.bin"
    p.write_bytes(dm.new_ring_bytes())
    return p


def send_params(**kw) -> nativeengine.Params:
    """The send lane passing the mic through as it is (no limiter, no shaping)."""
    p = dict(send_shape=1, mic=1.0, mic_on=1, send=1.0)
    p.update(kw)
    return nativeengine.Params(**p)


@pytest.fixture
def nat():
    n = nativeengine.NativeEngine(LIBS)
    n.close()
    n.pull(SEND)
    n.params(SEND, send_params())
    yield n
    n.mic_stop()
    n.close()


@pytest.fixture
def ring(ring_file):
    w = dm.RingWriter(ring_file)
    w.set_lead(0.03)
    yield w
    w.close()


def sine(start: int, n: int, f: float = 300.0, amp: float = 0.3) -> np.ndarray:
    t = np.arange(start, start + n) / SR
    m = (amp * np.sin(2 * np.pi * f * t)).astype(np.float32)
    return np.stack([m, m], 1)


def publish(w: dm.RingWriter, x: np.ndarray, publisher: int = 7):
    """Stand in for the effect: append clean mic (frames, 2) at 48 kHz."""
    pos = w.mic_write_pos
    w.mic[np.arange(pos, pos + len(x)) % dm.MIC_CAPACITY] = x
    h = w.h[0]
    h["publisher"], h["mic_rate"] = publisher, SR
    h["mic_write_pos"] = pos + len(x)
    h["mic_tick"] = dm._tick()


class Effect:
    """Publishes a block of clean mic every 10 ms on its own thread, frame f = sine(f)."""

    def __init__(self, w: dm.RingWriter):
        self.w, self.stop = w, threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        t0 = time.perf_counter()
        k = 0
        while not self.stop.is_set():
            k += 1
            while (d := t0 + k * B / SR - time.perf_counter()) > 0:
                time.sleep(d)
            pos = self.w.mic_write_pos
            publish(self.w, sine(pos, B))

    def run(self, seconds: float):
        self.t.start()
        time.sleep(seconds)
        self.stop.set()
        self.t.join()


class Inserter:
    """Python's side of the pump: takes each block and hands back fn(block, seq)."""

    def __init__(self, n: nativeengine.NativeEngine, fn):
        self.n, self.fn, self.stop = n, fn, threading.Event()
        self.blocks = 0
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        buf = np.zeros((nativeengine.MIC_BLOCK, 2), np.float32)
        while not self.stop.is_set():
            k, seq, _end = self.n.mic_take(buf)
            if not k:
                time.sleep(0.001)
                continue
            self.blocks += 1
            y = self.fn(buf[:k].copy(), seq)
            if y is not None:
                self.n.mic_insert(seq, y)

    def close(self):
        self.stop.set()
        self.t.join()


def started(nat, w) -> int:
    publish(w, sine(0, B))   # the clean mic is live
    pos = w.mic_write_pos
    assert nat.mic_start(SEND, w.address(), pos) == 0
    return pos


def sent(w: dm.RingWriter) -> np.ndarray:
    return w.data[:w.write_pos].copy()


def tone_level(x: np.ndarray, f: float, start: int) -> float:
    """x's amplitude at f (frames from ring frame `start`, ring frame k = mic frame k + B)."""
    t = (np.arange(len(x)) + start) / SR
    return float(np.abs(np.mean(x * np.exp(-2j * np.pi * f * t))) * 2)


# ------------------------------------------------------------------ the DLL's pump

def test_the_clean_mic_goes_out_with_no_python(nat, ring):
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.05)
    end = nat.mic_stop()
    st = nat.mic_stats()
    assert end == ring.mic_write_pos   # all of it taken and sent, in step
    assert ring.write_pos == end - pos and st["sent"] >= 25
    assert st["clean"] == st["sent"] and st["late"] == 0 and st["lost"] == 0
    # ring frame k is clean-mic frame pos + k (its mono mix)
    want = sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)
    h = ring.h[0]   # the sync pair: the effect fills in from the same moment
    assert int(h["sync_wp"]) == ring.write_pos and int(h["sync_mic"]) == end
    assert dm._tick() - int(h["board_tick"]) < 1000


def test_an_insert_in_time_is_what_goes_out(nat, ring):
    nat.mic_flags(True, True, None)
    ins = Inserter(nat, lambda x, seq: x * 0.5)
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.05)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["inserted"] >= st["sent"] - 1 and st["sent"] >= 25, st
    want = 0.5 * sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[2 * B:], want[2 * B:], atol=1e-5)


def test_a_late_insert_never_lets_a_changed_voice_out_and_the_sounds_go_on(nat, ring):
    sound = (0.2 * np.sin(2 * np.pi * 1000 * np.arange(SR) / SR)).astype(np.float32)
    assert nat.play(SEND, np.stack([sound, sound], 1).copy(), 1.0, loop=True)
    nat.mic_flags(True, True, None)   # waits for an insert that never comes
    ins = Inserter(nat, lambda x, seq: None)
    started(nat, ring)
    Effect(ring).run(0.4)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["late"] == st["sent"] >= 25 and st["inserted"] == 0, st
    x = sent(ring)[4 * B:]
    assert tone_level(x, 300, 0) < 0.003       # no voice at all (it was 0.3)
    assert tone_level(x, 1000, 0) > 0.15       # the sound plays on
    assert ins.blocks >= st["sent"]   # Python had every block sent (some taken, never sent)


def test_a_late_insert_with_your_own_voice_sends_the_clean_mic(nat, ring):
    nat.mic_flags(True, False, None)
    ins = Inserter(nat, lambda x, seq: None)
    pos = started(nat, ring)
    Effect(ring).run(0.3)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    want = sine(pos, ring.write_pos)[:, 0]
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)
    assert nat.mic_stats()["late"] >= 25


def test_a_dead_mic_channel_is_copied_over(nat, ring):
    nat.mic_flags(False, False, None)   # (the pump finds the dead channel itself)
    publish(ring, sine(0, B))
    pos = ring.mic_write_pos
    assert nat.mic_start(SEND, ring.address(), pos) == 0
    for _ in range(10):
        x = sine(ring.mic_write_pos, B)
        x[:, 1] = 0.0
        publish(ring, x)
        time.sleep(B / SR)
    time.sleep(0.05)
    nat.mic_stop()
    want = sine(pos, ring.write_pos)[:, 0]   # the mean of two live channels: not halved
    np.testing.assert_allclose(sent(ring)[B:], want[B:], atol=1e-5)


def feed(ring, blocks, nat=None, lane=None, out=None):
    """Publish these blocks of clean mic one by one, in step with the pump (and render a
    pulled lane's block after each, into `out`, as its device would)."""
    for x in blocks:
        publish(ring, x)
        time.sleep(B / SR)
        if lane is not None:
            y = nat.render(lane, B)
            if out is not None:
                out.append(y)
    time.sleep(0.05)


def test_it_finds_a_dead_channel_as_python_does(nat, ring):
    """EngineBus._mic_channels, block for block: the right channel dies, comes back."""
    from soundboard.audio.engine import Engine
    e = Engine()
    blocks = []
    for k in range(60):
        x = sine(k * B, B, amp=0.2)
        x[:, 1] *= 0.0 if 10 <= k < 40 else 0.5   # dead for 0.3 s
        blocks.append(x)
    want = []
    for x in blocks:
        e._mic_channels(x.copy())
        want.append(e._mic_dead)
    pos = started(nat, ring)
    feed(ring, blocks)
    nat.mic_stop()
    got = sent(ring)[:len(blocks) * B].reshape(len(blocks), B)
    for k, (x, d) in enumerate(zip(blocks, want)):
        m = x[:, 0] if d == 1 else x[:, 1] if d == 0 else x.mean(1)
        np.testing.assert_allclose(got[k], m, atol=1e-5, err_msg=f"block {k}")
    assert pos == B


def test_the_pump_keeps_your_voice_at_one_volume_as_python_does(nat, ring):
    """sendfx.VoiceLeveler on what's sent, block for block, with no Python insert at all."""
    from soundboard.audio.enginenative import _LEVEL_TUNE
    from soundboard.audio.sendfx import VoiceLeveler
    blocks = []
    for k in range(80):   # quiet talking, a pause, then loud
        amp = 0.02 if k < 35 else 0.0 if k < 45 else 0.5
        blocks.append(sine(k * B, B, f=220.0, amp=amp))
    lv = VoiceLeveler(SR)
    want = np.concatenate([lv.process(x.copy())[:, 0] for x in blocks])
    nat.mic_flags(False, False, None)
    nat.mic_level(_LEVEL_TUNE)
    started(nat, ring)
    feed(ring, blocks)
    nat.mic_stop()
    nat.mic_level(None)
    np.testing.assert_allclose(sent(ring)[:len(want)], want, atol=1e-6)
    assert np.abs(want[:30 * B]).max() > 0.03   # (it did turn the quiet voice up)


def test_while_python_inserts_the_pump_leaves_the_levelling_to_it(nat, ring):
    from soundboard.audio.enginenative import _LEVEL_TUNE
    nat.mic_flags(True, False, None)
    nat.mic_level(_LEVEL_TUNE)
    ins = Inserter(nat, lambda x, seq: x * 0.5)
    started(nat, ring)
    feed(ring, [sine(k * B, B, amp=0.02) for k in range(30)])
    ins.close()
    nat.mic_stop()
    nat.mic_level(None)
    y = sent(ring)[10 * B:25 * B]
    assert 0.009 < np.abs(y).max() < 0.011   # Python's version as it is: not lifted


def test_you_hear_yourself_from_the_pump_until_it_howls(nat, ring):
    """Mic check: the pump feeds the headphones' lane your voice; a steady loud note (the
    mic hearing its own speakers) stops it, once, and the lane's mic ring is emptied."""
    hear = nativeengine.LANE_HEAR
    nat.pull(hear)
    nat.params(hear, send_params())
    nat.active(hear, True)
    nat.mic_flags(False, False, None)
    nat.mic_hear(True)
    started(nat, ring)
    heard: list = []
    feed(ring, [sine(k * B, B, f=150.0 + 40 * np.sin(k), amp=0.05) for k in range(30)],
         nat, hear, heard)
    assert not nat.mic_howled()
    assert 0.03 < np.abs(np.concatenate(heard[10:])).max() < 0.06
    feed(ring, [sine((30 + k) * B, B, f=1000.0, amp=0.5) for k in range(120)],
         nat, hear)   # a howl
    assert nat.mic_howled() and not nat.mic_howled()   # (told once)
    heard = []
    feed(ring, [sine(k * B, B, amp=0.05) for k in range(20)], nat, hear, heard)
    nat.mic_stop()
    assert np.abs(np.concatenate(heard[5:])).max() < 1e-6   # not fed any more
    nat.mic_hear(False)


@pytest.mark.parametrize("what", ["talk", "note", "slide", "pinned", "quiet"])
def test_the_pumps_howl_guard_hears_what_pythons_does(what):
    from soundboard.audio.howl import HowlGuard
    rate = SR
    t = np.arange(rate * 3) / rate
    rng = np.random.default_rng(2)
    if what == "talk":
        x = 0.3 * np.sin(2 * np.pi * (140 * t + 30 * np.sin(2 * np.pi * 0.7 * t)))
        x *= np.sin(2 * np.pi * 0.4 * t) > -0.3
    elif what == "note":
        x = 0.5 * np.sin(2 * np.pi * 1200 * t)
    elif what == "slide":
        x = 0.5 * np.sin(2 * np.pi * (800 * t + 400 * t * t))
    elif what == "pinned":
        x = np.clip(rng.normal(0, 1.5, len(t)), -1, 1)
    else:
        x = 0.05 * np.sin(2 * np.pi * 1000 * t)
    x = x.astype(np.float32)
    py = HowlGuard(rate)
    lib = LIBS[1]
    h = lib.ob_howl_new(rate)
    try:
        for s in range(0, len(x), B):
            b = np.ascontiguousarray(x[s:s + B])
            assert bool(lib.ob_howl_feed(h, b.ctypes.data, len(b))) == py.feed(b), s
    finally:
        lib.ob_howl_free(h)

def test_no_step_when_the_voice_switches_between_insert_and_clean(nat, ring):
    nat.mic_flags(True, False, None)
    # every other block is inverted by "the effect" and the others come too late: the
    # voice jumps from -x to x and back each block, ramped
    ins = Inserter(nat, lambda x, seq: -x if seq % 2 == 0 else None)
    started(nat, ring)
    Effect(ring).run(0.4)
    time.sleep(0.1)
    nat.mic_stop()
    ins.close()
    st = nat.mic_stats()
    assert st["inserted"] >= 10 and st["late"] >= 10, st
    x = sent(ring)[B:]
    assert np.abs(np.diff(x)).max() < 0.03   # a 300 Hz sine moves 0.012 a sample at most


def test_it_hands_back_when_the_clean_mic_stops(nat, ring):
    started(nat, ring)
    Effect(ring).run(0.1)
    deadline = time.perf_counter() + 2.0
    while nat.mic_state() != nativeengine.MIC_BACK and time.perf_counter() < deadline:
        time.sleep(0.01)
    assert nat.mic_state() == nativeengine.MIC_BACK
    assert nat.mic_stats()["handbacks"] == 1
    assert nat.mic_stop() == ring.mic_write_pos
    assert nat.mic_state() == nativeengine.MIC_OFF


@pytest.mark.parametrize("what", ["publisher", "rate", "gap"])
def test_it_hands_back_on_anything_odd(nat, ring, what):
    started(nat, ring)
    h = ring.h[0]
    if what == "publisher":
        publish(ring, sine(0, B), publisher=8)
    elif what == "rate":
        publish(ring, sine(0, B))
        h["mic_rate"] = 44100
    else:
        h["mic_write_pos"] = int(h["mic_write_pos"]) + dm.MIC_CAPACITY
    deadline = time.perf_counter() + 1.0
    while nat.mic_state() != nativeengine.MIC_BACK and time.perf_counter() < deadline:
        time.sleep(0.005)
    assert nat.mic_state() == nativeengine.MIC_BACK
    nat.mic_stop()


def test_it_is_refused_where_it_cant_run(nat, ring, tmp_path):
    assert nat.mic_start(nativeengine.LANE_HEAR, ring.address(), 0) == -1   # not pulled
    bad = tmp_path / "bad.bin"
    raw = bytearray(dm.new_ring_bytes())
    raw[4] = 9   # another version
    bad.write_bytes(bytes(raw))
    import mmap
    with open(bad, "r+b") as f, mmap.mmap(f.fileno(), dm.FILE_BYTES) as mm:
        a = np.frombuffer(mm, np.uint8, 16)
        assert nat.mic_start(SEND, a.ctypes.data, 0) == -3
        del a
    assert nat.mic_start(SEND, ring.address(), 0) == 0
    assert nat.mic_start(SEND, ring.address(), 0) == -2   # one at a time
    with pytest.raises(RuntimeError):
        nat.render(SEND, B)   # the pump mixes that lane: nobody else may
    nat.mic_stop()


def test_closing_the_lane_stops_the_pump_first(nat, ring):
    started(nat, ring)
    nat.close(SEND)   # (the main output closing: it must let go of the ring before it goes)
    assert nat.mic_state() == nativeengine.MIC_OFF
    assert nat.mic_stop() == -1


def test_bad_inserts_are_refused_or_cleaned(nat):
    assert not nat.mic_insert(0, np.zeros((dm.BLOCK + 1, 2), np.float32))
    assert not nat.mic_insert(0, np.zeros((5, 1), np.float32))
    assert nat.mic_insert(3, np.full((8, 2), np.nan, np.float32))


# ------------------------------------------------------------------ DirectMicStream

class Link:
    """MicPumpLink's stand-in: the lane passes the mic through; `okv` says it can play."""

    lane = SEND

    def __init__(self, n, flags=(True, True, None)):
        self.engine, self.okv, self.flags_v, self.ended_n = n, True, flags, 0

    def ok(self, starting):
        if starting:
            self.engine.pull(SEND)
            self.engine.params(SEND, send_params())
        return self.okv

    def flags(self):
        return self.flags_v

    def ended(self):
        self.ended_n += 1
        self.engine.close(SEND)


def test_the_stream_hands_its_steady_state_to_the_pump_and_takes_it_back(ring_file, nat):
    rendered = [0]

    def render(out, frames, t, status):   # Python's mix: silence, its frames counted
        out.fill(0)
        rendered[0] += frames

    seen = []

    def mic(x, rate):   # the voice effects: half as loud
        seen.append(len(x))
        return x * 0.5

    link = Link(nat)
    s = dm.DirectMicStream(render, path=ring_file, mic_callback=mic, lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        deadline = time.perf_counter() + 2.0
        while not s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert s._nat_on
        time.sleep(0.3)
        st = nat.mic_stats()
        assert st["sent"] >= 20 and st["inserted"] >= st["sent"] - 3, st
        assert rendered[0] >= (st["sent"] - 3) * B   # Python's mirror kept up
        link.okv = False   # something came on the lane can't do: Python takes over
        deadline = time.perf_counter() + 1.0
        while s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert not s._nat_on and link.ended_n == 1
        wp = w.write_pos
        time.sleep(0.2)
        assert w.write_pos > wp   # Python's pump writes again
        tail = w.data[wp + 2 * B:w.write_pos - B]
        assert np.abs(tail).max() < 1e-6   # (its mix is silence)
    finally:
        eff.stop.set()
        eff.t.join()
        s.close()
        w.close()
    assert sum(seen) >= rendered[0] - 2 * B
    assert nat.mic_state() == nativeengine.MIC_OFF


def test_the_stream_closes_the_pump_before_the_ring(ring_file, nat):
    link = Link(nat)
    s = dm.DirectMicStream(lambda out, f, t, st: out.fill(0), path=ring_file,
                           mic_callback=lambda x, r: x, lead_s=0.03, native=link)
    w = dm.RingWriter(ring_file)
    eff = Effect(w)
    try:
        s.start()
        eff.t.start()
        deadline = time.perf_counter() + 2.0
        while not s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert s._nat_on
    finally:
        s.close()
        eff.stop.set()
        eff.t.join()
        w.close()
    assert nat.mic_state() == nativeengine.MIC_OFF and link.ended_n == 1


def test_without_a_link_nothing_changes(ring_file):
    s = dm.DirectMicStream(lambda out, f, t, st: out.fill(0), path=ring_file, lead_s=0.03)
    w = dm.RingWriter(ring_file)
    try:
        s.start()
        publish(w, sine(0, B))
        time.sleep(0.05)
        publish(w, sine(B, B))
        time.sleep(0.05)
        assert s.mic_live and not s._nat_on
    finally:
        s.close()
        w.close()


# ------------------------------------------------------------------ the engine's side

@pytest.fixture
def eng(nat):
    e = Engine()
    e.native = nat
    e.main_direct = True
    e.direct_mode = dm.MODE_REPLACE
    e.rates["mic"] = SR
    yield e
    nat.close()


def test_the_engine_lets_the_pump_play_only_what_the_lane_can(eng):
    link = MicPumpLink(eng)
    assert link.ok(True) and eng.native.device[SEND] == "pulled"
    assert link.ok(False)
    eng.sound_speed = 1.5   # the lane plays the live speed too
    assert link.ok(False)
    eng.radio_pitch = 40.0   # past the pitch a lane plays: Python's pump plays it
    assert not link.ok(False)
    eng.sound_speed, eng.radio_pitch = 1.0, 0.0
    eng.direct_mode = dm.MODE_ADD
    assert not link.ok(False)
    eng.direct_mode = dm.MODE_REPLACE
    eng.rates["mic"] = 44100   # (the pump has no resampler)
    assert not link.ok(False)
    eng.rates["mic"] = SR
    link.ended()
    assert eng.native.device[SEND] is None


def test_the_engine_says_how_your_voice_is_treated(eng):
    link = MicPumpLink(eng)
    eng.voice_chain, eng.voice_level = None, False
    assert link.flags() == (False, False, None)
    eng.voice_level = True   # Keep my voice at one volume: the pump's own, no insert
    assert link.flags()[:2] == (False, False)

    class Chain:
        active, changes_voice = True, True
    eng.voice_chain = Chain()
    eng._mic_dead = 0
    assert link.flags() == (True, True, 0)


def test_the_engine_leaves_the_direct_send_output_alone(eng):
    out = np.ones((B, 2), np.float32)
    eng._native_block("main", out, B)   # (the pump or Python's pump writes the ring)
    assert (out == 1).all()


def test_the_mic_callback_hands_back_the_voice_it_made(eng):
    eng.main_stream = object()   # (only "is there one")
    x = sine(0, B)
    y = eng._mic_direct(x.copy(), SR)
    assert isinstance(y, np.ndarray) and y.shape == x.shape


def test_the_engine_hands_hearing_yourself_and_levelling_to_the_pump(eng, monkeypatch):
    nat = eng.native
    nat.pull(nativeengine.LANE_HEAR)
    eng.mon_stream = object()
    link = MicPumpLink(eng)
    eng.mic_check, eng.voice_level = True, True
    link.flags()
    assert eng._nat_hear and eng._nat_level
    eng.main_stream = object()
    eng._mic_direct(sine(0, B), SR)
    assert not eng._mon_fed   # (Python feeds nothing to the headphones: the pump does)
    monkeypatch.setattr(nat, "mic_howled", lambda: True)   # the pump heard a howl
    link.flags()
    assert not eng.mic_check and eng.howl_stopped and not eng._nat_hear
    monkeypatch.setattr(nat, "mic_howled", lambda: False)
    eng.voice_level = False
    link.flags()
    assert not eng._nat_level
    eng.mic_check = True
    link.flags()
    assert eng._nat_hear
    link.ended()
    assert not eng._nat_hear


def test_also_play_on_opens_on_the_native_engine_or_python(eng, monkeypatch):
    from soundboard.audio import engine as engmod
    from soundboard.audio import enginedevices
    made = []

    class Tap:
        def __init__(self, name, latency):
            self.name, self.last_cb = name, 0.0
            made.append(name)

        def close(self):
            pass

    monkeypatch.setattr(engmod, "CableTap", Tap)
    real = enginedevices.NativeCopy
    monkeypatch.setattr(enginedevices, "NativeCopy",
                        lambda nat, name: real(nat, name, null=True))
    eng.set_copy_devices(["Cable A"])
    assert isinstance(eng.copies[0], real) and not made
    eng.native = None   # no native engine: Python's
    eng.set_copy_devices(["Cable A", "Cable B"])
    assert made == ["Cable B"]
    eng.copies[0].close()
