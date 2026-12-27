"""Level meter colours stay stable around their warning thresholds."""
import pytest

from soundboard.ui.kit.widgets import Meter


GREEN, YELLOW, RED = "#13ce66", "#ffb020", "#ff4d4f"


@pytest.mark.parametrize("levels, colours", [
    ([-12, -9, -9.1, -8.9, -10.99, -11, -11.01],
     [GREEN, YELLOW, YELLOW, YELLOW, YELLOW, YELLOW, GREEN]),
    ([-9, -2, -2.1, -1.9, -3.49, -3.5, -3.51],
     [YELLOW, RED, RED, RED, RED, RED, YELLOW]),
    ([-20, 0, -20, -2, -10, -12],
     [GREEN, RED, GREEN, RED, YELLOW, GREEN]),
])
def test_meter_threshold_hysteresis(qapp, levels, colours):
    meter = Meter()
    meter.resize(300, 8)
    for db, colour in zip(levels, colours):
        meter.set_level(10 ** (db / 20))
        frac, actual = meter._bar()
        assert actual == colour
        assert frac == pytest.approx((db + 50) / 50)
        # Painting calls _bar again; it must retain the same state.
        image = meter.grab().toImage()
        assert image.pixelColor(10, 4).name() == colour


def test_hot_override_tracks_underlying_level_and_silence_resets(qapp):
    meter = Meter()
    meter.hot = True
    meter.set_level(10 ** (-9 / 20))
    assert meter._bar()[1] == RED
    meter.hot = False
    assert meter._bar()[1] == YELLOW
    meter.set_level(1)
    meter.set_level(0)
    assert meter._bar() == (0, GREEN)
    meter.set_level(10 ** (-10 / 20))
    assert meter._bar()[1] == GREEN


def test_meter_colours_are_independent(qapp):
    first, second = Meter(), Meter()
    first.set_level(1)
    second.set_level(10 ** (-10 / 20))
    assert first._bar()[1] == RED
    assert second._bar()[1] == GREEN


def test_meter_tops_out_at_its_ceiling(qapp):
    """What others hear is held at the send limiter's ceiling: that's full and red."""
    from engine.dsp.sendfx import CEILING_DB
    meter = Meter()
    meter.top_db = CEILING_DB
    meter.set_level(10 ** (CEILING_DB / 20))
    assert meter._bar() == (pytest.approx(1.0), RED)
    meter.set_level(10 ** ((CEILING_DB - 9) / 20))
    assert meter._bar()[1] == YELLOW


def test_moving_bar_repaints_only_the_strip_it_moved_over(qapp):
    """The meter isn't opaque: a repaint of all of it repaints the window behind it
    too. A bar that only moves marks the strip between its old and new end (plus the
    rounded end); a new colour marks all of it."""
    meter = Meter()
    meter.resize(200, 8)
    calls = []
    meter.update = lambda *a: calls.append(a)
    db = lambda frac: 10 ** ((frac * 50 - 50) / 20)   # level for a bar fraction
    meter.set_level(db(0.30))          # first level: all of it
    assert calls == [()]
    calls.clear()
    meter.set_level(db(0.35))          # green, 60 -> 70 px
    assert calls == [(56, 0, 18, 8)]
    calls.clear()
    meter.set_level(db(0.20))          # back down, 70 -> 40 px
    assert calls == [(36, 0, 38, 8)]
    calls.clear()
    meter.set_level(db(0.20))          # no change: nothing
    assert calls == []
    meter.set_level(0)                 # silence: the bar's gone, a strip again
    assert calls == [(-4, 0, 48, 8)]
    calls.clear()
    meter.set_level(db(0.20))          # back from silence
    assert calls == [(-4, 0, 48, 8)]
    calls.clear()
    meter.set_level(db(0.90))          # yellow now: all of it
    assert calls == [()]


def test_a_segmented_meter_repaints_only_when_a_segment_changes(qapp):
    meter = Meter()
    meter.segmented = True
    meter.resize(200, 8)   # 40 segments
    db = lambda frac: 10 ** ((frac * 50 - 50) / 20)
    meter.set_level(db(0.30))   # 12 of them
    img = meter.grab().toImage()
    lit = [i for i in range(40) if img.pixelColor(i * 5 + 1, 4).name() == GREEN]
    assert lit == list(range(12))
    meter.set_level(db(0.30))   # (a grab sends a resize: the next level draws it all)
    calls = []
    meter.update = lambda *a: calls.append(a)
    meter.set_level(db(0.305))   # the same twelve
    assert calls == []
    meter.set_level(db(0.325))   # the thirteenth: it's inside what's drawn again
    (x, _y, w, _h), = calls
    assert x <= 60 and x + w >= 65


def test_level_dot_repaints_whole_and_only_when_its_look_changes(qapp):
    """The volume control's dot is a meter that paints a lit circle, not a bar: a
    strip would leave part of it stale, and how far the level went doesn't show."""
    from soundboard.ui.kit.panels.panelcontrols import _LevelDot
    dot = _LevelDot()
    calls = []
    dot.update = lambda *a: calls.append(a)
    dot.set_level(10 ** (-30 / 20))    # lit green
    dot.set_level(10 ** (-25 / 20))    # further, same look: nothing
    dot.set_level(10 ** (-20 / 20))
    assert calls == [()]
    dot.set_level(0)                   # off: all of it
    assert calls == [(), ()]
