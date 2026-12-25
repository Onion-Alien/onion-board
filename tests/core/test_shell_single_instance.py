"""A second launch while the first is still starting up brings the first to the
front instead of saying "already open, look in the tray"."""
import ctypes
import os
import uuid

import pytest

from conftest import own_time
from soundboard.core.startup import singleinstance as si

pytestmark = pytest.mark.windows   # Windows' named mutex


@pytest.fixture
def instance(monkeypatch):
    """A private instance name, so the real, running app is never found."""
    monkeypatch.setattr(si, "INSTANCE_NAME", f"onionboard-test-{os.getpid()}-{uuid.uuid4().hex}")
    boxes = []
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: boxes.append(a)))
    return boxes


def test_second_launch_waits_for_a_first_one_still_starting(qapp, instance, monkeypatch):
    assert si.claim_single_instance()   # the first copy: holds the lock, not listening yet
    servers = []

    def sleep(_s):   # the first copy gets as far as listening while the second waits
        if not servers:
            servers.append(si.listen_for_second_launch(qapp, lambda: None))
    own_time(monkeypatch, si, sleep=sleep)
    assert not si.claim_single_instance()   # the second copy
    assert instance == []                   # no "already open" message
    from conftest import process_events
    process_events(qapp, lambda: servers[0].show_requested, 3)
    assert servers[0].show_requested        # the first one will show its window
    servers[0].close()


def test_second_launch_gives_up_and_says_so(qapp, instance, monkeypatch):
    assert si.claim_single_instance()
    monkeypatch.setattr(si, "CONNECT_SECONDS", 0.3)
    assert not si.claim_single_instance()
    assert len(instance) == 1


def test_window_comes_to_front_on_a_normal_start_only():
    """The splash never takes the focus, so a normal start (the installer's "Open Onion
    Board now") must bring the window forward itself, or it lands behind the browser;
    a start with Windows (--tray) must not take the focus from a game."""
    from soundboard.core.startup.autostart import TRAY_ARG
    assert si.comes_to_front(["main.py"], False)
    assert si.comes_to_front(["main.py", "--resume-setup"], False)
    assert not si.comes_to_front(["main.py", TRAY_ARG], False)
    assert si.comes_to_front(["main.py", TRAY_ARG], True)   # launched again meanwhile
    assert not si.comes_to_front(["main.py", "--restarted"], False)   # after a crash


def test_bring_to_front_raises_and_activates(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget
    w = QWidget()
    calls = []
    monkeypatch.setattr(w, "raise_", lambda: calls.append("raise"))
    monkeypatch.setattr(w, "activateWindow", lambda: calls.append("activate"))
    w.show()
    si.bring_to_front(w)   # the Windows part never throws, even for an offscreen window
    assert calls == ["raise", "activate"]
    w.close()


def release_lock():
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(si.take_lock.handle))


def test_uninstaller_asks_the_running_one_to_quit(qapp, instance, monkeypatch):
    """--quit-running: the open board quits like the tray's Quit (settings saved) and
    the lock is gone, so it can't go on running, and counting, after the uninstall."""
    assert si.claim_single_instance()
    quits = []

    class Window:
        def quit_app(self):   # what the real quit ends in: the lock freed
            quits.append(1)
            release_lock()
    window = Window()
    server = si.listen_for_second_launch(qapp, lambda: window)
    own_time(monkeypatch, si, sleep=lambda _s: qapp.processEvents())
    assert si.running()
    assert si.ask_running_to_quit(5)
    assert quits == [1] and not si.running()
    server.close()


def test_quit_gives_up_on_one_that_never_quits(qapp, instance, monkeypatch):
    assert si.claim_single_instance()
    server = si.listen_for_second_launch(qapp, lambda: None)   # still starting: no window
    own_time(monkeypatch, si, sleep=lambda _s: qapp.processEvents())
    assert not si.ask_running_to_quit(0.5)   # the uninstaller then ends it
    assert not server.show_requested         # a quit is never taken for "show yourself"
    release_lock()
    server.close()


def test_nothing_running_is_nothing_to_quit(instance):
    assert not si.running()
    assert si.ask_running_to_quit(0.1)


