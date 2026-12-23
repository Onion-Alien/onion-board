"""Edit sound's Cut out: a part dragged out on the waveform (Simple's small one or
Advanced's big one) is taken out of what plays, and the sound plays straight on from
one side of it to the other (its joined splices)."""
import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from engine.dsp import soundfx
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
def test_a_cut_compacts_and_shows_a_clickable_tag(qapp, big):
    w = _wave(big)
    base_h = w.minimumHeight()
    w.selection = (50.0, 70.0)
    w.cut_out()
    assert w.cut_view() and w._view_len() == pytest.approx(100.0)
    assert w._x(50.0) == pytest.approx(w._x(70.0), abs=1e-6)
    assert w._gap_xs(0.0, 800.0) == []
    assert w.minimumHeight() == base_h + 24
    tags = w._cut_tags()
    assert len(tags) == 1 and tags[0][0] == 0 and tags[0][2] == (50.0, 70.0)
    asked = []
    w.gap_menu_asked.connect(lambda g, pos: asked.append((g, pos)))
    center = tags[0][3].center().toPoint()
    QTest.mouseClick(w, LEFT, NO, center)
    assert len(asked) == 1 and asked[0][0] == 0
    assert w.joined and w.splices == [[0.0, 50.0], [70.0, L]]   # menu picks action


@pytest.mark.parametrize("big", [False, True])
def test_tag_menu_restores_and_asks_delete(qapp, big):
    t = TrimPanel(np.full(200, 0.5, np.float32), L)
    t.set_big(big)
    t.resize(800, 180 if big else 100)
    w = t.wave
    w.selection = (50.0, 70.0)
    w.cut_out()
    w.selection = (90.0, 100.0)
    w.cut_out()
    assert len(w._cut_tags()) == 2
    deleted = []
    t.delete_cut_asked.connect(lambda a, b: deleted.append((a, b)))
    first_rect = w._cut_tags()[0][3]
    QTest.mouseClick(w, LEFT, NO, first_rect.center().toPoint())
    assert t._cut_menu is not None
    actions = [a for a in t._cut_menu.actions() if not a.isSeparator()]
    assert [a.text() for a in actions] == ["Restore", "Delete from file…"]
    actions[1].trigger()
    assert deleted == [(50.0, 70.0)]
    t._cut_menu.close()
    actions[0].trigger()
    assert w.joined and w.splices == [[0.0, 90.0], [100.0, L]]
    assert len(w._cut_tags()) == 1
    rect = w._cut_tags()[0][3]
    QTest.mouseClick(w, LEFT, NO, rect.center().toPoint())
    t._cut_menu.actions()[0].trigger()
    assert not w.joined and not w.splices and (w.start, w.end) == (0.0, L)
    assert w._cut_tags() == []


def test_close_cut_tags_do_not_overlap(qapp):
    w = _wave(True)
    for span in ((40.0, 42.0), (42.5, 44.5), (45.0, 47.0)):
        w.selection = span
        w.cut_out()
    tags = w._cut_tags()
    assert len(tags) == 3
    rects = [r for *_rest, r in tags]
    for a, b in zip(rects, rects[1:]):
        assert a.right() < b.left()


def test_drop_span_shifts_and_merges_plain_cuts():
    # middle cut removed: adjacent plain parts merge, later cut shifts left
    fx = {"speed": 1.25, "splices": [[0.0, 2.0], [4.0, 7.0], [8.0, 10.0]], "joined": True}
    got = soundfx.drop_span(fx, 10.0, 2.0, 4.0)
    assert got["speed"] == 1.25
    assert got["joined"] and got["splices"] == [[0.0, 5.0], [6.0, 8.0]]
    # removing the last cut restores an untrimmed sound
    got2 = soundfx.drop_span(got, 8.0, 5.0, 6.0)
    assert not got2["joined"] and got2["splices"] == []
    assert got2["start"] == 0.0 and got2["end"] == 0.0 and got2["speed"] == 1.25
    # start cut removed: remaining cut shifts left
    fx_start = {"splices": [[2.0, 5.0], [6.0, 10.0]], "joined": True}
    got_start = soundfx.drop_span(fx_start, 10.0, 0.0, 2.0)
    assert got_start["joined"] and got_start["splices"] == [[0.0, 3.0], [4.0, 8.0]]
    # named splices keep their names aligned and do not merge across a deleted gap
    fx_named = {"splices": [[0.0, 2.0], [4.0, 7.0], [8.0, 10.0]],
                "names": ["Intro", "", "Outro"], "joined": True}
    got_named = soundfx.drop_span(fx_named, 10.0, 2.0, 4.0)
    assert got_named["splices"] == [[0.0, 2.0], [2.0, 5.0], [6.0, 8.0]]
    assert got_named["names"] == ["Intro", "", "Outro"]
    # deleting the only named segment clears names when returning to untrimmed
    fx_one_named = {"splices": [[0.0, 2.0], [4.0, 6.0]], "names": ["", ""], "joined": True}
    got_plain = soundfx.drop_span(fx_one_named, 6.0, 2.0, 4.0)
    assert not got_plain["joined"] and got_plain["splices"] == [] and got_plain["names"] == []


