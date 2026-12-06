"""The mic thread beside a window that keeps Python's lock (the GIL) in long native calls,
at the app's switch interval (app.SWITCH_S).

The native mic pump hands Python a block every 10 ms (nativeengine.mic_wait wakes the
feed thread), and the voice effects run on it in Python. On Windows the wait for the GIL
is in whole milliseconds: with a switch interval under 1 ms, a thread waiting for it
spins a full core until the holder lets go, and the window holds it through long native
calls (Qt painting). That spin was most of the feed thread's CPU under load, and showed
up as spikes at mic_wait. Needs the DLL built (scripts/buildtools/build_engine.py)."""
from __future__ import annotations

import ctypes
import sys
import threading
import time

import numpy as np
import pytest
from conftest import real_pc_timing

from soundboard.audio import nativeengine
from soundboard.core import app
from soundboard.mic import micring as dm

LIBS = nativeengine._path().is_file() and nativeengine.load() or None
SEND = nativeengine.LANE_SEND
B, SR = dm.BLOCK, dm.RATE
pytestmark = [
    pytest.mark.skipif(LIBS is None, reason="obengine isn't built here"),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows' waits"),
]


def thread_cycles(tid: int) -> int:
    """CPU cycles the thread has used (exact: its CPU time only moves in 15.6 ms steps)."""
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenThread.restype = wintypes.HANDLE
    h = k32.OpenThread(0x0800, False, tid)   # THREAD_QUERY_LIMITED_INFORMATION
    n = ctypes.c_uint64()
    try:
        assert k32.QueryThreadCycleTime(h, ctypes.byref(n))
    finally:
        k32.CloseHandle(h)
    return n.value


class Link:
    """MicPumpLink's stand-in: the send lane passes the mic through."""

    lane = SEND

    def __init__(self, n):
        self.engine = n

    def ok(self, starting):
        if starting:
            self.engine.pull(SEND)
            self.engine.params(SEND, nativeengine.Params(send_shape=1, mic=1.0, mic_on=1,
                                                         send=1.0))
        return True

    def flags(self):
        return True, True, None   # the voice effects work on the mic: every block's insert

    def ended(self):
        self.engine.close(SEND)

    def track(self, frames, peak=-1.0):
        return False


def per_block(tmp_path, seconds: float, busy: str = "") -> tuple[float, int, int]:
    """(The feed thread's CPU cycles per block taken, blocks the pump sent, blocks it
    inserted) while a stand-in for the effect publishes clean mic every 10 ms and a
    stand-in for the window is `busy`: "native", keeping the GIL in ~5-10 ms native calls
    (a sort), 5 ms apart; "python", running Python all the time; "": not at all."""
    ring = tmp_path / "ring2.bin"
    ring.write_bytes(dm.new_ring_bytes())
    nat = nativeengine.NativeEngine(LIBS)
    nat.close()
    taken = [0]

    def voice(x, rate):   # the voice effects: a few steps on the block
        taken[0] += 1
        return np.tanh(x * 1.5) * np.float32(0.8)

    s = dm.DirectMicStream(lambda out, *a: out.fill(0), path=ring, mic_callback=voice,
                           lead_s=0.03, native=Link(nat))
    w = dm.RingWriter(ring)
    stop = threading.Event()

    def effect():
        t0, k = time.perf_counter(), 0
        while not stop.is_set():
            k += 1
            while (d := t0 + k * B / SR - time.perf_counter()) > 0:
                time.sleep(d)
            pos = w.mic_write_pos
            t = np.arange(pos, pos + B) / SR
            m = (0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
            w.mic[np.arange(pos, pos + B) % dm.MIC_CAPACITY] = np.stack([m, m], 1)
            h = w.h[0]
            h["publisher"], h["mic_rate"] = 7, SR
            h["mic_write_pos"], h["mic_tick"] = pos + B, dm._tick()

    data = list(np.random.default_rng(1).random(30_000))

    def window():
        while not stop.is_set():
            if busy == "native":
                sorted(data)   # one native call that keeps the GIL throughout
                time.sleep(0.005)
            else:
                sum(i * i for i in range(2000))

    threads = [threading.Thread(target=f, daemon=True) for f in (effect, window)]
    try:
        s.start()
        threads[0].start()
        deadline = time.perf_counter() + 2.0
        while not s._nat_on and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert s._nat_on
        if busy:
            threads[1].start()
        time.sleep(0.5)
        tid = s._thread.native_id
        st0, c0, n0 = nat.mic_stats(), thread_cycles(tid), taken[0]
        time.sleep(seconds)
        st1, c1, n1 = nat.mic_stats(), thread_cycles(tid), taken[0]
    finally:
        stop.set()
        for t in threads:
            if t.is_alive():
                t.join()
        s.close()
        w.close()
        nat.mic_stop()
        nat.close()
    return (c1 - c0) / max(1, n1 - n0), st1["sent"] - st0["sent"], \
        st1["inserted"] - st0["inserted"]


@real_pc_timing
def test_the_mic_thread_waits_for_pythons_lock_without_spinning(tmp_path):
    """Beside the busy window the feed thread used ~3-6 times its own CPU a block at a
    0.2 ms interval (spinning for the lock), ~1-1.5 times at the app's. And every block's
    voice still goes out in time."""
    old = sys.getswitchinterval()
    sys.setswitchinterval(app.SWITCH_S)
    try:
        alone = min(per_block(tmp_path, 1.5)[0] for _ in range(2))
        runs = [per_block(tmp_path, 1.5, "native") for _ in range(3)]
    finally:
        sys.setswitchinterval(old)
    for _cpu, sent, inserted in runs:
        assert sent >= 100 and inserted >= sent - 3, runs
    ratio = min(r[0] for r in runs) / alone   # (the best of three: a busy PC adds to each)
    assert ratio < 2.2, [round(r[0] / alone, 2) for r in runs]


def test_the_voice_goes_out_in_time_beside_a_window_busy_in_python(tmp_path):
    """The app's switch interval with its 1 ms timer (app.fine_timer): the feed thread gets
    the GIL back within a block. (On Windows' default 15.6 ms timer, a 1 ms wait for it
    lasted a whole tick, and every block's voice came too late.)"""
    old = sys.getswitchinterval()
    sys.setswitchinterval(app.SWITCH_S)
    on = app.fine_timer()
    try:
        _cpu, sent, inserted = per_block(tmp_path, 1.5, "python")
    finally:
        sys.setswitchinterval(old)
        if on:
            ctypes.windll.winmm.timeEndPeriod(1)
    assert sent >= 100 and inserted >= sent - 3, (sent, inserted)
