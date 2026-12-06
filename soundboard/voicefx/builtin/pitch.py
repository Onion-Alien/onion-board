"""Pitch, Harmony and Monster growl: effects that move the voice's pitch."""
from __future__ import annotations

from soundboard.voicefx import Effect, Param, register


@register
class PitchShift(Effect):
    """Time-domain pitch shifter (WSOLA, the SoundTouch approach).

    The voice is first time-stretched by the pitch ratio: it is cut into short
    overlapping sequences, and each one is spliced onto the previous at the
    offset where the two waveforms line up best (a cross-correlation search), so
    the splices fall on the voice's own period and don't beat against it. Then
    the stretched audio is resampled back to the original length, which moves
    the pitch and the formants together (the chipmunk / giant sound people expect
    from a voice changer). Latency is about SEQ + SEEK + one block, ~50 ms.

    Natural sound and Voice size move the formants on their own (_envelope_shift,
    one more ~20 ms frame): Natural 100% puts them back where your own voice has
    them, so a pitch change sounds like another person rather than a cartoon, and
    Voice size makes the throat behind the voice bigger or smaller (below 100% Mix,
    "Voice size on my voice too" reshapes the blended-in own voice as well, in its own
    frame; off for saves from before it). Both at 0 (the default, and what sounds and
    music use) skip that stage entirely.

    Autotune snaps the voice to the nearest note: a pitch tracker on the input picks
    the correction, which glides in (slow: natural tuning) or jumps (100%: the hard
    T-Pain effect). At 100% it snaps to the notes of one key (A minor) instead of
    every note: talking moves in small slides, and only bigger steps between held
    notes make it sound sung. A note is kept until the voice is clearly past the
    halfway point to the next one, so it flips cleanly instead of flickering.

    While bypassed (0 st) it keeps the last HIST_S of input, and switching on
    stretches that first, so the output doesn't go silent for the latency.
    Switching on or off crossfades dry <-> wet over XF_MS (no click).
    """

    type = "pitch"
    name = "Pitch"
    description = ("Higher or lower; a cartoon or a real-sounding person; a bigger or "
                   "smaller throat; autotune.")
    params = (Param("semitones", "Pitch", -12, 24, 0, " st", 0.5, ("lower", "higher")),
              Param("natural", "Natural sound", 0, 1, 0, "", 0, ("cartoon", "real person")),
              Param("size", "Voice size", -12, 12, 0, "", 0.5, ("smaller", "bigger")),
              Param("tune", "Autotune", 0, 1, 0, "", 0, ("off", "robotic")),
              Param("mix", "Mix", 0, 1, 1),
              Param("gap", "Gap between voices", 0, 1, 1, "", 0, ("together", "echo")),
              Param("blur", "Blur on the new voice", 0, 1, 0, "", 0, ("clear", "blurry")),
              Param("under", "Voice size on my voice too", 0, 1, 0, "", 0,
                    ("new voice only", "mine too")))

    SEQ_MS = 30.0       # one sequence of voice, copied to the output
    SEEK_MS = 10.0      # how far the splice point may move to line up
    OVL_MS = 7.0        # crossfade between one sequence and the next
    XF_MS = 10.0        # dry <-> wet crossfade when it switches on or off
    HIST_S = 0.35       # input kept while bypassed (enough to prime it at -24 st)
    FORMANT_S = 0.02    # the formant stage's frame (its added latency)
    LIFTER_S = 0.0011   # cepstrum kept as the envelope: shorter than any voice's period
    GAP_MAX_S = 0.15    # longest the blended-in voice can be held back to line up
    GAP_PER_OCTAVE_S = 0.0073   # the shifted voice's extra delay per octave down
    BLUR_SIZE, BLUR_TONE = 0.0, 9000.0   # the room Blur puts round the shifted voice: small
    BLUR_SCOOP_HZ, BLUR_SCOOP_DB = 500.0, 20.0   # ...minus its middle
    KEY = (0, 2, 3, 5, 7, 8, 10)    # Autotune at 100%: A minor (semitones above A)
    TUNE_HOLD = 0.15    # how far past halfway (semitones) before Autotune changes note

    def __new__(cls, rate=0, values=None, channels: int = 0):
        if channels:   # (stereo: the old Python sounds bus's, voicefx.stereopitch)
            from soundboard.voicefx import stereopitch
            return stereopitch.PitchShift(rate, values, channels)
        return super().__new__(cls)

@register
class PitchWave(Effect):
    """The Pitch effect with its pitch swept slowly up and down between two ends, round
    and round (low, middle, high, middle, low, ...), while you talk: goofy on its own,
    or on top of any other voice. A sine, a new pitch every block (the shifter's ratio
    moves block by block), and it keeps going through silence. Its C++ twin is
    obvoice.cpp's PitchWave, Pitch's shifter underneath."""

    type = "pitch_wave"
    name = "Pitch wave"
    description = "Your pitch slowly swings low, high, low, high while you talk."
    params = (Param("low", "Lowest pitch", -12, 12, -6, " st", 0.5, ("lower", "higher")),
              Param("high", "Highest pitch", -12, 24, 6, " st", 0.5, ("lower", "higher")),
              Param("cycle", "One swing takes", 0.5, 20, 4, " s", 0.5, ("quick", "slow")))


