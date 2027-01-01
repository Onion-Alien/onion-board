"""The open, save and folder windows: Windows' own on a thread of its own, and Qt's when
that one is stuck. Windows' window itself is stood in for: a test opens none."""
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QWidget

from conftest import process_events
from soundboard.core.reports import usage
from soundboard.ui.kit.dialogs import filewindow

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own file window")
APP = Path(filewindow.__file__).parents[3]


class Windows:
    """Windows' side: `ask` is its file window, open until `answer` is set."""

    def __init__(self):
        self.answer = threading.Event()
        self.asked, self.sent, self.counted, self.untied = [], [], [], []
        self.shown, self.hung = [], False
        self.replaced = self.other_in_front = False
        self.error: Exception | None = None
        self.picked = ["C:/sounds/a.mp3"]
        self.user32 = types.SimpleNamespace(
            IsHungAppWindow=lambda hwnd: self.hung,
            PostMessageW=lambda *a: self.sent.append(a) or 1,
            SetWindowLongPtrW=lambda *a: self.untied.append(a) or 1,
            EnableWindow=lambda hwnd, on: self.sent.append(("on", hwnd, on)))
        self.k32 = types.SimpleNamespace(GetDriveTypeW=lambda root: 3)

    def ask(self, *a, replaced=lambda: None):
        self.asked.append((threading.get_ident(), *a))
        if self.replaced:
            replaced()
        if self.error:
            raise self.error
        self.answer.wait(20)
        self.shown = []
        return self.picked


@pytest.fixture
def win(qapp, monkeypatch):
    from soundboard.win import filedialog
    w = Windows()
    monkeypatch.setattr(filewindow, "_threaded", lambda: True)
    monkeypatch.setattr(filewindow, "_user32_k32", lambda: [w.user32, w.k32])
    monkeypatch.setattr(filewindow, "_windows", lambda tid: list(w.shown))
    monkeypatch.setattr(filewindow, "_another_in_front", lambda: w.other_in_front,
                        raising=False)
    monkeypatch.setattr(filewindow, "_stuck", [])
    monkeypatch.setattr(filewindow, "LOOK_MS", 20)
    monkeypatch.setattr(filedialog, "ask", w.ask)
    monkeypatch.setattr(usage, "failed", lambda *a: w.counted.append(a))
    yield w
    w.answer.set()


def own_window(qapp, then, seen=None):
    """Once Qt's own file window is up: then(it)."""
    def look():
        d = qapp.activeModalWidget()
        if isinstance(d, QFileDialog) and d.isVisible():
            timer.stop()
            if seen is not None:
                seen.append(d)
            then(d)
    timer = QTimer(qapp)
    timer.timeout.connect(look)
    timer.start(20)
    return timer


def test_the_app_goes_on_while_windows_window_is_open(qapp, win):
    parent = QWidget()
    parent.show()
    beats, blocked = [], []

    def beat():
        beats.append(1)
        blocked.append(qapp.activeModalWidget() is not None)
        if len(beats) == 5:
            win.answer.set()
    t = QTimer()
    t.timeout.connect(beat)
    t.start(20)
    win.shown = [7]
    assert filewindow.open_files(parent, "Add sounds", "C:/sounds", "All (*)") == [
        "C:/sounds/a.mp3"]
    t.stop()
    assert len(beats) >= 5 and all(blocked[:5])   # ...and can't be used under it
    ident, kind, owner, title, folder, name, patterns = win.asked[0]
    assert ident != threading.get_ident()
    assert (kind, owner, title, folder, name, patterns) == (
        "files", int(parent.winId()), "Add sounds", "C:/sounds", "", "All (*)")
    assert qapp.activeModalWidget() is None and not win.counted


@pytest.mark.parametrize("call,kind,folder,name,gives", [
    (lambda: filewindow.open_file(None, "t", "C:/x"), "file", "C:/x", "", "C:/sounds/a.mp3"),
    (lambda: filewindow.save_file(None, "t", "C:/x/b.zip"), "save", "C:/x", "b.zip",
     "C:/sounds/a.mp3"),
    (lambda: filewindow.pick_folder(None, "t", "C:/x"), "folder", "C:/x", "",
     "C:/sounds/a.mp3")])
def test_what_each_asks_and_gives(win, call, kind, folder, name, gives):
    win.answer.set()
    assert call() == gives
    assert (win.asked[0][1], win.asked[0][4], win.asked[0][5]) == (kind, folder, name)
    win.picked = []
    assert call() == ""


