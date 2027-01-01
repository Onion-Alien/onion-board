"""Windows' file windows (open, save, pick a folder), for every place that asks for one.

Windows' own window runs other programs' code (shell add-ons, cloud drives) and looks at
folders that can be on a drive that no longer answers. QFileDialog runs all of that on the
window's thread: when it got stuck, the whole app was, for good. (Its show() has a thread
for it, but waits for a stuck one as soon as it's closed or let go of.) So here Windows'
window runs on a thread of its own (win/filedialog.py) and the app goes on; one that's
stuck is left behind, and Qt's own file window, which has none of that code in it, takes
over. It looks and works as it did otherwise.

A file manager can put its own file window in the place of Windows' for the whole PC. That
is a window of another program, which can't be looked at from here: while a window of
another program is in front, it's taken to be open.

A stuck one goes to the log and the usage count (`file-window`): how it was stuck and the
Windows call and file it was in, and whether it was Windows' own, never a folder or a
file's name."""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QFileInfo, QObject, Qt, QTimer, Signal
from PySide6.QtGui import (QAbstractFileIconProvider, QGuiApplication, QIcon, QPainter,
                           QPalette)
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QStyle, QToolButton,
                               QTreeView, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.core.runtime import pollthread

if TYPE_CHECKING:
    from soundboard.win.filedialog import Kind

log = logging.getLogger(__name__)

LOOK_MS = 250
UNSHOWN_S = 15.0     # not on screen this long after it was asked for: stuck
SILENT_S = 5.0       # on screen, and this long after Windows calls it "Not Responding" (it
#                      does once a window has been silent for 5 s) it still is: stuck
CLOSING_S = 60.0     # gone from the screen, but no answer yet this long after: stuck
UNTIE_S = 1.0
SEE_OFF_MS = 1000    # one given up on is asked to close this often, until it has
DRIVE_WAIT_S = 1.0   # a network folder has this long to answer before it's opened there

WM_CLOSE, DRIVE_REMOTE, GWLP_HWNDPARENT = 0x0010, 4, -8
# files every waiting thread is in: they don't say what it waits for
PLUMBING = {"ntdll.dll", "win32u.dll", "kernelbase.dll", "kernel32.dll", "user32.dll"}

_stuck: list[_Asked] = []   # given up on
_dlls: list = []


def open_file(parent: QWidget | None, title: str, start: str = "", patterns: str = "") -> str:
    """The file picked, "" for none. `patterns`: as QFileDialog's filter."""
    if not _threaded():
        return QFileDialog.getOpenFileName(parent, title, start, patterns)[0]
    return next(iter(_ask("file", parent, title, start, "", patterns)), "")


def open_files(parent: QWidget | None, title: str, start: str = "",
               patterns: str = "") -> list[str]:
    if not _threaded():
        return QFileDialog.getOpenFileNames(parent, title, start, patterns)[0]
    return _ask("files", parent, title, start, "", patterns)


def save_file(parent: QWidget | None, title: str, start: str = "", patterns: str = "") -> str:
    """Where to save, "" for nowhere. `start`: the folder with the name offered."""
    if not _threaded():
        return QFileDialog.getSaveFileName(parent, title, start, patterns)[0]
    folder, name = os.path.split(start)
    return next(iter(_ask("save", parent, title, folder, name, patterns)), "")


def pick_folder(parent: QWidget | None, title: str, start: str = "") -> str:
    if not _threaded():
        return QFileDialog.getExistingDirectory(parent, title, start)
    return next(iter(_ask("folder", parent, title, start, "", "")), "")


def _threaded() -> bool:
    """Windows' own file window is what opens (not in tests: Qt draws its own there)."""
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


class _Back(QObject):
    done = Signal()


class _Asked:
    """One Windows file window, on its own thread."""

    def __init__(self, kind: Kind, owner: int, title: str, folder: str, name: str,
                 patterns: str):
        self.tid = 0
        self.picked: list[str] = []
        self.failed = self.over = False
        self.replaced = False   # another program's file window, in the place of Windows'
        self.back = _Back()   # (kept by the thread too, however late it ends)

        def replaced():
            self.replaced = True

        def job():
            self.tid = threading.get_native_id()
            try:
                self.picked = filedialog.ask(kind, owner, title, _answering(folder), name,
                                             patterns, replaced=replaced)
            except Exception as e:  # noqa: BLE001 - the app's own window takes over
                self.failed = True
                log.warning("Windows' file window didn't open: %s", e, exc_info=True)
            self.over = True
            self.back.done.emit()
        from soundboard.win import filedialog
        self._job = job

    def start(self) -> None:
        pollthread.start(self._job, "file-window")