@register
class PitchSlide(Effect):
    """The Pitch effect with its pitch gliding from a start to an end the longer you talk,
    like a toy whose battery is running down: high on the first word, lower and lower as
    you keep going. Only talk counts (a level gate on the input); in silence the pitch
    holds, and after a pause the next word starts at the start again. A new pitch every
    block. Its C++ twin is obvoice.cpp's PitchSlide, Pitch's shifter underneath."""

    type = "pitch_slide"
    name = "Pitch slide"
    description = "The longer you talk, the further your pitch slides. Pause and it starts over."
    params = (Param("start", "Starts at", -12, 24, 5, " st", 0.5, ("lower", "higher")),
              Param("end", "Ends at", -12, 12, -9, " st", 0.5, ("lower", "higher")),
              Param("talk", "Gets there after talking for", 1, 30, 6, " s", 0.5,
                    ("quick", "slow")),
              Param("reset", "Starts again after a pause of", 0.2, 3, 0.6, " s", 0.1,
                    ("short", "long")))


@register
class PitchHop(Effect):
    """The Pitch effect with a new pitch for every word: when your voice comes back after a
    short pause, the pitch jumps (a 30 ms glide, so it doesn't click) and holds till the
    next word. Random picks anywhere between the two ends, never within 3 semitones of the
    last pick; Climb in steps goes up one step a word from the lowest pitch, back to the
    bottom past the highest one or after a long pause. Its C++ twin is obvoice.cpp's
    PitchHop, Pitch's shifter underneath."""

    type = "pitch_hop"
    name = "Pitch hop"
    description = "Every word you say comes out at a new pitch."
    params = (Param("low", "Lowest pitch", -12, 12, -8, " st", 0.5, ("lower", "higher")),
              Param("high", "Highest pitch", -12, 24, 10, " st", 0.5, ("lower", "higher")),
              Param("step", "Step up by", 0.5, 6, 2, " st", 0.5, ("small", "big")),
              Param("mode", "Climb in steps", 0, 1, 0, "", 1),
              Param("gap", "Pause between words", 40, 400, 100, " ms", 10, ("short", "long")))


@register
class PitchLoud(Effect):
    """The Pitch effect with its pitch set by how loud you talk: quiet talk low, shouting
    high and squeaky. Your level (in 5 ms windows) is followed by an envelope that rises in
    about 50 ms and falls in about 200 ms, then mapped from the quiet level to the loud one
    onto the quiet pitch to the loud one, a new pitch every block. In a pause (15 dB under
    the quiet level) it holds the last pitch. It runs before the compressor, so it hears
    your real level. Its C++ twin is obvoice.cpp's PitchLoud, Pitch's shifter underneath."""

    type = "pitch_loud"
    name = "Loudness pitch"
    description = "The louder you talk, the higher your voice goes."
    params = (Param("quiet", "Pitch when quiet", -12, 12, -3, " st", 0.5, ("lower", "higher")),
              Param("loud", "Pitch when shouting", -12, 24, 12, " st", 0.5, ("lower", "higher")),
              Param("quiet_db", "Quiet talk is", -70, -20, -40, " dB", 1, ("whisper", "yell")),
              Param("loud_db", "Shouting is", -40, 0, -10, " dB", 1, ("whisper", "yell")))


# --------------------------------------------------------------------------- growl


@register
class Harmony(Effect):
    """Two to four more voices at set intervals from yours (a chord of you): a pitch
    shifter per voice on copies of yours, added back under it. Your own voice waits
    the shifters' delay in a line of its own, so they all land together; the chord
    is a touch wider than that line (a shifter's delay moves a little with its
    interval), which is what a choir does anyway. The voices share one volume, so
    more of them make a fuller chord, not a louder one. A voice the count leaves
    out fades away, stops running and starts clean when it comes back."""

    type = "harmony"
    name = "Harmony"
    description = "Two to four more voices at intervals from yours: a chord, a choir."
    params = (Param("voices", "Voices", 2, 4, 2, "", 1),
              Param("first", "First voice", -12, 12, 4, " st", 1, ("lower", "higher")),
              Param("second", "Second voice", -12, 12, 7, " st", 1, ("lower", "higher")),
              Param("third", "Third voice", -12, 12, 12, " st", 1, ("lower", "higher")),
              Param("fourth", "Fourth voice", -12, 12, -12, " st", 1, ("lower", "higher")),
              Param("level", "Volume", 0, 1, 0.7, "", 0, ("behind you", "as loud as you")))
    # a slider shown only once Voices reaches its number (the effect row hides it)
    shown_when = {"third": ("voices", 3), "fourth": ("voices", 4)}
    KEYS = ("first", "second", "third", "fourth")


@register
class Growl(Effect):
    """A second voice an octave below yours, the way an octave pedal makes one: a
    square wave that flips at every other cycle of your voice (so it runs at half
    your pitch) multiplied with the voice. No delay, nothing to track: demons and
    monsters."""

    type = "growl"
    name = "Monster growl"
    description = "Adds a rough voice an octave below yours."
    params = (Param("amount", "Growl", 0, 1, 0.5, "", 0, ("subtle", "monster")),
              Param("tone", "Tone", 300, 3000, 1200, " Hz", 50, ("dark", "raspy")))

