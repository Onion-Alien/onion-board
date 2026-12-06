"""The voice changer's effects as they were in Python, kept as the reference their C++
twins (native/engine/obvoice.cpp) are tested against.

The app never imports this package: every built-in effect's `run()` goes through its C++
twin (voicefx.native). These are the per-sample Python bodies that twin replaced,
unchanged: same classes, same settings, not registered. `LEGACY[type]` is the Python
class of a built-in effect type, so a test can run the same effect both ways and compare.
"""
from __future__ import annotations

from soundboard.audio.reference.voicelegacy.pitch import (Growl, Harmony, PitchHop,
                                                           PitchLoud, PitchShift,
                                                           PitchSlide, PitchWave)
from soundboard.audio.reference.voicelegacy.synth import Monk, RingMod, Robot
from soundboard.audio.reference.voicelegacy.animals import (
    Cat, Cow, Dog, Duck, Farm, Goat, Pig, Sheep)
from soundboard.audio.reference.voicelegacy.syllables import Chatter, Drums, Fart
from soundboard.audio.reference.voicelegacy.tunes import ArcadeMelody, Kazoo, NasalHum, Whistle
from soundboard.audio.reference.voicelegacy.tone import (Compressor, Distortion, Helmet, Radio,
                                                          Shout, Tone)
from soundboard.audio.reference.voicelegacy.glitch import Glitch
from soundboard.audio.reference.voicelegacy.retro import BitCrush
from soundboard.audio.reference.voicelegacy.modulation import Chorus, Flanger, Wah, Wobble
from soundboard.audio.reference.voicelegacy.space import (Echo, ExtraAutotune, ExtraBitCrush,
                                                           ExtraEcho, ExtraRadio, ExtraReverb,
                                                           ExtraRobot, Reverb)
from soundboard.audio.reference.voicelegacy.background import Background
from soundboard.audio.reference.voicelegacy.polish import Polish
from soundboard.audio.reference.voicelegacy.advanced import VoiceEqualizer, VoiceOutput

LEGACY = {cls.type: cls for cls in (
    PitchShift, PitchWave, PitchSlide, PitchHop, PitchLoud, Harmony, Growl,
    Robot, Monk, RingMod, Cat, Dog, Goat,
    Sheep, Cow, Duck, Pig,
    Farm, Chatter, Fart, Drums, Whistle, Kazoo, NasalHum, ArcadeMelody, Compressor, Tone, Radio,
    Distortion, Shout, Helmet, Glitch, BitCrush, Chorus, Flanger, Wobble, Wah, Echo, Reverb,
    ExtraRobot, ExtraRadio, ExtraEcho, ExtraReverb, ExtraAutotune, ExtraBitCrush, Background,
    Polish, VoiceEqualizer, VoiceOutput)}

__all__ = ["LEGACY"]
