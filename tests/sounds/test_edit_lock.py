"""Splice names and Edit sound's Lock: a name follows its splice, changes nothing that
plays, and while the sound is locked nothing in the editor changes it."""
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from engine.dsp import soundfx
from soundboard.features.sounds.editor import effectspanel
from soundboard.features.sounds.editor.dialogs import EditDialog
from soundboard.ui.kit.dialogs import modalframe
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

LEFT, NO = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier


@pytest.fixture(autouse=True)
def _long_sound(monkeypatch):
    """A 10 s sound: the test board's are too short for splices."""
    monkeypatch.setattr(effectspanel, "original_length", lambda meta: 10.0)


def _dialog(w, advanced=True, **kw):
    d = EditDialog(w.meta("s0"), w.hotkeys, lambda *a: "playing", w, advanced=advanced, **kw)
    d.show()
    return d


def _named(d):
    """Three splices, the middle one named."""
    L = d.effects.trim.wave.length
    d.effects.trim.load(soundfx.clean({
        "splices": [[L * .1, L * .2], [L * .4, L * .6], [L * .7, L * .8]],
        "names": ["", "Drop", ""]}))
    d._remember()
    return d.effects.trim.wave


def _at(wave, t, y=0.5):
    return QPointF(wave._x(t), wave.height() * y).toPoint()


# ------------------------------------------------------------------ names
def test_names_are_cleaned_and_change_nothing_that_plays():
    fx = {"splices": [[1, 2], [3, 4]], "joined": True, "names": ["  My \n drop ", 7, "x"]}
    f = soundfx.clean(fx)
    assert f["names"] == ["My drop", "7"]
    assert soundfx.key(fx) == soundfx.key({**fx, "names": []})
    assert soundfx.clean({"names": ["x"]})["names"] == []
    assert soundfx.clean({**fx, "names": ["", ""]})["names"] == []
    assert len(soundfx.clean({**fx, "names": ["w" * 90]})["names"][0]) == 40
    assert soundfx.splice_alone(fx, 0)["names"] == ["My drop"]


def test_a_name_follows_its_splice(window):  # noqa: F811
    d = _dialog(window)
    wave = _named(d)
    assert [wave.title(i) for i in range(3)] == ["Splice 1", "Drop", "Splice 3"]
    wave.remove_splice(0)
    assert wave.names == ["Drop", ""] and d.effects.fx()["names"] == ["Drop", ""]
    d._flush()
    d.undo()
    assert d.effects.trim.wave.names == ["", "Drop", ""]
    d.close()


def test_rename_from_the_list_and_back_to_its_number(window, monkeypatch):  # noqa: F811
    d = _dialog(window)
    wave = _named(d)
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: "Intro")
    d.adv.splice_list._row_widgets[0].findChildren(QPushButton)[0].click()
    assert wave.names == ["Intro", "Drop", ""]
    wave.pick(1)
    assert "<b>Drop</b>" in d.adv.part_text.text()
    d.adv.part_name.click()                       # the banner's own button
    assert wave.names[1] == "Intro" and "<b>Intro</b>" in d.adv.part_text.text()
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: "Splice 2")
    d.adv.splices.rename(1)
    assert wave.names[1] == ""
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: None)   # Cancel
    d.adv.splices.rename(0)
    assert wave.names[0] == "Intro"
    wave.rename_splice(0, "<b>x</b>")
    wave.pick(0)
    assert "&lt;b&gt;x" in d.adv.part_text.text()
    d.close()


def test_cutting_a_named_splice_keeps_its_name_on_both_halves(window):  # noqa: F811
    d = _dialog(window)
    wave = _named(d)
    L = wave.length
    d.effects.trim.set_joined(True)
    wave.selection = [L * .48, L * .52]
    wave.cut_out()
    assert wave.names == ["", "Drop", "Drop", ""] and len(wave.splices) == 4
    assert not wave.cut_view()      # (a named one is a splice, not just a cut)
    d.close()


# ------------------------------------------------------------------ lock
def test_locked_nothing_on_the_waveform_changes(window):  # noqa: F811
    d = _dialog(window)
    wave = _named(d)
    before, steps = d._snap(), len(d._history)
    asked = []
    wave.refused.connect(lambda: asked.append(1))
    d.btn_lock.click()
    L = wave.length
    for a, b in ((.4, .3), (.02, .05), (0, .3), (.25, .35)):   # an edge, a range, the start
        QTest.mousePress(wave, LEFT, NO, _at(wave, L * a))
        QTest.mouseMove(wave, _at(wave, L * b))
        QTest.mouseRelease(wave, LEFT, NO, _at(wave, L * b))
    assert asked and wave.selection is None
    d.effects.trim._show_range()
    wave.make_splice()
    wave.rename_splice(1, "No")
    d.undo()
    d.redo()
    d._flush()
    assert d._snap() == before and len(d._history) == steps
    QTest.mouseClick(wave, LEFT, NO, _at(wave, L * .5))    # a splice can still be looked at
    assert wave.selected == 1
    d.btn_lock.click()
    assert not d.locked
    wave.rename_splice(1, "Yes")
    assert wave.names[1] == "Yes"
    d.close()


def test_locked_greys_what_changes_the_sound_in_both_views(window):  # noqa: F811
    d = _dialog(window)
    _named(d)
    d.btn_lock.click()
    adv, eff = d.adv, d.effects
    off = [adv.name, adv.hk, adv.fades, eff.speed, eff.volume, eff.boost, eff.fx_page,
           eff.eq_page, eff.add_effect, d.btn_reset, adv.btn_undo,
           adv.part_name, eff.trim.box_start]
    assert not any(w.isEnabled() for w in off)
    on = [d.btn_preview, d.btn_save, d.btn_cancel, d.btn_history, d.btn_lock, adv.switch,
          adv.btn_in, adv.nav, eff.trim.wave]
    assert all(w.isEnabled() for w in on)
    assert adv.splice_list.combine.isHidden()
    row = adv.splice_list._row_widgets[0].findChildren(QPushButton)
    assert [b.isEnabled() for b in row] == [False, True, True, True, False]
    d.set_advanced(False)
    assert not any(w.isEnabled() for w in (d.name, d.hk_btn, d.mode, d.loop, eff.speed,
                                           eff.knob_slot, d.summary, d.btn_reset))
    assert d.btn_lock.isEnabled() and d.btn_lock.text() == ""
    assert "Locked" in d.fx_note.text() and not d.fx_note.isHidden()
    d.btn_lock.click()
    assert all(w.isEnabled() for w in (d.name, d.hk_btn, eff.speed, d.summary))
    d.set_advanced(True)
    assert adv.name.isEnabled() and adv.fades.isEnabled()
    d.close()


def test_the_lock_is_remembered_even_on_cancel(window):  # noqa: F811
    m = window.meta("s0")
    d = window.editctl.edit("s0") or window.editctl._editors["s0"]
    d.btn_lock.click()
    assert m.edit_locked
    d.reject()
    d = window.editctl.edit("s0") or window.editctl._editors["s0"]
    assert d.locked and not d.name.isEnabled()
    d.load(window.meta("s1"))                       # another sound has its own lock
    assert not d.locked and d.name.isEnabled()
    d.close()


def test_a_copy_of_a_locked_sound_isnt_locked(window):  # noqa: F811
    from soundboard.sounds.library import duplicate
    m = window.meta("s0")
    m.edit_locked = True
    assert not duplicate(m, "Copy").edit_locked
