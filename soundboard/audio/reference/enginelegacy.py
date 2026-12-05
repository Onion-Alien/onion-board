"""The live engine's Python-only parts, kept as the reference its C++ is tested against.

The app never imports this (tests/test_reference_mix.py checks): what they did runs in
the native engine now. The buffers between audio clocks (Ring, DirectFifo) the reference
mixers read the mic, the radio and captured programs from (obengine.cpp's InRing does it
in the app) and Python's howl guard (obvoice.cpp's Howl, through soundboard.audio.howl).
LegacyFeeds is the
engine's old way in for the mic, the radio and programs, writing those rings: the
`reference_mixers` fixture plugs it into Engine (and LegacyAux in place of AuxSource).
"""
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import numpy as np

from soundboard.audio import nativedsp
from soundboard.audio.dsp import hermite
from soundboard.audio.engineparts import (
    CH,
    MIC_RING_BIG_S,
    MIC_RING_S,
    SENT_RING_BIG_S,
    SENT_RING_S,
    SR,
    AuxSource,
    StreamResampler,
    finite,
    finite_peak,
    peak,
)

F32 = np.float32

LOUD = 0.1          # peak a howl reaches at least (-20 dBFS); talking at arm's length is below
PURE = 0.8          # share of the band's energy in the loudest note's 3 bins
LOW_HZ, HIGH_HZ = 250.0, 8000.0   # where a speaker-to-mic howl lands
HOLD_S = 0.7        # the same note this long: a howl
CLIP = 0.95         # peak that counts as pinned...
DENSE = 0.25        # ...with this RMS too (a loop fills every sample; shouting has gaps)
CLIP_S = 2.0        # pinned this long (with a few gaps): a saturated loop
CLIP_SHARE = 0.9    # share of the hops in CLIP_S that must be pinned


