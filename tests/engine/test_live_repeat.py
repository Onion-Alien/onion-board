"""The player's Repeat (the loop button by the speed): the song playing loops until it's
stopped; off, it ends at the end of the time round it's on."""
import numpy as np
import pytest

from engine.playback.engine import SR
from tests.engine.test_engine import engine_with
from enginemix import mix
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


def dc(seconds=0.05, level=0.5):
    return np.full((int(seconds * SR), 2), level, np.float32)


def run(e, blocks, n=480):
    out = np.zeros((n, 2), np.float32)
    got = []
    for _ in range(blocks):
        mix(e, "main", out, n)
        got.append(out[:, 0].copy())
    return np.concatenate(got)


def test_a_swap_can_make_a_playing_sound_loop_and_end_again():
    e = engine_with("main")
    e.play("a", dc(), 1.0)
    run(e, 1)
    assert e.swap("a", dc(), loop=True)
    y = run(e, 30)                      # 0.3 s: six times as long as the sound
    assert np.all(y[-480:] > 0.4)       # still playing
    assert "a" in e.playing()
    assert e.swap("a", dc(), loop=False)
    run(e, 30)
    assert "a" not in e.playing()       # ended at its end, no stop needed


def test_a_swap_keeps_the_loop_it_had_when_not_told():
    e = engine_with("main")
    e.play("a", dc(), 1.0, loop=True)
    run(e, 1)
    assert e.swap("a", dc())
    run(e, 30)
    assert "a" in e.playing()


@pytest.mark.parametrize("what", ["sounds", "radio", "apps"])
def test_live_controls_have_no_repeat_box(qapp, what):
    """Repeat moved to the player bar, by the speed (MainWindow.btn_repeat)."""
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton(what, inline=True)
    assert not hasattr(b, "repeat") and not hasattr(b, "repeat_changed")


def test_the_repeat_button_loops_the_sound_playing_and_its_replays(main_window, monkeypatch):  # noqa: F811
    w = main_window
    w.audio["s0"] = dc()
    played, swapped = [], []
    monkeypatch.setattr(w.engine, "play",
                        lambda sid, data, gain, **kw: played.append((sid, kw["loop"])))
    monkeypatch.setattr(w.engine, "swap",
                        lambda sid, data, at=None, loop=None: swapped.append((sid, loop)))
    monkeypatch.setattr(w.engine, "playing", lambda: {"s0": (0.5, False)})
    w.playctl.select("s0")
    w.btn_repeat.click()                          # the button reaches the player
    assert w.playctl.repeat and swapped == [("s0", True)]
    w.playctl.play("s0", now=True)                # the same song again: still looping
    assert played == [("s0", True)]
    w.btn_repeat.click()
    assert not w.playctl.repeat and swapped[-1] == ("s0", False)
    w.playctl.play("s0", now=True)
    assert played[-1] == ("s0", False)


def test_a_pad_set_to_loop_is_left_looping(main_window, monkeypatch):  # noqa: F811
    w = main_window
    w.audio["s0"] = dc()
    w.meta("s0").loop = True
    swapped = []
    monkeypatch.setattr(w.engine, "swap", lambda sid, data, at=None, loop=None:
                        swapped.append(sid))
    monkeypatch.setattr(w.engine, "playing", lambda: {"s0": (0.5, False)})
    w.playctl.set_repeat(True)
    w.playctl.set_repeat(False)
    assert swapped == []
