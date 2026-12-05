"""The mic effect's feed as Python made it before the native mic pump took over: it took
the clean mic, rendered what's sent with the engine's callback and wrote it into the ring
(soundboard.mic.micring.DirectMicStream's old self), handing the steady state to the native
pump when it could and taking it back when not. Kept as the ring writer the tests run the
mic effect's host against, and as the reference the native pump is tested against. The app
never imports it (tests/test_reference_mix.py checks); tests/conftest.py makes it the
engine's straight-into-the-mic stream while Python's reference mixers play.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np

from soundboard.mic.micbase import log
from soundboard.mic.micring import (
    DirectMicStream,
    BATCH_REST_S, BATCH_S, BLOCK, BLOCK_S, CAPACITY, CUSHION_S, EARLY_S, LEAD_S, MIC_CAPACITY,
    MODE_REPLACE, NATIVE_RETRY_S, POLL_S, RATE, RENDER_MAX, RingWriter, _rate_ok, _tick,
    make_ring,
)

DECLICK = 120               # frames the ring's first block after the native pump ramps over


class ReferencePump(DirectMicStream):
    """Stands in for sounddevice's OutputStream when what others hear goes to the mic
    effect. Each stretch of clean mic the effect publishes is handed to `mic_callback`
    (frames x 2, rate) and the same stretch of the board's output is rendered with
    `callback` (the engine's) and written into the ring, downmixed to mono (voice chat
    is mono anyway). That's a thread, plus `pump()` from the board's own mic callback,
    which fires right after the effect ran on its block. The thread sleeps until the
    next block is due (it used to look every POLL_S, 500 times a second): when it
    takes the mic itself, it looks every POLL_S from just before then; when the mic
    callback takes it, the thread only steps in if that's late. Without the effect
    (nobody records the mic) the thread keeps time itself, a whole block at a time,
    so sounds still play at the right speed.

    With `native` (enginenative.MicPumpLink: the native engine is on) the steady state is
    handed to the native mic pump (obengine.cpp): it takes the clean mic, mixes the send lane
    and writes the ring on its own thread, so a busy Python no longer makes holes. This
    thread then takes each block it took, runs `mic_callback` on it (the voice effects, the
    meter, mic check, recordings) and hands the voice back as an insert, used if it's in
    time, and renders the same stretch here without writing it, so every voice keeps its
    place for when Python takes over again (anything the lane can't do):
    it only moves the voices on, no mixing, unless something reads Python's mix. The pump
    also keeps time itself while the clean mic isn't coming, and starts over on it when it
    comes back, at a new rate or from another effect, as this does; `mic_live` follows it.
    Starting before the pump is on stays here."""

    samplerate = RATE

    def __init__(self, callback, path: Path | None = None, mic_callback=None,
                 mode: int = MODE_REPLACE, lead_s: float = LEAD_S, voice_delay=None,
                 mic_stopped=None, batch_ok=None, native=None):
        self._callback = callback
        self._mic_callback = mic_callback
        # () called (under `lock`) when the clean mic stops coming, or the stream closes
        # while it came: the board's mic is back on its own device and rate
        self._mic_stopped = mic_stopped
        # () -> frames (at RATE) the voice in what was just rendered is behind the mic
        # handed over (see Engine._direct_voice_delay); None = none
        self._voice_delay = voice_delay
        # () -> whether the clean mic may come BATCH_S at a time (see _batch): not while
        # it also goes somewhere with a small cushion of its own (Engine._direct_batch_ok);
        # None = it may
        self._batch_ok = batch_ok
        # the native mic pump (see the class docstring); None = Python's pump alone
        self._native = native
        self._nat_on = False         # it runs the steady state now
        self._nat_retry = 0.0        # perf_counter: no new try before this
        self._nat_buf = np.zeros((BLOCK, 2), np.float32)
        self._declick = False        # Python's first block after it ramps from its last sample
        self._late_seen: int | None = None   # the effect's late count, all instances
        self._rest_until = 0.0      # perf_counter: no batches before this (BATCH_REST_S)
        if path is None:
            make_ring()
        self._ring = RingWriter(path)
        try:
            self._ring.claim()
        except RuntimeError:
            self._ring.close(owner=False)
            raise
        self._ring.set_mode(mode)
        self._ring.set_lead(lead_s)
        self.mode = mode
        self.latency = lead_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.lock = self._lock   # held while a block is taken: see Engine._cb_mic
        self.active = False
        self.mic_live = False       # the board is running on the effect's clean mic
        self.mic_rate = 0
        self._mic_pos = 0
        self._publisher = 0
        self._acc = 0.0
        self._start = time.perf_counter()
        self._made = 0
        self._buf = np.zeros((RENDER_MAX, 2), np.float32)
        # when the thread looks next (see _wait): the last clean mic taken (perf_counter),
        # how long a block of it lasts, and whether the thread took it (or the mic
        # callback did); on its own clock, when the next whole block is due
        self._fed_at: float | None = None
        self._fed_period = BLOCK_S
        self._fed_here = True
        self._due_at: float | None = None
        # since when (perf_counter) the clean mic has been nothing but exact zeros
        self._zeros_since: float | None = None
        # what has failed on the feed's thread and been logged: once each, not every block
        self._logged: set[str] = set()

    def start(self):
        self._ring.set_enabled(True)
        self.active = True
        self._start, self._made = time.perf_counter(), 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="direct-mic")
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(1.0)
        self.active = False
        with self._lock:   # (before the ring goes: the native pump writes into it)
            if self._nat_on:
                self._native_end(drain=False)

    def close(self):
        self.stop()
        with self._lock:
            if self.mic_live:
                self.mic_live = False
                self._stopped()
            self._ring.close()

    def _stopped(self):
        if self._mic_stopped is not None:
            try:
                self._mic_stopped()
            except Exception:  # noqa: BLE001 - the feed goes on regardless
                log.exception("mic stopped callback")

    def set_mode(self, mode: int):
        self.mode = mode
        self._ring.set_mode(mode)

    def set_lead(self, seconds: float):
        """How far behind the board the effect reads from now on."""
        try:
            self._ring.set_lead(seconds)
        except (ValueError, KeyError, AttributeError):   # closed
            return
        self.latency = seconds

    def set_mic_gain(self, g: float):
        """Add mode: the effect's own level for the mic (0 = muted)."""
        try:
            self._ring.set_mic_gain(g)
        except (ValueError, KeyError, AttributeError):   # closed
            pass

    def effect_alive(self) -> bool:
        try:
            return self._ring.effect_alive()
        except (ValueError, KeyError, AttributeError):   # closed
            return False

    def apps(self) -> int:
        try:
            return self._ring.apps()
        except (ValueError, KeyError, AttributeError):
            return 0

    def late(self) -> int:
        try:
            return self._ring.late()
        except (ValueError, KeyError, AttributeError):
            return 0

    def mic_silent_s(self) -> float:
        """How long the clean mic has been nothing but exact zeros: a mic stuck that way
        after an audio restart (every app hears nothing). A quiet room still has noise,
        so a working mic is never at it long. 0 at the first real sample, and without
        any clean mic (nobody records the mic: nothing to tell)."""
        since = self._zeros_since
        return 0.0 if since is None or not self.mic_live else time.perf_counter() - since

    def pump(self) -> bool:
        """Take whatever clean mic came in and send the same stretch out. Safe from any
        thread; False if another thread is at it (it'll take this block too)."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self.active:
                self._pump()
            return True
        finally:
            self._lock.release()

    def _delay(self) -> float:
        if self._voice_delay is None:
            return 0.0
        try:
            return max(0.0, float(self._voice_delay()))
        except Exception:  # noqa: BLE001 - only the fill-in's timing is off by it
            log.debug("voice delay", exc_info=True)
            return 0.0

    def _render(self, n: int, most: int = BLOCK, write: bool = True):
        """Render n frames with the engine's callback and write them (not `write`: the
        native pump wrote this stretch; it's only tracked, to keep every voice's place)."""
        buf = self._buf
        while n > 0:
            k = min(n, most)
            out = buf[:k]
            n -= k
            if not write:
                # nothing to mix unless something reads Python's mix (MicPumpLink.track)
                if not self._native_track(k):
                    self._callback(out, k, None, None)
                continue
            self._callback(out, k, None, None)
            # the two channels' mean, as out.mean(axis=1) to the bit at a sixth of the cost
            mono = (out[:, 0] + out[:, 1]) * np.float32(0.5)
            if self._declick:   # right after the native pump: from its last sample
                self._declick = False
                m = min(k, DECLICK)
                d = np.float32(_last_sample(self._ring)) - mono[0]
                mono[:m] = np.clip(mono[:m] + d * (1 - np.arange(1, m + 1, dtype=np.float32)
                                                   / DECLICK), -1.0, 1.0)
            self._ring.write(mono)

    def _batch(self, rate: int) -> int:
        """Clean-mic frames to wait for before taking them: BATCH_S's worth while the
        cushion is on, every instance of the effect reads at least that far behind (one
        still at the short lead, or an older effect that doesn't say, gets each block as
        it comes) and none has found the board late for BATCH_REST_S; otherwise any."""
        if self.latency < CUSHION_S:
            return 1
        if self._batch_ok is not None:
            try:
                if not self._batch_ok():
                    return 1
            except Exception:  # noqa: BLE001 - then each block as it comes, as before
                self._log_once("batch check")
                return 1
        slots = self._ring.live_slots()
        if not len(slots) or int(slots["lead"].min()) < int(CUSHION_S * RATE):
            return 1
        late, now = int(slots["underruns"].sum()), time.perf_counter()
        if late != self._late_seen:   # (or an instance came or went: the same caution)
            if self._late_seen is not None:
                self._rest_until = now + BATCH_REST_S
            self._late_seen = late
        if now < self._rest_until:
            return 1
        return int(rate * (BATCH_S - 0.005))

    def _catch_up(self):
        """(Re)starting on the clean mic: the effect went on reading meanwhile. Paced by
        the mic from here on, the board never got back a lead ahead of where it reads,
        and the effect waits for just that: after a quick reopen (a buffering change)
        or a change of publisher, the board's sounds stayed off the mic. Silence up to
        a lead past it fixes that."""
        ring = self._ring
        slots = ring.live_slots()
        if not len(slots):
            return
        short = (int(slots["read_pos"].max()) + int(slots["lead"].max()) + 2 * BLOCK
                 - ring.write_pos)
        if 0 < short <= CAPACITY // 4:
            ring.write(np.zeros(short, np.float32))

    # ------------------------------------------------------------ the native pump
    def _native_try(self):
        """In a steady state, on the clean mic or keeping time without it: hand it to the
        native pump, if it can."""
        link = self._native
        if link is None or self._nat_on or time.perf_counter() < self._nat_retry:
            return
        r = None
        try:
            if not link.ok(True):   # (the lane set up from scratch, the voices where we are)
                self._nat_retry = time.perf_counter() + NATIVE_RETRY_S / 4
                return
            link.engine.mic_flags(*link.flags())
            # (-1: no clean mic, the pump keeps time itself until it comes)
            r = link.engine.mic_start(link.lane, self._ring.address(),
                                      self._mic_pos if self.mic_live else -1)
        except Exception:  # noqa: BLE001 - Python's pump goes on, as it always did
            self._log_once("native pump start")
        if r == 0:
            self._nat_on = True
            if "native pump on" not in self._logged:
                self._logged.add("native pump on")
                log.info("native mic pump runs what's sent")
            return
        if r is not None and "start refused" not in self._logged:
            self._logged.add("start refused")
            log.info("native mic pump didn't start (%s): Python's pump goes on", r)
        self._nat_retry = time.perf_counter() + NATIVE_RETRY_S
        self._native_ended()

    def _link(self):
        link = self._native
        assert link is not None   # (only called while it's on: _nat_on)
        return link

    def _native_track(self, k: int) -> bool:
        try:
            return self._link().track(k)
        except Exception:  # noqa: BLE001 - rendered instead, as before
            self._log_once("native pump track")
            return False

    def _native_ended(self):
        try:
            self._link().ended()
        except Exception:  # noqa: BLE001
            self._log_once("native pump end")

    def _native_step(self) -> bool:
        """With the native pump on: take what it took (inserts, the mirror). True while it
        goes on; False once Python has taken over again (it stopped, or something came on
        that the lane can't do)."""
        link = self._link()
        nat = link.engine
        self._native_drain(insert=True)
        self._native_live(nat.mic_live())
        ok = nat.mic_state() == 1   # nativeengine.MIC_RUNNING
        if ok:
            try:
                ok = link.ok(False)
                if ok:
                    nat.mic_flags(*link.flags())
            except Exception:  # noqa: BLE001
                self._log_once("native pump check")
                ok = False
        if ok:
            return True
        self._native_end()
        return False

    def _native_live(self, rate: int):
        """The native pump takes the clean mic at `rate`, or (0) it stopped coming and the
        pump keeps time itself: what _pump does when that happens, here too (the board's
        mic goes back to its own device, or comes off it)."""
        if rate:
            if not self.mic_live or rate != self.mic_rate:   # (it started over on the mic)
                self.mic_live, self.mic_rate = True, rate
                self._publisher = int(self._ring._get("publisher"))
                self._zeros_since = None
        elif self.mic_live:
            self.mic_live = False
            self._zeros_since = None
            self._fed_at = None
            self._stopped()

    def _native_drain(self, insert: bool):
        nat = self._link().engine
        buf = self._nat_buf
        while True:
            n, seq, end, live = nat.mic_take(buf)
            if n <= 0:
                return
            if not live:   # (its own clock: nothing of the mic in it, only time going on)
                self._render(n, BLOCK, write=False)
                continue
            x = buf[:n].copy()
            if x.any():
                self._zeros_since = None
            elif self._zeros_since is None:
                self._zeros_since = time.perf_counter()
            self._fed_at, self._fed_period = time.perf_counter(), BLOCK_S
            y = None
            if self._mic_callback is not None:
                try:
                    y = self._mic_callback(x, RATE)
                except Exception:  # noqa: BLE001 - that block keeps the plain voice
                    self._log_once("mic callback")
            if insert and isinstance(y, np.ndarray) and y.shape == x.shape:
                nat.mic_insert(seq, y)
            self._render(n, BLOCK, write=False)
            self._mic_pos = end

    def _native_end(self, drain: bool = True):
        """Python takes over from the native pump: it sends what it took, then this goes on
        from the clean-mic frame it stopped at."""
        nat = self._link().engine
        pos = nat.mic_stop()
        if drain:
            self._native_drain(insert=False)
        self._nat_on = False
        if pos >= 0:
            self._mic_pos = pos
        self._declick = True
        self._native_ended()
        self._start, self._made = time.perf_counter(), 0

    def _pump(self):
        if self._nat_on and self._native_step():
            return
        ring = self._ring
        now = _tick()
        # the rate read once, and that value checked and used: the ring is shared, so
        # reading it again could get a value that never passed the check
        rate = ring.mic_rate
        if ring.mic_live(now) and _rate_ok(rate):
            wp = ring.mic_write_pos
            publisher = int(ring._get("publisher"))
            gap = wp - self._mic_pos
            # A new effect can take over before the old mic's heartbeat expires.
            # Its recorders read on during that gap, so restore our lead here too.
            if (not self.mic_live or publisher != self._publisher or rate != self.mic_rate
                    or gap < 0 or gap > MIC_CAPACITY // 2):
                self._publisher = publisher
                self._mic_pos, self.mic_rate, self._acc = wp, rate, 0.0   # (re)start here
                self.mic_live = True
                self._zeros_since = None
                self._catch_up()
                ring.heartbeat()
                return
            if gap == 0:
                ring.heartbeat()
                return
            batch = self._batch(rate)
            if gap < batch:   # the rest of the batch is a block or two away
                self._fed_at, self._fed_period = time.perf_counter(), BLOCK_S
                self._fed_here = threading.current_thread() is self._thread
                ring.heartbeat()
                return
            x = ring.read_mic(self._mic_pos, gap)
            self._mic_pos = wp
            if x.any():
                self._zeros_since = None
            elif self._zeros_since is None:
                self._zeros_since = time.perf_counter()
            # (never counted as more than a block: after a hiccup two can come at once,
            # and the next one is still only a block away)
            self._fed_at, self._fed_period = time.perf_counter(), min(gap / rate, BLOCK_S)
            self._fed_here = threading.current_thread() is self._thread
            if self._mic_callback is not None:
                # guarded per block: one bad block must not end the feed (the engine's
                # own guard counts it in cb_errors; this is for any other callback)
                try:
                    self._mic_callback(x, rate)
                except Exception:  # noqa: BLE001 - that block of the mic is lost, no more
                    self._log_once("mic callback")
            self._acc += gap * RATE / rate
            k = int(self._acc)
            self._acc -= k
            if k > CAPACITY // 2:   # (gap and rate are checked: never, but never rendered)
                k, self._acc = CAPACITY // 2, 0.0
            # a batch in one engine call; a backlog (the board is late) a block at a time,
            # so the effect has the first block of it as soon as it can (rendered whole, a
            # 40 ms backlog only reached the effect once all of it was done: more holes)
            self._render(k, RENDER_MAX if batch > 1 else BLOCK)
            ring.set_sync(ring.write_pos, max(0, wp - int(round(self._delay() * rate / RATE))))
            self._start, self._made = time.perf_counter(), 0
            self._native_try()
            return
        if self.mic_live:   # the mic stopped: keep time from here on our own
            self.mic_live = False
            self._zeros_since = None
            self._fed_at = None
            ring.clear_sync()
            self._stopped()
            self._start, self._made = time.perf_counter(), 0
        due = int((time.perf_counter() - self._start) * RATE)
        if due - self._made > RATE // 5:   # stalled (sleep, a hang): don't catch up
            self._made = due - BLOCK
        need = due - self._made
        if ring.effect_alive(now):
            # the effect reads the ring on its own clock (no clean mic from it): keep
            # the ring full, a whole block ahead as soon as one is started, and sleep
            # till the next one starts. (In small steps every POLL_S it ran the engine
            # 400 times a second, not 100: four times the CPU, and the window waited.)
            if need > 0:
                need += -need % BLOCK
            self._due_at = self._start + (self._made + max(need, 0)) / RATE
        else:
            # nobody listens: render whole blocks as they come due, and sleep between
            need -= need % BLOCK
            self._due_at = self._start + (self._made + need + BLOCK) / RATE
        if need > 0:
            self._made += need
            self._render(need)
            self._native_try()
        else:
            ring.heartbeat()

    def _wait(self) -> float:
        """How long the thread sleeps before it looks again."""
        now = time.perf_counter()
        if self._nat_on:   # the native pump keeps time: take its blocks as they come
            return POLL_S
        if self.mic_live:
            if self._fed_at is None:
                return POLL_S
            # the thread takes the mic: look from just before the next block is due.
            # The mic callback does: step in only if it's late with the next one.
            nxt = self._fed_at + self._fed_period + (-EARLY_S if self._fed_here else POLL_S)
        elif self._due_at is not None:
            nxt = self._due_at
        else:
            return POLL_S
        return min(max(nxt - now, POLL_S if self.mic_live else 0.0005), BLOCK_S + POLL_S)

    def _log_once(self, what: str):
        if what not in self._logged:
            self._logged.add(what)
            log.exception("mic effect feed: %s failed", what)

    def _run(self):
        # the try is inside the loop: one exception skips that block, and the feed goes
        # on (outside it, one stopped the thread for good, and nothing reported it)
        while not self._stop.is_set():
            try:
                self.pump()
                wait = self._wait()
            except Exception:  # noqa: BLE001 - logged once; the next block is tried as usual
                self._log_once("pump")
                wait = POLL_S
            try:
                time.sleep(wait)
            except OSError:   # Windows' high-resolution timer can fail: a coarser wait
                self._log_once("sleep")
                self._stop.wait(wait)


def _last_sample(ring) -> float:
    """The last sample written into the mic ring (0 before any)."""
    pos = ring.write_pos
    return float(ring.data[(pos - 1) & (CAPACITY - 1)]) if 0 < pos <= 1 << 52 else 0.0
