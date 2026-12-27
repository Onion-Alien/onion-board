"""The dial page edits the same real effects, preview and undo stack as Advanced."""
import numpy as np
import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QWidget

from engine.dsp import voicefx
from soundboard.core.reports import usage
from soundboard.features.voice.effects.voicefxpanel import VoiceFxPanel
from soundboard.voices import savedvoices


@pytest.fixture
def panel(qapp):
    p = VoiceFxPanel({})
    p.begin_make()
    p.dlg.resize(960, 800)
    qapp.processEvents()
    yield p
    p.dlg.close()
    p.deleteLater()
    qapp.processEvents()


def test_starter_is_one_edit_and_does_not_erase_the_previous_voice(panel, qapp, monkeypatch):
    editor = panel.advanced_editor
    dials = editor.dials
    used = []
    monkeypatch.setattr(usage, "used", used.append)
    monkeypatch.setattr(usage, "used_once", used.append)
    assert dials.isVisible() and not editor.library.isVisible()
    panel.mix_in("Robot")
    panel._flush()
    before = panel.spec()["effects"]
    QTest.mouseClick(dials.starters[-1], Qt.MouseButton.LeftButton)
    assert not panel.layers() and dials.starters[-1].isChecked()
    assert panel.rows["pitch"].state()["semitones"] == -6
    assert panel.rows["growl"].state()["amount"] == pytest.approx(.7)
    assert not editor.settings_card.isVisible()
    panel.undo()
    assert panel.spec()["effects"] == before
    panel.redo()
    dial = dials.controls[0].dial
    QTest.mousePress(dial, Qt.MouseButton.LeftButton, pos=QPoint(50, 68))
    QTest.mouseMove(dial, QPoint(50, 48))
    QTest.mouseRelease(dial, Qt.MouseButton.LeftButton, pos=QPoint(50, 48))
    qapp.processEvents()
    assert panel.rows["pitch"].state()["semitones"] > -6
    assert "voice-edit-starter" in used and "voice-edit-dial" in used
    assert not dials.starters[-1].isChecked()
    QTest.mouseDClick(dial, Qt.MouseButton.LeftButton)
    pitch = panel.rows["pitch"].state()
    assert pitch["semitones"] == 0 and pitch["size"] == 5 and pitch["on"]
    QTest.mouseDClick(dials.controls[1].dial, Qt.MouseButton.LeftButton)
    assert not panel.rows["pitch"].chk.isChecked()


def test_effect_chips_and_both_modes_follow_a_turn(panel, qapp):
    editor = panel.advanced_editor
    echo = editor.dials.controls[4].dial
    echo.setValue(42)
    qapp.processEvents()
    assert panel.rows["echo"].state()["mix"] == pytest.approx(.42)
    chip = editor.chips.itemAt(0).widget()
    QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
    assert editor.selected == "echo" and editor.settings_card.isVisible()
    editor.collapse.click()
    assert editor.summary.isVisible()
    panel.editor_modes.setCurrentIndex(1)
    assert editor.selected == "echo" and not editor.library.isVisible()
    editor.rotaries["mix"].setValue(110)
    qapp.processEvents()
    assert editor.controls["mix"][1].value() == pytest.approx(55)
    editor.controls["delay"][1].setValue(420)
    panel.editor_modes.setCurrentIndex(0)
    assert echo.value() == 55
    echo.setValue(0)
    assert not panel.rows["echo"].chk.isChecked()
    echo.setValue(20)
    assert panel.rows["echo"].state()["delay"] == 420


def test_blend_and_level_reach_the_rendered_output(panel):
    blend, level = panel.advanced_editor.dials.faders
    panel.advanced_editor.dials.controls[4].dial.setValue(50)
    blend.slider.setValue(0)
    level.slider.setValue(36)  # -24 dB + 36 half-dB steps
    chain = voicefx.VoiceChain()
    chain.configure(panel.chain_spec())
    samples = np.full(24000, .05, np.float32)
    assert np.allclose(chain.render(samples, 48000), samples * 10 ** (-6 / 20))
    blend.slider.setValue(blend.slider.maximum())
    level.slider.setValue(48)
    assert not panel.rows["voice_output"].chk.isChecked()


def test_a_dial_leaves_out_what_a_switched_off_pitch_kept(panel):
    """The dials read "no change" while Pitch is off, so turning one changes only that."""
    pitch, size = (c.dial for c in panel.advanced_editor.dials.controls[:2])
    row = panel.rows["pitch"]
    for kept in ({"on": False, "semitones": 7, "tune": 1, "natural": 1},
                 {"on": True, "semitones": 7, "mix": 0, "natural": 1}):
        row.load(kept)
        panel.advanced_editor.sync()
        assert pitch.value() == size.value() == 0
        size.setValue(4)
        cfg = row.state()
        assert cfg["on"] and cfg["size"] == 2 and cfg["mix"] == 1
        assert cfg["semitones"] == cfg["tune"] == 0 and cfg["natural"] == 1


