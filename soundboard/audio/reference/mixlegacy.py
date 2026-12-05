"""The Python versions of the mixers and send stages the app now runs in C++: the tests'
reference for them (tests compare the C++ block for block against these).

  LiveFx, SoundStage   livefx's live effects and a sound's own live stage (C++: obengine.cpp
                       LiveFx / Staged; nativefx.LiveFx on Python's thread)
  EQ                   the 7-band EQ's filter (C++: obengine.cpp Eq)
  Processor            a destination mode on the sounds bus (C++: obengine.cpp Dest)
  Limiter, SmartMono,  sendfx's send stages (C++: obdsp.cpp ob_send_limiter, ob_smartmono,
  VoiceLeveler, Ducker   ob_leveler; obengine.cpp ob_duck)

Never imported by the app."""
from __future__ import annotations

import math

import numpy as np

from soundboard.audio import livefx
from soundboard.audio.dsp import SmoothSos, butter, lfilter, running_min, sosfilt, sosfilt_bank
from soundboard.audio.eq import design
from soundboard.audio.engineparts import LivePitch, soft_limit
from soundboard.audio.livefx import FADE, PARAMS, REST_CHECK, REST_FLOOR, VOLUME, Stage
from soundboard.audio.sendfx import CEILING_DB, HOLD_S, LOOKAHEAD_S, RELEASE_DB_S, SAFETY_DB
from soundboard.mic.destination import BASS_BAND, BASS_SPLIT, Dest, _designs
from soundboard.audio.reference.voicelegacy import Distortion, Echo, Reverb

F32 = np.float32


# ---------------------------------------------------------------- livefx

class _Shelf(livefx._Shelf):
    """Bass / treble / muffle as one filter on both channels; a new design
    crossfades in (dsp.SmoothSos), so dragging a knob doesn't click."""

    def __init__(self, rate: int):
        super().__init__(rate)
        self.key = None
        self.sos = None
        self.f = SmoothSos()
        self.f.fresh = False       # made mid-stream: fade in from the dry sound

    @property
    def idle(self) -> bool:
        return self.sos is None and not self.f.fading

    def rung_out(self) -> bool:
        return self.f.rung_out(REST_FLOOR)

    def process(self, x: np.ndarray, key) -> np.ndarray:
        if key != self.key:
            self.key, self.sos = key, self.design(*key)
        if self.idle and self.f.sos is None:
            return x
        return self.f.run(x, self.sos).astype(F32, copy=False)


