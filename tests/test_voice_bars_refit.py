"""Regression tests for VoicePanel picked bars staying pinned without redundant signals."""
from __future__ import annotations

from PySide6.QtWidgets import QApplication

from soundboard.audio.engine import Engine
from soundboard.features.voice.voicepanel import VoicePanel


def test_picked_bars_stay_pinned_and_emit_room_changed_on_toggle(qapp):
    """Active voice bars stay pinned in VoicePanel and signal room_changed when shown or
    hidden, keeping the scroll area's minimum height at 0."""
    vp = VoicePanel(Engine(), {}, {})
    vp.show()
    QApplication.processEvents()

    rooms: list[int] = []
    vp.room_changed.connect(lambda: rooms.append(vp._scroll.minimumHeight()))

    vp.fx.btn_power.setChecked(True)
    QApplication.processEvents()
    assert vp.fx.picked.parentWidget() is vp
    assert vp.fx.picked.property("pinned") is True
    assert vp.fx.picked.isVisible()
    assert vp._scroll.minimumHeight() == 0
    assert rooms

    vp.fx.btn_power.setChecked(False)
    QApplication.processEvents()
    assert not vp.fx.picked.isVisible()
    assert vp._scroll.minimumHeight() == 0
    vp.close()
