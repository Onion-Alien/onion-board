"""One song fading into the next (Engine.play's `after`, Engine.fade_into), on the real
native engine: each test plays the ending song on the left and the next one on the right,
so what each does is measured by itself in what comes out."""
import numpy as np
import pytest

from engine.playback.engine import SR
from tests.engine.test_engine import engine_with
from enginemix import mix

LEVEL = 0.4


def song(seconds, side, level=LEVEL):
    x = np.zeros((int(seconds * SR), 2), np.float32)
    x[:, side] = level
    return x


def run(e, seconds, outs=("main",), n=480):
    """What comes out of each of `outs` over `seconds` (frames, 2), levels 0..1 of a song."""
    got = {o: [] for o in outs}
    for _ in range(round(seconds * SR / n)):
        for o in outs:
            got[o].append(mix(e, o, np.zeros((n, 2), np.float32), n).copy())
        e.playing()   # (the UI's tick reads it)
    every = [np.concatenate(got[o]) / LEVEL for o in outs]
    return every[0] if len(outs) == 1 else every


def fading(e, secs=1.0, first=4.0, then=4.0, outs=("main",), **kw):
    """Song a up to `secs` from its end, and b started there."""
    e.mon_vol = 1.0
    e.play("a", song(first, 0), 1.0, **kw.pop("a", {}))
    run(e, first - secs + 0.02, outs)
    b = song(then, 1)
    got = e.fade_into("a", secs, b)
    assert got == pytest.approx(secs - 0.02, abs=0.02)
    assert e.play("b", b, 1.0, after=("a", got), **kw) is not None
    return got


def steady(y, limit=0.002):
    """No click: nothing jumps between two frames."""
    return np.abs(np.diff(y, axis=0)).max() < limit


@pytest.mark.parametrize("out", ["main", "mon"])
def test_the_songs_cross_with_no_gap_click_or_change_in_loudness(out):
    e = engine_with(out)
    fading(e, outs=(out,))
    y = run(e, 1.5, (out,))
    loud = np.sqrt((y ** 2).sum(1))   # (two different songs' powers add up)
    assert loud.min() > 0.97 and loud.max() < 1.03
    assert steady(y)
    assert y[0, 0] > 0.99 and y[0, 1] < 0.02
    half = int(0.49 * SR)
    assert np.allclose(y[half], np.sqrt(0.5), atol=0.03)
    assert np.all(y[SR:, 0] == 0) and np.allclose(y[SR:, 1], 1.0, atol=1e-3)
    assert np.all(np.diff(y[:SR, 0]) <= 1e-6) and np.all(np.diff(y[:SR, 1]) >= -1e-6)


def test_you_and_the_others_hear_the_same_fade():
    e = engine_with("main", "mon")
    outs = ("main", "mon")
    fading(e, outs=outs)
    main, mon = run(e, 1.5, outs)
    assert np.allclose(main, mon, atol=0.01)


def test_the_ending_song_counts_as_over():
    e = engine_with("main")
    fading(e)
    assert set(e.playing()) == {"b"} and e.state("a") is None and e.time_left("a") is None
    run(e, 1.2)
    assert [v.sid for v in e.voices] == ["b"] and e.voices[0].line is None


def test_not_yet_paused_looping_or_too_short():
    e = engine_with("main")
    b = song(4, 1)
    e.play("a", song(4, 0), 1.0)
    run(e, 1.0)
    assert e.time_left("a") == pytest.approx(3.0, abs=0.03) and e.fade_into("a", 2.0, b) == 0
    run(e, 1.5)
    assert e.fade_into("a", 2.0, b) == 0          # a third of a 4 s song: 1.33 s
    run(e, 0.3)
    assert e.fade_into("a", 2.0, b) == pytest.approx(1.2, abs=0.03)
    assert e.fade_into("a", 2.0, song(0.9, 1)) == 0   # ...and 0.3 s of a 0.9 s one
    e.set_paused("a", True)
    assert e.time_left("a") is None and e.fade_into("a", 2.0, b) == 0
    e.stop_all()
    run(e, 0.1)
    e.play("a", song(2, 0), 1.0, loop=True)
    run(e, 1.7)
    assert e.time_left("a") is None and e.fade_into("a", 2.0, b) == 0


def test_a_song_playing_faster_ends_sooner():
    e = engine_with("main")
    e.sound_speed = 2.0
    e.play("a", song(4, 0), 1.0)
    run(e, 1.0)
    assert e.time_left("a") == pytest.approx(1.0, abs=0.05)
    run(e, 0.5)
    b = song(8, 1)
    secs = e.fade_into("a", 2.0, b)
    assert secs == pytest.approx(0.5, abs=0.05)
    e.play("b", b, 1.0, after=("a", secs))
    y = run(e, 1.0)
    loud = np.sqrt((y ** 2).sum(1))
    assert loud.min() > 0.95 and loud.max() < 1.05
    assert np.all(y[int(0.6 * SR):, 0] == 0)


