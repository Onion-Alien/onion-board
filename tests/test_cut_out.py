"""Edit sound's Cut out: a part dragged out on the waveform (Simple's small one or
Advanced's big one) is taken out of what plays, and the sound plays straight on from
one side of it to the other (its joined splices)."""
import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from soundboard.audio import soundfx
from soundboard.features.sounds.editor.trim import TrimPanel
from soundboard.features.sounds.editor.waveform import Waveform

LEFT = Qt.MouseButton.LeftButton
NO = Qt.KeyboardModifier.NoModifier
L = 120.0


def _wave(big: bool) -> Waveform:
    w = Waveform(np.full(200, 0.5, np.float32), L)
    w.set_big(big)
    w.resize(800, 160 if big else 70)
    return w


def _drag(w: Waveform, a: float, b: float):
    y = w.height() // 2 + (20 if w.big else 0)
    QTest.mousePress(w, LEFT, NO, QPoint(round(w._x(a)), y))
    QTest.mouseMove(w, QPoint(round(w._x((a + b) / 2)), y))
    QTest.mouseRelease(w, LEFT, NO, QPoint(round(w._x(b)), y))


@pytest.mark.parametrize("big", [False, True])
def test_a_dragged_part_is_cut_out(qapp, big):
    w = _wave(big)
    _drag(w, 50.0, 70.0)
    assert w.selection == pytest.approx((50.0, 70.0), abs=0.5)
    w.cut_out()
    assert w.joined and w.selection is None
    assert w.splices == [[0.0, pytest.approx(50.0, abs=0.5)], [pytest.approx(70.0, abs=0.5), L]]


def test_cutting_again_keeps_the_earlier_cut(qapp):
    w = _wave(True)
    w.selection = (50.0, 70.0)
    w.cut_out()
    w.selection = (100.0, 110.0)
    w.cut_out()
    assert w.splices == [[0.0, 50.0], [70.0, 100.0], [110.0, L]] and w.joined
    w.selection = (55.0, 65.0)          # already cut: nothing changes
    assert w.cut_result() is None
    w.selection = (0.0, L)              # all of it: nothing would be left
    assert w.cut_result() is None


def test_the_trim_handles_are_kept(qapp):
    w = _wave(False)
    w.set_range(10.0, 100.0)
    w.selection = (50.0, 70.0)
    w.cut_out()
    assert w.splices == [[10.0, 50.0], [70.0, 100.0]]


def test_a_cut_split_keeps_its_own_settings_not_its_volume_line(qapp):
    w = _wave(True)
    w.set_splices([[0.0, 100.0]], True, [{"volume": 1.5, "speed": 1.2,
                                          "line": [[0, 0, 0], [1, 1, 0]], "fade_in": 1.0}])
    w.selection = (40.0, 60.0)
    w.cut_out()
    assert w.parts == [{"volume": 1.5, "speed": 1.2}] * 2


def test_marked_splices_block_it_on_the_big_one_only(qapp):
    big = _wave(True)
    big.set_splices([[10.0, 20.0]], False)
    big.selection = (50.0, 70.0)
    assert big.cut_result() is None     # Combine splices first: they're on show there
    small = _wave(False)
    small.set_splices([[10.0, 20.0]], False)
    small.selection = (50.0, 70.0)      # Simple doesn't show them: plain ones make way
    assert small.cut_result() == ([[0.0, 50.0], [70.0, L]], [{}, {}])


def test_the_panel_plays_without_the_cut_part(qapp):
    t = TrimPanel(np.full(200, 0.5, np.float32), L)
    t.set_big(False)
    t.resize(700, 140)
    assert t.cut_out.isVisibleTo(t) and not t.cut.isVisibleTo(t)
    assert not t.cut_out.isEnabled()    # nothing selected yet
    changed = []
    t.changed.connect(lambda: changed.append(1))
    t.wave.selection = (50.0, 70.0)
    t.wave.range_changed.emit()
    assert t.cut_out.isEnabled()
    t.cut_out.click()
    assert changed and not t.cut_out.isEnabled()
    fx = t.trim_fx()
    assert fx["joined"] and fx["splices"] == [[0.0, 50.0], [70.0, L]]
    assert "1:40" in t.info.text()      # plays 1:40.0 of 2:00.0
    x = np.zeros((int(L * soundfx.SR), 2), np.int16)
    assert len(soundfx.trim(x, fx)) == pytest.approx(100.0 * soundfx.SR, abs=2)
    t.set_big(True)                     # Advanced: Make splice beside it
    assert t.cut.isVisibleTo(t) and t.cut_out.isVisibleTo(t)


