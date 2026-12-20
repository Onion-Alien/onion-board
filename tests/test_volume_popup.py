"""The volume pop-ups (ui/kit/controls/volpresets.py): open from the ▾ beside
Sounds for others, My headphones or My mic, close on Escape or a click outside.
Presets and the exact box set the slider volume to two decimals. The arrow buttons and the
mouse wheel over it step 0.1 % under 10 %, 1 % above."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_mainwindow import window  # noqa: F401


def pump():
    for _ in range(6):
        QApplication.processEvents()


def test_volume_popup_opens_closes_and_types(window):  # noqa: F811
    window.resize(1500, 860)
    window.show()
    window.tabs.setCurrentWidget(window.sounds_page)
    pump()
    b = window.vol_presets
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible(), "click on the arrow opens it"
    QTest.keyClick(b.pop, Qt.Key.Key_Escape)
    pump()
    assert not b.pop.isVisible(), "Esc closes it"
    b._hidden_at = 0
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible()
    # a click outside the pop-up (through its window, as Qt's popup handling sees it)
    QTest.mouseClick(b.pop.windowHandle(), Qt.MouseButton.LeftButton, pos=QPoint(-200, -200))
    pump()
    assert not b.pop.isVisible(), "a click outside closes it"
    # type 0.75 in its box + Enter
    b._hidden_at = 0
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)
    pump()
    b.box.lineEdit().selectAll()
    QTest.keyClicks(b.box, "0.75")
    QTest.keyClick(b.box, Qt.Key.Key_Return)   # not Quiet (the dialog's first button)
    pump()
    assert abs(window.cfg.sound_vol - 0.0075) < 1e-9, window.cfg.sound_vol
    assert window.vol_sound.spin.text() == "0.75%" and b.box.text() == "0.75%"
    # spam-click the presets
    for _ in range(10):
        for x, _p in b.buttons:
            x.click()
    pump()
    assert abs(window.cfg.sound_vol - 3.0) < 1e-9
    assert [x.isChecked() for x, _p in b.buttons] == [False, False, True]


def wheel(w, dy):
    c = QPointF(w.width() / 2, w.height() / 2)
    ev = QWheelEvent(c, w.mapToGlobal(c), QPoint(0, 0), QPoint(0, dy), Qt.MouseButton.NoButton,
                     Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(w, ev)


def test_volume_popup_arrows_and_wheel(window):  # noqa: F811
    window.resize(1500, 860)
    window.show()
    window.tabs.setCurrentWidget(window.sounds_page)
    pump()
    b = window.vol_presets
    b.open_pop()
    pump()
    assert b.box.text() == "100.00%"
    assert not b.box.hasFocus()
    wheel(b.box, 120)
    pump()                       # hovered, not focused
    assert abs(window.cfg.sound_vol - 1.01) < 1e-9
    wheel(b.box, -240)
    pump()
    assert abs(window.cfg.sound_vol - 0.99) < 1e-9
    b._set(10.0)
    b.down_btn.click()
    pump()
    assert b.box.text() == "9.90%" and abs(window.cfg.sound_vol - 0.099) < 1e-9
    b.up_btn.click()
    b.up_btn.click()
    pump()
    assert b.box.text() == "11.00%"
    b._set(0.05)
    b.down_btn.click()
    pump()
    assert b.box.text() == "0.00%"
    b.down_btn.click()
    pump()
    assert b.box.text() == "0.00%"
    b._set(300)
    b.up_btn.click()
    pump()
    assert b.box.text() == "300.00%"


def test_bar_shows_a_fraction_as_it_is(window):  # noqa: F811
    window.vol_sound.set_value(0.0025)
    assert abs(window.cfg.sound_vol - 0.0025) < 1e-9
    assert window.vol_sound.spin.text() == "0.25%"
    window.vol_sound.spin.setValue(40)   # typed in the bar: whole numbers again
    assert abs(window.cfg.sound_vol - 0.40) < 1e-9
    assert window.vol_sound.spin.text() == "40%"


def test_narrow_bar_the_speaker_icon_opens_it(window):  # noqa: F811
    """The ▾ gives way before Sounds for others' words do (the bar is no wider than before
    it had one), and the title, words or speaker icon, opens the pop-up instead."""
    from test_player_name_room import _fit_for, _settle, icon_width
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    b, title = w.vol_presets, w._transport_vol[1]
    _fit_for(w, "Pick a sound", icon_width(w, drop_gone=True))
    _settle()
    assert title.text() == "" and title.isVisible() and not b.isVisible()
    QTest.mouseClick(title, Qt.MouseButton.LeftButton)
    QTest.qWait(QApplication.doubleClickInterval() + 80)   # (a double-click could follow)
    assert b.pop.isVisible()
    b.pop.hide()
    _fit_for(w, "Pick a sound", 1500)
    _settle()
    assert title.text() and b.isVisible()


def test_double_click_renames_the_title_and_reset_puts_it_back(window):  # noqa: F811
    """A double-click on Sounds for others puts a name box there: Enter keeps the name
    (in the config, and in the pop-up's heading), Escape keeps the old one, and the reset
    button beside the box (shown while the name is yours) goes back to the app's words.
    A double-click doesn't also open the pop-up."""
    w = window
    w.resize(1500, 860)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    pump()
    b, title = w.vol_presets, w._transport_vol[1]
    r = b.rename
    QTest.mouseDClick(title, Qt.MouseButton.LeftButton)
    pump()
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    assert not b.pop.isVisible(), "a double-click is no click"
    assert r.edit.isVisible() and not title.isVisible()
    assert not r.reset.isVisible(), "the app's own name: nothing to reset"
    r.edit.selectAll()
    QTest.keyClicks(r.edit, "Loud stuff")
    QTest.keyClick(r.edit, Qt.Key.Key_Return)
    pump()
    assert title.isVisible() and title.text() == "Loud stuff"
    assert w.cfg.sound_vol_name == "Loud stuff"
    assert b._pop_title.text() == "Loud stuff"
    # Escape: as it was
    r.start()
    QTest.keyClicks(r.edit, "nope")
    QTest.keyClick(r.edit, Qt.Key.Key_Escape)
    pump()
    assert title.text() == "Loud stuff" and w.cfg.sound_vol_name == "Loud stuff"
    # double-click again: the reset button is there, and puts the app's words back
    r.start()
    pump()
    assert r.reset.isVisible()
    QTest.mouseClick(r.reset, Qt.MouseButton.LeftButton)
    pump()
    assert title.text() == "Sounds for others" and w.cfg.sound_vol_name == ""
    assert not r.edit.isVisible() and not r.reset.isVisible()
    # a single click still opens the pop-up, once a double-click can't follow
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    QTest.mouseClick(title, Qt.MouseButton.LeftButton)
    QTest.qWait(QApplication.doubleClickInterval() + 80)
    assert b.pop.isVisible()
    b.pop.hide()


def test_a_renamed_title_survives_the_narrow_icon(window):  # noqa: F811
    from test_player_name_room import _fit_for, _settle, icon_width
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    title = w._transport_vol[1]
    w.vol_presets.rename.finish(None)
    w.vol_presets.rename.name = "My very loud soundboard"
    w.vol_presets.rename.show_name()
    _fit_for(w, "Pick a sound", icon_width(w))
    _settle()
    assert title.text() == "" and title.accessibleName() == "My very loud soundboard"
    _fit_for(w, "Pick a sound", 1500)
    _settle()
    assert title.text() == "My very loud soundboard"


def test_mic_popup_sets_the_mic_volume(window):  # noqa: F811
    """My mic's ▾ opens its own pop-up, headed My mic: its presets and exact box set the
    mic's volume (its slider and % follow), not the sounds'."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    _fit_for(w, "Pick a sound", 1900)   # (the test font is wider: titles at 1500 went)
    _settle()
    b = w.mic_presets
    sounds0 = w.cfg.sound_vol
    assert b.isVisible() and b.pop.windowTitle() == "My mic"
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible()
    assert [round(p) for _b, p in b.buttons] == [50, 100, 300]
    b.buttons[0][0].click()
    pump()
    assert abs(w.cfg.mic_vol - 0.5) < 1e-9 and w.vol_mic.slider.value() == 50
    assert [x.isChecked() for x, _p in b.buttons] == [True, False, False]
    b.box.lineEdit().selectAll()
    QTest.keyClicks(b.box, "0.25")
    QTest.keyClick(b.box, Qt.Key.Key_Return)
    pump()
    assert abs(w.cfg.mic_vol - 0.0025) < 1e-9 and w.vol_mic.spin.text() == "0.25%"
    b.up_btn.click()
    pump()
    assert b.box.text() == "0.35%"
    assert w.cfg.sound_vol == sounds0
    QTest.keyClick(b.pop, Qt.Key.Key_Escape)
    pump()
    assert not b.pop.isVisible()
    # its slider moved by hand: the pop-up shows the new value
    w.vol_mic.slider.setValue(120)
    b._hidden_at = 0
    b.open_pop()
    pump()
    assert b.box.text() == "120.00%"
    b.pop.hide()


def test_narrow_strip_my_mic_title_opens_it(window):  # noqa: F811
    """The mic's ▾ goes first in a narrow window (the strip gets no wider for it), and
    the title, or its icon once the titles have gone, opens the pop-up instead."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    b = w.mic_presets
    _fit_for(w, "Pick a sound", 1900)
    _settle()
    assert b.isVisible()
    for width in (1100, 900, 760):
        _fit_for(w, "Pick a sound", width)
        _settle()
        assert not b.isVisible(), width
        target = w.mic_lbl if w.mic_lbl.isVisible() else w.mic_icon
        if not target.isVisible():
            continue   # (one group at a time and it isn't the mic's: its tab brings it)
        b._hidden_at = 0
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)
        QTest.qWait(QApplication.doubleClickInterval() + 80)   # (the title: a double-click?)
        pump()
        assert b.pop.isVisible(), width
        b.pop.hide()
    _fit_for(w, "Pick a sound", 1900)
    _settle()
    assert b.isVisible()


