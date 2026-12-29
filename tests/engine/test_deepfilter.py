"""Clean mic's Strong: DeepFilterNet, downloaded on first use (voicefx.deepfilter, the
Cleaner handing the mic to it, the card offering the download)."""
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import types

import numpy as np
import pytest

from soundboard.core.upkeep import updates
from engine.dsp import voicefx
from engine.dsp.voicefx import cleanmic, deepfilter
from test_cleanmic import FakeCleaner, Holder, _db, _make, _noisy
from test_voicepanel import FakeEngine

F = deepfilter.FRAME
real_rnnoise = pytest.mark.skipif(
    not cleanmic.available(), reason="RNNoise not fetched (tools/buildtools/fetch_rnnoise.py)")
# the real plugin DLL: ONIONBOARD_TEST_DEEPFILTER=<path to the downloaded DLL> (50 MB, not
# fetched by the tests)
REAL_DLL = os.environ.get("ONIONBOARD_TEST_DEEPFILTER", "")
real_dll = pytest.mark.skipif(not os.path.isfile(REAL_DLL),
                              reason="ONIONBOARD_TEST_DEEPFILTER isn't set to the plugin DLL")


class FakePlugin:
    """Halves each frame and answers it a frame late, as the real one does."""
    resting = False

    def __init__(self, hang: threading.Event | None = None):
        self.lock = threading.Lock()
        self.broken = ""
        self._last = np.zeros(F, np.float32)
        self.hang = hang
        self.runs = 0

    def delay(self):
        return F

    def run(self, frame):
        if self.hang is not None and self.runs >= 3:
            self.hang.wait()
        self.runs += 1
        out, self._last = self._last, np.asarray(frame, np.float32) * np.float32(0.5)
        return out


@pytest.fixture
def fake_plugin(monkeypatch):
    made = {}

    def plugin(use):
        p = made.get(use)
        if p is None:
            p = made[use] = FakePlugin()
        if p.broken:
            raise RuntimeError(p.broken)
        return p
    monkeypatch.setattr(deepfilter, "plugin", plugin)
    return made


def _ready(stream, timeout=5.0):
    end = time.monotonic() + timeout
    while stream.feed(np.zeros(0, np.float32)) is None and not stream.error:
        assert time.monotonic() < end, "Strong never started"
        time.sleep(0.005)


def _feed(stream, x, block):
    """Feed in blocks as the mic would, giving its thread a moment between them."""
    out = []
    for i in range(0, len(x), block):
        out.append(stream.feed(x[i:i + block]))
        time.sleep(0.002)
    return np.concatenate(out)


# ---------------------------------------------------------------- download
def test_strong_is_a_saved_strength():
    s = cleanmic.clean_settings({"on": True, "strength": "strong"})
    assert (s["on"], s["strength"]) == (True, "strong")


def test_download_is_the_pinned_file_into_the_app_folder(app_dir, monkeypatch):
    got = {}

    def fetch(url, sha, dest, trusted, max_size, what, size, progress, cancelled, feature,
              *, resilient):
        assert resilient
        got.update(url=url, sha=sha, dest=dest, trusted=trusted, feature=feature)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"dll")
        progress(3, 3)
        return dest
    monkeypatch.setattr(updates, "fetch", fetch)
    seen = []
    assert not deepfilter.downloaded()
    path = deepfilter.download(lambda d, t: seen.append((d, t)), lambda: False)
    assert path == app_dir / "models" / "deepfilter" / deepfilter.NAME and deepfilter.downloaded()
    assert got["url"].startswith(got["trusted"][0]) and "Rikorose/DeepFilterNet" in got["url"]
    assert len(got["sha"]) == 64 and got["feature"] == "addons" and seen == [(3, 3)]


