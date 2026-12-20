"""A debug run (ONIONBOARD_DEBUG=1): its own log of everything, and nothing at all
without the variable."""
import logging
import sys

import numpy as np
import pytest

from engine.playback import engine as eng
from engine.playback.engine import SR, Engine
from soundboard.core.diagnostics import applog, debugrun
from enginemix import mix


class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


def song(seconds=4.0):
    t = np.arange(int(seconds * SR)) / SR
    return np.stack([np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32) * 0.3


def engine_with_main():
    e = Engine()
    e.send_mono = e.limiter_on = False
    e.main_stream = FakeStream()
    e.names["main"] = "fake main"
    return e


@pytest.fixture
def logs(tmp_path, monkeypatch):
    """The app's logging set up in tmp_path, put back as it was afterwards."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(applog, "_state", dict(applog._state, log_path=None))
    monkeypatch.setattr(applog.sys, "stderr", None)
    applog.setup(tmp_path, keep_log=True)
    yield tmp_path
    debugrun.stop()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    for h in handlers:
        root.addHandler(h)
    root.setLevel(level)


def test_without_the_variable_nothing_changes(logs, monkeypatch):
    root = logging.getLogger()
    before = list(root.handlers)
    assert debugrun.setup(logs) is None
    assert root.handlers == before and not debugrun.ON
    for name in ("soundboard", "engine"):
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG)
    debugrun.watch_ui(object())   # (no Qt touched: it does nothing)
    monkeypatch.setattr(debugrun, "later",
                        lambda *a: pytest.fail("a follow-up look without a debug run"))
    e = engine_with_main()
    v = e.play("a", song(), 1.0)
    assert e.seek("a", 0.5)
    mix(e, "main", np.zeros((480, 2), np.float32), 480)
    assert v.seek_took is None   # the audio thread noted nothing
    assert not (logs / debugrun.LOG_NAME).exists()


def test_a_debug_run_hears_the_window_code_and_the_engine(logs, monkeypatch):
    monkeypatch.setattr(debugrun, "wanted", lambda *a: True)
    assert debugrun.setup(logs) is not None
    for name in ("soundboard.core.x", "engine.playback.engine"):
        assert logging.getLogger(name).isEnabledFor(logging.DEBUG)
    debugrun.stop()
    for name in ("soundboard.core.x", "engine.playback.engine"):
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG)


def test_an_installed_copy_needs_a_second_switch(monkeypatch):
    assert debugrun.wanted({"ONIONBOARD_DEBUG": "1"})
    assert not debugrun.wanted({})
    assert not debugrun.wanted({"ONIONBOARD_DEBUG": "0"})
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert not debugrun.wanted({"ONIONBOARD_DEBUG": "1"})
    assert debugrun.wanted({"ONIONBOARD_DEBUG": "1", "ONIONBOARD_DEBUG_FROZEN": "1"})


def test_a_seek_in_a_debug_run_writes_where_it_went(logs, monkeypatch):
    monkeypatch.setenv("ONIONBOARD_DEBUG", "1")
    path = debugrun.setup(logs)
    assert path == logs / debugrun.LOG_NAME and debugrun.ON
    looks = []
    monkeypatch.setattr(debugrun, "later", lambda s, fn, *a: looks.append((s, fn, a)))
    e = engine_with_main()
    v = e.play("a", song(), 1.0)
    assert e.seek("a", 0.5)
    assert not e.seek("nothing", 0.2)
    mix(e, "main", np.zeros((480, 2), np.float32), 480)   # the audio thread takes it
    assert v.seek_took == {"main": (0.5, 1)}
    [(seconds, fn, args)] = looks
    assert seconds == eng.SEEK_LOOK_S
    fn(*args)   # the look a second later
    applog.flush()
    text = path.read_text(encoding="utf-8")
    assert "play a: voice" in text
    assert "seek a to 0.5000: voice" in text
    assert "seek nothing to 0.2000: no voice playing it" in text
    assert "seek look" in text and "took (0.5, 1)" in text
    # the normal log stays at INFO
    normal = (logs / applog.LOG_NAME).read_text(encoding="utf-8")
    assert "debug run" in normal and "seek a to" not in normal


def test_a_debug_run_logs_a_click_on_the_seek_bar(logs, monkeypatch, qapp):
    """The first thing it's for: a seek bar click that snaps back. Its press, whether
    the slider took it (sliderPressed) and its release are each a line."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from soundboard.ui.kit.controls.seek import SeekSlider
    monkeypatch.setenv("ONIONBOARD_DEBUG", "1")
    path = debugrun.setup(logs)
    debugrun.watch_ui(qapp)
    s = SeekSlider(Qt.Orientation.Horizontal)
    s.setObjectName("seek")
    s.setRange(0, 1000)
    s.resize(400, 24)
    s.show()
    QTest.mouseClick(s, Qt.MouseButton.LeftButton, pos=QPoint(300, 12))
    QTest.keyClick(s, Qt.Key.Key_Right)
    s.close()
    applog.flush()
    text = path.read_text(encoding="utf-8")
    assert "mouse press LeftButton at 300,12: SeekSlider#seek" in text
    assert "slider pressed SeekSlider#seek" in text
    assert "slider released SeekSlider#seek value=7" in text
    assert "key Right on SeekSlider#seek" in text


def test_a_debug_run_logs_what_the_app_holds_in_ram(logs, monkeypatch, qapp):
    """A RAM line at the start and every minute: a log alone shows what grew and when.
    Without the variable: no timer, no line."""
    from PySide6.QtWidgets import QWidget

    class Board(QWidget):
        pass

    w = Board()
    w.audio = {"a": song(1.0), "b": song(2.0)}
    w.engine = engine_with_main()
    debugrun.watch_ram(w)
    assert "ram" not in debugrun._state   # not a debug run: nothing

    monkeypatch.setenv("ONIONBOARD_DEBUG", "1")
    path = debugrun.setup(logs)
    monkeypatch.setattr(debugrun, "later", lambda s, fn, *a: fn(*a))
    debugrun.watch_ram(w)
    timer = debugrun._state["ram"]
    assert timer.isActive() and timer.interval() == debugrun.RAM_EVERY_S * 1000
    timer.timeout.emit()
    applog.flush()
    text = path.read_text(encoding="utf-8")
    assert "RAM (start): app " in text and "RAM (every minute): app " in text
    assert "2 sounds, 0 long songs with 0.0 MB decoded" in text
    debugrun.stop()
    assert "ram" not in debugrun._state and not timer.isActive()


def test_the_perf_runner_never_starts_a_debug_run(tmp_path, monkeypatch):
    from scripts.perf import runner
    monkeypatch.setenv("ONIONBOARD_DEBUG", "1")
    monkeypatch.setenv("ONIONBOARD_DEBUG_FROZEN", "1")
    env = runner.child_env(tmp_path, "perf", False, {})
    assert "ONIONBOARD_DEBUG" not in env and "ONIONBOARD_DEBUG_FROZEN" not in env
