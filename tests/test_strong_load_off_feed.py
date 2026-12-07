"""Clean mic Strong's first load never holds the mic feed: voicefx.native.pump_clean runs on
the feed's thread (micring, every block), and loading deep_filter.dll there held the feed
long enough for it to be reopened as stalled (a gap in what others hear). The DLL loads on
a thread of its own (deepfilter.load_ahead) while the pump cleans with Normal."""
from __future__ import annotations

import threading
import time

import pytest

from soundboard.voicefx import deepfilter
from soundboard.voicefx import native as vnative


class Eng:
    def __init__(self):
        self.cleans = []
        self.handed = []

    def mic_clean(self, on, strength=0, *rest):
        self.cleans.append((on, strength))

    def mic_deepfilter(self, addr):
        self.handed.append(addr)
        return True


class Chain:
    clean_on = True
    _clean_want = "strong"
    _clean_opts: dict = {}


@pytest.fixture
def slow_dll(monkeypatch):
    """deep_filter.dll downloaded, not loaded yet; loading it takes until `go` is set."""
    go = threading.Event()
    seen = {}

    def load():
        if deepfilter._lib is None:
            seen.setdefault("thread", threading.current_thread().name)
            if not go.wait(1):
                raise AssertionError("the load waited on the caller's thread")
            deepfilter._lib = object()
        return deepfilter._lib

    monkeypatch.setattr(deepfilter, "_lib", None)
    monkeypatch.setattr(deepfilter, "_load_failed", False)
    monkeypatch.setattr(deepfilter, "_ahead", None, raising=False)
    monkeypatch.setattr(deepfilter, "downloaded", lambda: True)
    monkeypatch.setattr(deepfilter, "_load_lib", load)
    # (as the real one: it loads the DLL first if it isn't yet)
    monkeypatch.setattr(deepfilter, "descriptor_addr", lambda: deepfilter._load_lib() and 1234)
    monkeypatch.setattr(vnative, "_df_handed", False)
    monkeypatch.setattr(vnative, "clean_here", lambda chain: True)
    monkeypatch.setattr(vnative, "_hand_rnnoise", lambda eng: True)
    yield go, seen
    go.set()


def test_the_mic_feed_never_waits_for_strongs_first_load(slow_dll):
    go, seen = slow_dll
    eng = Eng()
    t = time.perf_counter()
    assert vnative.pump_clean(eng, Chain())
    assert time.perf_counter() - t < 0.2   # (the load is still going: it waits for `go`)
    assert eng.cleans[-1] == (True, vnative.PUMP_CLEAN["normal"]) and not eng.handed
    vnative.pump_clean(eng, Chain())        # the next blocks: still Normal, one load
    assert eng.cleans[-1][1] == vnative.PUMP_CLEAN["normal"]
    go.set()
    deepfilter._ahead.join(5)
    assert seen["thread"] == "clean-mic-strong-load"
    assert seen["thread"] != threading.current_thread().name
    vnative.pump_clean(eng, Chain())        # loaded: handed over, and Strong it is
    assert eng.handed == [1234]
    assert eng.cleans[-1] == (True, vnative.PUMP_CLEAN["strong"])


def test_strong_not_downloaded_is_still_asked_for_so_the_card_says_why(slow_dll, monkeypatch):
    monkeypatch.setattr(deepfilter, "downloaded", lambda: False)
    eng = Eng()
    vnative.pump_clean(eng, Chain())
    # (the pump answers "Strong isn't downloaded", shown on the card; Normal cleans)
    assert eng.cleans[-1] == (True, vnative.PUMP_CLEAN["strong"]) and not eng.handed
    assert deepfilter._ahead is None   # nothing to load


def test_a_dll_that_wont_load_is_tried_once_then_left_to_the_pump(slow_dll, monkeypatch):
    def broken():
        raise OSError("not a valid Win32 application")

    monkeypatch.setattr(deepfilter, "_load_lib", broken)
    eng = Eng()
    vnative.pump_clean(eng, Chain())
    deepfilter._ahead.join(5)
    assert deepfilter.load_failed()
    first = deepfilter._ahead
    vnative.pump_clean(eng, Chain())
    assert deepfilter._ahead is first   # not loaded again every block
    assert eng.cleans[-1] == (True, vnative.PUMP_CLEAN["strong"]) and not eng.handed