class Ring:
    """Low-latency ring buffer bridging two audio clocks (mic -> output)."""

    # Drift tracking (opt-in): when the writer's clock runs a little slower or faster
    # than the output device's, the ring slowly drains or fills and eventually glitches.
    # With track_drift, each read takes slightly fewer/more frames than asked and
    # stretches them to fit, steering the fill back to the prefill level. At most
    # ±DRIFT_MAX speed (about 1/3 of a semitone); real clock drift needs ~0.01–0.1%.
    DRIFT_MAX = 0.02
    # Running dry or skipping ahead is a jump in the waveform, heard as a crack. The
    # frames around it are faded over this long instead, so it's a soft dip.
    FADE_S = 0.004
    # auto_drift's early estimate: the writer's frames against the reader's, fitted
    # every EST_CHECK_S once there are EST_MIN_S of them. Tracking starts after two fits
    # in a row say the same side, by at least DRIFT_MIN and well beyond their own noise
    # (a ring that is on time never starts: no stretching, no pitch wobble).
    EST_CHECK_S, EST_MIN_S, EST_MAX_S = 1.0, 2.0, 30.0
    DRIFT_MIN = 0.00005
    MIC_KP, MIC_KI = 0.004, 0.000005   # the mic rings' drift controller (see _mic_err)

    def __init__(self, rate: int = SR, prefill_s: float = 0.015, max_s: float = 0.08,
                 track_drift: bool = False, grow_to_s: float = 0.0, auto_drift: bool = False):
        self.lock = threading.Lock()
        self.prefill_s, self.max_s = prefill_s, max_s
        self.track_drift = track_drift
        # auto_drift: start without drift tracking, and switch it on as soon as the
        # writer's clock is measured to be off (a wireless headset's mic or a USB
        # interface against the output clock), before the ring ever runs dry or
        # skips; failing that, once it has had to skip or refill twice
        self.auto_drift = auto_drift
        # grow_to_s: a writer that stalls now and then (the radio) gets a bigger
        # cushion each time the ring runs dry, up to this, so it stops skipping
        self.grow_to_s = grow_to_s
        self.underruns = 0   # ran dry while playing (a gap)
        self.overflows = 0   # skipped ahead to cut latency (a jump)
        self.est_scale = 1.0   # auto_drift's fits take this many times longer (set_block)
        self.configure(rate)

    def configure(self, rate: int):
        with self.lock:
            self.cap = max(rate // 2, int(rate * self.max_s * 2))
            self.buf = np.zeros((self.cap, CH), np.float32)
            self.prefill = int(rate * self.prefill_s)   # jitter cushion before (re)starting
            self.max_fill = int(rate * self.max_s)      # beyond this, skip ahead (latency)
            self.max_prefill = max(self.prefill, int(rate * self.grow_to_s))
            self.base_prefill = self.prefill
            self._calm = 0                 # frames read since it last ran dry
            self._calm_after = rate * 30   # ...before a grown cushion shrinks back a step
            self.fade = max(1, int(rate * self.FADE_S))
            self._stop_left = 0   # frames left of a fade_out()
            self._fade_in = True
            self.r = self.w = self.count = 0
            self.primed = False
            self.ratio = 1.0     # current read speed (drift tracking)
            self._acc = 0.0      # fractional frames carried between reads
            self._integ = 0.0    # learned clock offset
            self._last = np.zeros((1, CH), np.float32)   # the frame before the next read
            self.rate = rate
            self._est_reset()

    def _est_reset(self):
        """Start the clock estimate over (a gap, a skip, a restart: the old fit is moot)."""
        self._wrote = 0          # frames written since the estimate started
        self._ex = 0             # frames read since then (the reader's clock)
        self._sums = [0.0] * 6   # n, Σx, Σd, Σxx, Σxd, Σdd with d = written - read
        self._est_next = int(self.rate * self.EST_MIN_S * self.est_scale)
        self._est_side = 0       # the side the last fit came out on (+1 fast, -1 slow)
        self.drift_est = 1.0     # the last fit's writer/reader clock ratio

    def _mic_err(self, n: int) -> float:
        """The drift controller's error for a mic ring, aimed at the fill a read finds
        right after priming: the cushion plus the read (aimed at the bare cushion, it
        read the ring dry again and again: the mic's is only 1.5 blocks, 1.25 at lite
        mode's 20 ms blocks). The fill a
        read finds swings by a whole block as the two clocks' blocks slide past each
        other (every 20 s at 0.05% apart), so the mic's gains are gentler than the
        radio's: with those it wobbled by up to 1% (now 0.05%, 0.35% at worst). (Averaging
        the fill instead lags the loop, and it swings.) The integral is slow (MIC_KI):
        tracking often starts with the fill at the top of that swing, and a faster one
        took it for drift and wound up to 4x the real offset, reading the ring dry (a
        0.2% fast mic clicked ~10 s in, in half the runs). The seed and kp carry the
        start; the integral only trims what's left, over ~30 s."""
        aim = self.prefill + n
        return min(max((self.count - aim) / aim, -1.0), 1.0)   # (np.clip: ~5 us a number)

    def _estimate(self, n: int):
        """After a read of n frames: fit the writer's clock against the reader's and
        switch drift tracking on, seeded with the fit, once it's clearly off."""
        self._ex += n
        x, d = float(self._ex), float(self._wrote - self._ex)
        sm = self._sums
        sm[0] += 1
        sm[1] += x
        sm[2] += d
        sm[3] += x * x
        sm[4] += x * d
        sm[5] += d * d
        if self._ex < self._est_next:
            return
        self._est_next = self._ex + int(self.rate * self.EST_CHECK_S * self.est_scale)
        k, sx, sd, sxx, sxd, sdd = sm
        vxx, vxd, vdd = sxx - sx * sx / k, sxd - sx * sd / k, sdd - sd * sd / k
        if k < 8 or vxx <= 0:
            return
        slope = vxd / vxx                                 # writer/reader ratio - 1
        se = (max(vdd - slope * vxd, 0.0) / (k - 2) / vxx) ** 0.5
        self.drift_est = 1.0 + slope
        side = (slope > 0) - (slope < 0)
        if abs(slope) < max(self.DRIFT_MIN, 6 * se):
            side = 0
        if side and side == self._est_side:
            lim = self.DRIFT_MAX
            self._integ = min(max(slope, -lim), lim)   # read at the writer's pace
            self.track_drift = True
        self._est_side = side
        if self._ex >= self.rate * self.EST_MAX_S:   # on time so far: start a fresh fit
            self._est_reset()

    def _glitched(self):
        """Count toward switching drift tracking on (auto_drift)."""
        self._est_reset()
        if self.auto_drift and not self.track_drift and self.underruns + self.overflows >= 2:
            self.track_drift = True

    def clear(self):
        with self.lock:
            self._clear()

    def _clear(self):
        self.r = self.w = self.count = 0
        self.primed = False
        self._fade_in = True
        self._stop_left = 0
        self._est_reset()

    def keep(self, n: int):
        """Drop all but the newest n frames (before it starts playing)."""
        with self.lock:
            drop = max(0, self.count - n)
            self.r = (self.r + drop) % self.cap
            self.count -= drop

    def fade_out(self):
        """The source stopped: the next reads play what's queued for `fade` more
        frames, fading to silence, and drop the rest (no hard edge, no play-out)."""
        with self.lock:
            if self.count and self.primed:
                self._stop_left = self.fade
            else:
                self._clear()

    def write(self, x: np.ndarray):
        with self.lock:
            n = len(x)
            if n == 0:
                return
            if n >= self.cap:
                x, n = x[-self.cap:], self.cap
            end = self.w + n
            if end <= self.cap:
                self.buf[self.w:end] = x
            else:
                k = self.cap - self.w
                self.buf[self.w:] = x[:k]
                self.buf[: n - k] = x[k:]
            self.w = end % self.cap
            self.count = min(self.count + n, self.cap)
            if self.primed:
                self._wrote += n
            if self.count > self.max_fill:   # (always so once unread frames were overwritten)
                # keep the newest `prefill` frames: they end at w (r + count only
                # equals w if nothing unread was overwritten, so count back from w)
                self.r = (self.w - self.prefill) % self.cap
                self.count = self.prefill
                self.overflows += 1
                self._glitched()
                self._fade_in = True

    def read(self, n: int) -> np.ndarray | None:
        return self._take(n, make=True)

    def skip(self, n: int):
        """read(n) with the frames thrown away: the ring moves on (fill, drift
        tracking, priming) exactly as a read would, but no block is made, copied or
        stretched. For a ring kept drained while its frames aren't heard."""
        self._take(n, make=False)

    def _take(self, n: int, make: bool) -> np.ndarray | None:
        with self.lock:
            if self._stop_left:
                k = min(n, self.count, self._stop_left)
                out = None
                if make:
                    out = np.zeros((n, CH), np.float32)
                    g = (self._stop_left - np.arange(1, k + 1)) / np.float32(self.fade)
                    out[:k] = self._peek(k) * g.astype(np.float32)[:, None]
                self.r = (self.r + k) % self.cap
                self.count -= k
                self._stop_left -= k
                if k < n or not self._stop_left:
                    self._clear()
                return out
            if not self.primed:
                if self.count < self.prefill + n:
                    return None
                self.primed = True
                self._fade_in = True
                self._est_reset()
            m = n
            if self.track_drift:
                # PI control: the integral learns the steady clock offset, so the fill
                # settles back at the full prefill cushion instead of hovering near empty
                lim = self.DRIFT_MAX
                if self.auto_drift:
                    err, kp, ki = self._mic_err(n), self.MIC_KP, self.MIC_KI
                else:
                    err = min(max((self.count - self.prefill) / max(self.prefill, 1),
                                  -1.0), 1.0)
                    kp, ki = lim * 0.5, 0.0002
                self._integ = min(max(self._integ + err * ki, -lim), lim)
                want = 1.0 + min(max(err * kp + self._integ, -lim), lim)
                self.ratio += (want - self.ratio) * 0.05          # glide, no audible warble
                self._acc += n * self.ratio
                m = max(1, int(self._acc))
                self._acc -= m
            if self.count < m:
                # ran dry: play out what's left, fading to silence, then wait for
                # the cushion to refill (a bigger one next time if it can grow)
                self.primed = False
                self._acc = 0.0
                self._calm = 0
                self.underruns += 1
                self._glitched()
                self.prefill = min(self.max_prefill, int(self.prefill * 1.5))
                k = min(self.count, n)
                if not k:
                    return None
                out = None
                if make:
                    out = np.zeros((n, CH), np.float32)
                    out[:k] = self._peek(k) * np.linspace(1, 0, k, dtype=np.float32)[:, None]
                self.r = (self.r + k) % self.cap
                self.count -= k
                return out
            if not make:
                out = None
            elif m == n:
                out = self._peek(n)
            elif nativedsp.LIB is not None:   # the stretch below, read from the ring itself
                out = nativedsp.ring_cubic(self.buf, self.r, min(m + 2, self.count), self._last,
                                           m, n)
            else:  # stretch m frames to n (cubic, with a frame either side for the joints)
                src = self._peek(min(m + 2, self.count))
                while len(src) < m + 2:
                    src = np.concatenate([src, src[-1:]])
                src = np.concatenate([self._last, src])      # src[k + 1] is frame k
                pos = np.arange(n, dtype=np.float64) * (m / n)
                i = pos.astype(np.int64) + 1
                f = (pos - (i - 1)).astype(np.float32)[:, None]
                out = hermite(src[i - 1], src[i], src[i + 1], src[i + 2], f)
            self._last = self._peek_at(m - 1)
            self.r = (self.r + m) % self.cap
            self.count -= m
            if self._fade_in:   # (re)starting or after a skip: no hard edge
                self._fade_in = False
                if out is not None:
                    k = min(self.fade, n)
                    out[:k] *= np.linspace(0, 1, k, dtype=np.float32)[:, None]
            if self.auto_drift and not self.track_drift:
                self._estimate(n)
            self._calm_down(n)
            return out

    def _calm_down(self, n: int):
        """Thirty seconds without running dry: a quarter of the cushion grown since
        (prefill over base_prefill) goes back, so one bad moment doesn't cost latency
        for the rest of the session. Drift tracking drains the fill at its usual 2 %
        at most, so nothing is heard; without it the smaller cushion applies from the
        next priming."""
        self._calm += n
        if self.prefill > self.base_prefill and self._calm >= self._calm_after:
            self._calm = 0
            less = self.prefill - (self.prefill - self.base_prefill + 3) // 4
            self.prefill = max(less, self.base_prefill)

    def _peek_at(self, k: int) -> np.ndarray:
        """Frame k after the read position, as (1, CH)."""
        return self.buf[(self.r + k) % self.cap][None, :].copy()

    def _peek(self, n: int) -> np.ndarray:
        end = self.r + n
        if end <= self.cap:
            return self.buf[self.r:end].copy()
        k = self.cap - self.r
        return np.concatenate([self.buf[self.r:], self.buf[: n - k]])


class DirectFifo:
    """The clean mic on its way to what others hear, in "straight into my mic" mode.
    Writer and reader run on the same clock (the mic's) one right after the other, so
    unlike Ring there's no cushion: a read takes what's there. Short (a resampler's
    start-up delay), it's padded once with silence at the front; then every read finds
    what it needs.

    One write can be many reads long: when the board's thread wakes late it takes all
    the mic that came in meanwhile (40 ms, 100 ms...) and renders the same stretch in
    10 ms reads. That's all audio still to be sent, never a pile-up; dropping it there
    cut 20-40 ms holes out of the voice whenever the PC was busy. Only what's left over
    from earlier writes and never read (a stall) is stale: over MAX_S, it's dropped when
    the next write comes in."""

    MAX_S = 0.03

    def __init__(self, rate: int = SR):
        self.rate = rate
        self.parts: list[np.ndarray] = []
        self.count = 0

    def clear(self):
        self.parts, self.count = [], 0

    def write(self, x: np.ndarray):
        if not len(x):
            return
        if self.count > self.MAX_S * self.rate:   # a stall's leftovers: too late to send
            self.clear()
        self.parts.append(x)
        self.count += len(x)

    def read(self, n: int) -> np.ndarray | None:
        if not self.count:
            return None
        buf = self.parts[0] if len(self.parts) == 1 else np.concatenate(self.parts)
        if len(buf) >= n:
            out, rest = buf[:n], buf[n:]
        else:
            out = np.zeros((n, buf.shape[1]), np.float32)
            out[n - len(buf):] = buf
            rest = buf[:0]
        self.parts = [rest] if len(rest) else []
        self.count = len(rest)
        return out


class HowlGuard:
    """Feed it the mic (mono float32 at `rate`); `feed` returns True once it howls.
    `reset()` after acting on it, or when the playback stops."""

    def __init__(self, rate: int):
        self.rate = int(rate)
        self.n = 2048 if self.rate >= 32000 else 1024    # ~43 ms at 48 kHz, 23 Hz bins
        self.hop = self.n // 2
        self._buf = np.zeros(self.n, F32)
        self._fill = 0
        self._win = np.hanning(self.n).astype(F32)
        hz = self.rate / self.n
        self._lo = max(1, int(LOW_HZ / hz))
        self._hi = min(self.n // 2, int(HIGH_HZ / hz) + 1)
        hop_s = self.hop / self.rate
        self._need = max(2, int(round(HOLD_S / hop_s)))
        self._clip_hops = max(2, int(round(CLIP_S / hop_s)))
        self._clips = np.zeros(self._clip_hops, bool)
        self.reset()

    def reset(self):
        self._fill = 0
        self._bin = -1
        self._run = 0
        self._clips[:] = False
        self._clip_at = 0
        self._hops = 0

    def feed(self, x: np.ndarray) -> bool:
        """Add a block of mic samples; True when the last stretch was a howl."""
        x = np.asarray(x, F32).ravel()
        howl = False
        i = 0
        while i < len(x):
            take = min(len(x) - i, self.n - self._fill)
            self._buf[self._fill:self._fill + take] = x[i:i + take]
            self._fill += take
            i += take
            if self._fill == self.n:
                howl = self._hop() or howl
                self._buf[:self.hop] = self._buf[self.hop:]   # half overlap
                self._fill = self.hop
        return howl

    def _hop(self) -> bool:
        buf = self._buf
        top = float(np.max(np.abs(buf)))
        self._hops += 1
        self._clips[self._clip_at] = top >= CLIP and float(np.sqrt(np.mean(buf * buf))) >= DENSE
        self._clip_at = (self._clip_at + 1) % self._clip_hops
        if (self._hops >= self._clip_hops
                and np.count_nonzero(self._clips) >= CLIP_SHARE * self._clip_hops):
            return True
        if top < LOUD:
            self._run, self._bin = 0, -1
            return False
        p = np.abs(np.fft.rfft(buf * self._win)[self._lo:self._hi]) ** 2
        total = float(p.sum())
        k = int(np.argmax(p))
        note = float(p[max(0, k - 1):k + 2].sum())
        if total <= 0.0 or note < PURE * total:
            self._run, self._bin = 0, -1
            return False
        # a ringing note sits in one bin; at a bin's edge it may flip to the next one.
        # Measured from where the run started, so a slow slide (a whistle) can't creep
        if self._bin >= 0 and abs(k - self._bin) <= 1:
            self._run += 1
        else:
            self._run, self._bin = 1, k
        return self._run >= self._need



class LegacyAux(AuxSource):
    """A captured program as it was: its own rings the reference mixers read it from."""

    def __init__(self, key, rates: dict | None = None):
        self.ring_main = Ring(prefill_s=0.05, max_s=0.6, track_drift=True, grow_to_s=0.25)
        self.ring_mon = Ring(prefill_s=0.05, max_s=0.6, track_drift=True, grow_to_s=0.25)
        self.ring_obs = Ring(prefill_s=0.05, max_s=0.6, track_drift=True, grow_to_s=0.25)
        self._rs_main = StreamResampler(SR, SR)
        self._rs_mon = StreamResampler(SR, SR)
        self._rs_obs = StreamResampler(SR, SR)
        super().__init__(key, rates)
        if rates:
            self.configure(rates)

    def configure(self, rates: dict, outs=("main", "mon", "obs")):
        if "main" in outs:
            self._rs_main = StreamResampler(SR, rates["main"])
            self.ring_main.configure(rates["main"])
        if "mon" in outs:
            self._rs_mon = StreamResampler(SR, rates["mon"])
            self.ring_mon.configure(rates["mon"])
        if "obs" in outs and "obs" in rates:
            self._rs_obs = StreamResampler(SR, rates["obs"])
            self.ring_obs.configure(rates["obs"])

    def feed(self, x: np.ndarray, main: bool, mon: bool, obs: bool = False):
        lvl = peak(x)
        if not np.isfinite(lvl):
            x = finite(np.array(x, dtype=np.float32))
        x = super().feed(x, main, mon, obs)
        if main:
            self.ring_main.write(self._rs_main(x))
        if mon:
            self.ring_mon.write(self._rs_mon(x))
        if obs:
            self.ring_obs.write(self._rs_obs(x))
        return x


def legacy_fields(e):
    """The rings and resamplers the old way in fills, on a new Engine (the fixture)."""
    e.fifo_direct = DirectFifo()
    e.ring_main = Ring(auto_drift=True)
    e.ring_mon = Ring(auto_drift=True)
    e.ring_obs = Ring(auto_drift=True)
    e._rs_main = StreamResampler(SR, SR)
    e._rs_mon = StreamResampler(SR, SR)
    e._rs_obs = StreamResampler(SR, SR)
    e.ring_rmain = Ring(prefill_s=0.1, max_s=0.6, track_drift=True, grow_to_s=0.3)
    e.ring_rmon = Ring(prefill_s=0.1, max_s=0.6, track_drift=True, grow_to_s=0.3)
    e.ring_robs = Ring(prefill_s=0.1, max_s=0.6, track_drift=True, grow_to_s=0.3)
    e._rs_rmain = StreamResampler(SR, SR)
    e._rs_rmon = StreamResampler(SR, SR)
    e._rs_robs = StreamResampler(SR, SR)
    e.ring_sent = Ring(prefill_s=SENT_RING_S[0], max_s=SENT_RING_S[1],
                       grow_to_s=SENT_RING_S[2], auto_drift=True)
    e._rs_sent = StreamResampler(SR, SR)
    e._mic_pow = [0.0, 0.0]
    e._py_howl = None
    e._mon_fed = False
    e._obs_fed = False


class LegacyFeeds:
    """The engine's old way in (EngineBus._mic, Engine.feed_radio, _feed_sent), writing the
    rings above, and the old ring upkeep around the app's own (the fixture plugs these into
    Engine). Python's own mic fixes are here too, as the C++ is tested against them."""

    MIC_DEAD = 0.01
    MIC_ALIVE = 0.05

    if TYPE_CHECKING:   # everything else is the Engine's own (the fixture plugs these in)
        def __getattr__(self, name: str) -> Any: ...

    def _mic_channels(self, x: np.ndarray) -> np.ndarray:
        """A two-channel mic with one live input: the live channel copied over the dead
        one (ob_mic_in does this in the app)."""
        p = np.einsum("ij,ij->j", x, x)
        a = self._mic_pow
        a[0] += (float(p[0]) - a[0]) * 0.05
        a[1] += (float(p[1]) - a[1]) * 0.05
        if a[0] + a[1] > 1e-6 * len(x):
            d = self._mic_dead
            if d is not None and a[d] > a[1 - d] * self.MIC_ALIVE:
                d = None
            if d is None:
                d = 0 if a[0] < a[1] * self.MIC_DEAD else 1 if a[1] < a[0] * self.MIC_DEAD else None
            self._mic_dead = d
        d = self._mic_dead
        if d is not None:
            x[:, d] = x[:, 1 - d]
        return x

    def _howling(self, heard) -> bool:
        g = self._py_howl
        if g is None or g.rate != self.rates["mic"]:
            g = self._py_howl = HowlGuard(self.rates["mic"])
        if not g.feed(heard):
            return False
        g.reset()
        self.mic_check = self.voice_test = False
        self.howl_stopped = True
        return True

    def _mic(self, indata, direct: bool = False):
        from soundboard.audio.sendfx import VoiceLeveler
        if self._rs_main.src != self.rates["mic"]:   # (the mic's rate changed)
            self._reconfigure_mic_resamplers()
        rec = self._mic_rec
        want_rec = rec is not None and self._rec_buf is not None
        take = self._take
        listening = self.mic_check or self.voice_test
        send_main = self.main_stream is not None and (not self.main_direct or direct)
        send_obs = self.obs_voice and self.obs_stream is not None
        need_audio = want_rec or take is not None or listening or send_main or send_obs
        if not need_audio:
            raw_in = indata[:, :2] if indata.shape[1] >= 2 else indata
            if np.isfinite(raw_in).all():
                pk = peak(raw_in)
            else:
                pk = finite_peak(raw_in.astype(np.float32, copy=True))
            self.level_mic = max(pk, self.level_mic * 0.85)
            if self._mon_fed:
                self.ring_mon.clear()
                if self._py_howl is not None:
                    self._py_howl.reset()
                self._mon_fed = False
                self._native_mic(raw_in[:0], False, False)
            if self._obs_fed:
                self.ring_obs.clear()
                self._obs_fed = False
            return None
        frames = len(indata)
        buf = getattr(self, "_mic_buf", None)
        if buf is None or buf.shape != (frames, 2):
            buf = self._mic_buf = np.empty((frames, 2), dtype=np.float32)
        two = indata.shape[1] >= 2
        if two:
            np.copyto(buf, indata[:, :2], casting="unsafe")
        else:
            col = indata[:, 0]
            buf[:, 0] = col
            buf[:, 1] = col
        x = buf
        if two:
            x = self._mic_channels(finite(x))
            pk = peak(x)
        else:
            pk = finite_peak(x)
        self.level_mic = max(pk, self.level_mic * 0.85)
        raw = x[:, 0].copy() if want_rec else None
        if take is not None and not self._take_fx:
            take.append(x.copy())
        pump_hears = direct and getattr(self, "_nat_hear", False)
        heard = x[:, 0].copy() if listening and not pump_hears else None
        chain = self.voice_chain
        others = want_rec or take is not None or (listening and not pump_hears) or send_obs
        if (direct and getattr(self, "_nat_voice", False) and not others
                and chain is not None and chain.tap is None):
            x = np.zeros_like(x)
        elif chain is not None:
            x = chain.process(x, self.rates["mic"])
        if self.voice_level:
            lv = self._leveler
            if lv is None or lv.rate != self.rates["mic"]:
                lv = self._leveler = VoiceLeveler(self.rates["mic"])
            x = lv.process(x)
        if raw is not None and rec is not None:
            rec.append(np.stack([raw, x[:, 0]], 1))
        if take is not None and self._take_fx:
            take.append(x.copy())
        if send_main:
            if not self.main_direct:
                self.ring_main.write(self._rs_main(x))
            elif direct:
                self.fifo_direct.write(self._rs_main(x))
        fed = listening and self.mon_stream is not None and not pump_hears
        if fed and heard is not None and self._howling(heard):
            fed = False
        self._native_mic(x, send_main and not self.main_direct, send_obs, fed)
        if fed:
            self.ring_mon.write(self._rs_mon(x))
        elif self._mon_fed:
            self.ring_mon.clear()
            if self._py_howl is not None:
                self._py_howl.reset()
        self._mon_fed = fed
        if send_obs:
            self.ring_obs.write(self._rs_obs(x))
        elif self._obs_fed:
            self.ring_obs.clear()
        self._obs_fed = send_obs
        return x if direct else None

    def feed_radio(self, x: np.ndarray):
        lvl = peak(x)
        self.level_radio = max(lvl * self.radio_vol, self.level_radio)
        sv = self.radio_voice
        if sv is not None:
            x = sv.process(x, SR)
        tap = self.radio_tap
        if tap is not None:
            tap.append(np.array(x, np.float32))
        if lvl > 0.003:
            self._radio_heard = time.monotonic()
        self._native_radio(x, (self.main_stream is not None, self.mon_stream is not None,
                               self.obs_stream is not None))
        if self.main_stream is not None:
            self.ring_rmain.write(self._rs_rmain(x))
        if self.mon_stream is not None:
            self.ring_rmon.write(self._rs_rmon(x))
        if self.obs_stream is not None:
            self.ring_robs.write(self._rs_robs(x))

    def _feed_sent(self, mix, frames: int):
        r = self.rates
        rs = self._rs_sent
        if rs.src != r["main"] or rs.dst != r["mon"]:
            rs = self._rs_sent = StreamResampler(r["main"], r["mon"])
            self.ring_sent.configure(r["mon"])
        self.ring_sent.write(rs(np.zeros((frames, CH), np.float32) if mix is None else mix))
        self._native_sent(mix, frames)

    def _reconfigure_mic_resamplers(self):
        r = self.rates
        self._rs_main = StreamResampler(r["mic"], r["main"])
        self._rs_mon = StreamResampler(r["mic"], r["mon"])
        self._rs_obs = StreamResampler(r["mic"], r["obs"])

    def _out_opened(self, key: str, rate: int):
        from soundboard.audio.enginedevices import EngineDevices
        old = self.rates[key]
        EngineDevices._out_opened(_any(self), key, rate)
        r = self.rates
        if rate != old:   # rebuilt for the new rate
            setattr(self, f"_rs_{key}", StreamResampler(r["mic"], r[key]))
            setattr(self, f"_rs_r{key}", StreamResampler(SR, r[key]))
            for ring in (getattr(self, f"ring_{key}"), getattr(self, f"ring_r{key}")):
                ring.configure(r[key])
            for a in self.aux:
                if isinstance(a, LegacyAux):
                    a.configure(r, (key,))
            return
        # same rate: only drop what was queued for the old stream
        rings = [getattr(self, f"ring_{key}"), getattr(self, f"ring_r{key}")]
        rings += [getattr(a, f"ring_{key}") for a in self.aux if isinstance(a, LegacyAux)]
        if key in ("main", "mon"):
            rings.append(self.ring_sent)
        for ring in rings:
            ring.clear()

    def stop_radio(self):
        for ring in (self.ring_rmain, self.ring_rmon, self.ring_robs):
            ring.fade_out()
        e = _any(self)   # (Engine.stop_radio, which this one replaces in the fixture)
        e._native_radio_end()
        e._flush_fx("radio")

    def _open_direct(self, callback):
        from soundboard.audio.enginedevices import EngineDevices
        self.fifo_direct.clear()
        return EngineDevices._open_direct(_any(self), callback)

    def set_block(self, seconds: float):
        from soundboard.audio.enginedevices import EngineDevices
        EngineDevices.set_block(_any(self), seconds)
        big = seconds > 0.01
        for r in (self.ring_main, self.ring_mon, self.ring_obs):
            r.prefill_s, r.max_s = MIC_RING_BIG_S if big else MIC_RING_S
            r.est_scale = seconds / 0.01 if big else 1.0
            r.configure(r.rate)
        s = SENT_RING_BIG_S if big else SENT_RING_S
        self.ring_sent.prefill_s, self.ring_sent.max_s, self.ring_sent.grow_to_s = s
        self.ring_sent.est_scale = seconds / 0.01 if big else 1.0
        self.ring_sent.configure(self.ring_sent.rate)

    def device_delay(self) -> float | None:
        try:
            mic, out = self.mic_stream, self.main_stream
            if mic is None or out is None:
                return None
            return float(mic.latency) + float(out.latency) + self.ring_main.prefill_s
        except Exception:  # noqa: BLE001
            return None

    def _native_track(self, out: str, frames: int):
        from soundboard.audio.enginenative import EngineNative
        EngineNative._native_track(_any(self), out, frames)
        if out == "main":
            if self.main_direct:
                self.fifo_direct.read(frames)
            else:
                self.ring_main.skip(frames)
            self.ring_rmain.skip(frames)
        elif out == "mon":
            self.ring_mon.skip(frames)
            self.ring_rmon.skip(frames)
            if self._sent_want:
                self.ring_sent.skip(frames)
        else:
            self.ring_obs.skip(frames)
            self.ring_robs.skip(frames)
        for a in self.aux:
            if isinstance(a, LegacyAux):
                (a.ring_main if out == "main" else a.ring_mon if out == "mon"
                 else a.ring_obs).skip(frames)


def _any(e) -> Any:
    """`e` (an Engine with these plugged in) as the app's classes' own self."""
    return e
