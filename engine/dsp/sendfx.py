"""The last stage before the send device (a virtual cable or any other output):
what makes a mix survive voice chat.

Measured with the codec bench (engine.sim.codecsim) and the voice chat check:

  Limiter    Opus puts peaks back up to ~2.5 dB above what went in (more on a
             brick-walled master), and the listener's decoder clips them. A
             lookahead peak limiter holds the send to CEILING_DB, turning the
             level down around a peak instead of bending the waveform (the old
             waveshaper made -30 dB of distortion whenever voice + song summed
             over full scale).
  SmartMono  Every voice chat sends one channel: Discord averages left and right,
             some games take only the left. Averaging cancels whatever is out of
             phase between the channels (a wide synth, phasey bass: measured
             -25 dB) and drops ~3 dB of wide stereo. This downmix does it first,
             per band: a band that is mostly out of phase has its right channel
             flipped before summing, and decorrelated bands get their power back
             (up to +3 dB). Identical channels come out unchanged.
  Ducker     Turns the sounds down while you talk, so your voice isn't buried under
             a song (and the sum doesn't slam the limiter).

Each keeps its own state and is built for one output rate. The sound itself is worked
out in C++: the limiter, mono and voice leveller in engine/native/dsp/obdsp.cpp (nativedsp), the
ducker in engine/native/engine/obengine.cpp (nativefx).
"""
from __future__ import annotations

import math

import numpy as np

from engine.dsp import nativedsp, nativefx
from engine.dsp.dsp import butter

F32 = np.float32
CEILING_DB = -3.0          # peak level sent to others (room for the codec's overshoot)
LOOKAHEAD_S = 0.003        # the limiter's delay: how early it sees a peak coming
RELEASE_DB_S = 40.0        # how fast its gain comes back up, dB per second
# ...but only once nothing has needed the cut for this long: longer than half a cycle
# of the lowest bass, so the gain doesn't creep up between a bass note's peaks and
# come back down at each one (that rides the waveform: a gritty edge on 808s)
HOLD_S = 0.015
SAFETY_DB = -0.3           # headphones / stream: just never clip (SafetyLimiter)
DUCK_CHOICES = (0.0, -6.0, -12.0, -20.0)   # "lower sounds while I talk": off .. a lot


def _need_dsp() -> None:
    if nativedsp.LIB is None:
        raise nativefx.NativeMissing("the native audio maths (obdsp) isn't loaded")


