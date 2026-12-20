"""The volume ▾'s pop-up is made on its first open, not with the window."""
from PySide6.QtWidgets import QComboBox, QWidget

from soundboard.ui.kit.controls.volpresets import VolumePresetsButton
from soundboard.ui.kit.panels.panelcontrols import VolumeControl


def test_volume_popup_made_on_first_open_with_its_device_and_value(qapp):
    vol = VolumeControl(0.5)
    b = VolumePresetsButton(vol, "Sounds for others")
    src = QComboBox()
    src.addItems(["Speakers", "Headphones"])
    src.setCurrentIndex(1)
    b.attach_device("Output", src, lambda i: src.setCurrentIndex(i))
    vol.set_value(0.25)
    assert not b._pop_built
    assert len(b.findChildren(QWidget)) < 3

    b.open_pop()
    assert b._pop_built
    assert len(b.pop.findChildren(QWidget)) > 10
    assert b.device_box.currentText() == "Headphones"
    assert abs(b.box.value() - 25.0) < 0.01
    b.pop.hide()


def test_asking_for_a_part_makes_it(qapp):
    b = VolumePresetsButton(VolumeControl(1.0), "My mic")
    assert b.buttons and not b.pop.isVisible() and b._pop_built
