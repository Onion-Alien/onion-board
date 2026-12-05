"""The Sounds tab's volume pop-up (ui/window/volpresets.py): opens from the ▾ beside
Sounds for others, closes on Escape or a click outside, its presets and its exact box
set the same volume as the bar's slider, to two decimals; its arrow buttons and the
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
    from test_player_name_room import _fit_for, _settle
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    b, title = w.vol_presets, w._transport_vol[1]
    _fit_for(w, "Pick a sound", 900)
    _settle()
    assert title.text() == "" and title.isVisible() and not b.isVisible()
    QTest.mouseClick(title, Qt.MouseButton.LeftButton)
    pump()
    assert b.pop.isVisible()
    b.pop.hide()
    _fit_for(w, "Pick a sound", 1500)
    _settle()
    assert title.text() and b.isVisible()
