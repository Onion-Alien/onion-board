"""The round knob (ui/kit/controls/knob.py) and Live controls' effects drawn with it."""
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from soundboard.ui.kit.controls.knob import DRAG_PX, Knob
from test_livedock import pump, shown
from test_mainwindow import window  # noqa: F401

L, NONE = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton


def send(k, kind, y, button, buttons):
    p = QPointF(28, y)
    QApplication.sendEvent(k, QMouseEvent(kind, p, k.mapToGlobal(p), button, buttons,
                                          Qt.KeyboardModifier.NoModifier))


def drag(k, dy):
    send(k, QEvent.Type.MouseButtonPress, 28, L, L)
    send(k, QEvent.Type.MouseMove, 28 + dy, NONE, L)
    send(k, QEvent.Type.MouseButtonRelease, 28 + dy, L, NONE)


def test_live_effects_are_knobs_that_turn_and_reset(window):  # noqa: F811
    dock = shown(window)
    dock.set_open(True)
    pump()
    sp = window.speed_btn
    assert all(isinstance(s.slider, Knob) for s in sp.fx.values())
    reverb = sp.fx["reverb"]
    drag(reverb.slider, -DRAG_PX // 2)   # up half the travel: half way
    pump()
    assert abs(reverb.value() - 0.5) < 0.02
    assert window.engine.sound_fx.get("reverb") == reverb.value()   # heard at once
    assert reverb.val.text() == "50%"
    drag(reverb.slider, DRAG_PX)   # down past the bottom: stops at 0
    pump()
    assert reverb.value() == 0
    bass = sp.fx["bass"]
    drag(bass.slider, -40)
    pump()
    assert bass.value() > 0
    QTest.mouseDClick(bass.slider, L)   # back to "no change", the middle of a ±dB knob
    pump()
    assert bass.value() == 0 and "bass" not in window.engine.sound_fx
    bass.slider.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(bass.slider, Qt.Key.Key_Down)   # the keys: a slider's own
    pump()
    assert bass.value() < 0


def test_edit_sound_keeps_its_sliders(window):  # noqa: F811
    from soundboard.features.effects.soundpanel import SoundPanel
    from soundboard.features.effects.speedpitch import PITCH, SPEED, VOLUME, VOLUME_QUICK
    p = SoundPanel(SPEED, PITCH, VOLUME, VOLUME_QUICK, narrow=True)
    assert not any(isinstance(s.slider, Knob) for s in p.knobs.values())