def test_mic_arrow_never_without_its_title_words(window):  # noqa: F811
    """Across a width sweep the mic's ▾ is only ever beside the words My mic: once the
    strip drops its titles, the ▾ has gone too (and comes back with them)."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    b = w.mic_presets
    for width in [*range(1900, 439, -80), *range(460, 1901, 80)]:
        _fit_for(w, "Pick a sound", width)
        _settle()
        assert not (b.isVisible() and not w.mic_lbl.isVisible()), width
        # (the titles gone: nothing empty left before Others hear it)
        box = w.mic_lbl.parentWidget()
        assert box.isVisible() == w.mic_lbl.isVisible(), width
    assert b.isVisible() and w.mic_lbl.isVisible()


def test_mic_title_renames_and_muted_still_says_so(window):  # noqa: F811
    """A double-click on My mic renames it, as Sounds for others: kept in the config, in
    the pop-up's heading and on the strip's tab. Muted, the title says Mic muted (the
    warning stays), then the name again; the reset button puts My mic back."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    _fit_for(w, "Pick a sound", 1900)
    _settle()
    b, title = w.mic_presets, w.mic_lbl
    r = b.rename
    QTest.mouseDClick(title, Qt.MouseButton.LeftButton)
    pump()
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    assert not b.pop.isVisible(), "a double-click is no click"
    assert r.edit.isVisible() and not title.isVisible() and not r.reset.isVisible()
    r.edit.selectAll()
    QTest.keyClicks(r.edit, "Discord voice")
    QTest.keyClick(r.edit, Qt.Key.Key_Return)
    pump()
    assert title.isVisible() and title.text() == "Discord voice"
    assert w.cfg.mic_vol_name == "Discord voice"
    assert b._pop_title.text() == "Discord voice"
    assert w._deck_tabs[0].toolTip() == "Discord voice"
    assert w.cfg.sound_vol_name == "", "the other title is its own"
    # muted: Mic muted, then its name again
    w.chk_mic.setChecked(False)
    pump()
    assert title.text() == "Mic muted"
    w.chk_mic.setChecked(True)
    pump()
    assert title.text() == "Discord voice"
    # Escape: as it was
    r.start()
    QTest.keyClicks(r.edit, "nope")
    QTest.keyClick(r.edit, Qt.Key.Key_Escape)
    pump()
    assert title.text() == "Discord voice" and w.cfg.mic_vol_name == "Discord voice"
    # the reset button: My mic again
    r.start()
    pump()
    assert r.reset.isVisible()
    QTest.mouseClick(r.reset, Qt.MouseButton.LeftButton)
    pump()
    assert title.text() == "My mic" and w.cfg.mic_vol_name == ""
    assert b._pop_title.text() == "My mic"
    # a single click on the title still opens the pop-up; one on its icon at once
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    QTest.mouseClick(title, Qt.MouseButton.LeftButton)
    QTest.qWait(QApplication.doubleClickInterval() + 80)
    assert b.pop.isVisible()
    b.pop.hide()
    b._hidden_at = 0
    QTest.mouseClick(w.mic_icon, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible()
    b.pop.hide()


def test_mic_rename_fits_the_compact_strip(window):  # noqa: F811
    """The editor and reset button both fit before the mic title gives way."""
    from test_player_name_room import _fit_for
    w = window
    w.show()
    r = w.mic_presets.rename
    for name in ("", "test"):
        for width in range(900, 1601, 10):
            _fit_for(w, "Pick a sound", width)
            if w.mic_lbl.isVisible():
                break
        assert w.mic_lbl.isVisible()
        QTest.mouseDClick(w.mic_lbl, Qt.MouseButton.LeftButton)
        pump()
        box = w.mic_lbl.parentWidget()
        assert r.edit.isVisible() and box.rect().contains(r.edit.geometry())
        assert box.geometry().right() < w.chk_mic.x()
        if name:
            assert r.reset.isVisible() and box.rect().contains(r.reset.geometry())
            assert r.edit.geometry().right() < r.reset.x()
            QTest.mouseClick(r.reset, Qt.MouseButton.LeftButton)
        else:
            QTest.keyClicks(r.edit, "test")
            QTest.keyClick(r.edit, Qt.Key.Key_Return)
        pump()
        assert w.vol_mic.isVisible()
        assert w.cfg.mic_vol_name == ("" if name else "test")


def test_a_renamed_mic_title_is_kept(window):  # noqa: F811
    """The name comes back from the config with the window, and a mute moves nothing
    beside the title (Others hear it stays put: no refit on a mute)."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    _fit_for(w, "Pick a sound", 1900)
    _settle()
    r = w.mic_presets.rename
    r.start()
    r.finish("A rather long mic name")
    pump()
    assert w.cfg.mic_vol_name == "A rather long mic name"
    at = w.chk_mic.mapTo(w, w.chk_mic.rect().topLeft())
    w.chk_mic.setChecked(False)
    pump()
    assert w.mic_lbl.text() == "Mic muted"
    assert w.chk_mic.mapTo(w, w.chk_mic.rect().topLeft()) == at
    w.chk_mic.setChecked(True)
    pump()
    from soundboard.ui.kit.controls.volpresets import TitleRename
    again = TitleRename(w.mic_lbl, "My mic", w.cfg.mic_vol_name, lambda _n: None,
                        lambda: None)
    assert again.shown() == "A rather long mic name"


def test_mic_arrow_sits_right_after_the_words(window):  # noqa: F811
    """The ▾ follows My mic's words (the room kept for Mic muted goes after it), with
    a short name, a long one, and muted, and Others hear it doesn't move for any."""
    from test_player_name_room import _fit_for, _settle
    w = window
    w.show()
    _fit_for(w, "Pick a sound", 1900)
    _settle()
    b, lbl, r = w.mic_presets, w.mic_lbl, w.mic_presets.rename

    def gap():
        return b.mapTo(w, b.rect().topLeft()).x() - lbl.mapTo(w, lbl.rect().topRight()).x()

    assert 0 < gap() <= 8, gap()
    at = w.chk_mic.mapTo(w, w.chk_mic.rect().topLeft())
    w.chk_mic.setChecked(False)
    pump()
    assert 0 < gap() <= 8 and w.chk_mic.mapTo(w, w.chk_mic.rect().topLeft()) == at
    w.chk_mic.setChecked(True)
    r.start()
    r.finish("A rather long mic name")
    _settle()
    assert 0 < gap() <= 8, gap()
    r.start()
    r.finish("")
    _settle()
    assert lbl.text() == "My mic" and 0 < gap() <= 8


def test_headphones_icon_opens_picker_without_title(window):  # noqa: F811
    from test_player_name_room import _fit_for, _settle

    w = window
    w.show()
    _fit_for(w, "Pick a sound", 760)
    w._focus_deck(2)
    _settle()
    b = w.hp_presets
    assert not b.isVisible() and not w.hp_lbl.isVisible()
    icon = w._deck_rows[2].itemAt(0).widget()
    assert icon.isVisible()
    QTest.mouseClick(icon, Qt.MouseButton.LeftButton)
    pump()
    assert b.device_box.isVisible()
    b.pop.hide()


def test_speaker_popup_switches_output_device(window):  # noqa: F811
    """Only My headphones has the speaker picker mirroring Setup's Play on."""
    w = window
    w.resize(1500, 860)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.cb_mon.blockSignals(True)
    w.cb_mon.clear()
    w.cb_mon.addItem("(none)", None)
    w.cb_mon.addItem("Headphones (Realtek)", "Headphones (Realtek)")
    w.cb_mon.addItem("Desk Speakers", "Desk Speakers")
    w.cb_mon.setCurrentIndex(1)
    w.cb_mon.blockSignals(False)
    pump()

    assert w.vol_presets.device_box is None
    b = w.hp_presets
    assert b.device_box is not None
    assert b.driver_lbl is None
    QTest.mouseClick(w.hp_lbl, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible()
    sent = w.cfg.sound_vol
    b.box.setValue(18)
    assert w.cfg.mon_vol == 0.18 and w.cfg.sound_vol == sent
    assert b.device_box.count() == 3
    assert b.device_box.currentData() == "Headphones (Realtek)"

    b.device_box.setCurrentIndex(2)
    b.device_box.activated.emit(2)
    pump()
    assert w.cb_mon.currentData() == "Desk Speakers"
    assert w.cfg.mon_device == "Desk Speakers"
    b.pop.hide()


def test_mic_popup_switches_mic_and_shows_driver_status(window, monkeypatch):  # noqa: F811
    """My mic's pop-up has a mic dropdown and a green/red driver installed indicator
    that updates when switching between mics."""
    from soundboard.mic import directmic

    w = window
    w.resize(1500, 860)
    w.show()
    w.cb_mic.blockSignals(True)
    w.cb_mic.clear()
    w.cb_mic.addItem("HyperX QuadCast", "HyperX QuadCast")
    w.cb_mic.addItem("Webcam Mic", "Webcam Mic")
    w.cb_mic.setCurrentIndex(0)
    w.cb_mic.blockSignals(False)
    w.cfg.mic_device = "HyperX QuadCast"
    monkeypatch.setattr(directmic, "status",
                        lambda name=None: "ready" if name == "HyperX QuadCast" else "other")
    pump()

    b = w.mic_presets
    assert b.device_box is not None and b.driver_lbl is not None and b.driver_icon is not None
    b.open_pop()
    pump()
    assert b.device_box.currentData() == "HyperX QuadCast"
    assert b.driver_lbl.isVisible() and b.driver_icon.isVisible()
    assert b.driver_lbl.text() == "Driver installed"
    assert b.driver_lbl.property("tone") == "ok"

    b.device_box.setCurrentIndex(1)
    b.device_box.activated.emit(1)
    pump()
    assert w.cb_mic.currentData() == "Webcam Mic"
    assert w.cfg.mic_device == "Webcam Mic"
    assert b.driver_lbl.text() == "Driver not installed"
    assert b.driver_lbl.property("tone") == "error"
    b.pop.hide()


def test_rename_box_shows_how_many_letters_are_left_near_the_limit(window):  # noqa: F811
    """Past 30 letters the box shows "n/40", so the 40-letter stop is no surprise."""
    from soundboard.ui.kit.controls.volpresets import NAME_MAX
    w = window
    w.show()
    pump()
    r = w.mic_presets.rename
    r.start()
    pump()
    r.edit.setText("short")
    assert r.count.isHidden()
    r.edit.setText("x" * 35)
    assert not r.count.isHidden() and r.count.text() == f"35/{NAME_MAX}"
    r.edit.setText("y" * 60)   # (the box takes 40)
    assert r.count.text() == f"{NAME_MAX}/{NAME_MAX}" and r.count.property("tone") == "warn"
    r.finish(None)


def test_long_device_names_end_in_dots_with_the_whole_name_as_tooltip(window):  # noqa: F811
    from soundboard.ui.kit.controls.cutcombo import CutCombo
    w = window
    long = "Speakers (Realtek High Definition Audio)"
    for cb in (w.cb_mon, w.cb_mic, w.cb_route):
        assert isinstance(cb, CutCombo)
    b = w.hp_presets
    w.resize(1500, 860)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.cb_mon.blockSignals(True)
    w.cb_mon.clear()
    w.cb_mon.addItem(long, long)
    w.cb_mon.setCurrentIndex(0)
    w.cb_mon.blockSignals(False)
    b.open_pop()
    pump()
    box = b.device_box
    assert isinstance(box, CutCombo)
    box.grab()   # (a paint: the tooltip follows the choice)
    assert box.toolTip() == long
    b.pop.hide()
