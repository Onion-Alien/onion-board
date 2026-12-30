"""Only one Onion Board at a time.

A second copy would fight the first over the audio devices and the hotkeys, and
every extra launch used to leave two more pythonw.exe processes lying around. The
lock is a named mutex, which Windows frees automatically if the app crashes, so
a stale lock can't keep it from starting. The second launch asks the first to
come to the front over a local socket; the uninstaller (--quit-running) asks it to quit.
"""
from __future__ import annotations

import ctypes
import logging
import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

# overridable so a test copy never finds (and pops up) the real, running app
INSTANCE_NAME = os.environ.get("ONIONBOARD_INSTANCE", "OnionBoard.App")
CONNECT_SECONDS = 5.0   # how long a second launch waits for the first to answer
QUIT_SECONDS = 15.0     # how long --quit-running waits for the running one to be gone


def take_lock() -> bool:
    """Only the lock, no Qt: True when this process takes it now (it's held until the
    process exits). core/startup/earlystart.py takes it this way before the loading screen, so
    a second launch never shows one; claim_single_instance does the rest."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = k32.CreateMutexW(None, False, f"Local\\{INSTANCE_NAME}")
    if handle and ctypes.get_last_error() != 183:   # 183 = ERROR_ALREADY_EXISTS
        take_lock.handle = handle
        return True
    if handle:
        k32.CloseHandle(handle)   # the other copy's: not kept alive by this one
    return False


def claim_single_instance() -> bool:
    """True if we're the only Onion Board running. Otherwise asks the running one to
    come to the front and returns False."""
    if take_lock():
        return True
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY: let it take focus
    except Exception:  # noqa: BLE001
        log.debug("AllowSetForegroundWindow failed", exc_info=True)
    sock = QLocalSocket()
    # The running copy may still be starting up (its server not listening yet): keep
    # trying for a few seconds before telling the user to go look for it.
    deadline = time.monotonic() + CONNECT_SECONDS
    while True:
        sock.connectToServer(INSTANCE_NAME)
        if sock.waitForConnected(500) or time.monotonic() >= deadline:
            break
        sock.abort()
        time.sleep(0.2)
    if sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
        sock.write(b"show")
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
    else:   # the running copy didn't answer: don't just vanish without a word
        log.warning("the running Onion Board didn't answer: %s", sock.errorString())
        try:
            from PySide6.QtWidgets import QMessageBox

            from soundboard.i18n import _
            QMessageBox.information(
                None, _("Onion Board is already running"),
                _("Onion Board is already open. Look for its icon in the taskbar tray "
                  "(the ^ arrow by the clock).\n\nIf you can't find it, end “Onion Board” "
                  "in Task Manager and start it again."))
        except Exception:  # noqa: BLE001
            log.debug("couldn't show the already-running message", exc_info=True)
    return False


class InstanceServer(QLocalServer):
    show_requested = False   # launched again before the window existed


def comes_to_front(argv: list[str], show_requested: bool) -> bool:
    """Whether the main window takes the focus once it first shows. Yes on a normal
    start (the installer's "Open Onion Board now", a shortcut): the splash never takes
    the focus, so without this the window lands behind the browser. Not when started
    with Windows (--tray) or started again by Windows after a crash or an update
    (--restarted), where a game may be in front, unless someone launched it again
    meanwhile (that copy already let us take the focus)."""
    from soundboard.core.startup.autostart import TRAY_ARG
    return not ({TRAY_ARG, "--restarted"} & set(argv)) or show_requested


def bring_to_front(w):
    """raise_ + activateWindow, and on Windows past the foreground lock: the launcher
    (the installer) has usually exited by now, so Windows keeps whatever is next in
    front and only flashes the taskbar button. Joining the input of the window in front
    for a moment lets SetForegroundWindow work."""
    w.raise_()
    w.activateWindow()
    try:
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.c_void_p)
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
        u32.BringWindowToTop.argtypes = (wintypes.HWND,)
        u32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        hwnd = int(w.winId())
        front = u32.GetForegroundWindow()
        if not hwnd or front == hwnd:
            return
        theirs = u32.GetWindowThreadProcessId(front, None) if front else 0
        mine = k32.GetCurrentThreadId()
        joined = bool(theirs and theirs != mine and u32.AttachThreadInput(mine, theirs, True))
        try:
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            if joined:
                u32.AttachThreadInput(mine, theirs, False)
    except Exception:  # noqa: BLE001 - raise_ + activateWindow already ran
        log.debug("couldn't bring the window to the front", exc_info=True)


HWND_NOTOPMOST = -2


def behind(front: int, pinned: bool) -> int:
    """What to put the window after so it sits behind `front`. Right after an
    always-on-top window would make ours always-on-top too (Windows does that), and it
    stayed over every other app; then it goes on top of the ordinary windows instead,
    which is still under `front`."""
    return HWND_NOTOPMOST if pinned else front


def stay_behind(w):
    """The window is up, but the user went on to another window while it loaded: put
    it right behind the one they're in and flash its taskbar button, like any app that
    finishes loading in the background (shown with WA_ShowWithoutActivating)."""
    try:
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT)

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND),
                        ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                        ("dwTimeout", wintypes.DWORD)]

        u32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        hwnd = int(w.winId())
        front = u32.GetForegroundWindow()
        if front and front != hwnd:   # SWP_NOSIZE | NOMOVE | NOACTIVATE
            pinned = bool(u32.GetWindowLongW(front, -20) & 0x8)   # GWL_EXSTYLE: TOPMOST
            u32.SetWindowPos(hwnd, behind(front, pinned), 0, 0, 0, 0, 0x13)
        # FLASHW_TRAY | FLASHW_TIMERNOFG: the button glows until they open it
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x2 | 0xC, 0, 0)
        u32.FlashWindowEx(ctypes.byref(info))
    except Exception:  # noqa: BLE001 - it's up either way
        log.debug("couldn't keep the window behind", exc_info=True)


def running() -> bool:
    """Whether an Onion Board holds the lock (in this Windows session)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenMutexW.restype = ctypes.c_void_p
    handle = k32.OpenMutexW(0x00100000, False, f"Local\\{INSTANCE_NAME}")   # SYNCHRONIZE
    if handle:
        k32.CloseHandle(ctypes.c_void_p(handle))
    return bool(handle)


def ask_running_to_quit(seconds: float = QUIT_SECONDS) -> bool:
    """The uninstaller's `--quit-running`: ask the Onion Board that's open (often hidden
    in the tray) to quit like the tray's Quit, so it saves its settings, and wait for it
    to be gone. Left open, it went on running and sending its counts after the uninstall.
    True once none is running."""
    if not running():
        return True
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_NAME)
    if sock.waitForConnected(2000):   # kept open: hanging up at once can lose it
        sock.write(b"quit")
        sock.waitForBytesWritten(500)
    else:
        log.warning("the running Onion Board didn't answer: %s", sock.errorString())
    deadline = time.monotonic() + seconds
    try:
        while running():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        return True
    finally:
        sock.abort()


