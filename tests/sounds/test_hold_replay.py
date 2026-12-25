"""Hold-to-play sounds, pads' MIDI hotkeys in the window, and instant replay (the
last seconds of what you heard saved as a pad). The real MainWindow, headless; the
replay's capture is a fake."""
import time

import numpy as np
import pytest

from conftest import clips_saved, process_events, said
from engine.capture.replay import MAX_BACKOFF_S, ReplayBuffer
from soundboard.features.apps import replay as rp
from engine.playback.engine import SR
from soundboard.sounds.library import SoundMeta
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


class FakeCapture:
    """Stands in for appaudio.AppCapture: records what it was asked for, and lets the
    test push audio as the capture thread would."""
    made = []

    def __init__(self, pid, sink, include_tree=True, name=""):
        self.pid, self.sink, self.include_tree = pid, sink, include_tree
        self.error = None
        self.stopped = False
        FakeCapture.made.append(self)

    def start(self, timeout=6.0):
        return True

    def stop(self):
        self.stopped = True

    @property
    def running(self):
        return not self.stopped


def noise(seconds):
    rng = np.random.default_rng(0)
    return (rng.standard_normal((int(seconds * SR), 2)) * 0.2).astype(np.float32)


def test_a_hold_sound_stops_when_its_key_is_let_go(window, monkeypatch):
    w = window
    for sid, hold in (("h", True), ("n", False)):
        w.cfg.sounds.append(SoundMeta(id=sid, name=sid, file=f"{sid}.wav", hold=hold))
        w.audio[sid] = np.zeros((480, 2), np.float32)
    w._index()
    stopped = []
    monkeypatch.setattr(w.engine, "stop", stopped.append)
    w.hkctl.on_hotkey_released("h")
    w.hkctl.on_hotkey_released("n")       # an ordinary sound plays on
    w.hkctl.on_hotkey_released("__stop__")
    assert stopped == ["h"]


def test_midi_pads_are_registered_like_keys(window, monkeypatch):
    w = window
    w.cfg.sounds.append(SoundMeta(id="p", name="p", file="p.wav",
                                  hotkey="midi:note 36:LPD8"))
    w._index()
    sent = []
    monkeypatch.setattr(w.hotkeys, "register", lambda m: sent.append(dict(m)))
    w.hkctl.register_hotkeys()
    assert sent[-1]["midi:note 36:LPD8"] == "p"


def test_instant_replay_runs_only_while_its_hotkey_is_set(window, qapp, monkeypatch):
    w = window
    FakeCapture.made.clear()
    monkeypatch.setattr(w.replay, "_capture_cls", FakeCapture)
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (True, ""))
    assert not w.replay.enabled
    toasts = []
    monkeypatch.setattr(w, "toast", lambda text, kind="": toasts.append(text))
    w.hkctl.set_global_hotkey("replay_hotkey", "ctrl+alt+r")
    assert w.replay.enabled
    assert len(toasts) == 1 and "everyone's OK" in toasts[0]   # recording people: ask
    w.hkctl.set_global_hotkey("replay_hotkey", "ctrl+alt+t")
    assert len(toasts) == 1                                    # only when it goes on
    assert process_events(qapp, lambda: w.replay.running)
    cap = FakeCapture.made[-1]
    import os
    assert cap.pid == os.getpid() and cap.include_tree is False   # everything but us
    cap.sink(noise(1.0))
    n = len(w.cfg.sounds)
    w.hkctl.on_hotkey("__replay__")
    clips_saved()   # (written on a worker)
    assert len(w.cfg.sounds) == n + 1
    new = w.cfg.sounds[-1]
    assert new.name.startswith("Replay") and 0.9 < new.duration <= 1.05
    assert len(toasts) == 2 and "Added" in toasts[1] and "Replay" in toasts[1]
    w.hkctl.set_global_hotkey("replay_hotkey", "")
    assert not w.replay.enabled
    assert process_events(qapp, lambda: cap.stopped)