class LiveFx:
    """The live effects for one output (stereo blocks at its rate)."""

    REST = True    # may rest on silence (False: every block runs, to compare against)

    def __init__(self, rate: int, fx: dict | None = None):
        """`fx`: a sound's own knobs it starts with (a sound starting, not a knob
        moved mid-stream): its volume is there from the first sample, not glided to."""
        self.rate = rate
        self.shelf = _Shelf(rate)
        self._fx: dict[str, tuple] = {}      # key -> one effect per channel
        self._last: dict[str, float] = {}    # key -> its last amount (for the fade-out)
        self._gone: dict[str, int] = {}      # key -> samples into its fade-out
        self._flush: int | None = None       # samples into a flush() fade, or None
        self.gen = 0                         # the engine's flush count it last saw
        self._rest: dict | None = None       # the knobs it's resting at, None: awake
        self._still = 0                      # silent samples since it last looked
        # the volume the last block ended at
        self._gain = float((fx or {}).get(VOLUME.key, VOLUME.default)) / 100.0

    @property
    def idle(self) -> bool:
        return not self._fx and self.shelf.idle and self._gain == 1.0

    def resting(self, fx: dict) -> bool:
        """Zeros in would give zeros out and change nothing, with these knobs."""
        return self._rest is not None and fx == self._rest

    def _look(self, n: int, fx: dict):
        """After a silent block: rest if every tail and fade has run its course."""
        self._still += n
        if self._still < REST_CHECK:
            return
        self._still = 0
        if self._flush is None and not self._gone and self.shelf.rung_out() and all(
                e.rung_out(REST_FLOOR) for pair in self._fx.values() for e in pair):
            self._rest = fx

    def _pair(self, key: str, cls, values: dict):
        pair = self._fx.get(key)
        if pair is None:
            pair = self._fx[key] = (cls(self.rate, values), cls(self.rate, values))
        for e in pair:
            e.p = e._values(values)        # set directly: one dict swap
        return pair

    def _run(self, pair, x: np.ndarray) -> np.ndarray:
        out = np.empty_like(x)
        for c, e in enumerate(pair):
            out[:, c] = e.run(np.ascontiguousarray(x[:, c]), self.rate)
        return out

    def _knob(self, key: str, a: float, y: np.ndarray, run) -> np.ndarray:
        """One effect knob: `run(a, y)` is its output at amount `a`. Once the knob
        hits 0 it keeps running at its last amount while the output crossfades back
        to the dry `y` (dropping it at once clicked and cut the echo's tail off).
        Raised again mid fade-out, it backs up the same ramp from where it had got
        to, rather than jumping straight to the full wet sound (a click)."""
        if a:
            pos = self._gone.pop(key, 0)
            self._last[key] = a
            if pos <= 0:
                return run(a, y)
            n = len(y)
            wet = run(a, y)
            ramp = np.clip(1 - (pos - np.arange(1, n + 1, dtype=F32)) / F32(FADE), 0, 1)
            if pos - n > 0:
                self._gone[key] = pos - n
            return (y + (wet - y) * ramp[:, None]).astype(F32, copy=False)
        if key not in self._fx:
            return y
        pos = self._gone.get(key, 0)
        n = len(y)
        wet = run(self._last[key], y)
        ramp = np.clip(1 - (pos + np.arange(1, n + 1, dtype=F32)) / F32(FADE), 0, 1)
        out = (y + (wet - y) * ramp[:, None]).astype(F32, copy=False)
        if pos + n >= FADE:
            self._fx.pop(key, None)
            self._last.pop(key, None)
            self._gone.pop(key, None)
        else:
            self._gone[key] = pos + n
        return out

    def _crunch(self, a: float, y: np.ndarray) -> np.ndarray:
        d = self._run(self._pair("crunch", Distortion, {
            "drive": 6 + 24 * a, "tone": 9000 - 3000 * a, "level": 0.5}), y)
        return y * F32(1 - a) + d * F32(a)

    def _echo(self, a: float, y: np.ndarray) -> np.ndarray:
        return self._run(self._pair("echo", Echo, {
            "delay": 300, "feedback": 0.25 + 0.4 * a, "mix": 0.75 * a,
            "tone": 7000}), y)

    def _reverb(self, a: float, y: np.ndarray) -> np.ndarray:
        return self._run(self._pair("reverb", Reverb, {
            "size": 0.5 + 0.35 * a, "tone": 6000, "mix": a}), y)

    def flush(self):
        """Stop all: the echo and reverb tails fade out over FADE samples, then every
        effect starts again from silence. Knobs stay where they are. Audio thread."""
        if self._fx:
            self._flush = 0
            self._rest = None

    def _volume(self, y: np.ndarray, to: float) -> np.ndarray:
        """`y` at the volume (1 = 100 %), glided from the last block's over this one
        so a drag doesn't click; over 100 % its peaks are rounded off."""
        was, self._gain = self._gain, to
        if was == to == 1.0 or not len(y):
            return y
        if was == to:
            y = y * F32(to)
        else:
            ramp = np.linspace(was, to, len(y) + 1, dtype=F32)[1:]
            y = y * ramp[:, None]
        if max(was, to) > 1.0:
            soft_limit(y)
        return y.astype(F32, copy=False)

    def process(self, x: np.ndarray, fx: dict) -> np.ndarray:
        silent = self.REST and not x.any()
        if silent and self.resting(fx):
            return x
        self._rest = None
        y = self._process(x, fx)
        if silent:
            self._look(len(x), fx)
        else:
            self._still = 0
        return y

    def _process(self, x: np.ndarray, fx: dict) -> np.ndarray:
        g = {q.key: float(fx.get(q.key, 0.0)) for q in PARAMS}
        dry = self.shelf.process(x, (g["bass"], g["treble"], g["muffle"]))
        y = self._knob("crunch", g["crunch"], dry, self._crunch)
        y = self._knob("echo", g["echo"], y, self._echo)
        y = self._knob("reverb", g["reverb"], y, self._reverb)
        y = self._wet(dry, y)
        return self._volume(y, float(fx.get(VOLUME.key, VOLUME.default)) / 100.0)

    def _wet(self, dry: np.ndarray, y: np.ndarray) -> np.ndarray:
        """The effects' output, or during a flush() its fade back to `dry`."""
        if self._flush is None:
            return y
        pos, n = self._flush, len(y)
        ramp = np.clip(1 - (pos + np.arange(1, n + 1, dtype=F32)) / F32(FADE), 0, 1)
        y = (dry + (y - dry) * ramp[:, None]).astype(F32, copy=False)
        if pos + n >= FADE:
            self._fx.clear()
            self._last.clear()
            self._gone.clear()
            self._flush = None
        else:
            self._flush = pos + n
        return y


