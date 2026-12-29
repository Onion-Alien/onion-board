"""The hotkey that opens Onion Board: its window comes to the front from the tray, minimised
or behind another app, and it's counted only when the key itself was pressed."""
import sys

import pytest
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

from soundboard.control.hotkeys import winkeys
from soundboard.core.reports import usage
from soundboard.sounds.library import Config


@pytest.fixture
def fronted(monkeypatch):
    asked = []
    monkeypatch.setattr(winkeys, "to_front", lambda hwnd: asked.append(hwnd) or True)
    return asked


def test_the_key_is_registered_and_brings_the_window_back(window, qapp, monkeypatch, fronted):  # noqa: F811
    registered = []
    monkeypatch.setattr(window.hotkeys, "register", lambda m: registered.append(dict(m)))
    window.hkctl.set_global_hotkey("show_hotkey", "f9")
    assert registered[-1]["f9"] == "__show__"
    window.show()
    window.hide()   # in the tray
    window.hotkeys.fired.emit("__show__")
    qapp.processEvents()
    assert window.isVisible()
    window.showMinimized()
    qapp.processEvents()
    window.hotkeys.fired.emit("__show__")
    qapp.processEvents()
    assert not window.isMinimized()
    if sys.platform == "win32":   # Qt's own activateWindow only flashes the taskbar button
        assert fronted == [int(window.winId())] * 2


def test_it_does_nothing_while_hotkeys_are_off(window, monkeypatch, fronted):  # noqa: F811
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    window.hide()
    window.hkctl._hotkeys_off = True
    window.hotkeys.fired.emit("__show__")
    assert not window.isVisible() and not fronted and "open-app-hotkey" not in seen


def test_it_is_counted_by_name_only(window, monkeypatch, fronted):  # noqa: F811
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    window.hotkeys.fired.emit("__show__")
    assert seen.count("open-app-hotkey") == 1
    assert "open-app-hotkey-set" not in usage.features_now(Config())
    assert "open-app-hotkey-set" in usage.features_now(Config(show_hotkey="f9"))
    assert {"open-app-hotkey", "open-app-hotkey-set"} <= set(usage.FEATURES)
