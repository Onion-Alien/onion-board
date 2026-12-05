"""Live effects on the sounds bus: the Effects knobs in the speed & pitch popup.

Like the live speed and pitch they change every sound while it plays, aren't
saved, and leave the app's own playback (test recording, cues, previews) alone.
Each knob is one amount; the effect behind it is a voicefx building block run
once per channel. At 0 a knob costs nothing: its effect fades out to the dry
sound (FADE samples, like the filter knobs' crossfade) and is then dropped, so
turning it back up starts from silence instead of an old tail.

An effect left on with nothing playing would keep filtering zeros, so once the input
has been silent and every effect's memory has rung out under REST_FLOOR, LiveFx rests:
blocks of zeros pass straight through, and the memory waits as it is until a block
with sound in it, a moved knob or a flush.

`Engine.sound_fx` holds the amounts ({key: value}, missing = 0), swapped whole by
the UI and read once per block on the audio thread.

All of it runs in C++ (native/engine/obengine.cpp's LiveFx and Staged): live on the sounds
bus, and on Python's thread through nativefx.LiveFx (LiveFx here) where a sound is baked
(soundboard.audio.soundfx: Live controls stages). This module holds the knobs, presets and the
shelf's design; the Python the C++ is tested against is reference.mixlegacy."""
from __future__ import annotations

import math

import numpy as np

from soundboard.audio.dsp import butter, matched_biquad
from soundboard.audio.nativefx import LiveFx  # noqa: F401 - the live effects, in C++
from soundboard.voicefx import Param

F32 = np.float32

BASS = Param("bass", "Bass", -12, 18, 0, " dB", 1)
TREBLE = Param("treble", "Treble", -12, 12, 0, " dB", 1)
MUFFLE = Param("muffle", "Muffle", 0, 1, 0)
REVERB = Param("reverb", "Reverb", 0, 1, 0)
ECHO = Param("echo", "Echo", 0, 1, 0)
CRUNCH = Param("crunch", "Distortion", 0, 1, 0)
PARAMS = (BASS, TREBLE, MUFFLE, REVERB, ECHO, CRUNCH)
# the volume of everything here (100 % = as it is): kept apart from the effect knobs,
# its slider sits under the pitch. Over 100 % the peaks are rounded off (soft_limit) so
# a boost gets louder instead of crackling
VOLUME = Param("volume", "Volume", 0, 400, 100, "%", 5)

# the chips under the knobs. One with a speed, pitch or "keep" (keep pitch, 0 = off:
# record-style, the pitch rises with the speed) also sets those (tuning()); the rest
# only the knobs. Nightcore: 1.3x record-style (+4.5 st), like nightcore uploads.
PRESETS: dict[str, dict[str, float]] = {
    "Nightcore": {"speed": 1.3, "keep": 0, "bass": 3},
    "Slowed + reverb": {"speed": 0.8, "keep": 0, "reverb": 0.45, "bass": 3},
    "Bass boosted": {"bass": 12},
    "Chipmunk": {"pitch": 7},
    "Deep voice": {"pitch": -5, "bass": 4},
    "Underwater": {"muffle": 0.8, "reverb": 0.3, "bass": 4},
}
TUNING = ("speed", "pitch", "keep")


def tuning(preset: dict, has_speed: bool = True) -> tuple[float, float, bool] | None:
    """The (speed, semitones, keep pitch) a preset sets, None if it only sets knobs.
    Without a speed (a live stream: radio, apps) a record-style speed-up becomes the
    pitch it would have given."""
    if not any(k in preset for k in TUNING):
        return None
    speed, pitch = preset.get("speed", 1.0), preset.get("pitch", 0.0)
    keep = bool(preset.get("keep", 1))
    if not has_speed:
        if not keep:
            pitch += round(12 * math.log2(speed))
        speed, keep = 1.0, True
    return speed, pitch, keep


