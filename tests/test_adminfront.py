"""Games run as admin (soundboard.control.hotkeys.adminfront): Windows keeps their keys from the board,
so a full-screen admin window in front gets a notice with Restart as admin."""
import os

from conftest import process_events, said
from PySide6.QtWidgets import QApplication
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.control.hotkeys import adminfront
from soundboard.core.startup import autostart
from soundboard.ui.kit import toast


def run_loop(monkeypatch, fronts, admins, fullscreen=lambda pid: True):
    """Drive Watcher._loop over `fronts` (the pid in front at each look); the
    programs in `admins` run as admin. What it reported, in order."""
    from soundboard.core import tips
    w = adminfront.Watcher()
    seen, asked, left = [], [], list(fronts)
    w.found.connect(seen.append)

    def front():
        if not left:
            w.stop()
            return 0
        front.pid = left.pop(0)
        return front.pid
    front.pid = 0
    monkeypatch.setattr(adminfront, "EVERY_S", 0)
    monkeypatch.setattr(adminfront, "front_pid", front)
    monkeypatch.setattr(tips, "fullscreen_in_front", lambda: fullscreen(front.pid))
    monkeypatch.setattr(adminfront, "elevated",
                        lambda pid=None: asked.append(pid) or pid in admins)
    monkeypatch.setattr(adminfront, "exe_name", lambda pid: f"game{pid}.exe")
    w._loop()
    return seen, asked


def test_full_screen_admin_game_reported_once(monkeypatch):
    seen, asked = run_loop(monkeypatch, [5, 5, 7, 5, 9, 9], admins={5, 9})
    assert seen == ["game5.exe", "game9.exe"]
    assert asked == [5, 7, 9]   # each program asked once


def test_not_full_screen_or_not_admin_or_the_board(monkeypatch):
    me = os.getpid()
    seen, asked = run_loop(monkeypatch, [me, 3, 4, 4], admins={me, 3, 4},
                           fullscreen=lambda pid: pid != 4)   # Task Manager, windowed
    assert seen == ["game3.exe"] and me not in asked and 4 not in asked
    seen, _ = run_loop(monkeypatch, [6, 6], admins=set())
    assert seen == []


def test_restart_args_drop_one_off_ones(window, monkeypatch):  # noqa: F811
    import sys
    monkeypatch.setattr(sys, "argv", ["main.py", autostart.TRAY_ARG, "--restart-after",
                                      "123", "--resume-setup"])
    assert window.restart_args() == ["main.py", "--restart-after", str(os.getpid())]


def notice(w):
    return [t for t in toast.shown(w) if t.key == "admin-game"]


def test_notice_restarts_as_admin(window, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(adminfront, "start_elevated", lambda args: calls.append(args) or True)
    monkeypatch.setattr(window, "quit_app", lambda: calls.append("quit"))
    window.hkctl._admin_in_front("game.exe")
    [t] = notice(window)
    assert "can't reach this game" in said(window) and t.kind == "warn"
    assert t.card.action.text() == "Restart as admin"
    t.card.action.click()
    process_events(QApplication.instance(), lambda: "quit" in calls)
    assert calls == [window.restart_args(), "quit"]


def test_notice_answered_no_keeps_running(window, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(adminfront, "start_elevated", lambda args: False)
    monkeypatch.setattr(window, "quit_app", lambda: calls.append("quit"))
    window.hkctl._admin_in_front("game.exe")
    notice(window)[0].card.action.click()
    process_events(QApplication.instance(), lambda: "without admin" in said(window))
    assert "without admin" in said(window) and calls == []


def test_no_notice_while_hotkeys_are_off(window):  # noqa: F811
    window.hkctl._hotkeys_off = True
    window.hkctl._admin_in_front("game.exe")
    assert notice(window) == []


def test_elevated_reads_this_process():
    assert adminfront.elevated() in (True, False)
    assert adminfront.exe_name(os.getpid()).lower().startswith("python")


def test_a_window_handle_above_31_bits(monkeypatch):
    """ctypes refused it (ArgumentError), so the watcher stopped looking."""
    import ctypes
    import sys

    import pytest
    if sys.platform != "win32":
        pytest.skip("Windows only")
    real = ctypes.WinDLL

    def dll(name, **kw):
        u = real(name, **kw)
        if name == "user32":
            u.GetForegroundWindow = lambda: 0xFFFFFFFF80010203
            u.GetForegroundWindow.restype = None
        return u
    monkeypatch.setattr(ctypes, "WinDLL", dll)
    monkeypatch.setattr(adminfront, "_user32", None)   # set up again, from the dll above
    assert adminfront.front_pid() == 0          # no such window: no process, no exception
    tips = real_tips()
    tips._user32 = None
    assert tips.fullscreen_in_front() is False


def real_tips():
    """A copy of soundboard.core.tips of its own: the tests' conftest swaps the real
    fullscreen_in_front out for the whole run."""
    import importlib.util

    from soundboard.core import tips
    spec = importlib.util.spec_from_file_location("tips_for_real", tips.__file__)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_looking_at_the_front_window_keeps_nothing():
    """The watcher looks every EVERY_S for as long as the app runs, the board left idle
    too. Each look made its own ctypes struct class, and ctypes kept a pointer type for
    each one for good: ~1,000 Python objects a minute, ~10 MB an hour."""
    import ctypes
    import gc
    import sys

    import pytest
    if sys.platform != "win32":
        pytest.skip("Windows only")
    tips = real_tips()

    def look(n):
        for _ in range(n):
            adminfront.front_pid()
            tips.fullscreen_in_front()

    look(5)   # set up once
    gc.collect()
    cache = getattr(ctypes, "_pointer_type_cache", {})
    objects, pointers = len(gc.get_objects()), len(cache)
    look(300)   # ten minutes' worth
    gc.collect()
    assert len(cache) == pointers
    assert len(gc.get_objects()) - objects < 50