def test_uninstaller_closes_the_board_before_it_counts():
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[2] / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text("utf-8")
    unins = iss[iss.index("procedure CurUninstallStepChanged("):]
    unins = unins[:unins.index("\nend;")]
    assert unins.index("'--quit-running'") < unins.index("BoardProcesses(True)") \
        < unins.index("'--uninstall-count'")


def test_uninstaller_spares_its_own_first_half():
    """BoardProcesses ends what runs from {app}: unins000.exe is there too, waiting for
    the uninstall's second half, and ending it made the uninstall return -1."""
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[2] / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text("utf-8")
    procs = iss[iss.index("function BoardProcesses(Kill: Boolean): Integer;\nvar"):]
    procs = procs[:procs.index("\nend;")]
    assert "-notlike ''unins*''" in procs


@pytest.mark.windows
def test_a_copy_the_installer_ends_while_it_loads_leaves_no_failed_start(tmp_path):
    """The old version opened again while its update got going is ended by the installer:
    its breadcrumb stayed, and the new version counted a start that had failed. The
    installer's own script is run here, on a stand-in for the app."""
    import json
    import re
    import shutil
    import subprocess
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[2] / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text("utf-8")
    body = iss[iss.index("function BoardProcesses(Kill: Boolean): Integer;\nvar"):]
    body = body[body.index("if Kill then"):body.index("Lines := Lines + 'Set-Content")]
    script = "".join(m.replace("''", "'") + ("\n" if line.rstrip().rstrip(";").endswith("#10") or
                                            "#13#10" in line else "")
                     for line in body.splitlines()
                     for m in re.findall(r"'((?:[^']|'')*)'", line))
    (tmp_path / "OnionBoard").mkdir()
    crumb = tmp_path / "OnionBoard" / "starting.txt"
    shell = shutil.which("powershell")

    def end(pid_in_note):
        crumb.write_text(json.dumps({"version": "2.15.1", "pid": pid_in_note(app.pid)}), "utf-8")
        subprocess.run([shell, "-NoProfile", "-Command",
                        f"$p = @(Get-Process -Id {app.pid})\n{script}"],
                       env=dict(os.environ, APPDATA=str(tmp_path)), timeout=60, check=True)
        assert app.wait(10) is not None
    app = subprocess.Popen([shutil.which("ping"), "-n", "60", "127.0.0.1"],
                           stdout=subprocess.DEVNULL)
    end(lambda pid: pid)
    assert not crumb.exists()
    app = subprocess.Popen([shutil.which("ping"), "-n", "60", "127.0.0.1"],
                           stdout=subprocess.DEVNULL)
    end(lambda pid: pid + 1)   # another copy's, left before: that one did die
    assert crumb.exists()


def test_behind_a_pinned_window_goes_under_it_not_pinned():
    """Coming up behind an always-on-top window must not pin the board on top too."""
    assert si.behind(1234, pinned=False) == 1234
    assert si.behind(1234, pinned=True) == si.HWND_NOTOPMOST


def test_stay_behind_a_pinned_window_leaves_ours_unpinned():
    from ctypes import wintypes as wt

    u = ctypes.WinDLL("user32")
    H = ctypes.c_void_p
    u.CreateWindowExW.restype = H
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, H, H, H, H]
    u.SetWindowPos.argtypes = [H, H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               wt.UINT]
    u.GetWindowLongW.argtypes = [H, ctypes.c_int]
    u.DestroyWindow.argtypes = [H]
    # never shown, far off screen: a pinned tool window and an ordinary one
    pinned = u.CreateWindowExW(0x8 | 0x80, "Static", "pinned", 0x80000000,
                               -9000, -9000, 10, 10, None, None, None, None)
    ours = u.CreateWindowExW(0, "Static", "ours", 0x80000000,
                             -9000, -9000, 10, 10, None, None, None, None)
    try:
        assert u.GetWindowLongW(pinned, -20) & 0x8
        u.SetWindowPos(ours, H(si.behind(pinned, True)), 0, 0, 0, 0, 0x13)
        assert not u.GetWindowLongW(ours, -20) & 0x8
    finally:
        u.DestroyWindow(ours)
        u.DestroyWindow(pinned)
