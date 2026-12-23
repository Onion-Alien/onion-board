"""On a full-screen 27" window a slider stays a length you can aim at, not a line across it."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QSlider

from soundboard.ui.kit.controls.seek import EDIT_SLIDER_MAX_W, SLIDER_MAX_W
from test_mainwindow import window  # noqa: F401


def _shown(root) -> dict[str, int]:
    return {s.accessibleName(): s.width() for s in root.findChildren(QSlider)
            if s.orientation() == Qt.Orientation.Horizontal and s.isVisible()}


def _settle(qapp):
    for _ in range(8):
        qapp.processEvents()


def test_the_players_bars_fill_a_wide_window(window, qapp):  # noqa: F811
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    sizes = []
    for width in (900, 1920, 2560):   # narrow first: the fitter sets the meter's most as it goes
        w.resize(width, 900)
        _settle(qapp)
        sizes.append((w.seek.width(), w.out_meter.width()))
    # all of the extra room goes to the two bars, none of it to a gap beside them
    assert sizes[2][0] - sizes[1][0] >= 600
    assert sizes[2][1] - sizes[1][1] >= 600
    # the volume stays a small slider with its % beside it: the spare room isn't in there
    assert w.vol_sound.width() <= w.vol_sound.sizeHint().width()
    seek_end = w.seek.mapTo(w, QPoint(w.seek.width(), 0)).x()
    assert w.speed_btn.mapTo(w, QPoint(0, 0)).x() - seek_end < 40


def test_settings_sliders_stop_growing(window, qapp):  # noqa: F811
    window.resize(2560, 1392)
    window.show()
    d = window.setctl.open_settings("storage")
    try:
        _settle(qapp)
        assert _shown(d)["Space limit"] <= SLIDER_MAX_W
        d.show_page("appearance")
        d.look_tabs[1].click()
        _settle(qapp)
        shown = _shown(d)
        assert 200 < shown["Opacity"] <= SLIDER_MAX_W
        assert 200 < shown["Highlight colour hue"] <= SLIDER_MAX_W
    finally:
        window.setctl.close_settings()


def test_the_editors_sliders_stop_growing(window, qapp):  # noqa: F811
    window.show()
    fx = window.voice.fx
    fx.pick("Robot")
    fx.ensure_editor()
    fx.editor_modes.setCurrentIndex(1)
    fx.advanced_editor._select(("fx", "robot"))
    fx.advanced_editor.sync()
    for d in (window.editctl.edit("s0"), fx.dlg):
        d.show()
        d.resize(2560, 1392)
        _settle(qapp)
        shown = _shown(d)
        assert shown and max(shown.values()) <= EDIT_SLIDER_MAX_W, shown
        d.close()
