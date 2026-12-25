"""The first ✕ asks: keep running in the tray, or close fully."""
import sys

from PySide6.QtGui import QCloseEvent
import pytest
from soundboard.core.reports import usage
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen



@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


class Tray:
    def isVisible(self):
        return True

    def hide(self):
        pass

    def showMessage(self, *a):
        pass


def press_x(window):
    ev = QCloseEvent()
    window.closeEvent(ev)
    return ev


def setup(window, mp):
    mp.setattr(window, "tray", Tray())
    mp.setattr(window, "shutdown", lambda: None)
    mp.setattr(window, "close", lambda: press_x(window))
    window.cfg.tray, window.cfg.close_asked = True, False
    window.show()


def finish(window):
    if window._close_ask is not None:
        window._close_ask.reject()
    window.cfg.close_asked = True


def test_first_x_asks_and_the_window_stays(window, monkeypatch, qapp):
    with monkeypatch.context() as mp:
        setup(window, mp)
        assert not press_x(window).isAccepted()
        dlg = window._close_ask
        assert dlg is not None and dlg.isVisible() and window.isVisible()
        assert not press_x(window).isAccepted() and window._close_ask is dlg   # only one
        finish(window)


def test_keep_running_hides_and_never_asks_again(window, monkeypatch, qapp):
    with monkeypatch.context() as mp:
        setup(window, mp)
        press_x(window)
        monkeypatch.setattr(usage, "_used", set())
        monkeypatch.setattr(usage.net, "allowed", lambda _f: True)
        window._close_ask.keep_btn.click()
        assert usage._used == {"close-ask-keep"}
        assert window.cfg.close_asked and window.cfg.tray and window._close_ask is None
        assert not window.isVisible()
        window.show()
        assert not press_x(window).isAccepted()
        assert window._close_ask is None and not window.isVisible()


def test_close_fully_quits_and_turns_the_tray_setting_off(window, monkeypatch, qapp):
    closed = []
    with monkeypatch.context() as mp:
        setup(window, mp)
        mp.setattr(window, "close", lambda: closed.append(press_x(window).isAccepted()))
        press_x(window)
        monkeypatch.setattr(usage, "_used", set())
        monkeypatch.setattr(usage.net, "allowed", lambda _f: True)
        window._close_ask.quit_btn.click()
        assert usage._used == {"close-ask-quit"}
        assert window.cfg.close_asked and not window.cfg.tray
        assert closed == [True]
    window.cfg.tray = True


def test_esc_keeps_the_window_and_asks_next_time(window, monkeypatch, qapp):
    with monkeypatch.context() as mp:
        setup(window, mp)
        press_x(window)
        monkeypatch.setattr(usage, "_used", set())
        monkeypatch.setattr(usage.net, "allowed", lambda _f: True)
        window._close_ask.reject()
        assert not usage._used
        assert window._close_ask is None and window.isVisible()
        assert not window.cfg.close_asked and window.cfg.tray
        press_x(window)
        assert window._close_ask is not None
        finish(window)


def test_a_real_quit_never_asks(window, monkeypatch, qapp):
    with monkeypatch.context() as mp:
        setup(window, mp)
        window._on_session_end()   # Windows signing out, an installer closing the app
        assert press_x(window).isAccepted() and window._close_ask is None
        window._quitting = False
        window.cfg.close_asked = True


def test_closed_by_windows_while_it_loads_is_no_failed_start(window, monkeypatch, tmp_path):
    """Signing out, or an installer, during a slow start: the next start counted it."""
    from soundboard.core.startup import bootmark
    from soundboard.sounds import library
    monkeypatch.setattr(library, "APP_DIR", tmp_path)
    bootmark.mark("2.16.0", tmp_path)
    window._on_session_end()
    window._quitting = window._session_ending = False
    assert not (tmp_path / bootmark.NAME).exists()