class SoundStage:
    """A playing sound's live stage on one output: its pitch shift (Live controls'
    shifter), each Live controls stage (a LiveFx, as the bake runs them), then the
    boost and the clip to [-1, 1] the bake ends with. A stage taken off fades out (its
    knobs to 0) before it's dropped. The shifter is there from the start, as on the
    sounds bus: at 0 st it only keeps its history, so turning it on crossfades."""

    def __init__(self, rate: int, fresh: bool = False):
        """`fresh`: the sound is starting with it (else it came on mid-way): its
        volume and boost are there from the first sample, not glided to."""
        self.rate = rate
        self._pitch = LivePitch(rate)
        self._fx: list[LiveFx] = []
        self._gain = 1.0
        self._fresh = fresh

    def process(self, x: np.ndarray, stage: Stage) -> np.ndarray:
        _speed, st, stages, gain = stage
        fresh, self._fresh = self._fresh, False
        if fresh:
            self._gain = gain
        x = self._pitch.process(x, float(st))
        while len(self._fx) < len(stages):
            self._fx.append(LiveFx(self.rate, stages[len(self._fx)] if fresh else None))
        for i, f in enumerate(self._fx):
            x = f.process(x, stages[i] if i < len(stages) else {})
        while len(self._fx) > len(stages) and self._fx[-1].idle:
            self._fx.pop()
        was, self._gain = self._gain, gain
        if was != gain and len(x):   # glided over the block, like the volume
            x = x * np.linspace(was, gain, len(x) + 1, dtype=F32)[1:, None]
        elif gain != 1.0:
            x = x * F32(gain)
        return np.clip(x, -1.0, 1.0).astype(F32, copy=False)


# ---------------------------------------------------------------- eq

class EQ:
    """Stateful stereo EQ for one audio path at one sample rate."""

    def __init__(self, rate: int, fade_in: bool = False):
        """`fade_in`: switched on mid-stream, so the first block fades in from the dry
        signal instead of jumping to the EQ'd one."""
        self.rate = rate
        self._filter = SmoothSos()
        self._filter.fresh = not fade_in
        self._sos = None
        self._gains = None

    @property
    def idle(self) -> bool:
        """Off (or flat) and done fading: passing audio through untouched."""
        return self._filter.idle

    def process(self, x: np.ndarray, gains: list[float] | None) -> np.ndarray:
        """`gains` None: off. The EQ'd sound fades back to the dry one (a switch
        straight to it clicked), then the audio passes through untouched (idle)."""
        if gains is None:
            self._sos = self._gains = None
            if self._filter.idle:
                return x
            if x.dtype != np.float32:
                x = x.astype(np.float32)
            return self._filter.run(x, None, axis=0)
        if gains != self._gains:
            self._gains = list(gains)
            self._sos = design(self._gains, self.rate)
        if self._sos is None and self._filter.idle:
            return self._filter.run(x, None)       # flat: straight through
        if x.dtype != np.float32:
            x = x.astype(np.float32)
        # float32 in, float32 sos and state -> float32 out, no conversion
        return self._filter.run(x, self._sos, axis=0)


# ---------------------------------------------------------------- sendfx