def _ask(kind: Kind, parent: QWidget | None, title: str, folder: str, name: str,
         patterns: str) -> list[str]:
    _stuck[:] = [one for one in _stuck if not one.over]
    if _stuck:   # Windows' would only get stuck again
        return _own(kind, parent, title, folder, name, patterns)
    # Keeps the rest of the app from being used meanwhile: a dialog nobody sees, as
    # QFileDialog's own is while Windows' is open
    block = QDialog(parent)
    block.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    owner = int(parent.window().winId()) if parent is not None else 0
    asked = _Asked(kind, owner, title, folder, name, patterns)
    watch = _Watch(asked)
    timer = QTimer()
    asked.back.done.connect(block.accept, Qt.ConnectionType.QueuedConnection)
    timer.timeout.connect(lambda: block.accept() if watch.look() else None)
    timer.start(LOOK_MS)
    asked.start()
    block.exec()
    timer.stop()
    if qt_valid(block):
        block.deleteLater()
    if parent is not None and not qt_valid(parent):   # gone meanwhile
        parent, owner = None, 0
    watch.tell()
    if asked.over:
        return (_own(kind, parent, title, folder, name, patterns) if asked.failed else
                asked.picked)
    # Stuck, or closed by a click outside it (modals.py). Only ever asked to close, from
    # afar: whatever waits for a stuck one is stuck too.
    user32, _k32 = _user32_k32()
    _see_off(asked, watch)
    if not watch.stuck:
        return []
    log.warning("gave up on Windows' file window")
    _stuck.append(asked)
    if owner:
        _untie(watch.shown())
        user32.EnableWindow(owner, True)   # (Windows' had switched it off)
    return _own(kind, parent, title, folder, name, patterns) if watch.gave_up else []


def _see_off(asked: _Asked, watch: _Watch) -> None:
    """Ask its windows to close, and any that still come up later (a very slow PC: the
    app's own window is there by then)."""
    if asked.over:
        return
    user32, _k32 = _user32_k32()
    for hwnd in watch.shown():
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    QTimer.singleShot(SEE_OFF_MS, asked.back, lambda: _see_off(asked, watch))


def _untie(stuck: list[int]) -> None:
    """Take the stuck windows off the app's own. A window over one of another thread shares
    its keyboard and mouse, and then no window of ours can come to the front until the
    stuck one has answered. On a thread, waited for only briefly, in case this is stuck too."""
    def job():
        user32, _k32 = _user32_k32()
        for hwnd in stuck:
            user32.SetWindowLongPtrW(hwnd, GWLP_HWNDPARENT, 0)
        done.set()
    done = threading.Event()
    pollthread.start(job, "file-window-untie")
    done.wait(UNTIE_S)


def _answering(folder: str) -> str:
    """`folder`, or this PC's own drive for a network folder that doesn't answer: only
    looking at it holds up whoever asks, for 20 s and more."""
    if not _on_network(folder):
        return folder
    seen = threading.Event()
    pollthread.start(lambda: seen.set() if os.path.isdir(folder) else None, "file-window-folder")
    if seen.wait(DRIVE_WAIT_S):
        return folder
    log.warning("the file window opens somewhere else: its network folder doesn't answer")
    return _this_pc()


def _this_pc() -> str:
    return os.environ.get("SystemDrive", "C:") + "\\"


def _on_network(folder: str) -> bool:
    root = os.path.splitdrive(folder)[0]
    if root.startswith(("\\\\", "//")):
        return True
    return bool(root) and _user32_k32()[1].GetDriveTypeW(root + "\\") == DRIVE_REMOTE


class _Watch:
    """Looks every LOOK_MS whether Windows' file window is stuck, and how."""

    def __init__(self, asked: _Asked):
        self._asked = asked
        self._at = time.monotonic()
        self._waited = 0.0       # so far, since it last answered
        self._seen = False       # it has been on screen
        self.how = ""            # stuck, now or before: `not-shown`, `silent` or `closing`
        self.stuck = self.gave_up = False
        self._where: list[str] = []

    def shown(self) -> list[int]:
        """Its windows on screen."""
        tid = self._asked.tid
        return _windows(tid) if tid else []

    def look(self) -> bool:
        """True: it's stuck, and has been for long enough to give up on it."""
        now = time.monotonic()
        gap, self._at = min(now - self._at, 1.0), now   # (the PC asleep isn't it stuck)
        shown = self.shown()
        self._seen = self._seen or bool(shown)
        if shown and not any(map(_user32_k32()[0].IsHungAppWindow, shown)):
            self._waited, self.stuck = 0.0, False
            return False
        if not shown and self._asked.replaced and _another_in_front():
            self._seen, self._waited, self.stuck = True, 0.0, False
            return False
        self._waited += gap
        how, limit = (("silent", SILENT_S) if shown else
                      ("closing", CLOSING_S) if self._seen else ("not-shown", UNSHOWN_S))
        self.gave_up = self._waited >= limit
        self.stuck = bool(shown) or self.gave_up
        if self.stuck:
            self._note(how)
        return self.gave_up

    def _note(self, how: str) -> None:
        if self.how:
            return
        from soundboard.core.diagnostics import nativewhere
        self.how = how
        files, call = nativewhere.where(self._asked.tid) if self._asked.tid else ([], "")
        self._where = [call or "no-call",
                       next((f for f in files if f not in PLUMBING), "no-file"),
                       "replaced" if self._asked.replaced else "windows-own"]
        log.warning("%s file window is stuck (%s), in %s: %s",
                    "another program's" if self._asked.replaced else "Windows'", how,
                    call or "?", ", ".join(files) or "?")

    def tell(self) -> None:
        """Count a stuck one, given up on or not."""
        if self.how:
            from soundboard.core.reports import usage
            usage.failed("file-window", self.how if self.stuck else self.how + "-back",
                         *self._where)