def test_locked_waveform_refuses_cut_tag_clicks_and_zero_length_columns(qapp):
    w = _wave(True)
    w.selection = (50.0, 70.0)
    w.cut_out()
    asked, refused = [], []
    w.gap_menu_asked.connect(lambda g, pos: asked.append((g, pos)))
    w.refused.connect(lambda: refused.append(True))
    w.set_locked(True)
    center = w._cut_tags()[0][3].center().toPoint()
    QTest.mouseClick(w, LEFT, NO, center)
    assert asked == [] and refused == [True]
    t = TrimPanel(np.full(200, 0.5, np.float32), L)
    t.wave.selection = (50.0, 70.0)
    t.wave.cut_out()
    t.set_locked(True)
    t._open_cut_menu(0, QPoint(0, 0))
    assert t._cut_menu is None
    w_zero = Waveform(np.full(10, 0.5, np.float32), 0.0)
    cols, mids = w_zero._compacted_columns(np.full(10, 0.5, np.float32), 10, 0.0, 1.0)
    assert len(cols) == 10 and len(mids) == 10 and not np.any(cols)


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


@pytest.mark.parametrize("big", [False, True])
@pytest.mark.parametrize("cut, gap_key", [((0.0, 20.0), Waveform.GAP_START),
                                           ((100.0, L), Waveform.GAP_END)])
def test_a_cut_at_the_start_or_end_gets_an_edge_tag(qapp, big, cut, gap_key):
    w = _wave(big)
    w.selection = cut
    w.cut_out()
    assert w.joined and len(w.splices) == 1
    tags = w._cut_tags()
    assert len(tags) == 1 and tags[0][0] == gap_key
    w.rejoin(gap_key)
    assert not w.splices and not w.joined
    assert (w.start, w.end) == (0.0, L)


@pytest.mark.parametrize("big", [False, True])
def test_cuts_at_both_ends_and_the_middle_all_go_back(qapp, big):
    w = _wave(big)
    for span in ((0.0, 10.0), (50.0, 60.0), (110.0, L)):
        w.selection = span
        w.cut_out()
    assert w.splices == [[10.0, 50.0], [60.0, 110.0]]
    assert [g for g, *_ in w._cut_tags()] == [Waveform.GAP_START, 0, Waveform.GAP_END]
    w.rejoin(Waveform.GAP_START)
    assert w.splices == [[0.0, 50.0], [60.0, 110.0]] and w.joined
    w.rejoin(Waveform.GAP_END)
    assert w.splices == [[0.0, 50.0], [60.0, L]] and w.joined
    w.rejoin(0)
    assert not w.splices and not w.joined and (w.start, w.end) == (0.0, L)


def test_a_plain_trim_end_is_put_back_with_a_click(qapp):
    w = _wave(False)
    w.set_range(10.0, 100.0)
    _click(w, 5.0)
    assert (w.start, w.end) == (0.0, 100.0)
    _click(w, 110.0)
    assert (w.start, w.end) == (0.0, L)


def test_the_start_handle_still_drags_inward_after_a_start_cut(qapp):
    w = _wave(False)
    w.selection = (0.0, 20.0)
    w.cut_out()
    assert w._x(20.0) == pytest.approx(w._area()[0])
    # drag inward from 20 -> 30 in source time (pointer stays 1:1 during drag)
    y = w.height() // 2 + 12
    QTest.mousePress(w, LEFT, NO, QPoint(round(w._x(20.0)), y))
    QTest.mouseMove(w, QPoint(round(w._x(25.0)), y))
    QTest.mouseMove(w, QPoint(round(w._x(30.0)), y))
    QTest.mouseRelease(w, LEFT, NO, QPoint(round(w._x(30.0)), y))
    assert w.joined and w.splices[0][0] == pytest.approx(30.0, abs=1.0)
    assert w._x(w.splices[0][0]) == pytest.approx(w._area()[0])


def test_keep_all_takes_plain_cuts_away(qapp):
    p = TrimPanel(np.full(200, 0.5, np.float32), L)
    w = p.wave
    for span in ((0.0, 10.0), (50.0, 60.0)):
        w.selection = span
        w.cut_out()
    p._keep_all()
    assert not w.splices and not w.joined and p.values() == (0.0, 0.0)