def test_no_question_while_windows_has_no_screen(window, monkeypatch, qapp):
    """Every monitor off or unplugged for a moment: Qt has no screen, so a window's
    screen() and the primary screen are both None. The ✕ then hides to the tray without
    building the question (which measured the screen and failed), and asks next time."""
    from PySide6.QtWidgets import QApplication
    with monkeypatch.context() as mp:
        setup(window, mp)
        with monkeypatch.context() as gone:
            gone.setattr(QApplication, "screens", staticmethod(lambda: []))
            gone.setattr(QApplication, "primaryScreen", staticmethod(lambda: None))
            gone.setattr(type(window), "screen", lambda _self: None)
            assert not press_x(window).isAccepted() and window._close_ask is None
            assert not window.isVisible() and not window.cfg.close_asked
        window.show()   # a monitor is back: the next ✕ asks
        assert not press_x(window).isAccepted() and window._close_ask is not None
        finish(window)


def test_no_question_while_the_window_is_hidden(window, monkeypatch, qapp):
    with monkeypatch.context() as mp:
        setup(window, mp)
        window.hide()
        assert not press_x(window).isAccepted() and window._close_ask is None
        window.cfg.close_asked = True


def test_close_screen_check_avoids_qapplication_screens_list(window, monkeypatch, qapp):
    """Checking for a screen on the first close uses primaryScreen() rather than
    QApplication.screens(), avoiding a QList<QScreen *> copy and wrapper walk."""
    from PySide6.QtWidgets import QApplication
    with monkeypatch.context() as mp:
        setup(window, mp)
        mp.setattr(QApplication, "screens",
                   staticmethod(lambda: (_ for _ in ()).throw(AssertionError("screens() called"))))
        assert not press_x(window).isAccepted() and window._close_ask is not None
        finish(window)


def close_message(mid=0x0010):
    from ctypes import addressof, wintypes
    msg = wintypes.MSG()
    msg.message = mid
    return msg, addressof(msg)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows messages")
@pytest.mark.parametrize("asked", [True, False])
def test_end_task_in_task_manager_ends_the_app(window, monkeypatch, qapp, asked):
    """It went to the tray instead (or asked), so Windows took it for hung and its icon
    stayed for minutes."""
    from soundboard.control.hotkeys import adminfront
    from soundboard.core import app as core_app
    done = []
    with monkeypatch.context() as mp:
        setup(window, mp)
        window.cfg.close_asked = asked
        mp.setattr(window.tray, "hide", lambda: done.append("icon gone"), raising=False)
        mp.setattr(window, "shutdown", lambda: done.append("saved"))
        mp.setattr(core_app, "end_process", lambda code: done.append(("ended", code)))
        mp.setattr(adminfront, "front_pid", lambda: 77)
        mp.setattr(adminfront, "exe_name", lambda pid: "Taskmgr.exe" if pid == 77 else "")
        msg, at = close_message()
        assert window.nativeEvent(b"windows_generic_MSG", at) == (True, 0)
        assert done == ["icon gone", "saved", ("ended", 0)]
        assert window._close_ask is None
        window._quitting = False
        window.cfg.close_asked = True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows messages")
def test_only_a_close_with_task_manager_in_front_counts(monkeypatch):
    from soundboard.control.hotkeys import adminfront
    from soundboard.ui.window import windowlife
    for mid, is_close in ((0x0010, True), (0x0018, False), (0x0112, False)):
        msg, at = close_message(mid)
        assert windowlife.closing(at) is is_close
    monkeypatch.setattr(adminfront, "front_pid", lambda: 77)
    for exe, ours in (("Taskmgr.exe", True), ("OnionBoard.exe", False),   # (our own ✕)
                      ("explorer.exe", False), ("", False)):              # (the taskbar)
        monkeypatch.setattr(adminfront, "exe_name", lambda _pid, exe=exe: exe)
        assert windowlife.from_task_manager() is ours