class Limiter:
    """Lookahead peak limiter: never lets a sample past `ceiling`. Adds LOOKAHEAD_S
    of delay. Gain = sliding minimum of what each sample needs (over the lookahead)
    smoothed by a box filter as long as the lookahead, which provably reaches a peak's
    gain by the time the peak leaves the delay line; then a linear-in-dB release.
    Run in C++ (nativedsp.Limiter, which holds the state)."""

    def __init__(self, rate: int, ceiling_db: float = CEILING_DB):
        _need_dsp()
        self.rate = int(rate)
        self.ceiling = F32(10 ** (ceiling_db / 20))
        self.la = max(1, int(LOOKAHEAD_S * rate))
        self.hold = max(1, int(HOLD_S * rate))
        self.rel = RELEASE_DB_S / rate                 # dB per sample
        self.env_db = 0.0                              # released gain at the last sample
        self.reduction_db = 0.0                        # deepest gain cut in the last block
        self._ceiling = float(self.ceiling)
        self._native = nl = nativedsp.Limiter(self.la, self.hold)
        # its state, updated in place by each call: recent per-sample needed gains, the box
        # filter's history and last outputs, the audio waiting to go out
        self.need, self.box, self.fhist, self.delay = nl.need, nl.box, nl.fhist, nl.delay
        self._resting = 0   # zeros fed through since the gain came to rest

    def _at_rest(self) -> bool:
        """Gain 1 now and for every sample still in the lookahead."""
        return (self.env_db == 0.0 and float(self.need.min()) == 1.0
                and float(self.box.min()) == 1.0 and float(self.fhist.min(initial=1.0)) == 1.0)

    def silence(self, n: int) -> np.ndarray | None:
        """process() of n silent frames, or None when that is n zeros with nothing
        changed: the gain is at rest and the delay line holds only silence. With
        nothing playing that's every block, and costs nothing."""
        if self._resting >= self.la:
            return None
        was = self._resting
        out = self.process(np.zeros((n, 2), F32))
        if self._at_rest():   # the delay line now ends in `was + n` zeros
            self._resting = was + n
        return out

    def process(self, x: np.ndarray) -> np.ndarray:
        self._resting = 0
        if len(x) == 0:
            return x
        out, self.env_db, self.reduction_db = self._native.run(x, self._ceiling, self.rel,
                                                               self.env_db)
        return out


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

    @classmethod
    def bank(cls, rate: int) -> np.ndarray:
        """The crossovers' filters at `rate`, (4, 4, 6). Only numbers: the native engine's
        own downmix takes them too, and has to where this one's DLL didn't load."""
        nyq = rate / 2
        lo = butter(2, cls.SPLITS[0] / nyq, "low")
        hi = butter(2, cls.SPLITS[0] / nyq, "high")
        lo2 = butter(2, cls.SPLITS[1] / nyq, "low")
        hi2 = butter(2, cls.SPLITS[1] / nyq, "high")
        # LR4 = the Butterworth pair run twice; the low band also runs through the
        # upper split's all-pass (its LP + HP) so all three bands stay in phase.
        # Four cascades of four sections, run side by side in one call (five
        # separate filter calls cost four times as much on the audio thread):
        # low = [0] + [1] (its LP and HP halves of that all-pass), mid, high.
        return np.stack([
            np.vstack([lo, lo, lo2, lo2]),
            np.vstack([lo, lo, hi2, hi2]),
            np.vstack([hi, hi, lo2, lo2]),
            np.vstack([hi, hi, hi2, hi2]),
        ])

    def __init__(self, rate: int):
        self.rate = int(rate)
        self._bank = self.bank(self.rate)
        _need_dsp()
        self._native = nativedsp.SmartMono(self._bank, self.FLIP_BELOW, self.UNFLIP_ABOVE,
                                           self.MAX_GAIN)

    def process(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        k = 1.0 - math.exp(-n / (self.rate * self.TAU_S))
        return self._native.run(x, k)


class Ducker(nativefx.Ducker):
    """Lowers the sounds while the mic hears you talk. Speech is detected against a
    noise floor it tracks itself (fans, hiss), so it works with any mic without a
    threshold to set. Gain moves per block: down fast, up slowly after a hold.
    The floor starts at the first mic block's level: from a fixed -60 dB it took ~10 s
    to creep up to a room's steady hiss, and the sounds were lowered all that time.
    Worked out in C++ (nativefx.Ducker: obengine.cpp's ob_duck, these numbers built in)."""

    ATTACK_S, RELEASE_S, HOLD_S = 0.03, 0.4, 0.35
    ABOVE_FLOOR_DB = 12.0     # this much over the noise floor counts as talking
    MIN_TALK_DB = -50.0       # and never quieter than this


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
    (what makes an AGC "breathe"). Sound that stays at one level (hiss, static, a fan) is
    never taken for talking, and the lift stops where the room's own noise would be heard:
    after a moment of silence, a mic's hiss alone used to be turned all the way up. A
    sudden shout is caught at once: the block's peak is kept under PEAK_DB. Gain moves
    as a ramp, down to a shout too (no clicks)."""

    TARGET_DB = -20.0         # speech level sent (RMS), where voice chats aim
    MAX_UP_DB = 15.0          # most it lifts a quiet mic (more lifts the room too)
    MAX_DOWN_DB = -12.0       # most it takes off a loud one
    UP_DB_S = 3.0             # how fast it turns you up, dB per second
    DOWN_DB_S = 10.0          # ...and down
    AVG_S = 0.5               # the talking level's averaging time
    PEAK_DB = -3.0            # a block's peak is never sent louder than this
    ABOVE_FLOOR_DB = Ducker.ABOVE_FLOOR_DB
    MIN_TALK_DB = -55.0

    # the state, in one array the C++ version updates in place: floor_db, gain_db,
    # level_db (NaN until heard), _pow, talking, the last block's level, how much the
    # level moves block to block, room_db
    floor_db = _Slot(0)
    gain_db = _Slot(1)
    _pow = _Slot(3)

    @classmethod
    def tune_array(cls) -> np.ndarray:
        """The leveler's tuning constants as a float64 array (no native DSP required)."""
        return np.array([cls.TARGET_DB, cls.MAX_UP_DB, cls.MAX_DOWN_DB, cls.UP_DB_S,
                         cls.DOWN_DB_S, cls.AVG_S, cls.PEAK_DB, cls.ABOVE_FLOOR_DB,
                         cls.MIN_TALK_DB])

    def __init__(self, rate: int):
        self.rate = int(rate)
        self._st = np.array([-60.0, 0.0, math.nan, 0.0, 0.0, -65.0, 0.0, -120.0])
        self._tune = self.tune_array()
        self._at = (self._st.ctypes.data, self._tune.ctypes.data)
        _need_dsp()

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
        return nativedsp.leveler(x, self.rate, *self._at)


__all__ = ["CEILING_DB", "DUCK_CHOICES", "Ducker", "Limiter", "SmartMono",
           "VoiceLeveler"]


class SafetyLimiter(Limiter):
    """The last stage of the headphones and the stream output: transparent up to
    SAFETY_DB, so overlapping loud sounds are turned down a moment instead of bent
    by a waveshaper (soft_limit's curve, -30 dB of distortion)."""

    def __init__(self, rate: int):
        super().__init__(rate, ceiling_db=SAFETY_DB)
