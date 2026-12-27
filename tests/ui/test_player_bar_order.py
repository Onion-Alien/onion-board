"""The player bar in a narrowing window: its parts go in one order (the volume for others
first, the sound's name last) and none comes back at a smaller width. And a theme with
a wider font fits the window again, with no resize to do it."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication
from test_mainwindow import window  # noqa: F401

from soundboard.ui.window.appearance import fitcontrol


def _idle():
    for _ in range(10):
        QApplication.processEvents()


def _gone(w) -> list[str]:
    parts = {"volume": w.vol_sound, "repeat": w.btn_repeat, "speed": w.speed_btn,
             "name": w.np_name}
    return [k for k, x in parts.items() if x.isHidden()]


def test_player_parts_go_in_order_and_stay_gone(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fitcontrol, "SETTLE_MS", 0)   # each width settled, as when idle
    w = window
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.resize(1000, 760)
    _idle()
    w.playctl.play("s0")
    _idle()
    went: list[str] = []
    for dragging in (True, False):
        w.resize(1000, 760)
        w.fitctl._fit.reset()
        w.fitctl._refit()
        _idle()
        went.clear()
        w.fitctl.live(dragging)
        # down to where the side rail folds to its icons (more room for everything)
        for width in range(1000, 590, -10):
            w.resize(width, 760)
            _idle()
            if not dragging:
                w.fitctl._refit()
                _idle()
            gone = _gone(w)
            assert gone[:len(went)] == went, (width, went, gone)   # nothing came back
            went[:] = gone
        w.fitctl.live(False)
        _idle()
        # (the side rail folds before the speed and the name have to go)
        order = ["volume", "repeat", "speed", "name"]
        assert len(went) >= 2 and went == order[:len(went)], (dragging, went)


def test_a_wider_font_fits_the_levels_strip_again(window):  # noqa: F811
    w = window
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.themectl._apply_theme("Dark")
    w.resize(1180, 720)
    _idle()
    w.fitctl._refit()
    _idle()
    w.themectl._apply_theme("Amber Terminal")   # a pixel font, wider than Dark's
    _idle()
    assert w.fitctl._mixer_fits()
    box = w.chk_mic
    assert box.isVisible() and box.width() >= box.sizeHint().width()
