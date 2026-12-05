"""Live controls' Repeat: the sound playing now (and the ones played while it's on) loops
until it's stopped; off, it ends at the end of the time round it's on."""
import numpy as np
import pytest

from soundboard.audio.engine import SR
from tests.test_engine import engine_with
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


def test_repeat_is_a_tick_box_beside_redline_that_moves_nothing(qapp):
    from PySide6.QtWidgets import QCheckBox

    from soundboard.ui.sounds.speedpitch import SpeedPitchButton
    b = SpeedPitchButton("sounds", inline=True)
    b.pop.resize(900, 700)
    b.pop.show()
    qapp.processEvents()
    told = []
    b.repeat_changed.connect(told.append)
    assert isinstance(b.repeat, QCheckBox) and not b.repeat.isChecked()
    # one row with Redline: the card is no taller for it
    assert abs(b.repeat.mapTo(b.pop, b.repeat.rect().topLeft()).y()
               - b.redline.mapTo(b.pop, b.redline.rect().topLeft()).y()) <= 2
    before = b.pop.sizeHint().height()
    b.repeat.click()
    b.repeat.click()
    qapp.processEvents()
    assert told == [True, False]
    assert b.pop.sizeHint().height() == before
    b.pop.hide()


@pytest.mark.parametrize("what", ["radio", "apps"])
def test_a_live_stream_has_no_repeat(qapp, what):
    from soundboard.ui.sounds.speedpitch import SpeedPitchButton
    b = SpeedPitchButton(what, inline=True)
    b.pop.show()
    qapp.processEvents()
    assert not b.repeat.isVisible()
    b.pop.hide()


def test_repeat_loops_the_sound_playing_and_the_next_ones(main_window, monkeypatch):  # noqa: F811
    w = main_window
    w.audio["s0"] = dc()
    played, swapped = [], []
    monkeypatch.setattr(w.engine, "play",
                        lambda sid, data, gain, **kw: played.append((sid, kw["loop"])))
    monkeypatch.setattr(w.engine, "swap",
                        lambda sid, data, at=None, loop=None: swapped.append((sid, loop)))
    monkeypatch.setattr(w.engine, "playing", lambda: {"s0": (0.5, False)})
    w.speed_btn.repeat.setChecked(True)          # the tick box reaches the player
    assert w.playctl.repeat and swapped == [("s0", True)]
    w.playctl.play("s0", now=True)
    assert played == [("s0", True)]
    w.speed_btn.repeat.setChecked(False)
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
