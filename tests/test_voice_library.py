"""Opening and auditioning a draft must not switch the live voice."""
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from soundboard.speech.ai import aipreview
from test_voicepanel import panel  # noqa: F401


def test_library_preview_and_apply(panel, monkeypatch):  # noqa: F811
    v, _ = panel
    v.resize(1200, 800)
    v.show()
    fx = v.fx
    fx.pick("Robot")
    tile = fx._tile["Chipmunk"]
    fx.bar.search.setText("chip")
    assert fx.bar.library.view() == "grid"
    fx.bar.library.buttons["list"].click()
    assert fx._tile_cols == 1 and fx.bar.text() == "chip"
    fx.bar.library.buttons["grid"].click()
    QTest.qWait(100)
    assert fx._tile_cols >= 3
    heard = []
    monkeypatch.setattr(fx, "hear", lambda *args: heard.append(args))
    for tool in ("play", "sliders"):
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile.tool_rect(tool).center())
    d = v.drawer
    assert heard == [("Chipmunk",)] and d.key == "Chipmunk"
    d.knobs["pitch"][0].setValue(4)
    d.preview()
    assert heard[-1][1]["pitch"]["semitones"] == 2
    assert fx.preset == "Robot" and fx.btn_power.isChecked()
    d.reset()
    assert d.draft()["pitch"]["semitones"] == 8
    d.knobs["tone"][0].setValue(-3)
    d.apply.click()
    assert fx.spec()["effects"]["tone"]["bass"] == -3
    assert fx.spec()["effects"]["pitch"]["semitones"] == 8
    QTest.qWait(250)
    assert d.isHidden()


def test_ai_draft_is_local_to_one_voice(panel, monkeypatch):  # noqa: F811
    v, _ = panel
    ai, d = v.ai, v.drawer
    ai.set_modules([], voices=[{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
    ai.pick("a")
    ai.bar.library.buttons["list"].click()
    assert ai._tile_cols == 1
    ai._tile["b"].tune.emit()
    d.knobs["pitch"][0].setValue(-5)
    heard, used = [], []
    monkeypatch.setattr(ai, "hear_card", lambda *args: heard.append(args))
    monkeypatch.setattr(ai, "use", used.append)
    d.preview()
    assert heard[0][0]["id"] == "b" and heard[0][1]["pitch"]["semitones"] == -2.5
    assert not v.ai_fx and ai.current_voice() == "a"
    d.apply.click()
    assert used == ["b"] and "a" not in v.ai_fx
    assert v.ai_fx["b"]["pitch"]["semitones"] == -2.5


def test_preview_does_not_change_cached_audio():
    y = np.sin(np.arange(16000, dtype=np.float32) / 50)
    sample = np.stack([y, y], axis=1)
    original = sample.copy()
    edited = aipreview.with_effects(sample, {"tone": {"on": True, "bass": 5}})
    assert np.array_equal(sample, original)
    assert edited.shape[1] == 2 and np.isfinite(edited).all()
    assert 0 < np.max(np.abs(edited)) <= 0.801


def test_edit_drawer_keeps_scrolled_cards_in_place(panel):  # noqa: F811
    v, _ = panel
    v.resize(1100, 560)
    v.show()
    QTest.qWait(200)
    tile = v.fx._tile["Sheep"]
    v._scroll.ensureWidgetVisible(tile, 0, 100)
    bar = v._scroll.verticalScrollBar()
    assert bar.value() > 0

    def layout():
        return v._scroll.width(), bar.value(), tile.mapTo(v, tile.rect().center())

    before = layout()
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile.tool_rect("sliders").center())
    QTest.qWait(250)
    assert v.drawer.isVisible()
    assert layout() == before
    QTest.keyClick(v.drawer.knobs["pitch"].slider, Qt.Key.Key_Escape)
    QTest.qWait(250)
    assert v.drawer.isHidden()
    assert layout() == before