class Limiter:
    """Lookahead peak limiter: never lets a sample past `ceiling`. Adds LOOKAHEAD_S
    of delay. Gain = sliding minimum of what each sample needs (over the lookahead)
    smoothed by a box filter as long as the lookahead, which provably reaches a peak's
    gain by the time the peak leaves the delay line; then a linear-in-dB release,
    done with a running minimum instead of a sample loop."""

    def __init__(self, rate: int, ceiling_db: float = CEILING_DB):
        self.rate = int(rate)
        self.ceiling = F32(10 ** (ceiling_db / 20))
        self.la = max(1, int(LOOKAHEAD_S * rate))
        self.delay = np.zeros((self.la, 2), F32)       # audio waiting to go out
        self.need = np.ones(2 * self.la, F32)          # recent per-sample needed gains
        self.box = np.ones(self.la, F32)               # the box filter's history
        self.env_db = 0.0                              # released gain at the last sample
        self.hold = max(1, int(HOLD_S * rate))
        self.fhist = np.ones(self.hold - 1, F32)        # the box filter's last outputs
        self.rel = RELEASE_DB_S / rate                 # dB per sample
        self.reduction_db = 0.0                        # deepest gain cut in the last block
        self._ones = np.ones(2 * self.la, F32)         # `need` at rest (never written to)
        self._ones.flags.writeable = False
        self._open = True   # gain 1 and every history above all 1s: nothing to check
        self._resting = 0   # zeros fed through the gain-1 fast path since anything else
        self._fast = False  # the last block took that path
        self._ceiling = float(self.ceiling)

    def silence(self, n: int) -> np.ndarray | None:
        """process() of n silent frames, or None when that is n zeros with nothing
        changed: the gain is at rest and the delay line holds only silence. With
        nothing playing that's every block, and costs nothing."""
        if self._resting >= self.la:
            return None
        was = self._resting
        out = self.process(np.zeros((n, 2), F32))
        if self._fast:   # gain 1 throughout: the delay line now ends in `was + n` zeros
            self._resting = was + n
        return out

    def process(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        self._resting = 0
        self._fast = False
        if n == 0:
            return x
        la = self.la
        at_rest = self._open or (self.env_db == 0.0 and float(self.need.min()) == 1.0
                                 and float(self.box.min()) == 1.0
                                 and float(self.fhist.min(initial=1.0)) == 1.0)
        if at_rest and float(np.abs(x).max()) <= self.ceiling:
            # Nothing near the ceiling now or in the lookahead (the delay line's
            # samples are covered by `need`): the gain is exactly 1, so the block
            # only goes through the delay. Most of the time, e.g. just the mic.
            buf = np.concatenate([self.delay, x.astype(F32, copy=False)])
            self.delay = buf[n:]
            self.need = self._ones
            self.reduction_db = 0.0
            self._fast = self._open = True   # (box and fhist were all 1s and still are)
            return buf[:n]
        self._open = False
        pk = np.max(np.abs(x), axis=1)
        need = np.minimum(F32(1), self.ceiling / np.maximum(pk, F32(1e-9))).astype(F32)
        # all needed gains so far: [older history | this block]
        hist = np.concatenate([self.need, need])
        self.need = hist[-2 * la:]
        # hold: each sample takes the smallest gain needed over the next `la` samples
        held = _forward_min(hist, la)
        # the samples whose gains are final now: the block, delayed by `la`
        held = held[len(hist) - n - la: len(hist) - la]
        # box filter of length `la` (continuous across blocks)
        seq = np.concatenate([self.box, held])
        c = np.concatenate([[0.0], np.cumsum(seq, dtype=np.float64)])
        fast = ((c[la:] - c[:-la]) / la)[1:].astype(F32)   # n values
        self.box = seq[-la:]
        # hold: the smallest gain of the last `hold` samples, before any release
        if self.hold > 1:
            seq = np.concatenate([self.fhist, fast])
            self.fhist = seq[len(seq) - (self.hold - 1):]
            fast = running_min(seq, self.hold)
        # release: env_db[i] = min(fast_db[i], env_db[i-1] + rel)
        fast_db = 20 * np.log10(np.maximum(fast, F32(1e-6)))
        idx = np.arange(1, n + 1, dtype=np.float64)
        start = self.env_db
        cand = np.minimum.accumulate(np.concatenate([[start], fast_db - self.rel * idx]))
        env_db = np.minimum(cand[1:] + self.rel * idx, 0.0)
        self.env_db = float(env_db[-1])
        self.reduction_db = float(env_db.min())
        g = (10 ** (env_db / 20)).astype(F32)
        # delay the audio by `la` so the gain lands on the samples it was computed for
        buf = np.concatenate([self.delay, x.astype(F32, copy=False)])
        out = buf[:n] * g[:, None]
        self.delay = buf[n:]
        return np.minimum(np.maximum(out, -self.ceiling), self.ceiling)


def _mean_square(x: np.ndarray) -> float:
    """float(np.mean(np.square(x, dtype=np.float64))), the same sum and division
    without np.mean's wrapper (this runs on the audio thread every block)."""
    sq = np.square(x, dtype=np.float64)
    return float(np.add.reduce(sq, axis=None)) / sq.size


def _forward_min(x: np.ndarray, la: int) -> np.ndarray:
    """out[i] = min(x[i : i + la + 1]) (the window runs past the end as 1s)."""
    return running_min(np.concatenate([x, np.ones(la, x.dtype)]), la + 1)


class _Band:
    """One band of SmartMono: smoothed channel powers and cross power, the polarity
    it sums with, and its make-up gain."""

    def __init__(self):
        self.ll = self.rr = self.lr = 0.0
        self.sign = 1.0
        self.gain = 1.0


class SmartMono:
    """Phase-aware mono downmix (see the module docstring). Crossovers at 200 Hz and
    2 kHz (4th-order Linkwitz-Riley: the bands sum back flat)."""

    SPLITS = (200.0, 2000.0)
    TAU_S = 1.0            # how fast the per-band statistics follow the music (slow:
                           # stereo width changes slowly, and a moving make-up gain
                           # would be heard as pumping)
    FLIP_BELOW = -0.35     # correlation under which a band is summed with R flipped
    UNFLIP_ABOVE = -0.10   # ...and back above this (hysteresis: no flapping)
    MAX_GAIN = 1.4125      # +3 dB at most for power lost to decorrelation

    def __init__(self, rate: int):
        self.rate = int(rate)
        nyq = rate / 2
        lo = butter(2, self.SPLITS[0] / nyq, "low")
        hi = butter(2, self.SPLITS[0] / nyq, "high")
        lo2 = butter(2, self.SPLITS[1] / nyq, "low")
        hi2 = butter(2, self.SPLITS[1] / nyq, "high")
        # LR4 = the Butterworth pair run twice; the low band also runs through the
        # upper split's all-pass (its LP + HP) so all three bands stay in phase.
        # Four cascades of four sections, run side by side in one call (five
        # separate filter calls cost four times as much on the audio thread):
        # low = [0] + [1] (its LP and HP halves of that all-pass), mid, high.
        self._bank = np.stack([
            np.vstack([lo, lo, lo2, lo2]),
            np.vstack([lo, lo, hi2, hi2]),
            np.vstack([hi, hi, lo2, lo2]),
            np.vstack([hi, hi, hi2, hi2]),
        ])
        self._state = None
        self._ramp = None   # 0..1 over a block, cached per block size
        self.bands = {k: _Band() for k in ("low", "mid", "high")}

    def _split(self, x: np.ndarray) -> np.ndarray:
        """The three bands of x ((n, 2) float64) as (3, 2, n): low, mid, high."""
        y, self._state = sosfilt_bank(self._bank, x.T, self._state)   # (4, 2, n)
        bands = np.empty((3,) + y.shape[1:])
        np.add(y[0], y[1], out=bands[0])
        bands[1:] = y[2:]
        return bands

    def process(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        k = 1.0 - math.exp(-n / (self.rate * self.TAU_S))
        x64 = np.asarray(x, np.float64)
        bands = self._split(x64)
        left, right = bands[:, 0], bands[:, 1]          # (3, n) each
        # the bands' statistics in three calls (one per product) rather than nine, and
        # the per-band decisions in plain Python floats: this runs on the audio thread
        ll = np.einsum("bn,bn->b", left, left) / n
        rr = np.einsum("bn,bn->b", right, right) / n
        lr = np.einsum("bn,bn->b", left, right) / n
        s0, s1, g0, g1 = [], [], [], []
        for i, b_ in enumerate(self.bands.values()):
            b_.ll += (float(ll[i]) - b_.ll) * k
            b_.rr += (float(rr[i]) - b_.rr) * k
            b_.lr += (float(lr[i]) - b_.lr) * k
            tot = b_.ll + b_.rr
            corr = b_.lr / math.sqrt(b_.ll * b_.rr) if b_.ll * b_.rr > 1e-18 else 1.0
            sign = b_.sign
            if sign > 0 and corr < self.FLIP_BELOW:
                sign = -1.0
            elif sign < 0 and corr > self.UNFLIP_ABOVE:
                sign = 1.0
            # power of the mono sum vs the channels' average power
            m_pow = (tot + 2 * sign * b_.lr) / 4
            want = math.sqrt((tot / 2) / m_pow) if m_pow > 1e-18 and tot > 1e-18 else 1.0
            gain = min(max(want, 1.0), self.MAX_GAIN)
            s0.append(b_.sign)
            s1.append(sign - b_.sign)
            g0.append(b_.gain)
            g1.append(gain - b_.gain)
            b_.sign, b_.gain = sign, gain
        if any(s1) or any(g1):
            # crossfade a polarity change (and the make-up gain) over the block, per band
            ramp = self._ramp
            if ramp is None or len(ramp) != n:
                ramp = self._ramp = np.linspace(0.0, 1.0, n, endpoint=False) + 1.0 / n
            sg = np.array(s0)[:, None] + np.array(s1)[:, None] * ramp
            gg = np.array(g0)[:, None] + np.array(g1)[:, None] * ramp
        else:   # settled (nearly always): one polarity and gain per band
            sg = np.array(s0)[:, None]
            gg = np.array(g0)[:, None]
        mono = ((left + right * sg) * (0.5 * gg)).sum(axis=0)
        out = np.empty((n, 2), F32)
        out[:, 0] = mono
        out[:, 1] = mono
        return out


class Ducker:
    """Lowers the sounds while the mic hears you talk. Speech is detected against a
    noise floor it tracks itself (fans, hiss), so it works with any mic without a
    threshold to set. Gain moves per block: down fast, up slowly after a hold.
    The floor starts at the first mic block's level: from a fixed -60 dB it took ~10 s
    to creep up to a room's steady hiss, and the sounds were lowered all that time."""

    ATTACK_S, RELEASE_S, HOLD_S = 0.03, 0.4, 0.35
    ABOVE_FLOOR_DB = 12.0     # this much over the noise floor counts as talking
    MIN_TALK_DB = -50.0       # and never quieter than this

    def __init__(self, rate: int):
        self.rate = int(rate)
        self.floor_db = -60.0
        self.gain_db = 0.0
        self.held = 0.0          # seconds of hold left
        self.talking = False
        self.heard = False       # a mic block came: the floor starts from it

    def process(self, mic: np.ndarray | None, n: int, depth_db: float,
                ramp: bool = True) -> np.ndarray | float:
        """The gain for the sounds bus this block: a float 1.0 when there's nothing to
        do, else an (n, 1) ramp, or (1, 1) when the gain holds still. `mic` is this
        block of the mic as sent, or None. Not `ramp`: the gain isn't wanted this block
        (the bus is silence), only kept moving: 1.0."""
        dt = n / self.rate
        if mic is not None and len(mic):
            lvl = 10 * np.log10(_mean_square(mic) + 1e-12)
            if not self.heard:
                self.heard = True
                self.floor_db = lvl
            # the floor follows quiet stretches down fast and creeps up slowly
            if lvl < self.floor_db:
                self.floor_db += (lvl - self.floor_db) * min(1.0, dt / 0.2)
            else:
                self.floor_db += min(lvl - self.floor_db, 3.0 * dt)   # 3 dB/s
            self.talking = lvl > max(self.floor_db + self.ABOVE_FLOOR_DB, self.MIN_TALK_DB)
        else:
            self.talking = False
        if self.talking:
            self.held = self.HOLD_S
        else:
            self.held = max(0.0, self.held - dt)
        target = depth_db if (depth_db < 0 and self.held > 0) else 0.0
        g0 = self.gain_db
        if target == g0 == 0.0:
            return 1.0
        tau = self.ATTACK_S if target < g0 else self.RELEASE_S
        g1 = target + (g0 - target) * float(np.exp(-dt / tau))
        if abs(g1 - target) < 0.05:
            g1 = target
        self.gain_db = g1
        if not ramp:
            return 1.0
        if g1 == g0:   # (held down while you talk: the same gain all block)
            return (10 ** (np.full((1, 1), g1) / 20)).astype(F32)
        steps = np.linspace(g0, g1, n + 1, dtype=np.float64)[1:]
        return (10 ** (steps / 20)).astype(F32)[:, None]


class _Slot:
    """An attribute kept in its object's `_st` array, at index i."""

    def __init__(self, i: int):
        self.i = i

    def __get__(self, obj, owner=None) -> float:
        return float(obj._st[self.i])

    def __set__(self, obj, v: float):
        obj._st[self.i] = v


class VoiceLeveler:
    """Keeps your voice at one volume, so nobody in the call has to keep turning you
    up and down. Voice chats do this themselves (Discord's automatic gain control),
    but that's one of the clean-ups that wipes out or pumps the sounds, so it's best
    off there: this one runs on the voice alone, before the sounds are added.

    How: the level while you talk (block RMS against a noise floor it tracks, as
    Ducker) is averaged over about half a second, and the gain eases toward what
    brings that to TARGET_DB: up slowly, down faster, never past MAX_UP_DB / MAX_DOWN_DB.
    Between words the gain holds, so the room's hiss isn't pulled up in the pauses
    (what makes an AGC "breathe"). A sudden shout is caught at once: the block's
    peak is kept under PEAK_DB. Gain moves as a ramp over each block (no clicks)."""

    TARGET_DB = -20.0         # speech level sent (RMS), where voice chats aim
    MAX_UP_DB = 15.0          # most it lifts a quiet mic (more lifts the room too)
    MAX_DOWN_DB = -12.0       # most it takes off a loud one
    UP_DB_S = 3.0             # how fast it turns you up, dB per second
    DOWN_DB_S = 10.0          # ...and down
    AVG_S = 0.5               # the talking level's averaging time
    PEAK_DB = -3.0            # a block's peak is never sent louder than this
    ABOVE_FLOOR_DB = 12.0
    MIN_TALK_DB = -55.0

    # the state, in one array the C++ version updates in place: floor_db, gain_db,
    # level_db (NaN until heard), _pow, talking
    floor_db = _Slot(0)
    gain_db = _Slot(1)
    _pow = _Slot(3)

    def __init__(self, rate: int):
        self.rate = int(rate)
        self._st = np.array([-60.0, 0.0, math.nan, 0.0, 0.0])
        self._tune = np.array([self.TARGET_DB, self.MAX_UP_DB, self.MAX_DOWN_DB, self.UP_DB_S,
                               self.DOWN_DB_S, self.AVG_S, self.PEAK_DB, self.ABOVE_FLOOR_DB,
                               self.MIN_TALK_DB])

    @property
    def level_db(self) -> float | None:
        """Your talking level (before the gain), once heard."""
        v = float(self._st[2])
        return None if math.isnan(v) else v

    @level_db.setter
    def level_db(self, v: float | None):
        self._st[2] = math.nan if v is None else v

    @property
    def talking(self) -> bool:
        return bool(self._st[4])

    @talking.setter
    def talking(self, v: bool):
        self._st[4] = 1.0 if v else 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        """x (n, channels) float32, the mic after the voice changer; returns it levelled."""
        n = len(x)
        if not n:
            return x
        dt = n / self.rate
        p = _mean_square(x)
        lvl = 10 * math.log10(p + 1e-12)
        if lvl < self.floor_db:
            self.floor_db += (lvl - self.floor_db) * min(1.0, dt / 0.2)
        else:
            self.floor_db += min(lvl - self.floor_db, 3.0 * dt)   # 3 dB/s
        self.talking = lvl > max(self.floor_db + self.ABOVE_FLOOR_DB, self.MIN_TALK_DB)
        g0 = self.gain_db
        g1 = g0
        if self.talking:
            if self.level_db is None:   # the first words: start from them
                self._pow = p
            else:
                self._pow += (p - self._pow) * min(1.0, dt / self.AVG_S)
            self.level_db = 10 * math.log10(self._pow + 1e-12)
            want = min(self.MAX_UP_DB, max(self.MAX_DOWN_DB, self.TARGET_DB - self.level_db))
            # far under (the first words, or back from a shout): catch up faster
            up = self.UP_DB_S * (4.0 if want - g0 > 3.0 else 1.0)
            step = (up if want > g0 else self.DOWN_DB_S) * dt
            g1 = g0 + max(-step, min(step, want - g0))
        pk = float(np.abs(x).max())
        if pk > 0:   # a shout: down at once, whatever the average says
            cap = max(self.PEAK_DB - 20 * math.log10(pk), self.MAX_DOWN_DB - 12.0)
            if cap < g1:
                g0 = g1 = min(g0, cap)   # the whole block, not a ramp down into it
        self.gain_db = g1
        if g0 == g1 == 0.0:
            return x
        if g0 == g1:
            return (x * F32(10 ** (g1 / 20))).astype(F32, copy=False)
        ramp = np.linspace(g0, g1, n + 1, dtype=np.float64)[1:]
        return (x * (10 ** (ramp / 20)).astype(F32)[:, None]).astype(F32, copy=False)


class SafetyLimiter(Limiter):
    """The last stage of the headphones and the stream output: transparent up to
    SAFETY_DB, so overlapping loud sounds are turned down a moment instead of bent
    by a waveshaper (soft_limit's curve, -30 dB of distortion)."""

    def __init__(self, rate: int):
        super().__init__(rate, ceiling_db=SAFETY_DB)


# ---------------------------------------------------------------- destination

class _Sos:
    """A stateful second-order-section filter (sosfilt with kept memory)."""

    def __init__(self, sos: np.ndarray):
        self.sos = np.asarray(sos, F32)
        self.zi = None

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self.zi is None:
            self.zi = np.zeros((len(self.sos), 2, x.shape[1]), F32)
        y, self.zi = sosfilt(self.sos, x, axis=0, zi=self.zi)
        return y


class Processor:
    """Runs one Dest on one output's sounds bus. Re-designs its filters when the
    Dest changes; keeps state otherwise so switching a knob doesn't click."""

    BASS_SPLIT, BASS_BAND = BASS_SPLIT, BASS_BAND
    BASS_GAIN = 1.0             # harmonics level at bass = 1
    ENV_S = 0.015               # the sub-bass envelope the saturator is normalised by
    COMP_THRESHOLD_DB = -20.0   # RMS, after the sound's levelling
    ATTACK_S, RELEASE_S = 0.03, 0.30
    GATE_DB = -50.0             # quieter than this the compressor holds its gain

    def __init__(self, rate: int):
        self.rate = int(rate)
        self.dest: Dest | None = None
        self._lp = self._bp = self._cut = self._ceil = None
        self._env_zi = np.zeros(1)
        self._mono = None
        self._pw = None   # compressor's smoothed power
        self.g = 1.0      # compressor gain

    def _design(self, d: Dest):
        # (the audio thread: apply() designed them already, this only looks them up)
        lp, bp, cut, ceil = (None if c is None else _Sos(c)
                             for c in _designs(d.bass > 0, d.lowcut, d.ceiling, self.rate))
        self._lp, self._bp, self._cut, self._ceil = lp, bp, cut, ceil
        if lp is not None:
            self._env_zi = np.zeros(1)
        self.dest = d

    def process(self, x: np.ndarray, d: Dest | None) -> np.ndarray:
        if d is None or not d.active:
            self.dest = None
            self.g = 1.0
            self._pw = None
            return x
        if d != self.dest:
            keep = self.dest is not None and (d.bass > 0) == (self.dest.bass > 0) \
                and d.ceiling == self.dest.ceiling and d.lowcut == self.dest.lowcut
            old = self._lp, self._bp, self._cut, self._ceil, self._env_zi
            self._design(d)
            if keep:                 # only amounts changed: keep filter memory
                self._lp, self._bp, self._cut, self._ceil, self._env_zi = old
        if x.dtype != F32:
            x = x.astype(F32)
        if d.bass > 0:
            x = x + self._harmonics(x, d.bass)
        if self._cut is not None:
            x = self._cut(x)
        if self._ceil is not None:
            x = self._ceil(x)
        if d.comp > 0:
            x = self._compress(x, d.comp)
        if d.mono:
            if self._mono is None:
                from soundboard.audio.sendfx import SmartMono  # (the C++ one)
                self._mono = SmartMono(self.rate)
            x = self._mono.process(x)
        return np.ascontiguousarray(x, dtype=F32)

    def _harmonics(self, x: np.ndarray, amount: float) -> np.ndarray:
        """The sub-bass's 2nd..4th harmonics, (n, 1) to add to both channels.
        The band is divided by its own envelope before the saturator, so a quiet bass
        line gets the same harmonics as a loud one (just quieter): |u| makes the even
        ones (mostly the 2nd, an octave up), tanh the odd ones."""
        lp, bp = self._lp, self._bp
        assert lp is not None and bp is not None   # _design made them: bass > 0
        low = lp(x.mean(axis=1, keepdims=True))[:, 0]
        a = math.exp(-1.0 / (self.rate * self.ENV_S))
        env, self._env_zi = lfilter([1.0 - a], [1.0, -a], np.abs(low), zi=self._env_zi)
        env = np.maximum(env, 1e-5)
        u = low / env
        drive = (np.abs(u) + 0.5 * np.tanh(1.5 * u)) * env
        return bp(drive.astype(F32)[:, None]) * F32(self.BASS_GAIN * amount)

    def _compress(self, x: np.ndarray, amount: float) -> np.ndarray:
        """Block-wise RMS compressor (one gain per block, ramped; no sample loop).
        amount 0..1 -> ratio 1..4:1 above COMP_THRESHOLD_DB. No make-up: the sound's
        levelling and the limiter set the loudness; this only evens it out."""
        n = len(x)
        pw = float(np.mean(np.square(x, dtype=np.float64)))
        if 10 * math.log10(pw + 1e-20) < self.GATE_DB:   # a pause: hold, don't wind up
            g = self.g
        else:
            if self._pw is None:
                self._pw = pw
            tau = self.ATTACK_S if pw > self._pw else self.RELEASE_S
            k = math.exp(-n / (self.rate * tau))
            self._pw = k * self._pw + (1 - k) * pw
            level = 10 * math.log10(self._pw + 1e-20)
            over = level - self.COMP_THRESHOLD_DB
            ratio = 1.0 + 3.0 * amount
            g = 10 ** (-over * (1 - 1 / ratio) / 20) if over > 0 else 1.0
        ramp = np.linspace(self.g, g, n + 1, dtype=F32)[1:]
        self.g = float(g)
        return x * ramp[:, None]
