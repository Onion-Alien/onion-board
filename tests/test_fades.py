"""Per-sound fade in / fade out in the engine (Voice.fade_in / fade_out)."""
import numpy as np

from soundboard.audio import volumeline

from soundboard.audio.engine import SR, START_FADE_S
from tests.test_engine import engine_with
from enginemix import block, mix


def dc(seconds=1.0, level=0.5):
    """A constant signal: the output is the fade envelope times `level`. (It starts
    away from zero, so without a fade-in of its own it rises over START_FADE_S.)"""
    return np.full((int(seconds * SR), 2), level, np.float32)


RISE = int(START_FADE_S * SR) + 1


def run(e, blocks, n=480):
    out = np.zeros((n, 2), np.float32)
    got = []
    for _ in range(blocks):
        mix(e, "main", out, n)
        got.append(out[:, 0].copy())
    return np.concatenate(got)


def test_fade_in_rises_from_silence_over_its_length():
    e = engine_with("main")
    e.play("a", dc(), 1.0, fade_in=0.1)          # 4800 frames = 10 blocks
    y = run(e, 12)
    assert y[0] < 0.01
    assert 0.2 < y[2400] < 0.3                   # half way up
    assert np.allclose(y[4800:], 0.5)
    assert np.all(np.diff(y[:4800]) >= -1e-6)    # never dips


def test_no_fades_is_unchanged():
    e = engine_with("main")
    e.play("a", dc(), 1.0)
    y = run(e, 2)
    assert np.allclose(y[RISE:], 0.5) and y[0] < 0.01   # only the 2 ms anti-pop rise


def test_stop_fades_out_over_the_sounds_fade_out():
    e = engine_with("main")
    v = e.play("a", dc(), 1.0, fade_out=0.05)    # 2400 frames = 5 blocks
    run(e, 1)
    e.stop("a")
    assert e.any_playing()                       # still heard while it fades
    y = run(e, 6)
    assert 0.2 < y[1200] < 0.3 and y[0] > 0.45
    assert np.all(y[2400:] == 0)
    assert v.finished and not e.any_playing()


def test_one_shot_fades_before_its_natural_end():
    e = engine_with("main")
    e.play("a", dc(0.2), 1.0, fade_out=0.05)     # 9600 frames, last 2400 fade
    y = run(e, 22)
    assert np.allclose(y[RISE:7000], 0.5)
    assert 0.2 < y[9600 - 1200] < 0.3
    assert y[9599] < 0.01 and np.all(y[9600:] == 0)


def test_loop_does_not_fade_at_each_wrap():
    e = engine_with("main")
    e.play("a", dc(0.05), 1.0, loop=True, fade_out=0.02)
    assert np.allclose(run(e, 20)[RISE:], 0.5)


def test_stop_all_skips_the_fade_out():
    e = engine_with("main")
    v = e.play("a", dc(), 1.0, fade_out=2.0)
    run(e, 1)
    e.stop_all()
    y = run(e, 2)
    assert np.all(y[480:] == 0) and v.finished


def test_stop_all_can_keep_one_playing():
    """Stop all sounds: the computer voice's line is heard on, the sounds aren't."""
    e = engine_with("main")
    e.play("a", dc(), 1.0, fade_out=2.0)
    line = e.play("tts", dc(), 0.5, mode="overlap")
    run(e, 5)
    e.stop_all(keep="tts")
    y = run(e, 3)
    assert np.allclose(y[480:], 0.25) and not line.stopping
    e.stop_all()
    assert np.all(run(e, 3)[480:] == 0)


def test_pause_during_fade_in_then_resume_finishes_the_fade():
    e = engine_with("main")
    e.play("a", dc(), 1.0, fade_in=0.1)
    run(e, 2)
    e.set_paused("a", True)
    assert np.all(run(e, 3)[480:] == 0)
    e.set_paused("a", False)
    y = run(e, 15)
    assert np.allclose(y[-480:], 0.5)


def _db(y):
    return 20 * np.log10(max(float(np.abs(y).max()), 1e-6))


def tone(seconds, hz=660.0, level=0.5):
    t = np.arange(int(seconds * SR)) / SR
    x = (np.sin(2 * np.pi * hz * t) * level).astype(np.float32)
    return np.column_stack([x, x])


