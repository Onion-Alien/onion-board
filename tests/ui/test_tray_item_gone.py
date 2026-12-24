"""The tray menu's Bun item counted as deleted (how that came about:
test_focuschain.test_tab_in_the_overlay_editor): a theme change that touched it stopped
halfway, and opening the tray's menu was an error."""
import logging

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QSystemTrayIcon
from shiboken6 import isValid

from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def _tray(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    if window.tray is None:
        window._init_tray()
    return window.tray.contextMenu()


def test_a_theme_change_finishes_without_the_item(window, monkeypatch, caplog):  # noqa: F811
    menu = _tray(window, monkeypatch)
    item = window._tray_bun
    item.deleteLater()   # (shiboken6.delete frees a menu's item twice: a crash at the end)
    QCoreApplication.sendPostedEvents(item, QEvent.Type.DeferredDelete)
    assert not isValid(item)
    last = []   # the last thing a theme change does
    monkeypatch.setattr(window.fitctl, "theme_changed", lambda: last.append(True))
    name = "light" if window.cfg.theme != "light" else "midnight"
    with caplog.at_level(logging.WARNING):
        window.themectl.apply_theme(name)
        window.themectl.apply_theme(name)
        menu.aboutToShow.emit()
    assert last
    assert sum("Bun item is gone" in r.message for r in caplog.records) == 1   # said once


def test_the_item_still_says_what_it_does(window, monkeypatch):  # noqa: F811
    menu = _tray(window, monkeypatch)
    window._tray_bun.setText("")
    menu.aboutToShow.emit()
    assert window._tray_bun.text() == "Turn into Bun"
