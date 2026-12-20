"""The speed & pitch button and the volume control restyle only when their look
changes: each setStyleSheet re-polishes the widget (the button: its whole popup)."""
import pytest


@pytest.mark.parametrize("what", ["sounds", "apps", "radio"])
def test_live_popup_only_shows_speed_heading_for_sounds(qapp, what):
    from PySide6.QtWidgets import QLabel

    from soundboard.ui.kit.appearance import theme
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    theme.apply(qapp, "Dark")
    with theme.styled_after(qapp):
        button = SpeedPitchButton(what)
    try:
        for name in (None, "Light", "Dark"):
            if name:
                theme.apply(qapp, name)
            button._open()
            qapp.processEvents()
            assert button._mine_lab.font().weight() >= 600
            assert button._setups_lab.font().weight() >= 600
            visible = [w.text() for w in button.pop.findChildren(QLabel)
                       if w.isVisible()]
            assert visible.count("Pitch") == 1
            assert ("Speed & pitch" in visible) == button.has_speed
            button.pop.hide()
    finally:
        button.pop.close()
        button.deleteLater()


@pytest.mark.parametrize("what", ["sounds", "radio", "apps"])
def test_live_reset_has_a_large_target_and_clears_controls(qapp, what):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    from soundboard.features.effects.speedpitch import SpeedPitchButton

    button = SpeedPitchButton(what)
    try:
        button.pop.show()
        qapp.processEvents()
        reset = button.pop.findChild(QPushButton, "liveReset")
        assert reset.width() >= 96 and reset.height() >= 36
        assert reset.width() >= reset.minimumSizeHint().width()
        assert reset.iconSize().width() >= 18
        assert reset.toolTip() and reset.text()
        button.set_values(1.5 if button.has_speed else 1, 4, False)
        button.set_fx({"bass": 6, "reverb": 0.3})
        # The enlarged edge is clickable, not just padding around the old target.
        QTest.mouseClick(reset, Qt.MouseButton.LeftButton,
                         pos=QPoint(reset.width() - 3, reset.height() // 2))
        assert button.speed.value() == 1
        assert button.pitch.value() == 0
        assert not button.keep.isChecked()
        assert button.fx_values() == {}
        assert button.pop.isVisible()
    finally:
        button.pop.close()
        button.deleteLater()


def _count_sheets(w):
    calls = []
    real = w.setStyleSheet
    w.setStyleSheet = lambda sheet: (calls.append(sheet), real(sheet))[1]
    return calls


def test_speed_pitch_button_restyles_only_when_its_look_changes(qapp):
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    calls = _count_sheets(b)
    s = b.speed.slider
    for v in range(s.value() + 1, s.value() + 11):   # faster: the warning look, once
        s.setValue(v)
    assert len(calls) == 1 and calls[0]
    assert b.text() != "1x"
    b.speed.slider.setValue(b.speed.slider.minimum())   # still not the default
    b.speed.set_value(1.0)
    b._edited()                                         # back to normal: plain again
    assert calls[-1] == "" and len(calls) <= 3


@pytest.mark.parametrize("what", ["sounds", "radio"])
def test_the_live_controls_button_has_a_name(qapp, what):
    """Its text is the speed ("1x"): a screen reader said only that."""
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton(what)
    assert b.accessibleName() == "Live controls" and b.accessibleDescription() == b.toolTip()


def test_volume_control_restyles_only_when_its_colour_changes(qapp):
    from soundboard.ui.kit.panels.panel import VolumeControl
    vc = VolumeControl(1.0)
    calls = _count_sheets(vc.spin)
    for v in range(20, 90, 5):                 # all under 100 %: the same look
        vc.slider.setValue(v)
    assert calls == []
    vc.slider.setValue(150)                    # over 100 %: warning colour
    vc.slider.setValue(160)
    assert len(calls) == 1


def test_live_stream_button_has_no_speed(qapp):
    """The Radio and Apps tabs' button: pitch and effects only, a live stream can't
    be sped up."""
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton("radio")
    got = []
    b.changed.connect(lambda s, p, k: got.append((s, p)))
    assert not b.has_speed and b.speed.isHidden() and b.keep.isHidden()
    assert b.text() == "Effects"
    b.pitch.set_value(3)
    b._edited()
    assert got[-1] == (1.0, 3) and b.text() == "+3 st"
    b.set_fx({"reverb": 0.5})
    assert b.text() == "+3 st · FX"
    b.set_redline(True)                    # a stream's Redline: the pitch only
    assert b.pitch.q.hi == 36
    b.pitch.set_value(30)
    b._edited()
    assert got[-1] == (1.0, 30)
    b.reset()
    assert b.text() == "Effects"


@pytest.mark.parametrize("what", ["sounds", "radio", "apps"])
def test_live_controls_pop_up_beside_the_button_and_click_away(qapp, what):
    """A pop-up, not a window: it opens by its button, on the button's screen, a
    click outside (or Escape) closes it, and the settings stay for next time."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    from soundboard.features.effects.speedpitch import SpeedPitchButton

    owner = QWidget()
    owner.setGeometry(30, 80, 760, 650)
    layout = QVBoxLayout(owner)
    button = SpeedPitchButton(what)
    layout.addWidget(button, 0, Qt.AlignBottom | Qt.AlignRight)
    owner.show()
    qapp.processEvents()
    pop = button.pop
    try:
        button.click()
        qapp.processEvents()
        assert pop.isVisible() and pop.windowType() == Qt.Popup
        area = button.screen().availableGeometry()
        assert area.contains(pop.frameGeometry())
        b = button.rect().translated(button.mapToGlobal(button.rect().topLeft()))
        assert pop.geometry().bottom() < b.top()          # just above its button
        assert abs(pop.geometry().right() - b.right()) <= 1

        button.set_redline(True)                          # taller: re-placed above it
        assert pop.isVisible() and area.contains(pop.frameGeometry())
        button.set_redline(False)

        button.set_fx({"bass": 4})
        pop.close()                                       # a click outside / Escape
        assert not pop.isVisible()
        button.click()            # the press that closed it was on the button: stays shut
        assert not pop.isVisible()
        button._hidden_at = 0.0   # (a later click)
        button.click()
        assert pop.isVisible() and button.fx_values() == {"bass": 4}
    finally:
        pop.close()
        owner.close()


def test_redline_starts_at_eight_times(qapp):
    from soundboard.features.effects.speedpitch import RED, SpeedPitchButton

    button = SpeedPitchButton()
    button.set_redline(True)
    button.set_values(7.95, 0, True)
    assert RED not in button.styleSheet()
    button.set_values(8, 0, True)
    assert RED in button.styleSheet()
    button.set_values(10, 0, True)
    assert button.speed.value() == 10


def test_no_change_sits_mid_slider_on_lopsided_ranges(qapp):
    """1x speed and +0 dB bass sit in the middle like 0 st pitch does, though
    their ranges are lopsided (0.25x to 2x, -12 to +18 dB)."""
    from soundboard.audio import liveknobs
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    for s in (b.speed, b.pitch, b.fx["bass"], b.fx["treble"]):
        sl = s.slider
        assert sl.value() * 2 == sl.maximum(), s.q.key
        sl.setValue(sl.minimum())
        assert s.value() == s.q.lo
        sl.setValue(sl.maximum())
        assert s.value() == s.q.hi
        for v in (s.q.lo, s.q.default, s.q.hi):   # every value comes back as set
            s.set_value(v)
            assert s.value() == v
    b.speed.set_value(1.5)
    assert b.speed.value() == 1.5 and b.speed.slider.value() > b.speed.slider.maximum() / 2
    b.set_redline(True)                            # 0.1x to 10x: 1x still mid
    b.speed.set_value(1.0)
    assert b.speed.slider.value() * 2 == b.speed.slider.maximum()
    assert b.fx["muffle"].slider.value() == 0      # 0 to 100 %: starts at the left
    assert liveknobs.MUFFLE.default == liveknobs.MUFFLE.lo


def test_the_values_can_be_typed(qapp):
    """The sliders had positions only: each value is a box you can type in too."""
    from soundboard.features.effects.speedpitch import SpeedPitchButton, ValueBox
    b = SpeedPitchButton()
    got = []
    b.fx_changed.connect(got.append)
    box = b.fx["bass"].val
    assert isinstance(box, ValueBox) and box.suffix() == " dB"
    box.setValue(7)                                   # typed, then Enter
    assert b.fx["bass"].value() == 7 and got[-1]["bass"] == 7
    b.fx["bass"].slider.setValue(b.fx["bass"].slider.maximum())
    assert box.value() == 18                          # and it follows the slider
    reverb = b.fx["reverb"].val
    assert reverb.suffix() == "%" and reverb.maximum() == 100
    reverb.setValue(40)
    assert b.fx["reverb"].value() == 0.4
    b.speed.val.setValue(1.5)
    assert b.speed.value() == 1.5


def test_live_value_editors_have_room_for_their_numbers(qapp):
    from soundboard.ui.kit.appearance import theme
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    theme.apply(qapp, "Dark")
    button = SpeedPitchButton()
    try:
        button._open()
        for name in ("Dark", "Light"):
            theme.apply(qapp, name)
            qapp.processEvents()
            for slider in (button.speed, button.pitch, *button.fx.values()):
                box = slider.val
                assert box.lineEdit().width() >= box.width() - 12
    finally:
        button.pop.close()
        button.deleteLater()


def test_a_typed_value_survives_enter(qapp):
    """Enter in a value box also reached the popup's Reset (its default button), which
    put the typed value straight back."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    b.click()
    for s, text, want in ((b.speed, "1.25", 1.25), (b.pitch, "7", 7.0),
                          (b.fx["bass"], "5", 5.0)):
        box = s.val
        box.setFocus()
        box.selectAll()
        QTest.keyClicks(box, text)
        QTest.keyClick(box, Qt.Key.Key_Return)
        assert s.value() == want and box.value() == want
    assert b.speed.value() == 1.25 and b.pitch.value() == 7.0   # none of them reset
    b.pop.hide()


def test_a_typed_value_past_the_range_is_capped(qapp):
    """A number past the range kept only its first digit (20 into Bass gave +2 dB, 1.5
    gave +1 dB): Qt refused the keystroke that went past. Now it's capped on Enter."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    b.click()
    bass = b.fx["bass"]
    for text, want, shown in (("999", 18.0, "+18 dB"), ("20", 18.0, "+18 dB"),
                              ("-999", -12.0, "-12 dB"), ("1.5", 2.0, "+2 dB"),
                              ("18", 18.0, "+18 dB")):
        box = bass.val
        box.setFocus()
        box.selectAll()
        QTest.keyClicks(box, text)
        assert box.lineEdit().text().startswith(text)   # every key went in
        QTest.keyClick(box, Qt.Key.Key_Return)
        assert bass.value() == want and box.lineEdit().text() == shown, text
    speed = b.speed                         # a minus on a range with none: as slow as it goes
    for text, want, shown in (("-999", 0.25, "0.25x"), ("1.5", 1.5, "1.50x"), ("-", 1.5, "1.50x")):
        box = speed.val
        box.setFocus()
        box.selectAll()
        QTest.keyClicks(box, text)
        assert box.lineEdit().text().startswith(text)   # the minus went in (it made 999 = 2x)
        QTest.keyClick(box, Qt.Key.Key_Return)
        assert speed.value() == want and box.lineEdit().text() == shown, text
    box = b.speed.val                                    # clicked away, not Enter
    box.setFocus()
    box.selectAll()
    QTest.keyClicks(box, "9")
    b.pitch.val.setFocus()
    assert b.speed.value() == box.maximum()
    b.pop.hide()


def test_a_lit_preset_clicked_again_puts_the_knobs_back(qapp):
    """Clicked again, a lit preset turned every knob off, a tweak made before it too."""
    from soundboard.audio import liveknobs
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    b.set_fx({"reverb": 0.3})
    name = next(n for n, a in liveknobs.PRESETS.items() if "reverb" not in a)
    b.fx_presets[name].click()
    assert b.fx_values() == liveknobs.clean(liveknobs.PRESETS[name])
    assert b.fx_presets[name].isChecked()
    b.fx_presets[name].click()
    assert b.fx_values() == {"reverb": 0.3}


def test_switching_preset_puts_the_old_ones_speed_back(qapp):
    """Slowed + reverb, then Bass boosted: the 0.8x stayed on. Picking another preset
    takes the old one's place; clicked off, it all goes back to before both."""
    from soundboard.audio import liveknobs
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    b.set_values(1.0, 0.0, True)
    b.fx_presets["Slowed + reverb"].click()
    assert abs(b.values()[0] - 0.8) < 1e-3
    for name in ("Bass boosted", "Underwater"):
        b.fx_presets[name].click()
        assert b.values() == (1.0, 0.0, True), name
        assert b.fx_values() == liveknobs.clean(liveknobs.PRESETS[name])
        assert b.fx_presets[name].isChecked()
        assert not b.fx_presets["Slowed + reverb"].isChecked()
    b.fx_presets["Nightcore"].click()                   # one with its own speed
    assert abs(b.values()[0] - 1.3) < 1e-3
    b.fx_presets["Nightcore"].click()                   # off: back to before all of them
    assert b.values() == (1.0, 0.0, True)
    assert b.fx_values() == {}


def test_my_setups_label_lines_up_with_its_chips(qapp):
    """"My voice combos" sat a few pixels below "No voice": the section label's top padding."""
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton()
    b.set_setups([], "")
    chip = b._setup_chips[""]
    assert b._setups_lab.property("head") is True
    assert b._setups_lab.height() == chip.sizeHint().height()


@pytest.mark.parametrize("what", ["sounds", "radio"])
def test_live_controls_count_opening_and_what_changed_by_name(qapp, what, monkeypatch):
    """The usage count hears that it was opened, that something changed in it and which
    control, never the values; values put back while it's shut (at start) aren't a use."""
    from soundboard.core import usage
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    monkeypatch.setattr(usage, "_used", set())
    b = SpeedPitchButton(what)
    try:
        b.set_values(1.5, 3, False)   # the saved values, at start
        b.set_fx({"bass": 6})
        assert usage._used == set()
        b._open()
        assert usage._used == {f"live-opened-{what}"}
        b.pitch.set_value(5)
        b.set_fx({"bass": 6, "reverb": 0.4})
        b.fx_presets["Underwater"].click()
        b.set_redline(True)
        b.reset()
        assert {f"live-changed-{what}", "live-pitch", "live-fx-reverb", "live-fx-muffle",
                "live-preset-underwater", "live-redline", "live-reset"} <= usage._used
        assert usage._used <= set(usage.FEATURES)
    finally:
        b.pop.close()
        b.deleteLater()


def test_every_live_preset_and_effect_has_a_count_name():
    from soundboard.audio import liveknobs
    from soundboard.core import usage
    tags = {usage.live_preset_tag(n) for n in liveknobs.PRESETS}
    assert tags == set(usage.LIVE_PRESETS) - {"other"}
    assert {f"fx-{q.key}" for q in liveknobs.PARAMS} <= set(usage.LIVE_CONTROLS)


def test_live_header_buttons_fit_their_words_on_the_screen_they_open_on(qapp):
    """Measured where it opens: a pop-up built on one monitor and opened on one with
    other scaling cut its button's words off ("Save as new pa")."""
    from PySide6.QtWidgets import QPushButton
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    button = SpeedPitchButton("sounds")
    try:
        save = button.save_btn
        save.setText("Save as new pad, a much longer label")   # words that grew
        save.setText("Save as new pad")
        wide = save.font()
        wide.setPointSizeF(wide.pointSizeF() * 1.3)
        save.setFont(wide)
        button._open()
        qapp.processEvents()
        assert button.pop.screen() is button.screen()
        for b in (save, button.pop.findChild(QPushButton, "liveReset")):
            need = b.fontMetrics().horizontalAdvance(b.text()) + b.iconSize().width()
            assert b.width() > need, b.text()
    finally:
        button.pop.close()
        button.deleteLater()


@pytest.mark.parametrize("what", ["sounds", "radio"])
def test_live_volume_is_sent_kept_by_presets_and_reset(qapp, what):
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    button = SpeedPitchButton(what)
    sent = []
    button.fx_changed.connect(sent.append)
    try:
        assert button.volume.isVisibleTo(button.pop)
        button.volume.set_value(200)
        button.volume.changed.emit()
        assert sent[-1] == {"volume": 200.0}
        button.fx_presets["Bass boosted"].click()
        assert sent[-1] == {"volume": 200.0, "bass": 12.0}
        assert button.preset_on("Bass boosted")
        button.fx_presets["Bass boosted"].click()   # undone: the volume stays
        assert sent[-1] == {"volume": 200.0}
        button.reset()
        assert sent[-1] == {} and button.volume.value() == 100
    finally:
        button.pop.close()
        button.deleteLater()


def test_the_pitch_the_speed_adds_is_said_under_pitch(qapp):
    from soundboard.features.effects.speedpitch import SpeedPitchButton

    button = SpeedPitchButton("sounds")
    try:
        assert button.pitch_note.isHidden()           # keep pitch on, 1x
        button.fx_presets["Nightcore"].click()        # 1.3x, keep pitch off
        assert not button.pitch_note.isHidden()
        assert button.pitch_note.text().startswith("+4.5 st")
        button.set_values(1.3, 2, False)
        assert "+6.5 st" in button.pitch_note.text()
        button.set_values(1.3, 2, True)                # kept: the speed adds nothing
        assert button.pitch_note.isHidden()
    finally:
        button.pop.close()
        button.deleteLater()
    stream = SpeedPitchButton("radio")
    assert stream.pitch_note.isHidden()
    stream.deleteLater()


def test_redline_is_a_tick_box_that_moves_nothing(qapp):
    """Redline only widens the ranges: nothing shows or hides under it, so the card
    keeps its height (a rev meter that came up with it moved everything)."""
    from PySide6.QtWidgets import QCheckBox

    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton("sounds", inline=True)
    b.pop.resize(900, 700)
    b.pop.show()
    qapp.processEvents()
    assert isinstance(b.redline, QCheckBox)
    before = b.pop.sizeHint().height()
    b.redline.click()
    qapp.processEvents()
    assert b.redline.isChecked() and b.speed.q.hi == 10
    assert b.pop.sizeHint().height() == before
    b.pop.hide()
