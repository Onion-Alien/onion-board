"""The wheel over a volume's % box changes it (1 % a notch); over its slider the page
still scrolls."""
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from soundboard.ui.kit.panels.panelcontrols import VolumeControl


def _wheel(w, dy):
    ev = QWheelEvent(QPointF(5, 5), QPointF(w.mapToGlobal(QPoint(5, 5))), QPoint(0, 0),
                     QPoint(0, dy), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(w, ev)


def test_wheel_over_the_box_steps_the_volume(qapp):
    vc = VolumeControl(1.0)
    got = []
    vc.changed.connect(got.append)
    _wheel(vc.spin, 120)
    _wheel(vc.spin, 120)
    assert vc.spin.value() == 102 and vc.slider.value() == 102
    assert not vc.spin.lineEdit().hasSelectedText()
    _wheel(vc.spin, -360)
    assert vc.spin.value() == 99
    assert got[-1] == 0.99
    for _ in range(3):   # touchpad: part-notches add up to one
        _wheel(vc.spin, 40)
    assert vc.spin.value() == 100


def test_wheel_stops_at_the_ends(qapp):
    vc = VolumeControl(0.0)
    _wheel(vc.spin, -120)
    assert vc.spin.value() == 0


def test_wheel_over_the_slider_leaves_it(qapp):
    vc = VolumeControl(1.0)
    _wheel(vc.slider, 120)
    assert vc.slider.value() == 100