class _PlainIcons(QAbstractFileIconProvider):
    """Folder and file icons that aren't asked of Windows' shell, the part that's stuck.
    (Wanted on another thread too, so they're made here.)"""

    def __init__(self):
        super().__init__()
        style, pix = QApplication.style(), QStyle.StandardPixmap
        self._file, self._folder, self._drive = (
            QIcon(style.standardIcon(p).pixmap(32, 32))
            for p in (pix.SP_FileIcon, pix.SP_DirIcon, pix.SP_DriveHDIcon))

    def icon(self, what):
        if isinstance(what, QFileInfo):
            return (self._drive if what.isRoot() else
                    self._folder if what.isDir() else self._file)
        kind = QAbstractFileIconProvider.IconType
        return (self._folder if what in (kind.Folder, kind.Desktop) else
                self._drive if what in (kind.Drive, kind.Computer, kind.Network) else self._file)


def _own(kind: Kind, parent: QWidget | None, title: str, folder: str, name: str,
         patterns: str) -> list[str]:
    """Qt's own file window, with nothing of Windows' shell in it."""
    if _on_network(folder):   # (Qt looks at it on the window's thread)
        folder = _this_pc()
    icons = _PlainIcons()   # (ours to keep: the dialog doesn't)
    dlg = QFileDialog(parent, title, folder, patterns)
    dlg.setOption(QFileDialog.Option.DontUseNativeDialog)
    dlg.setOption(QFileDialog.Option.DontUseCustomDirectoryIcons)
    dlg.setIconProvider(icons)
    mode = QFileDialog.FileMode
    dlg.setFileMode({"file": mode.ExistingFile, "files": mode.ExistingFiles,
                     "save": mode.AnyFile, "folder": mode.Directory}[kind])
    if kind == "save":
        dlg.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dlg.selectFile(name)
    elif kind == "folder":
        dlg.setOption(QFileDialog.Option.ShowDirsOnly)
    dlg.destroyed.connect(lambda _=None, keep=icons: None)
    _readable(dlg)
    picked = dlg.selectedFiles() if dlg.exec() else []
    dlg.deleteLater()
    return picked


def _readable(dlg: QFileDialog) -> None:
    """Its arrows in the text's colour (Qt's are black, on Dark's black), and wide enough
    for whole dates."""
    colour = dlg.palette().color(QPalette.ColorRole.WindowText)
    for name in ("backButton", "forwardButton", "toParentButton"):
        button = dlg.findChild(QToolButton, name)
        if button is None:
            continue
        pix = button.icon().pixmap(32, 32)
        paint = QPainter(pix)
        paint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        paint.fillRect(pix.rect(), colour)
        paint.end()
        button.setIcon(QIcon(pix))
    if (files := dlg.findChild(QTreeView, "treeView")) is not None:
        for column, width in enumerate((260, 90, 130, 170)):
            files.header().resizeSection(column, width)
    dlg.resize(820, 500)


def _user32_k32() -> list:
    """Our own copies of the two, typed (ctypes' shared ones may be typed otherwise)."""
    if not _dlls:
        import ctypes
        from ctypes import wintypes as w
        u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        for f, res, args in (
                (u.IsHungAppWindow, w.BOOL, (w.HWND,)),
                (u.IsWindowVisible, w.BOOL, (w.HWND,)),
                (u.EnableWindow, w.BOOL, (w.HWND, w.BOOL)),
                (u.PostMessageW, w.BOOL, (w.HWND, w.UINT, w.WPARAM, w.LPARAM)),
                (u.SetWindowLongPtrW, ctypes.c_ssize_t, (w.HWND, ctypes.c_int, ctypes.c_ssize_t)),
                (u.EnumThreadWindows, w.BOOL, (w.DWORD, ctypes.c_void_p, w.LPARAM)),
                (u.GetForegroundWindow, w.HWND, ()),
                (u.GetWindowThreadProcessId, w.DWORD, (w.HWND, w.LPDWORD)),
                (k.GetDriveTypeW, w.UINT, (w.LPCWSTR,))):
            f.restype, f.argtypes = res, args
        _dlls.extend((u, k))
    return _dlls


def _another_in_front() -> bool:
    """The window in front is another program's."""
    from ctypes import byref, wintypes
    user32, _k32 = _user32_k32()
    pid, front = wintypes.DWORD(), user32.GetForegroundWindow()
    return bool(front and user32.GetWindowThreadProcessId(front, byref(pid))
                and pid.value != os.getpid())


def _windows(tid: int) -> list[int]:
    """Thread `tid`'s windows on screen."""
    import ctypes
    from ctypes import wintypes as w
    user32, _k32 = _user32_k32()
    out: list[int] = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def one(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            out.append(hwnd)
        return True
    user32.EnumThreadWindows(tid, one, 0)
    return out
