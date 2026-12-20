"""Non-compact ParamSlider paints its name, value and end labels directly."""
from PySide6.QtWidgets import QLabel, QWidget

from engine.dsp import voicefx
from soundboard.features.effects.fxcontrols import ParamSlider


def test_paramslider_paints_labels_with_one_child_widget(qapp):
    q = voicefx.Param("mix", "Mix", 0.0, 1.0, 0.5, "", ends=("Dry", "Wet"))
    s = ParamSlider(q, 0.5, compact=False)
    s.resize(240, s.sizeHint().height())

    # Only the _NotchSlider child exists (zero QLabels).
    assert s.findChildren(QLabel) == []
    assert len(s.findChildren(QWidget)) == 1
    assert s.name.text() == "Mix"
    assert s.val.text() == "50%"

    s.set_value(0.75)
    assert s.val.text() == "75%"
    pm = s.grab()
    assert not pm.isNull()