def test_stop_all_cuts_the_live_echo_tail_too():
    # Stop all is the panic button: the sounds bus' echo and reverb hold what they
    # already had and kept repeating it for a second or two after it
    e = engine_with("main")
    e.sound_fx = {"echo": 0.6, "reverb": 0.2}
    e.play("a", tone(0.3), 1.0)
    run(e, 35)                                   # the click and its first repeats
    e.stop_all()
    fade = run(e, 3)                             # a short fade, no click
    assert np.all(np.abs(np.diff(fade)) < 0.05)
    assert _db(run(e, 50)) < -90                 # then silence, not the echo
    e.sound_fx = {"echo": 0.6}                   # the knobs stay on for the next sound
    e.play("b", tone(0.1), 1.0)
    assert _db(run(e, 60)[16000:]) > -30         # ...which echoes as before


def test_stop_all_leaves_a_sound_started_right_after_it_alone():
    e = engine_with("main")
    e.sound_fx = {"muffle": 0.3}
    e.play("a", dc(), 1.0)
    run(e, 5)
    e.stop_all()
    e.play("b", dc(), 1.0)
    y = run(e, 10)
    assert y[-1] > 0.3


def test_the_radio_stopping_drops_what_was_still_buffered():
    # stopping the radio left 0.1-0.3 s of it queued in the engine to play out
    e = engine_with("mon")
    e.feed_radio(tone(0.4, level=0.25))
    run_mon = lambda k: run_out(e, "mon", k)   # noqa: E731
    run_mon(5)
    e.stop_radio()
    fade = run_mon(2)
    assert np.all(np.abs(np.diff(fade)) < 0.05)
    assert _db(run_mon(20)) < -90
    e.feed_radio(tone(0.4, level=0.25))          # the next station plays again
    assert _db(run_mon(20)) > -20


def run_out(e, out, blocks, n=480):
    got = []
    for _ in range(blocks):
        got.append(block(e, out, n)[:, 0])
    return np.concatenate(got)


# ------------------------------------------------------------------ a volume line

def test_a_volume_line_plays_its_points_and_curves():
    e = engine_with("main")
    # 0.4 s: from half up to full at 0.1 s, a straight slope to 0.6 at 0.3 s (stored
    # from the end), a curve down to a fifth (of dc()'s 0.5)
    line = [[0, 0.5, 0], [0.1, 1.0, 0], [-0.1, 0.6, 0.8], [0, 0.2, 0]]
    e.play("a", dc(0.4), 1.0, fade_out=0.1, line=line)
    y = run(e, 40) / 0.5
    assert abs(y[RISE] - (0.5 + 0.5 * RISE / 4800)) < 0.02   # from half, not silence
    assert abs(y[4800] - 1.0) < 0.02              # full at its point
    assert abs(y[9600] - 0.8) < 0.02              # half way down the slope
    assert abs(y[14400] - 0.6) < 0.02             # the last point
    half = 0.6 - 0.4 * 0.5 ** (2 ** (0.8 * volumeline.BEND))
    assert abs(y[16800] - half) < 0.02            # curved: held up, then down
    assert abs(y[19199] - 0.2) < 0.02             # ends at a fifth, no tail fade to 0
    assert np.all(np.diff(y[4800:19200]) <= 1e-6)   # only ever down after the top


def test_a_volume_line_starting_mid_way_is_at_its_level_there():
    e = engine_with("main")
    e.play("a", dc(0.4), 1.0, line=[[0, 0, 0], [0.1, 0.5, 0], [0, 0.5, 0]], start=0.5)
    y = run(e, 4)
    assert abs(y[-1] - 0.25) < 0.01


def test_a_loop_keeps_its_plain_fades_and_a_stop_still_fades_out():
    e = engine_with("main")
    e.play("a", dc(0.05), 1.0, loop=True, fade_out=0.02, line=[[0, 0.3, 0], [0, 0.3, 0]])
    assert np.allclose(run(e, 20)[RISE:], 0.5)    # (a volume line is for one-shots)
    e = engine_with("main")
    v = e.play("a", dc(), 1.0, fade_out=0.05, line=[[0, 1, 0], [0.5, 1, 0], [0, 0, 0]])
    run(e, 1)
    e.stop("a")
    y = run(e, 6)
    assert 0.2 < y[1200] < 0.3 and np.all(y[2400:] == 0) and v.finished


def test_a_swap_goes_on_with_its_volume_line():
    e = engine_with("main")
    e.play("a", dc(1.0), 1.0, line=[[0, 0.4, 0], [0, 0.4, 0]])
    run(e, 2)
    assert e.swap("a", dc(1.0))
    assert abs(run(e, 6)[-1] - 0.2) < 0.01