def before_preset(preset: dict, knobs: dict, now: tuple, last=None,
                  has_speed: bool = True) -> tuple[dict, tuple[float, float, bool]]:
    """What picking `preset` over `knobs` and `now` (speed, pitch, keep) goes back to when
    it's clicked off: (knobs, (speed, pitch, keep)) without what a preset put there.

    `last`: (the preset picked before this, what it was to go back to), or None. A value
    still as that one set it goes back to what it was before it; one moved by hand stays.
    One that's the new preset's own already goes to its default: Nightcore with Keep pitch
    ticked isn't Nightcore any more, and clicking it on and off "put back" its own 1.3x."""
    def same(a, b):
        return abs(a - b) < 1e-3

    values = {"speed": float(now[0]), "pitch": float(now[1]), "keep": bool(now[2])}
    have = {q.key: knobs.get(q.key, q.default) for q in (*PARAMS, VOLUME)}

    def knob_of(p, q):   # (a preset without a volume leaves it alone)
        return None if q is VOLUME and q.key not in p else p.get(q.key, q.default)

    if last is not None:
        p, (was_knobs, was) = last
        for q in (*PARAMS, VOLUME):
            v = knob_of(p, q)
            if v is not None and same(have[q.key], v):
                have[q.key] = was_knobs.get(q.key, q.default)
        t = tuning(p, has_speed)
        if t is not None:
            for i, k in enumerate(TUNING):
                if same(values[k], t[i]):
                    values[k] = was[i]
    t = tuning(preset, has_speed)
    if t is not None:
        if not same(t[0], 1) and same(values["speed"], t[0]):
            values["speed"] = 1.0
            if values["keep"] == t[2]:
                values["keep"] = True
        if same(values["pitch"], t[1]):
            values["pitch"] = 0.0
    for q in (*PARAMS, VOLUME):
        v = knob_of(preset, q)
        if v is not None and same(have[q.key], v):
            have[q.key] = q.default
    return clean(have), (values["speed"], values["pitch"], bool(values["keep"]))


MUFFLE_TOP, MUFFLE_LOW = 18000.0, 350.0     # lowpass cutoff at 0 and at full muffle
FADE = 1024    # samples an effect takes to fade out once its knob hits 0 (as SmoothSos)
# what's left of a tail when an effect may stop (-120 dBFS: 30 times under the smallest
# step of 16-bit sound), and how often a silent LiveFx looks (the look reads every delay
# line, so not every block)
REST_FLOOR = 1e-6
REST_CHECK = 4800


def clean(fx) -> dict[str, float]:
    """Only the knobs that are off 0 (the volume: off 100 %), each clamped into its
    range."""
    if not isinstance(fx, dict):
        return {}
    out = {}
    for q in PARAMS:
        v = q.clamp(fx.get(q.key, 0))
        if abs(v) > 1e-6:
            out[q.key] = v
    v = VOLUME.clamp(fx.get(VOLUME.key, VOLUME.default))
    if abs(v - VOLUME.default) > 1e-6:
        out[VOLUME.key] = v
    return out


class _Shelf:
    """Bass / treble / muffle as one filter on both channels: its design (the C++ runs it
    and crossfades a new one in)."""

    def __init__(self, rate: int):
        self.rate = rate

    def design(self, bass: float, treble: float, muffle: float):
        rows = []
        if bass:
            rows.append(matched_biquad("lowshelf", 110, bass, self.rate)[None])
        if treble:
            rows.append(matched_biquad("highshelf", 5000, treble, self.rate)[None])
        if muffle:
            hz = MUFFLE_TOP * (MUFFLE_LOW / MUFFLE_TOP) ** muffle
            rows.append(butter(2, min(hz, self.rate * 0.45), btype="low", fs=self.rate))
        return np.vstack(rows) if rows else None


# One sound's own live stage (Engine.set_sound_live): what Edit sound changes, heard
# at once on the playing sound instead of baked in first. (speed, pitch in semitones,
# its Live controls stages, boost as a gain): the speed is how fast the engine reads
# the sound (like Live controls' speed), the rest runs on it (the engine's Staged). A
# stage {} is knobs at 0; NO_STAGE fades a stage that was on back out.
Stage = tuple[float, float, tuple[dict, ...], float]
NO_STAGE: Stage = (1.0, 0.0, (), 1.0)

