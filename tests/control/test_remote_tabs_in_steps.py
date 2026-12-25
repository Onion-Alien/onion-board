"""A phone's (or a hotkey's) first ask for a tab that isn't made yet: the tab is made a piece
at a time, so the window runs on meanwhile, and the answer comes once it's in."""
import time

import pytest
from PySide6.QtCore import QTimer

from conftest import process_events
from soundboard.control.api import remote
from soundboard.ui.window import taboff
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)
from test_remote import call

PIECES, PIECE_S = 20, 0.03   # a tab that takes 0.6 s to make


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


@pytest.fixture
def slow_tabs(window, monkeypatch):
    """Every tab takes PIECES * PIECE_S longer to make, as on a slow PC."""
    real = window._new_tab

    def slow(key):
        for _ in range(PIECES):
            time.sleep(PIECE_S)
            yield
        return (yield from real(key))
    monkeypatch.setattr(window, "_new_tab", slow)


def not_made(window, key):
    if not isinstance(getattr(window, key), taboff.TabLoading):
        window.tabctl._swap_tab(key)
    assert isinstance(getattr(window, key), taboff.TabLoading)


class Pieces:
    """How many times the window's own timer ran while something else went on."""

    def __init__(self):
        self.beats = 0
        self._timer = QTimer()
        self._timer.timeout.connect(self._beat)
        self._timer.start(5)

    def _beat(self):
        self.beats += 1

    def stop(self) -> int:
        self._timer.stop()
        return self.beats


@pytest.mark.parametrize("key, path", [("apps", "/api/apps"), ("voice", "/api/voices")])
def test_a_request_that_needs_a_tab_lets_the_window_run(qapp, window, slow_tabs, key, path):
    not_made(window, key)
    ctl = window.remote
    ctl.start(0, "tok")
    try:
        beats = Pieces()
        status, body = call(qapp, ctl, f"{path}?token=tok")
        assert status == 200 and body is not None
        assert window.tabctl.loaded(key)
        assert beats.stop() >= PIECES / 2   # (made in one go: a beat or two)
    finally:
        ctl.stop()


def test_two_requests_for_the_same_tab_are_both_answered(qapp, window, slow_tabs):
    not_made(window, "apps")
    went = []
    for n in (1, 2):
        assert remote.prepare(window, "apps", {}, lambda n=n: went.append(n))
    assert went == []
    assert process_events(qapp, lambda: len(went) == 2)
    assert went == [1, 2] and window.tabctl.loaded("apps")
    assert not remote.prepare(window, "apps", {}, lambda: went.append(3))   # it's there


def test_a_tab_that_cant_be_made_still_gets_an_answer(qapp, window, monkeypatch):
    not_made(window, "apps")
    raised = []

    def broken(key):
        yield
        raised.append(key)
        raise RuntimeError("no tab")
    monkeypatch.setattr(window, "_new_tab", broken)
    monkeypatch.setattr("sys.excepthook", lambda *_a: None)
    ctl = window.remote
    ctl.start(0, "tok")
    try:
        status, _body = call(qapp, ctl, "/api/apps?token=tok")
        assert status == 500 and raised
    finally:
        ctl.stop()


def test_a_request_that_needs_no_tab_waits_for_none(window):
    not_made(window, "voice")
    assert not remote.prepare(window, "status", {}, lambda: None)
    assert not remote.prepare(window, "play", {}, lambda: None)
    assert not remote.prepare(window, "setup", {"tab": "sounds"}, lambda: None)
    assert isinstance(window.voice, taboff.TabLoading)


def test_a_voice_hotkey_lets_the_window_run_while_the_tab_is_made(qapp, window, slow_tabs):
    not_made(window, "voice")
    beats = Pieces()
    window.hkctl.on_hotkey("__voice__")
    assert isinstance(window.voice, taboff.TabLoading)   # (it came back at once)
    assert process_events(qapp, lambda: window.tabctl.loaded("voice")
                          and window.voice.fx.btn_power.isChecked())
    assert beats.stop() >= PIECES / 2
