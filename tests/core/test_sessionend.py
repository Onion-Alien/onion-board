"""Windows signing out while the app is only a tray icon (core/startup/sessionend.py)."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# what app.main() has when it starts into the tray: a main window never shown and an icon.
# Then Windows' own two messages, to every top-level window of the thread, as at a sign-out
CHILD = textwrap.dedent("""
    import ctypes, sys
    from ctypes import wintypes as wt
    from PySide6.QtGui import QIcon, QPixmap
    from PySide6.QtWidgets import QApplication, QMainWindow, QSystemTrayIcon
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    w = QMainWindow()
    tray = QSystemTrayIcon(QIcon(QPixmap(16, 16)), w)
    heard = []
    app.commitDataRequest.connect(lambda _m: heard.append("asked"))
    app.aboutToQuit.connect(lambda: heard.append("quit"))
    if LISTEN:
        from soundboard.core.startup import sessionend
        keep = sessionend.listen()
        assert not keep.isVisible()
    u32 = ctypes.WinDLL("user32")
    u32.SendMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    found = []
    PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u32.EnumThreadWindows(ctypes.windll.kernel32.GetCurrentThreadId(),
                          PROC(lambda h, _l: found.append(h) or True), 0)
    LOGOFF = -0x80000000
    for h in found:
        u32.SendMessageW(h, 0x0011, 0, LOGOFF)   # WM_QUERYENDSESSION
    for h in found:
        u32.SendMessageW(h, 0x0016, 1, LOGOFF)   # WM_ENDSESSION
    print(len(found) > 0, *heard, flush=True)
    import os
    os._exit(0)
""")


@pytest.mark.windows   # Qt's real windows, in a child process
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' messages")
@pytest.mark.parametrize("listen, heard", [(False, "True"), (True, "True asked quit")])
def test_signing_out_reaches_an_app_that_is_only_a_tray_icon(listen, heard):
    env = dict(os.environ, QT_QPA_PLATFORM="windows", PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, "-c", CHILD.replace("LISTEN", str(listen))], cwd=ROOT,
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == heard, out.stderr[-2000:]


def test_a_start_into_the_tray_listens():
    text = (ROOT / "soundboard/core/app.py").read_text(encoding="utf-8")
    start = text.index("    if not show:   # only the tray icon")
    assert "sessionend.listen()" in text[start:start + 400]
    assert start < text.index("app.exec()")