def test_remove_deletes_it_or_moves_it_aside_when_its_loaded(app_dir, monkeypatch):
    p = deepfilter.path()
    p.parent.mkdir(parents=True)
    p.write_bytes(b"dll")
    deepfilter.remove()
    assert not p.exists() and not deepfilter.downloaded()
    deepfilter.remove()                      # nothing there: fine
    p.write_bytes(b"dll")
    real_unlink = type(p).unlink

    def locked(self, *a, **k):
        if self.name == deepfilter.NAME:
            raise PermissionError("in use")
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(type(p), "unlink", locked)
    deepfilter.remove()
    assert not deepfilter.downloaded()
    left = list(p.parent.glob(f"{deepfilter.NAME}.old-*"))
    assert len(left) == 1
    monkeypatch.setattr(type(p), "unlink", real_unlink)
    monkeypatch.setattr(updates, "fetch", lambda *a, **k: p)
    deepfilter.download()                    # the next download clears it
    assert not left[0].exists()


def test_failed_downloads_read_as_sentences():
    assert deepfilter.friendly(updates.UpdateError("the download failed (x)")) == \
        "The download failed (x)"
    assert "internet" in deepfilter.friendly(OSError("no route"))


# ---------------------------------------------------------------- the plugin's guard
def test_it_stops_long_before_the_plugin_would_end_the_app(monkeypatch):
    p = object.__new__(deepfilter._Plugin)
    p.broken, p._late, p._calm = "", 0, 0
    p._in, p._out = np.zeros(F, np.float32), np.zeros(F, np.float32)
    slow = {"s": 0.0}

    class D:
        @staticmethod
        def run(h, n):
            time.sleep(slow["s"])
    p._d, p._h = D, None
    clock = iter(range(10 ** 6))
    # each run "takes" one and a half frames (late) or nothing, by a fake clock
    monkeypatch.setattr(deepfilter, "time", types.SimpleNamespace(
        perf_counter=lambda: next(clock) * (1.5 * F / deepfilter.RATE) * slow["late"]))
    slow["late"] = 0
    for _ in range(1100):                     # quick runs: never late, never below zero
        assert p.run(np.zeros(F, np.float32)) is not None
    assert p._late == 0 and p.delay() == deepfilter.DELAY
    slow["late"] = 1
    for _ in range(deepfilter.GIVE_UP - 1):
        assert p.run(np.zeros(F, np.float32)) is not None
    assert p.delay() == deepfilter.DELAY + (deepfilter.GIVE_UP - 1) * F
    assert p.run(np.zeros(F, np.float32)) is None and "too slow" in p.broken
    assert p.run(np.zeros(F, np.float32)) is None     # for good
    assert deepfilter.GIVE_UP < 100   # the plugin ends the process at a second of delay


class _Timed(deepfilter._Plugin):
    """Python's plugin with its runs' length set by the test, `took` (1: its frame's)."""

    def __init__(self):
        self.lock, self.broken = threading.Lock(), ""
        self._late = self._calm = 0
        self._rests = getattr(deepfilter, "RESTS", 0)
        self._in, self._out = np.zeros(F, np.float32), np.zeros(F, np.float32)
        self.took, self.runs, self.most, self.starts = 0.0, 0, 0, 0

    def _start(self, lib):
        self.starts += 1

    def _run(self):
        self.runs += 1
        self.most = max(self.most, self._late)
        return self.took * F / deepfilter.RATE


def _fed(s, what):
    for _ in range(200_000):
        s.feed(np.zeros(4 * F, np.float32))
        if what():
            return
        if len(s._todo) > 1:
            time.sleep(0.0002)
    raise AssertionError("not in time")


def test_strong_comes_back_after_a_crowded_spell_three_times(monkeypatch):
    """The bug: late 40 times on a crowded PC, Strong was off until the app was restarted."""
    p = _Timed()
    monkeypatch.setattr(deepfilter, "plugin", lambda use: p)
    monkeypatch.setattr(deepfilter, "_load_own", lambda use: None)
    s = deepfilter.Stream()
    try:
        for back in range(1, 4):
            _ready(s)
            p.took = 1.5
            _fed(s, lambda: not s.ready or s.error)
            p.took = 0.0
            given_up = p.runs
            assert p.run(np.zeros(F, np.float32)) is None and p.runs == given_up
            assert s.error == "" and s.feed(np.zeros(F, np.float32)) is None   # Normal cleans
            runs = p.runs
            _fed(s, lambda: s.ready)
            assert p.runs - runs >= 1000 and p.starts == back   # a fresh one, tried first
            assert p.delay() == deepfilter.DELAY   # and none of the delay it added is left
        p.took = 1.5
        _fed(s, lambda: s.error)
        assert "too slow" in s.error and p.most < 100    # that's not one crowded spell
    finally:
        s.close()