@pytest.mark.parametrize("how", ["stop", "stop_all", "solo"])
def test_stop_and_skip_end_both(how):
    e = engine_with("main")
    fading(e)
    run(e, 0.4)
    if how == "stop":
        e.stop("b")
    elif how == "stop_all":
        e.stop_all()
    else:   # another sound pressed (or Skip's next one) stops the others
        e.play("c", np.zeros((SR, 2), np.float32), 1.0, mode="solo")
    y = run(e, 0.2)
    assert steady(y, 0.01) and np.all(y[int(0.05 * SR):] == 0)


def test_a_file_being_changed_stops_even_as_it_fades_out():
    e = engine_with("main")
    fading(e)
    run(e, 0.2)
    e.lock_sounds(["a"])
    y = run(e, 0.2)
    assert np.all(y[int(0.05 * SR):, 0] == 0) and y[-1, 1] > 0.3


@pytest.mark.parametrize("every", [False, True])
def test_pause_holds_both_and_they_go_on(every):
    e = engine_with("main")
    fading(e)
    y = run(e, 0.4)
    e.pause_all() if every else e.set_paused("b", True)
    held = run(e, 0.6)
    assert np.all(held[int(0.05 * SR):] == 0)
    e.pause_all() if every else e.set_paused("b", False)
    on = run(e, 1.0)
    assert np.allclose(on[int(0.03 * SR)], y[-1], atol=0.08)   # where they were
    loud = np.sqrt((on[int(0.03 * SR):] ** 2).sum(1))
    assert loud.min() > 0.97 and loud.max() < 1.03


def test_the_songs_own_volume_lines_and_fades_stay():
    e = engine_with("main")
    half = [[0, 0.5, 0], [0, 0.5, 0]]
    fading(e, a={"line": half}, line=half)
    y = run(e, 2.0)
    loud = np.sqrt((y[:SR] ** 2).sum(1))
    assert np.allclose(loud, 0.5, atol=0.02) and np.allclose(y[-1], [0, 0.5], atol=0.01)
    # b's own fade out at its end is still there
    e = engine_with("main")
    fading(e, fade_out=0.5)
    y = run(e, 4.2)
    assert y[int(3.75 * SR), 1] == pytest.approx(0.5, abs=0.05)
    # a's own, longer than what's left: it goes on as it was
    e = engine_with("main")
    fading(e, a={"fade_out": 2.0})
    y = run(e, 1.0)
    assert steady(y) and y[0, 0] == pytest.approx(0.49, abs=0.03)
    # b's own fade in, longer: that one plays
    e = engine_with("main")
    fading(e, fade_in=2.0)
    assert run(e, 1.0)[-1, 1] == pytest.approx(0.5, abs=0.02)


def test_the_volume_moved_mid_fade_moves_that_song():
    e = engine_with("main")
    fading(e, a={"mon_gain": 1.0})
    run(e, 0.3)
    e.set_gain("b", 0.5)
    y = run(e, 1.2)
    assert steady(y, 0.01) and y[-1, 1] == pytest.approx(0.5, abs=0.01)


def test_repeat_picked_as_it_fades_in_goes_on_rising():
    e = engine_with("main")
    fading(e)
    run(e, 0.5)
    assert e.swap("b", song(4, 1), loop=True)
    y = run(e, 1.0)
    assert steady(y) and y[-1, 1] == pytest.approx(1.0, abs=0.01)


def test_the_same_song_again():
    e = engine_with("main")
    x = song(4, 0)
    e.play("a", x, 1.0)
    run(e, 3.02)
    secs = e.fade_into("a", 1.0, x)
    assert secs and e.play("a", x, 1.0, after=("a", secs)) is not None
    assert e.state("a")[0] < 0.01
    run(e, 1.2)
    assert len(e.voices) == 1 and e.voices[0].progress() == pytest.approx(0.3, abs=0.02)


def test_seeking_near_its_end_as_it_fades_in_and_on_to_a_third():
    e = engine_with("main")
    fading(e, first=9.0, then=9.0, secs=3.0)
    run(e, 0.3)
    e.seek("b", 0.9)
    run(e, 0.1)
    c = song(9, 1)
    secs = e.fade_into("b", 3.0, c)
    assert secs and e.play("c", c, 1.0, after=("b", secs)) is not None
    assert {v.into for v in e.voices} == {None, "c"}
    e.stop("c")   # all three
    assert np.all(run(e, 0.2)[int(0.05 * SR):] == 0)


def test_the_next_one_not_playing_leaves_the_song_alone():
    e = engine_with("main")
    e.play("a", song(4, 0), 1.0)
    run(e, 3.1)
    e.lock_sounds(["b"])
    assert e.play("b", song(4, 1), 1.0, after=("a", 0.9)) is None
    assert set(e.playing()) == {"a"} and np.allclose(run(e, 0.85)[:, 0], 1.0, atol=1e-3)


def test_straight_into_the_mic_fades_the_same():
    e = engine_with("main")
    e.main_direct = True
    fading(e)
    y = run(e, 1.5)
    loud = np.sqrt((y ** 2).sum(1))
    assert loud.min() > 0.95 and loud.max() < 1.05 and steady(y)
    assert np.all(y[SR:, 0] == 0)