def listen_for_second_launch(app, get_window) -> InstanceServer:
    """Bring the window to the front when someone launches Onion Board again, or quit
    when the uninstaller asks (ask_running_to_quit)."""
    QLocalServer.removeServer(INSTANCE_NAME)
    server = InstanceServer(app)

    def on_message(data: bytes):
        w = get_window()
        if data.startswith(b"quit"):
            if w is None:   # still starting up: the uninstaller ends it
                log.info("asked to quit while starting up")
                return
            log.info("asked to quit (the uninstaller)")
            from PySide6.QtWidgets import QApplication, QDialog
            for d in QApplication.topLevelWidgets():   # an open dialog's own loop
                if isinstance(d, QDialog) and d.isVisible():
                    d.reject()
            QTimer.singleShot(0, w.quit_app)
        elif w is None:   # still starting up: app.main() shows it once it exists
            server.show_requested = True
        else:
            w.setWindowState((w.windowState() & ~Qt.WindowState.WindowMinimized)
                             | Qt.WindowState.WindowActive)
            w.show()
            w.raise_()
            w.activateWindow()

    def on_connect():
        conn = server.nextPendingConnection()
        if conn is None:
            return
        done = []

        def read():   # once per connection
            if not done:
                done.append(True)
                on_message(bytes(conn.readAll().data()))
        conn.readyRead.connect(read)
        # a second launch's "show" can be lost when it hangs up at once: nothing = show
        conn.disconnected.connect(read)
        conn.disconnected.connect(conn.deleteLater)
        if conn.bytesAvailable():   # sent with the connection: already here
            read()

    server.newConnection.connect(on_connect)
    if not server.listen(INSTANCE_NAME):
        log.warning("single-instance server couldn't listen: %s", server.errorString())
    return server