def test_a_slow_plugin_isnt_brought_back(monkeypatch):
    p = _Timed()
    monkeypatch.setattr(deepfilter, "plugin", lambda use: p)
    monkeypatch.setattr(deepfilter, "_load_own", lambda use: None)
    s = deepfilter.Stream()
    try:
        _ready(s)
        p.took = 1.5
        _fed(s, lambda: not s.ready)
        ready = []
        _fed(s, lambda: ready.append(s.ready) or s.error)
        assert not any(ready) and "too slow" in s.error
        assert p.most < 100 and p.starts == deepfilter.FRESH   # (it ends the app at ~100)
    finally:
        s.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own Sleep is the plugin")
def test_a_busy_app_is_not_a_slow_plugin(monkeypatch):
    """The bug: a run was timed by Python, so the wait to get Python's lock back afterwards
    counted as the plugin's own time. A window busy for a second read as "too slow on this
    PC" and Strong stayed off, though the plugin had never been late."""
    from engine.playback import nativeengine
    engine = nativeengine.get()
    assert engine is not None
    k32, winmm = ctypes.WinDLL("kernel32"), ctypes.WinDLL("winmm")
    p = object.__new__(deepfilter._Plugin)
    p.broken, p._late, p._calm, p._engine = "", 0, 0, engine
    p._in, p._out = np.zeros(F, np.float32), np.zeros(F, np.float32)
    # a plugin that takes 1 ms in native code, with Python's lock let go: Sleep(1)
    run = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_ulong)
    p._d = types.SimpleNamespace(run=run(ctypes.cast(k32.Sleep, ctypes.c_void_p).value))
    p._h = 1
    done, took = threading.Event(), []
    timed = engine.deepfilter_run
    monkeypatch.setattr(engine, "deepfilter_run", lambda *a: took.append(timed(*a)) or took[-1])

    def busy():
        while not done.is_set():
            sum(range(200))
    was = sys.getswitchinterval()
    t = threading.Thread(target=busy, daemon=True)
    winmm.timeBeginPeriod(1)
    try:
        sys.setswitchinterval(0.1)   # the busy thread keeps the lock this long each time
        t.start()
        t0 = time.perf_counter()
        for runs in range(1, 31):   # (the busy thread doesn't get the lock in every one)
            assert p.run(np.zeros(F, np.float32)) is not None
            waited = time.perf_counter() - t0
            if runs >= 8 and waited - sum(took) > 8 * F / deepfilter.RATE * 2:
                break
    finally:
        sys.setswitchinterval(was)
        done.set()
        winmm.timeEndPeriod(1)
        t.join(10)
    # the wait for the lock, long enough for eight to be late, is no part of the times the
    # engine gave (a PC slow to wake the Sleep makes both longer: no matter here)...
    assert waited - sum(took) > 8 * F / deepfilter.RATE * 2
    # ...and a run is late by those times alone
    assert p._late == sum(t * deepfilter.RATE / F >= 1 for t in took)
    # what the plugin really takes still counts
    monkeypatch.setattr(deepfilter, "GIVE_UP", p._late + 3)
    p._h = 15
    assert [p.run(np.zeros(F, np.float32)) is None for _ in range(3)] == [False, False, True]
    assert "too slow" in p.broken