def test_one_that_never_shows_is_left_for_the_apps_own(qapp, win, monkeypatch, tmp_path):
    monkeypatch.setattr(filewindow, "UNSHOWN_S", 0.2)
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    seen = []
    keep = own_window(qapp, lambda d: (d.selectFile(str(f)), d.accept()), seen)
    began = time.monotonic()
    assert filewindow.open_file(None, "Add", str(tmp_path), "Sounds (*.mp3)") == \
        str(f).replace("\\", "/")
    assert time.monotonic() - began < 5 and len(seen) == 1
    (what, how, *_where, whose), = win.counted
    assert (what, how, whose) == ("file-window", "not-shown", "windows-own")
    # while that one is still stuck, the next opens the app's own at once
    keep = own_window(qapp, lambda d: d.reject(), seen)
    assert filewindow.pick_folder(None, "Folder", str(tmp_path)) == ""
    assert len(win.asked) == 1 and len(seen) == 2 and len(win.counted) == 1
    # and once it answered, Windows' is asked again
    win.answer.set()
    assert process_events(qapp, lambda: all(one.over for one in filewindow._stuck))
    assert filewindow.open_file(None, "Add") == "C:/sounds/a.mp3"
    assert len(win.asked) == 2
    del keep


def test_another_programs_file_window_is_waited_for(qapp, win, monkeypatch):
    """A file manager's own, in the place of Windows': none of its windows are ours to see."""
    monkeypatch.setattr(filewindow, "UNSHOWN_S", 0.2)
    win.replaced = win.other_in_front = True
    QTimer.singleShot(900, win.answer.set)
    seen = []
    keep = own_window(qapp, lambda d: d.reject(), seen)
    assert filewindow.open_file(None, "Add") == "C:/sounds/a.mp3"
    assert not seen and not win.counted
    keep.stop()   # (it saw none: left on, it closed the next test's)


@pytest.mark.parametrize("replaced,in_front", [(True, False), (False, True)])
def test_another_programs_that_never_comes_is_given_up_on(qapp, win, monkeypatch, replaced,
                                                          in_front):
    """...and Windows' own that never shows is too, whatever else is in front."""
    monkeypatch.setattr(filewindow, "UNSHOWN_S", 0.2)
    win.replaced, win.other_in_front = replaced, in_front
    keep = own_window(qapp, lambda d: d.reject())
    assert filewindow.open_file(None, "Add") == ""
    (_what, how, *_where, whose), = win.counted
    assert (how, whose) == ("not-shown", "replaced" if replaced else "windows-own")
    del keep


def test_whose_file_window_it_is():
    """Told from the file its code is in. (Made, never opened.)"""
    import ctypes
    from soundboard.win import filedialog as fd
    got = []

    def job():
        ole = ctypes.WinDLL("ole32")
        ole.CoCreateInstance.argtypes = (*(ctypes.c_void_p,) * 2, ctypes.c_ulong,
                                         *(ctypes.c_void_p,) * 2)
        ole.CoInitializeEx(None, fd.STA)
        try:
            ptr = ctypes.c_void_p()
            if ole.CoCreateInstance(ctypes.byref(fd.CLSID_OPEN), None, fd.CLSCTX_ALL,
                                    ctypes.byref(fd.IID_OPEN), ctypes.byref(ptr)) >= 0:
                with fd.Com(ptr.value) as dlg:
                    got.append(fd._is_windows(dlg))
        finally:
            ole.CoUninitialize()
    t = threading.Thread(target=job)
    t.start()
    t.join(20)
    calls = (ctypes.c_void_p * 3)()   # an object whose code isn't in that file
    thing = ctypes.c_void_p(ctypes.addressof(calls))
    other = types.SimpleNamespace(ptr=ctypes.addressof(thing))
    assert got == [True] and not fd._is_windows(other)


def test_one_that_stops_answering_lets_go_of_the_app(qapp, win, monkeypatch):
    monkeypatch.setattr(filewindow, "SILENT_S", 0.2)
    parent = QWidget()
    parent.show()
    win.shown, win.hung = [7], True
    keep = own_window(qapp, lambda d: d.reject())
    assert filewindow.open_files(parent, "Add") == []
    assert win.counted[0][:2] == ("file-window", "silent")
    owner = int(parent.winId())
    assert (7, filewindow.WM_CLOSE, 0, 0) in win.sent    # asked to go, never waited for
    assert win.untied == [(7, filewindow.GWLP_HWNDPARENT, 0)]
    assert ("on", owner, True) in win.sent               # the app can be used again
    del keep


def test_one_that_shows_up_late_is_closed(qapp, win, monkeypatch):
    """A very slow PC: the app's own is open by then, and two would be on screen."""
    monkeypatch.setattr(filewindow, "UNSHOWN_S", 0.1)
    monkeypatch.setattr(filewindow, "SEE_OFF_MS", 20)
    keep = own_window(qapp, lambda d: d.reject())
    assert filewindow.open_file(None, "Add") == ""
    assert not win.sent
    win.shown = [9]
    assert process_events(qapp, lambda: (9, filewindow.WM_CLOSE, 0, 0) in win.sent)
    win.answer.set()
    assert process_events(qapp, lambda: filewindow._stuck[0].over)
    del keep


