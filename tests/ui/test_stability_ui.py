"""Guards in the window's code against Qt objects gone stale or deleted: a screen's
wrapper after a display change, the set-up guide's cable step on the mic route, and
the download bar's cached pictures."""
from __future__ import annotations

from test_setupwizard import devices, resume, wizard  # noqa: F401  (fake devices)


def test_fit_screen_room_handles_stale_non_screen_wrapper(qapp, monkeypatch):
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    from soundboard.ui.kit.layout import fit

    class _StaleWrapper:
        pass

    class _FakeWidget:
        def screen(self):
            return _StaleWrapper()

    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: _StaleWrapper()))
    rect = fit.screen_room(_FakeWidget())
    assert isinstance(rect, QRect)
    assert rect == fit.NO_SCREEN


def test_fit_screen_room_skips_a_deleted_widget_and_never_invalidates(qapp, monkeypatch):
    """A widget Qt deleted, or one whose screen() hands back another type: the next
    one counts. The odd wrapper is left alone (it may be a live object's)."""
    import shiboken6
    from PySide6.QtWidgets import QApplication, QLabel, QWidget

    from soundboard.ui.kit.layout import fit

    gone = QWidget()
    shiboken6.delete(gone)
    other = QLabel("in use elsewhere")

    class _Odd:
        def screen(self):
            return other

    monkeypatch.setattr(shiboken6, "invalidate", lambda o: (_ for _ in ()).throw(
        AssertionError("invalidated a wrapper it doesn't own")))
    want = QApplication.primaryScreen().availableGeometry()
    assert fit.screen_room(gone, _Odd(), None) == want
    assert shiboken6.isValid(other) and other.text() == "in use elsewhere"


def test_mic_route_with_a_restart_pending_shows_the_restart(wizard, devices):  # noqa: F811
    """The cable installed from the mic's page said Windows must restart: the step
    says so (it showed the other-device card, "Pick the device...", before)."""
    from conftest import devices_done
    from test_setupwizard import _DoneProc

    from soundboard.features.setup.wizard import setupwizard
    devices["cable"] = False
    w, wiz = wizard
    wiz.go(1)
    w.cfg.route = "mic"
    wiz._cable_tries, wiz._proc = 1, _DoneProc(setupwizard.RESTART_NEEDED)
    wiz._tick()
    devices_done(w)
    assert "restart" in wiz.cable_status.text()
    assert not wiz.btn_restart.isHidden()


def test_mic_route_with_the_cable_there_stays_on_the_mic(wizard, devices, monkeypatch):  # noqa: F811
    """Tried the cable, it's there now, but the mic is the route: the mic's page, and
    the cable isn't opened behind its back."""
    from soundboard.features.setup.wizard import cablestep
    w, wiz = wizard
    wiz.go(1)
    w.cfg.route = "mic"
    wiz._cable_tries = 1
    opened = []
    monkeypatch.setattr(cablestep.CableStep, "_open_cable", lambda self: opened.append(1))
    wiz.recheck_cable(rescan=False)
    assert not opened
    assert w.cfg.route == "mic"


def test_download_bar_pictures_are_cached_per_size_dpr_and_theme(qapp, monkeypatch):
    from PySide6.QtGui import QColor, QPixmap

    from soundboard.ui.kit.appearance import theme
    from soundboard.features.downloads import downloadparts as dp

    dp._ROUNDED_CACHE.clear()
    dp._PLACEHOLDER_CACHE.clear()
    src = QPixmap(64, 48)
    src.fill(QColor("red"))
    a = dp._rounded(src, 40, 30, 8, 1.0)
    assert dp._rounded(src, 40, 30, 8, 1.0) is a
    assert dp._rounded(src, 40, 30, 8, 2.0) is not a   # another screen scale
    src.fill(QColor("blue"))                           # changed picture: new key
    assert dp._rounded(src, 40, 30, 8, 1.0) is not a
    p = dp._placeholder(40, 30, 8, 1.0)
    assert dp._placeholder(40, 30, 8, 1.0) is p
    monkeypatch.setitem(theme.T, "accent", "#123456")  # another theme
    assert dp._placeholder(40, 30, 8, 1.0) is not p
    for i in range(100):                               # bounded
        dp._rounded(src, 10 + i, 10, 2, 1.0)
    assert len(dp._ROUNDED_CACHE) <= 64