# ---------------------------------------------------------------- one DLL per plugin
def test_each_plugin_has_a_dll_of_its_own(app_dir, monkeypatch):
    """Two plugins of one loaded deep_filter.dll end the app: they share parts of the model
    with counts that aren't thread-safe. Hear the difference on a mic that Strong is
    cleaning did just that."""
    deepfilter.folder().mkdir(parents=True)
    deepfilter.path().write_bytes(b"the dll")
    opened, made = [], []
    real_cdll = deepfilter.ctypes.CDLL

    def cdll(name, *a, **k):
        if "deep_filter" not in str(name):
            return real_cdll(name, *a, **k)
        opened.append(os.path.realpath(name))
        assert open(name, "rb").read() == b"the dll"
        return types.SimpleNamespace(ladspa_descriptor=types.SimpleNamespace(), path=opened[-1])

    def start(self, lib):
        time.sleep(0.05)     # (as long as it takes two threads to meet here)
        made.append(lib.path)
    monkeypatch.setattr(deepfilter.ctypes, "CDLL", cdll)
    monkeypatch.setattr(deepfilter, "_cpu_supported", lambda: True)
    monkeypatch.setattr(deepfilter, "_lib", None)
    monkeypatch.setattr(deepfilter, "_own_libs", {}, raising=False)
    monkeypatch.setattr(deepfilter, "_plugins", {})
    monkeypatch.setattr(deepfilter._Plugin, "_start", start)
    pumps = deepfilter._load_lib().path
    got = []
    ts = [threading.Thread(target=lambda u=use: got.append(deepfilter.plugin(u)))
          for use in ("live", "clip", "live", "clip")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert len(got) == 4 and len(set(map(id, got))) == 2
    assert len(made) == 2                       # one plugin per use, whoever asks at once
    assert len({pumps, *made}) == 3             # ...each in a DLL nobody else has
    assert len(opened) == 3
    deepfilter.remove()                         # the copies go with the download
    assert not list(deepfilter.folder().iterdir())


def test_the_copy_is_kept_and_made_again_for_another_download(app_dir):
    deepfilter.folder().mkdir(parents=True)
    src, dest = deepfilter.path(), deepfilter._copy_path("live")
    src.write_bytes(b"one")
    deepfilter._copy(src, dest)
    first = dest.stat().st_ino
    deepfilter._copy(src, dest)
    assert dest.stat().st_ino == first          # already there: not written again
    src.write_bytes(b"another")
    deepfilter._copy(src, dest)
    assert dest.read_bytes() == b"another"
    assert len(list(deepfilter.folder().iterdir())) == 2


def test_no_room_for_the_copy_says_it_didnt_start(app_dir, monkeypatch):
    deepfilter.folder().mkdir(parents=True)
    deepfilter.path().write_bytes(b"dll")
    monkeypatch.setattr(deepfilter, "_cpu_supported", lambda: True)
    monkeypatch.setattr(deepfilter, "_own_libs", {})

    def full(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(deepfilter.shutil, "copy2", full)
    with pytest.raises(RuntimeError, match="^it didn't start$"):
        deepfilter._load_own("live")
    assert not deepfilter._own_libs


TWO_AT_WORK = """
import ctypes, sys, threading, time
from pathlib import Path
import numpy as np
ctypes.windll.kernel32.SetErrorMode(0x8007)          # (no crash pop-up)
from soundboard.sounds import library
library.APP_DIR = Path(sys.argv[1])
from engine.dsp.voicefx import deepfilter
t = np.arange(480 * 200) / 48000
x = sum(0.1 / k * np.sin(2 * np.pi * 140 * k * t) for k in range(1, 12))
x = (x + 0.01 * np.random.default_rng(1).standard_normal(len(t))).astype(np.float32)
end = time.monotonic() + 8
def work(use):
    p = deepfilter.plugin(use)
    k = 0
    while time.monotonic() < end:
        p.run(x[k % 200 * 480:][:480])
        k += 1
ts = [threading.Thread(target=work, args=(u,)) for u in ("live", "clip")]
[t.start() for t in ts]
[t.join() for t in ts]
"""


@real_dll
def test_two_real_plugins_at_work_dont_end_the_app(app_dir):
    """(With one DLL for both about one process in three is gone within 5 seconds.)"""
    deepfilter.folder().mkdir(parents=True)
    shutil.copy2(REAL_DLL, deepfilter.path())
    for use in ("live", "clip"):      # (made once here, not by six processes at once)
        getattr(deepfilter, "_copy", lambda *a: None)(
            deepfilter.path(), deepfilter.folder() / f"deep_filter-{use}.dll")
    root = os.path.dirname(os.path.dirname(os.path.abspath(deepfilter.__file__)))
    env = {**os.environ, "PYTHONPATH": os.path.dirname(root), "RUST_LOG": "off"}
    for _ in range(3):
        ps = [subprocess.Popen([sys.executable, "-c", TWO_AT_WORK, str(app_dir)], env=env,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
              for _ in range(4)]
        assert [hex(p.wait(60) & 0xffffffff) for p in ps] == ["0x0"] * 4


# ---------------------------------------------------------------- the stream
@pytest.mark.parametrize("block", [480, 441, 1024])
def test_stream_cleans_any_block_size_and_says_its_latency(fake_plugin, block):
    s = deepfilter.Stream()
    try:
        _ready(s)
        x = np.sin(np.arange(48000) / 7).astype(np.float32)
        y = _feed(s, x, block)
        assert len(y) == len(x) and not s.error
        lag = round(s.latency() * deepfilter.RATE)
        assert lag >= deepfilter.PRIME + F    # (a block over PRIME: that much more, once)
        h = len(x) // 2
        assert np.allclose(y[h:], x[h - lag:len(x) - lag] * 0.5, atol=1e-6)
    finally:
        s.close()


def test_stream_that_wont_start_says_why(monkeypatch):
    def no(use):
        raise RuntimeError("Strong isn't downloaded")
    monkeypatch.setattr(deepfilter, "plugin", no)
    s = deepfilter.Stream()
    for _ in range(500):
        if s.feed(np.zeros(480, np.float32)) is None and s.error:
            break
        time.sleep(0.005)
    assert s.error == "Strong isn't downloaded"


def test_stream_that_stalls_gives_up(monkeypatch):
    hang = threading.Event()
    p = FakePlugin(hang)
    monkeypatch.setattr(deepfilter, "plugin", lambda use: p)
    s = deepfilter.Stream()
    try:
        _ready(s)
        out = [s.feed(np.ones(480, np.float32)) for _ in range(80)]   # 0.8 s, none back
        assert s.error == "it stopped answering"
        assert all(o is None or len(o) == 480 for o in out)
    finally:
        hang.set()
        s.close()


def test_the_python_cleaner_tries_a_stalled_strong_again(monkeypatch):
    """One hold-up kept Strong off until Clean mic was set again; now it's tried again
    three times before the card says it stopped."""
    if not cleanmic.available():
        pytest.skip("no RNNoise here")
    go = threading.Event()
    go.set()
    p = FakePlugin(go)
    monkeypatch.setattr(deepfilter, "plugin", lambda use: p)
    monkeypatch.setattr(deepfilter, "AGAIN_S", (0.2, 0.2, 0.2), raising=False)
    monkeypatch.setattr(cleanmic, "STRONG_AFTER_S", 0.1)
    c = cleanmic.Cleaner(48000, "strong")

    def until(what):
        for _ in range(3000):
            c.process(np.full(480, 0.1, np.float32))
            if what():
                return
            time.sleep(0.001)
        raise AssertionError("not in time")
    try:
        for left in (3, 2, 1, 0):
            until(lambda: c._deep is not None and c._deep.ready)
            until(lambda enough=p.runs + 5: p.runs > enough)
            go.clear()
            until(lambda: c._deep is None)
            go.set()
            assert c.note == ("" if left else "it stopped answering")
        for _ in range(100):
            c.process(np.full(480, 0.1, np.float32))
        assert c._deep is None   # for good
    finally:
        go.set()
        if c._deep is not None:
            c._deep.close()


def test_clip_is_lined_up_with_the_recording(fake_plugin, monkeypatch):
    monkeypatch.setattr(deepfilter, "time", types.SimpleNamespace(
        perf_counter=time.perf_counter, sleep=lambda s: None))
    x = np.sin(np.arange(9000) / 5).astype(np.float32)
    y = deepfilter.clean_clip(x)
    assert len(y) == len(x) and np.allclose(y, x * 0.5, atol=1e-6)


# ---------------------------------------------------------------- the Cleaner
def _strong_now(monkeypatch):
    """A Cleaner on Strong that starts it at its first block."""
    monkeypatch.setattr(cleanmic, "STRONG_AFTER_S", 0.0)
    c = cleanmic.Cleaner(48000, "strong")
    c.process(np.zeros(480, np.float32))
    return c


@pytest.fixture
def streams(monkeypatch):
    """Strong's streams started (none of them ever ready)."""
    made = []

    class Stream:
        ready, error = False, ""

        def __init__(self):
            made.append(self)

        def feed(self, x):
            return None

        def close(self):
            pass

    monkeypatch.setattr(deepfilter, "Stream", Stream)
    return made


@real_rnnoise
def test_strong_isnt_loaded_for_the_moment_before_the_pump_cleans(streams):
    """The app's start: Python cleans the first blocks, then the native mic pump does with
    a model of its own. The one loaded here for those blocks stayed for the run (~40 MB)."""
    ch = voicefx.VoiceChain()
    ch.set_clean(True, "strong")
    x = np.zeros((480, 2), np.float32)
    for _ in range(150):                       # 1.5 s
        ch.process(x, 48000)
    ch.set_clean(True, "strong", {"volume": 90})   # (the card says its settings again)
    ch.process(x, 48000)
    assert ch.cleaner.strength == "strong" and streams == []


@real_rnnoise
def test_strong_is_loaded_once_python_keeps_cleaning(streams):
    c = cleanmic.Cleaner(48000, "strong")
    try:
        x = np.zeros(480, np.float32)
        for _ in range(299):
            c.process(x)
        assert streams == []
        for _ in range(50):
            c.process(x)
        assert len(streams) == 1
        c.set_strength("normal")
        assert c.wants_deep("strong")          # picked again: at once, no new wait
    finally:
        c.close()


@real_rnnoise
def test_short_turns_of_cleaning_dont_add_up_to_loading_strong(streams, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(cleanmic, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    c = cleanmic.Cleaner(48000, "strong")
    try:
        for _ in range(10):                    # a new voice picked now and then
            for _ in range(100):
                c.process(np.zeros(480, np.float32))
                now[0] += 0.01
            now[0] += 60.0
        assert streams == []
    finally:
        c.close()


@real_rnnoise
def test_cleaner_uses_strong_once_its_running(fake_plugin, monkeypatch):
    c = _strong_now(monkeypatch)
    try:
        _ready(c._deep)
        # a tone, not a flat level: the rumble filter after it takes a flat one out
        x = (0.2 * np.sin(2 * np.pi * 300 * np.arange(48000) / 48000)).astype(np.float32)
        y = []
        for i in range(0, len(x), 480):
            y.append(c.process(x[i:i + 480]))
            time.sleep(0.001)
        tail = np.concatenate(y)[-4800:]
        assert abs(float(np.max(np.abs(tail))) - 0.1) < 0.005 and not c.note
        assert c.latency() >= (deepfilter.PRIME + F + c._prime) / 48000
        c.set_strength("normal")              # off Strong: its stream goes
        assert c._deep is None
    finally:
        c.close()


@real_rnnoise
def test_cleaner_falls_back_to_normal_when_strong_cant_run(monkeypatch):
    def no(use):
        raise RuntimeError("Strong isn't downloaded")
    monkeypatch.setattr(deepfilter, "plugin", no)
    monkeypatch.setattr(cleanmic, "STRONG_AFTER_S", 0.0)
    c = cleanmic.Cleaner(48000, "strong")
    try:
        m = _noisy()
        for i in range(0, len(m), 480):
            c.process(m[i:i + 480])
            if c.note:
                break
            time.sleep(0.001)
        assert c.note == "Strong isn't downloaded" and c._deep is None
        y = np.concatenate([c.process(m[i:i + 480]) for i in range(0, len(m), 480)])
        assert len(y) == len(m) and np.all(np.isfinite(y))   # Normal goes on cleaning
    finally:
        c.close()


@real_rnnoise
@real_dll
def test_the_real_plugin_takes_the_noise_out(app_dir, monkeypatch):
    deepfilter.folder().mkdir(parents=True)
    shutil.copy(REAL_DLL, deepfilter.path())
    m = _noisy(seconds=3.0)
    noise = (0.03 * np.random.default_rng(1).standard_normal(48000)).astype(np.float32)
    c = _strong_now(monkeypatch)
    try:
        _ready(c._deep, 10)
        out = []
        for i in range(0, 48000, 480):          # in real time, as a mic
            out.append(c.process(noise[i:i + 480]))
            time.sleep(0.009)
        y = np.concatenate(out)
        assert not c.note and _db(y[-24000:]) < _db(noise) - 20
    finally:
        c.close()
    y = cleanmic.clean_clip(m, 48000, "strong")
    assert len(y) == len(m) and np.all(np.isfinite(y))


# ---------------------------------------------------------------- the card
@pytest.fixture
def card(qapp, monkeypatch, app_dir):
    FakeCleaner.made = []
    monkeypatch.setattr(cleanmic, "Cleaner", FakeCleaner)
    monkeypatch.setattr(cleanmic, "available", lambda: True)
    from soundboard.ui.kit.dialogs import modalframe
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)   # "Turn off anyway"
    c, chain = _make(FakeEngine(), {"on": False})
    saved = []
    c.changed.connect(lambda s: saved.append({"clean": dict(s)}))
    yield Holder(c, chain), saved
    c.shutdown()
    c.deleteLater()


def _wait(qapp, cond):
    for _ in range(500):
        qapp.processEvents()
        if cond():
            return
        time.sleep(0.002)
    raise AssertionError("never happened")


def _fake_download(monkeypatch, gate=None, fail=None):
    def download(progress=None, cancelled=None):
        progress(10, 100)
        if gate is not None:
            while not gate.is_set():
                if cancelled():
                    raise updates.UpdateError("cancelled")
                time.sleep(0.002)
        if fail:
            raise updates.UpdateError(fail)
        deepfilter.folder().mkdir(parents=True, exist_ok=True)
        deepfilter.path().write_bytes(b"dll")
        progress(100, 100)
        return deepfilter.path()
    monkeypatch.setattr(deepfilter, "download", download)


def test_picking_strong_offers_the_download_then_uses_it(card, qapp, monkeypatch):
    p, saved = card
    c = p.clean
    c.b_on.click()
    gate = threading.Event()
    _fake_download(monkeypatch, gate)
    c.b_strength["strong"].click()
    assert c.s["strength"] == "normal" and c.b_strength["normal"].isChecked()
    assert not c.get_box.isHidden() and "51 MB" in c.lbl_get.text()
    assert "51 MB" in c.b_get.text() and c.b_drop.isHidden()
    c.b_get.click()
    _wait(qapp, lambda: "10%" in c.lbl_get.text())
    assert c.b_get.isHidden() and not c.b_cancel.isHidden() and not c.get_bar.isHidden()
    gate.set()
    _wait(qapp, lambda: c.s["strength"] == "strong")
    assert c.get_box.isHidden() and c.b_strength["strong"].isChecked()
    assert p.chain._clean_want == "strong" and saved[-1]["clean"]["strength"] == "strong"
    assert not c.b_drop.isHidden() and "Strong" in c.lbl_strength.text()
    c.b_drop.click()                          # removed: Normal cleans again
    assert c.s["strength"] == "normal" and not deepfilter.downloaded()
    assert c.b_drop.isHidden() and p.chain._clean_want == "normal"


def test_a_failed_or_cancelled_download_can_be_tried_again(card, qapp, monkeypatch):
    p, _saved = card
    c = p.clean
    _fake_download(monkeypatch, fail="the download failed (offline)")
    c.b_strength["strong"].click()
    c.b_get.click()
    _wait(qapp, lambda: "Couldn't download" in c.lbl_get.text())
    assert "offline" in c.lbl_get.text() and c.b_get.text() == "Try again"
    assert c.s["strength"] == "normal" and not c.b_get.isHidden()
    gate = threading.Event()
    _fake_download(monkeypatch, gate)
    c.b_get.click()
    _wait(qapp, lambda: not c.b_cancel.isHidden())
    c.b_cancel.click()
    _wait(qapp, lambda: not c.b_get.isHidden())
    assert "one-time download" in c.lbl_get.text() and c.s["strength"] == "normal"
    c.b_strength["light"].click()             # another strength: the offer goes
    assert c.get_box.isHidden() and c.s["strength"] == "light"


def test_cancel_on_a_stuck_download_works_at_once(card, qapp, monkeypatch):
    """Cancel went grey till the connection gave up, up to 30 s. The first one, ending
    late, says nothing on the card and doesn't end the one started after it."""
    p, _saved = card
    c = p.clean
    there, unstick, second, runs = (threading.Event(), threading.Event(), threading.Event(), [])

    def download(progress=None, cancelled=None):
        runs.append(1)
        if len(runs) == 1:
            there.set()
            unstick.wait(10)
            progress(50, 100)
            raise updates.UpdateError("the download failed (timed out)")
        second.wait(10)
        raise updates.UpdateError("the download failed (offline)")
    monkeypatch.setattr(deepfilter, "download", download)
    try:
        c.b_strength["strong"].click()
        c.b_get.click()
        assert there.wait(10)
        c.b_cancel.click()
        assert not c._getting and c.b_cancel.isHidden() and not c.b_get.isHidden()
        assert "one-time download" in c.lbl_get.text()
        c.b_get.click()
        unstick.set()
        _wait(qapp, lambda: len(runs) == 2 and sum(
            t.name == "clean-mic-strong-get" for t in threading.enumerate()) == 1)
        qapp.processEvents()
        assert c._getting and c.lbl_get.text() == "Downloading Strong…"
        second.set()
        _wait(qapp, lambda: not c._getting)
        assert "offline" in c.lbl_get.text() and c.b_get.text() == "Try again"
    finally:
        unstick.set()
        second.set()


def test_when_strong_stops_the_card_says_so_and_shows_normal(card, monkeypatch):
    p, _saved = card
    c = p.clean
    deepfilter.folder().mkdir(parents=True)
    deepfilter.path().write_bytes(b"dll")
    c.b_on.click()
    c.b_strength["strong"].click()
    assert c.s["strength"] == "strong"
    p.chain.process(np.zeros((480, 1), np.float32), 48000)   # the fake cleaner is made
    p.chain.cleaner.note = "it's too slow on this PC"
    c._tick()
    assert c.s["strength"] == "normal" and c.b_strength["normal"].isChecked()
    assert "too slow" in c.lbl_fallback.text() and not c.lbl_fallback.isHidden()
    c.b_strength["light"].click()             # picked again: the message goes
    assert c.lbl_fallback.isHidden()


def test_when_strong_stops_in_the_mic_pump_the_card_says_so(card):
    p, _saved = card
    c = p.clean
    deepfilter.folder().mkdir(parents=True)
    deepfilter.path().write_bytes(b"dll")
    c.b_on.click()
    c.b_strength["strong"].click()
    p.chain.pump_strong_err = lambda: 0       # the pump cleans, Strong running
    c._tick()
    assert c.s["strength"] == "strong" and c.lbl_fallback.isHidden()
    p.chain.pump_strong_err = lambda: deepfilter.TRIED_AGAIN   # it may come back:
    c._tick()                                                  # the choice stays
    assert c.s["strength"] == "strong" and c.lbl_fallback.isHidden()
    p.chain.pump_strong_err = lambda: 4
    c._tick()
    assert c.s["strength"] == "normal" and "stopped answering" in c.lbl_fallback.text()


def test_the_pumps_codes_read_as_the_streams_errors():
    assert deepfilter.error_text(0) == "" and deepfilter.error_text(99) == ""
    assert [deepfilter.error_text(k) for k in (1, 2, 3, 4)] == [
        "Strong isn't downloaded", "it didn't start", "it's too slow on this PC",
        "it stopped answering"]


def test_a_dll_that_wont_load_is_said_once(app_dir, monkeypatch, caplog):
    deepfilter.folder().mkdir(parents=True)
    deepfilter.path().write_bytes(b"not a dll")
    monkeypatch.setattr(deepfilter, "_lib", None)
    monkeypatch.setattr(deepfilter, "_load_failed", False)
    assert deepfilter.descriptor_addr() is None
    assert deepfilter.descriptor_addr() is None
    assert sum("didn't load" in r.message for r in caplog.records) == 1