def test_a_short_stall_is_only_counted(qapp, win, monkeypatch):
    monkeypatch.setattr(filewindow, "SILENT_S", 5)
    win.shown, win.hung = [7], True

    def back():
        win.hung = False
        QTimer.singleShot(150, win.answer.set)
    QTimer.singleShot(200, back)
    assert filewindow.open_file(None, "Add") == "C:/sounds/a.mp3"
    assert win.counted[0][:2] == ("file-window", "silent-back")


def test_refusal_reports_the_windows_code_without_the_filename(qapp, win, caplog):
    from engine.capture.appcom import ComError
    from soundboard.core.reports import usagelog
    win.error = ComError(0x80070005, "private-folder")
    asked = filewindow._Asked("file", 0, "Add", "", "", "")
    asked._job()
    assert asked.failed and asked.over
    record = next(r for r in caplog.records if r.name == filewindow.__name__)
    attrs, _ = usagelog._read(record)
    assert attrs["win_error"] == 0x80070005
    assert "private-folder" not in str(attrs)


def test_windows_refusing_opens_the_apps_own(qapp, win):
    win.error = OSError("no")
    keep = own_window(qapp, lambda d: d.reject())
    assert filewindow.open_file(None, "Add") == ""
    assert not win.counted and not keep.isActive()


def test_closed_from_outside_picks_nothing(qapp, win):
    """A click on another window of the app closes the dialog in front (modals.py)."""
    win.shown = [7]
    QTimer.singleShot(100, lambda: qapp.activeModalWidget().reject())
    assert filewindow.open_files(None, "Add") == []
    assert (7, filewindow.WM_CLOSE, 0, 0) in win.sent and not win.counted


def test_its_window_gone_meanwhile(qapp, win):
    import shiboken6
    parent = QWidget()
    parent.show()
    win.shown = [7]
    QTimer.singleShot(100, lambda: shiboken6.delete(parent))
    QTimer.singleShot(200, win.answer.set)
    assert filewindow.open_files(parent, "Add") in ([], ["C:/sounds/a.mp3"])


def test_a_dead_network_folder_isnt_waited_for(qapp, win, monkeypatch):
    monkeypatch.setattr(filewindow, "DRIVE_WAIT_S", 0.1)
    gone = threading.Event()
    monkeypatch.setattr(filewindow.os.path, "isdir", lambda p: gone.wait(5))
    win.answer.set()
    try:
        began = time.monotonic()
        filewindow.open_file(None, "Add", r"\\nas\sounds")
        assert time.monotonic() - began < 3
        assert win.asked[0][4] == filewindow._this_pc()
    finally:
        gone.set()


def test_the_count_is_one_the_usage_count_takes():
    assert "file-window" in usage.FAILED


@pytest.mark.parametrize("patterns,types", [
    ("Zip file (*.zip)", [("Zip file (*.zip)", "*.zip")]),
    ("Sounds (*.mp3 *.wav);;All files (*)",
     [("Sounds (*.mp3 *.wav)", "*.mp3;*.wav"), ("All files", "*")]),
    ("", [])])
def test_file_types(patterns, types):
    from soundboard.win.filedialog import file_types
    assert file_types(patterns) == types


def test_a_file_inside_a_zip_is_copied_out(tmp_path, monkeypatch):
    """What has no path of its own (in a zip, on a phone) comes back as a copy, as Qt's."""
    import ctypes
    import tempfile
    import zipfile
    from soundboard.win import filedialog as fd
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with zipfile.ZipFile(tmp_path / "pack.zip", "w") as z:
        z.writestr("a sound.mp3", b"abc" * 1000)
    got = []

    def job():   # (COM as the file window's thread has it)
        ole = ctypes.WinDLL("ole32")
        ole.CoTaskMemFree.argtypes, ole.CoTaskMemFree.restype = (ctypes.c_void_p,), None
        ole.CoInitializeEx(None, fd.STA)
        try:
            parse = ctypes.WinDLL("shell32").SHCreateItemFromParsingName
            parse.argtypes = (ctypes.c_wchar_p, *(ctypes.c_void_p,) * 3)
            ptr = ctypes.c_void_p()
            if parse(str(tmp_path / "pack.zip" / "a sound.mp3"), None,
                     ctypes.byref(fd.IID_ITEM), ctypes.byref(ptr)) or not ptr.value:
                return
            with fd.Com(ptr.value) as item:
                got.append(fd._path(item, ole))
        finally:
            ole.CoUninitialize()
    t = threading.Thread(target=job)
    t.start()
    t.join(20)
    if not got:
        pytest.skip("this Windows doesn't open zips as folders")
    assert Path(got[0]).name == "a sound.mp3" and Path(got[0]).read_bytes() == b"abc" * 1000


def test_nothing_else_opens_a_file_window():
    """QFileDialog runs Windows' window on the app's own thread, and hangs with it."""
    direct = [f"{p.relative_to(APP)}" for p in APP.rglob("*.py")
              if p.name != "filewindow.py"
              and re.search(r"QFileDialog\s*[.(]", p.read_text(encoding="utf-8"))]
    assert direct == []