def test_double_click_resets_a_value_between_two_steps(panel, qapp):
    editor = panel.advanced_editor
    row = panel.rows["pitch"]
    row.load({"on": True, "semitones": .2, "size": 3})
    editor.sync()
    dial = editor.dials.controls[0]
    assert dial.dial.value() == 0 and dial.readout.text() == "+0.2 st"
    QTest.mouseDClick(dial.dial, Qt.MouseButton.LeftButton)
    assert row.state()["semitones"] == 0 and row.state()["size"] == 3
    row.load({"on": True, "semitones": .2, "size": 3})
    panel.editor_modes.setCurrentIndex(1)
    qapp.processEvents()
    QTest.mouseDClick(editor.rotaries["semitones"], Qt.MouseButton.LeftButton)
    assert row.state()["semitones"] == 0 and row.state()["size"] == 3


def test_a_mixed_in_voices_dial_shows_how_much_of_it_you_hear(panel, qapp):
    editor = panel.advanced_editor
    panel.mix_in("Robot")
    panel.editor_modes.setCurrentIndex(1)
    editor.show_layer(0)
    dial = editor.rotaries["amount"]
    assert dial.value() == dial.maximum()
    dial.setValue(dial.maximum() // 2)
    qapp.processEvents()
    assert panel.layers()[0]["amount"] == pytest.approx(.5)
    assert editor.controls["amount"][1].value() == pytest.approx(50)


def test_a_starter_is_picked_only_while_the_voice_is_exactly_it(panel):
    dials = panel.advanced_editor.dials
    robot = next(b for b in dials.starters if b.name == "Robot")
    QTest.mouseClick(robot, Qt.MouseButton.LeftButton)
    assert robot.isChecked() and not robot.hasFocus()
    QTest.mouseClick(robot, Qt.MouseButton.LeftButton)   # again: still that voice
    assert robot.isChecked()
    panel._mix["order"] = ["reverb", "robot", "compressor"]
    panel.layers_changed()
    panel.advanced_editor.sync()
    assert not robot.isChecked()


def test_edit_voice_opens_on_the_dials_not_the_last_effect(panel):
    editor = panel.advanced_editor
    editor.dials.controls[4].dial.setValue(40)
    editor.sync()
    editor.chips.itemAt(0).widget().click()
    assert editor.selected == "echo"
    panel.dlg.close()
    panel.pick("Chipmunk")
    panel.open_tweak()
    assert editor.selected == "" and editor.summary.isVisible()
    assert not editor.settings_card.isVisible()
    assert ("fx", "echo") not in editor._keys()


def test_a_starter_never_changes_the_live_voice_while_another_is_edited(panel):
    panel.dlg.close()
    panel.pick("Chipmunk")
    live = panel.spec()["effects"]
    panel.edit_voice("Ghost")
    panel.advanced_editor.dials.starters[-1].click()
    assert panel.spec()["effects"] == live
    panel.dlg.close()
    assert panel.preset == "Chipmunk" and panel.spec()["effects"] == live


def test_a_starter_keeps_the_background(panel):
    row = panel.rows["backdrop"]
    row.load({**row.state(), "on": True})
    kept = row.state()
    panel.advanced_editor.dials.starters[0].click()
    assert row.state() == kept


def test_edit_voice_shows_nothing_as_a_window_of_its_own(qapp):
    # with a voice in Recently deleted, its button was shown before it was in its row
    store = savedvoices.Store()
    store.put("Gone", {"echo": {"on": True}})
    store.remove("Gone")

    class Spy(QObject):
        shown: list[str] = []

        def eventFilter(self, obj, event):
            if (event.type() == QEvent.Type.Show and isinstance(obj, QWidget)
                    and obj.isWindow() and not isinstance(obj, QDialog)):
                self.shown.append(f"{type(obj).__name__} {obj.objectName()!r}")
            return False

    spy = Spy()
    qapp.installEventFilter(spy)
    p = VoiceFxPanel({}, store)
    try:
        p.begin_make()
        qapp.processEvents()
        assert p.btn_bin.isVisible()
        editor = p.advanced_editor
        QTest.mouseClick(editor.dials.starters[-1], Qt.MouseButton.LeftButton)
        for key in list(editor._chips):   # each effect's own settings, both ways
            for mode in (1, 0):
                p.editor_modes.setCurrentIndex(mode)
                editor._details(key)
                qapp.processEvents()
        editor.overview()
        qapp.processEvents()
    finally:
        qapp.removeEventFilter(spy)
        p.dlg.close()
        p.deleteLater()
        qapp.processEvents()
    assert spy.shown == []