def test_simple_keeps_its_start_and_end_handles_after_a_cut(qapp):
    w = _wave(False)
    w.selection = (50.0, 70.0)
    w.cut_out()
    y = w.height() // 2
    QTest.mousePress(w, LEFT, NO, QPoint(round(w._x(0.0)), y))      # the start handle
    QTest.mouseMove(w, QPoint(round(w._x(10.0)), y))
    QTest.mouseRelease(w, LEFT, NO, QPoint(round(w._x(10.0)), y))
    QTest.mousePress(w, LEFT, NO, QPoint(round(w._x(L)), y))        # the end handle
    QTest.mouseMove(w, QPoint(round(w._x(110.0)), y))
    QTest.mouseRelease(w, LEFT, NO, QPoint(round(w._x(110.0)), y))
    near = lambda t: pytest.approx(t, abs=0.5)  # noqa: E731
    assert w.splices == [[near(10.0), 50.0], [70.0, near(110.0)]]
    assert w.joined and w.selection is None


def _click(w: Waveform, t: float):
    y = w.height() // 2 + (20 if w.big else 0)
    QTest.mouseClick(w, LEFT, NO, QPoint(round(w._x(t)), y))


@pytest.mark.parametrize("big", [False, True])
def test_after_a_cut_it_stays_one_sound_that_can_be_cut_again(qapp, big):
    w = _wave(big)
    _drag(w, 50.0, 70.0)
    w.cut_out()
    assert w.cut_view()
    _drag(w, 20.0, 30.0)                # inside what's left: selects, picks nothing
    assert w.selection == pytest.approx((20.0, 30.0), abs=0.5) and w.selected is None
    w.cut_out()
    assert len(w.splices) == 3 and w.cut_view()
    _click(w, 90.0)                     # a click on the sound: no splice gets picked
    assert w.selected is None


@pytest.mark.parametrize("big", [False, True])
def test_a_click_on_a_cut_puts_it_back(qapp, big):
    w = _wave(big)
    w.selection = (50.0, 70.0)
    w.cut_out()
    w.selection = (90.0, 100.0)
    w.cut_out()
    _click(w, 60.0)                     # the first cut: back
    assert w.joined and w.splices == [[0.0, 90.0], [100.0, L]]
    _click(w, 95.0)                     # the last one: one sound again, plainly trimmed
    assert not w.joined and not w.splices and (w.start, w.end) == (0.0, L)


def test_putting_back_keeps_the_trim(qapp):
    w = _wave(False)
    w.set_range(10.0, 100.0)
    w.selection = (50.0, 70.0)
    w.cut_out()
    w.rejoin(0)
    assert not w.joined and (w.start, w.end) == (10.0, 100.0)


def test_splices_with_effects_of_their_own_still_show_as_splices(qapp):
    w = _wave(True)
    w.set_splices([[0.0, 50.0], [70.0, L]], True, [{"speed": 1.2}, {}])
    assert not w.cut_view()
    _click(w, 25.0)
    assert w.selected == 0


def _click(w: Waveform, t: float):
    y = w.height() // 2 + (20 if w.big else 0)
    QTest.mouseClick(w, LEFT, NO, QPoint(round(w._x(t)), y))


@pytest.mark.parametrize("big", [False, True])
@pytest.mark.parametrize("cut, grey", [((0.0, 20.0), 10.0), ((100.0, L), 110.0)])
def test_a_cut_at_the_start_or_end_is_put_back_like_any_other(qapp, big, cut, grey):
    w = _wave(big)
    w.selection = cut
    w.cut_out()
    assert w.joined and len(w.splices) == 1
    _click(w, grey)                     # the grey part it left
    assert not w.splices and not w.joined
    assert (w.start, w.end) == (0.0, L)


@pytest.mark.parametrize("big", [False, True])
def test_cuts_at_both_ends_and_the_middle_all_go_back(qapp, big):
    w = _wave(big)
    for span in ((0.0, 10.0), (50.0, 60.0), (110.0, L)):
        w.selection = span
        w.cut_out()
    assert w.splices == [[10.0, 50.0], [60.0, 110.0]]
    _click(w, 5.0)
    assert w.splices == [[0.0, 50.0], [60.0, 110.0]] and w.joined
    _click(w, 115.0)
    assert w.splices == [[0.0, 50.0], [60.0, L]] and w.joined
    _click(w, 55.0)
    assert not w.splices and not w.joined and (w.start, w.end) == (0.0, L)


def test_a_plain_trim_end_is_put_back_with_a_click(qapp):
    w = _wave(False)
    w.set_range(10.0, 100.0)
    _click(w, 5.0)
    assert (w.start, w.end) == (0.0, 100.0)
    _click(w, 110.0)
    assert (w.start, w.end) == (0.0, L)


def test_the_handle_still_drags_beside_a_cut_at_the_start(qapp):
    w = _wave(False)
    w.selection = (0.0, 20.0)
    w.cut_out()
    _drag(w, 20.0, 8.0)                 # its handle (moved halfway), not the grey
    assert w.joined and w.splices[0][0] == pytest.approx(14.0, abs=1.0)


def test_keep_all_takes_plain_cuts_away(qapp):
    p = TrimPanel(np.full(200, 0.5, np.float32), L)
    w = p.wave
    for span in ((0.0, 10.0), (50.0, 60.0)):
        w.selection = span
        w.cut_out()
    p._keep_all()
    assert not w.splices and not w.joined and p.values() == (0.0, 0.0)
