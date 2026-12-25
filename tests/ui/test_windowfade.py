"""Window fades where the system has none (Wayland): solid at once, and Qt isn't asked for
one frame after frame. (Qt's offscreen platform has none either and gives the same warning,
so it's Qt's own that is counted here.)"""
import time

import pytest
from PySide6.QtCore import qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog

from soundboard.ui.kit.dialogs import modals
from test_overlay import make  # noqa: F401


@pytest.fixture
def refused(qapp, monkeypatch):
    """What Qt said about fading, on a Linux desktop with Wayland."""
    monkeypatch.setattr(QGuiApplication, "platformName", staticmethod(lambda: "wayland"))
    said = []
    before = qInstallMessageHandler(
        lambda _k, _c, msg: said.append(msg) if "window opacity" in msg else None)
    yield said
    qInstallMessageHandler(before)


def spin(qapp, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)


def test_the_overlay_comes_and_goes_at_once(qapp, make, refused):  # noqa: F811
    win = make().window
    win.present()
    assert win.isVisible() and win.windowOpacity() == 1.0
    spin(qapp, 0.2)
    win.dismiss()
    assert not win.isVisible()   # (it stayed up, solid, for as long as the fade took)
    spin(qapp, 0.2)
    assert refused == []


def test_a_dialog_is_never_hidden(qapp, refused):
    dlg = QDialog()
    modals._polished(dlg)
    dlg.show()
    assert dlg.windowOpacity() == 1.0
    spin(qapp, modals.SHOW_ANYWAY_MS / 1000 + 0.05)
    dlg.close()
    assert refused == []
