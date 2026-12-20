"""The wheel over a Live controls knob turns it, one typed step a notch (1 dB, 1 %)."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from soundboard.audio import liveknobs
from soundboard.ui.kit.controls.knob import Knob
from soundboard.features.effects.soundpanel import as_knob, popup_slider


def _wheel(w, dy):
    ev = QWheelEvent(QPointF(5, 5), QPointF(w.mapToGlobal(QPoint(5, 5))), QPoint(0, 0),
                     QPoint(0, dy), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(w, ev)
    return ev.isAccepted()


def _knob(q):
    s = as_knob(popup_slider(q, q.default))
    assert isinstance(s.slider, Knob)
    return s


def test_wheel_steps_bass_a_db_a_notch(qapp):
    s = _knob(liveknobs.BASS)
    got = []
    s.changed.connect(lambda: got.append(s.value()))
    _wheel(s.slider, 120)
    _wheel(s.slider, 120)
    assert s.value() == 2 and got[-1] == 2
    _wheel(s.slider, -360)
    assert s.value() == -1
    assert not s.val.lineEdit().hasSelectedText()


def test_wheel_steps_a_percent_knob_one_percent(qapp):
    s = _knob(liveknobs.REVERB)
    _wheel(s.slider, 120)
    assert abs(s.value() - 0.01) < 1e-9
    for _ in range(3):   # touchpad: part-notches add up to one
        _wheel(s.slider, 40)
    assert abs(s.value() - 0.02) < 1e-9


def test_wheel_stops_at_the_ends(qapp):
    s = _knob(liveknobs.MUFFLE)
    _wheel(s.slider, -120)
    assert s.value() == 0


def test_disabled_knob_stays_put(qapp):
    s = _knob(liveknobs.ECHO)
    s.slider.setEnabled(False)
    _wheel(s.slider, 120)
    assert s.value() == 0