def test_instant_replay_with_nothing_heard_adds_nothing(window, qapp, monkeypatch):
    w = window
    monkeypatch.setattr(w.replay, "_capture_cls", FakeCapture)
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (True, ""))
    w.hkctl.set_global_hotkey("replay_hotkey", "ctrl+alt+r")
    process_events(qapp, lambda: w.replay.running)
    FakeCapture.made[-1].sink(np.zeros((SR, 2), np.float32))   # silence
    n = len(w.cfg.sounds)
    w.hkctl.on_hotkey("__replay__")
    assert len(w.cfg.sounds) == n and "Nothing to save" in said(w)


def test_replay_keeps_only_the_last_seconds():
    buffer = ReplayBuffer(2)
    push = buffer.new_sink()
    push(noise(1.0) * 0 + 0.5)
    push(noise(3.0))
    assert 0 < len(buffer.clip()) <= 2 * SR
    buffer.resize(1)
    assert not len(buffer.clip())
    push(noise(2))
    assert 0 < len(buffer.clip()) <= SR


def test_replay_buffer_is_freed_when_switched_off():
    buffer = ReplayBuffer(120)
    push = buffer.new_sink()
    assert buffer._rec.replay is None
    push(noise(1))
    assert buffer._rec.replay is not None and len(buffer.clip())
    buffer.clear()
    push(noise(1))
    assert buffer._rec.replay is None and not len(buffer.clip())


def test_late_capture_cannot_join_a_new_session(qapp, monkeypatch):
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (True, ""))
    r = rp.InstantReplay(capture_cls=FakeCapture)
    try:
        r.set_enabled(True)
        assert process_events(qapp, lambda: r.running)
        old = r._cap
        r.set_enabled(False)
        r.set_enabled(True)
        assert process_events(qapp, lambda: r.running)
        current = r._cap
        old.sink(noise(1))
        assert not len(r.clip())
        r._on_started(old.sink, old, "")
        assert r._cap is current and current.running
        current.sink(noise(1))
        assert len(r.clip())
    finally:
        r.stop()


def test_capture_exception_allows_retry(qapp, monkeypatch):
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (True, ""))

    class Broken(FakeCapture):
        def start(self):
            raise OSError("device unavailable")

    r = rp.InstantReplay(capture_cls=Broken)
    try:
        r.set_enabled(True)
        assert process_events(qapp, lambda: bool(r.error))
        assert not r._starting and r._fails == 1
        r._capture_cls = FakeCapture
        r._next_try = 0
        r._check()
        assert process_events(qapp, lambda: r.running)
        assert not r.error
    finally:
        r.stop()


def test_replay_says_why_when_windows_cant(qapp, monkeypatch):
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (False, "needs Windows 11"))
    r = rp.InstantReplay(capture_cls=FakeCapture)
    r.set_enabled(True)
    assert r.error == "needs Windows 11" and not r.running


def test_replay_that_cant_start_backs_off(qapp, monkeypatch):
    """Each failed try can leave Windows' late answer behind: no retry every 3 s forever."""
    monkeypatch.setattr(rp.appaudio, "supported", lambda: (True, ""))
    r = rp.InstantReplay(capture_cls=FakeCapture)
    starts = []
    monkeypatch.setattr(r, "_start", lambda: starts.append(1))
    r._enabled = True
    for n in range(1, 6):
        r._on_started(r._sink, None, "Windows didn't answer in time.")
        assert r._fails == n
        wait = r._next_try - time.monotonic()
        assert wait == pytest.approx(min(MAX_BACKOFF_S, 3 * 2 ** (n - 1)), abs=0.5)
        r._check()
        assert not starts                     # still waiting
    r._next_try = 0.0
    r._check()
    assert starts                             # the wait is over: tries again
    r._on_started(r._sink, FakeCapture(1, None), "")   # it worked: the next failure waits 3 s again
    assert r._fails == 0
    r.stop()
