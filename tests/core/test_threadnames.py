"""Python threads carry their names in Windows too (soundboard.core.runtime.threadnames)."""
import ctypes
import sys
import threading
import time
from pathlib import Path

import pytest

from soundboard.core.runtime import threadnames


def _windows_name(native_id: int) -> str:
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenThread.restype = ctypes.c_void_p
    k32.OpenThread.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    k32.GetThreadDescription.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p))
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    k32.LocalFree.argtypes = (ctypes.c_void_p,)
    h = k32.OpenThread(0x0800, False, native_id)   # THREAD_QUERY_LIMITED_INFORMATION
    assert h
    try:
        out = ctypes.c_wchar_p()
        assert k32.GetThreadDescription(h, ctypes.byref(out)) >= 0
        name = out.value or ""
        k32.LocalFree(ctypes.cast(out, ctypes.c_void_p))
        return name
    finally:
        k32.CloseHandle(h)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_a_thread_started_after_install_has_its_name_in_windows(monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", threading.Thread.start)  # undone after
    threadnames.install()
    threadnames.install()                       # twice: still wrapped once
    assert getattr(threading.Thread.start, "_names_native", False)
    seen, go = {}, threading.Event()

    def work():
        seen["name"] = _windows_name(threading.get_native_id())
        go.wait(5)

    class Sub(threading.Thread):                # a subclass with its own run(), too
        def run(self):
            seen["sub"] = _windows_name(threading.get_native_id())
    t = threading.Thread(target=work, name="voicesdk-listeners", daemon=True)
    t.start()
    s = Sub(name="tts-speaker", daemon=True)
    s.start()
    s.join(5)
    go.set()
    t.join(5)
    assert seen == {"name": "voicesdk-listeners", "sub": "tts-speaker"}


def test_naming_never_fails_a_thread(monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", threading.Thread.start)
    monkeypatch.setattr(threadnames, "_api", False)    # no such call on this Windows
    threadnames.install()
    ran = []
    t = threading.Thread(target=lambda: ran.append(1))
    t.start()
    t.join(5)
    assert ran == [1]
    assert not threadnames.name_native(None, "x") and not threadnames.name_native(1, "")


# ------------------------------------------------- the window never waits for a thread

SLOW_S = 1.5   # how long Windows holds a new thread up in these
AT_ONCE_S = 0.7


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", threading.Thread.start)   # undone after
    threadnames.install()


@pytest.fixture
def slow_threads(installed, monkeypatch):
    """A new thread is there at once but only gets to run SLOW_S later. Gives the list of
    those that did."""
    real, up = threading._start_joinable_thread, []

    def slow(bootstrap, **kw):
        def late():
            time.sleep(SLOW_S)
            up.append(1)
            bootstrap()
        return real(late, **kw)
    monkeypatch.setattr(threading, "_start_joinable_thread", slow)
    return up


def test_the_windows_thread_never_waits_for_one_it_starts(slow_threads):
    """Freeze reports from 26 PCs: 10 s and more in Thread.start, from every kind of small
    background job."""
    ran = []
    t = threading.Thread(target=lambda: ran.append(1), name="slow-one", daemon=True)
    t0 = time.monotonic()
    t.start()
    assert time.monotonic() - t0 < AT_ONCE_S and not ran
    assert t.is_alive() and t.name == "slow-one" and t in threading.enumerate()
    with pytest.raises(RuntimeError):
        t.start()                               # once only, as ever
    t.join(0.05)
    assert t.is_alive()                         # a join that gives up in time
    t.join(10)
    assert ran == [1] and not t.is_alive() and t.ident
    assert "wait" not in vars(t._started)


def test_a_librarys_threads_dont_hold_the_window_either(slow_threads):
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.monotonic()
    pool = ThreadPoolExecutor(1)
    got = pool.submit(lambda: "done")
    assert time.monotonic() - t0 < AT_ONCE_S
    assert got.result(10) == "done"
    pool.shutdown()


def test_places_from_the_reports_go_on_at_once(slow_threads, monkeypatch):
    from types import SimpleNamespace

    from engine.dsp.voicefx import backdrop
    from soundboard.core import app
    from soundboard.online.youtube import ytdl
    ran = []
    monkeypatch.setattr(ytdl, "auto_update", lambda wanted: ran.append("yt-dlp"))
    monkeypatch.setattr(app, "helpers_follow_app", lambda: ran.append("helpers"))
    monkeypatch.setattr(backdrop.Maker, "_run", lambda self: ran.append("backdrop"))
    before = set(threading.enumerate())
    t0 = time.monotonic()
    app.start_ytdlp_check(SimpleNamespace(ytdlp_auto=True))
    backdrop.Maker(lambda _b: None).update(None, lambda _k: None)
    assert time.monotonic() - t0 < AT_ONCE_S and not ran
    for t in set(threading.enumerate()) - before:
        t.join(10)
    assert sorted(ran) == ["backdrop", "helpers", "yt-dlp"]


@pytest.mark.windows
def test_a_dll_being_loaded_doesnt_hold_the_window(installed):
    """The real thing: a thread is in Windows' loader (a DLL on a slow disk), and Windows
    lets no new thread run until it's out."""
    nt, held, ran = ctypes.WinDLL("ntdll"), threading.Event(), []

    def loading():
        cookie, state = ctypes.c_void_p(), ctypes.c_ulong()
        nt.LdrLockLoaderLock(0, ctypes.byref(state), ctypes.byref(cookie))
        try:
            held.set()
            time.sleep(SLOW_S)
        finally:
            nt.LdrUnlockLoaderLock(0, cookie)
    loader = threading.Thread(target=loading, daemon=True)
    loader.start()
    assert held.wait(5)
    t = threading.Thread(target=lambda: ran.append(loader.is_alive()), daemon=True)
    t0 = time.monotonic()
    t.start()
    assert time.monotonic() - t0 < AT_ONCE_S and not ran
    t.join(10)
    loader.join(10)
    assert len(ran) == 1


def test_other_threads_still_wait_for_theirs(slow_threads):
    seen = []

    def work():
        t = threading.Thread(target=lambda: None, daemon=True)
        t.start()
        seen.append(t.ident)
    w = threading.Thread(target=work, daemon=True)
    w.start()
    w.join(10)
    assert seen and seen[0]


def test_a_thread_windows_refuses_still_says_so(installed, monkeypatch):
    def refuse(*_a, **_k):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading, "_start_joinable_thread", refuse)
    t = threading.Thread(target=lambda: None)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        t.start()
    assert not t.is_alive() and "wait" not in vars(t._started)
    assert t not in threading.enumerate()


def test_nothing_starts_a_thread_around_it():
    """install() covers every Thread.start in the app, new ones too, as long as the app
    calls it before its own first thread and nothing goes past it."""
    root = Path(__file__).resolve().parents[2]
    app = (root / "soundboard/core/app.py").read_text(encoding="utf-8")
    main = app[app.index("\ndef main("):]
    assert main.index("threadnames.install()") < main.index(".start(")
    early = (root / "soundboard/core/startup/earlystart.py").read_text(encoding="utf-8")
    show = early[early.index("\ndef show("):]
    assert show.index("threadnames.install()") < show.index("QApplication(")
    past = [f"{f.relative_to(root).as_posix()}: {word}"
            for top in ("soundboard", "engine") for f in (root / top).rglob("*.py")
            if f.name != "threadnames.py"
            for word in ("Thread.start(", "Thread.start =", "_start_joinable_thread",
                         "._started.wait")
            if any(word in line.split("#")[0] for line in
                   f.read_text(encoding="utf-8").splitlines()
                   if not line.lstrip().startswith(("#", '"', "`")))]
    assert not past
