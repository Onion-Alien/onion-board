"""A tray change waits for Explorer off the window: with Explorer hung, each one held every
thread of the app for 21 s (a freeze report in _tell_tray)."""
import json
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject

from conftest import process_events
from soundboard.win import traycalls
from test_mainwindow import window  # noqa: F401


class Tray(QObject):
    def __init__(self):
        super().__init__()
        self.said = []

    def showMessage(self, *a):   # noqa: N802 - Qt API
        self.said.append((a, threading.current_thread()))


def test_a_hung_explorer_never_holds_the_window(qapp, monkeypatch):
    monkeypatch.setattr(traycalls.QGuiApplication, "platformName", lambda: "windows")
    monkeypatch.setattr(traycalls, "RETRY_S", 0.01)
    hung, asked = threading.Event(), []

    def answers():
        asked.append(threading.current_thread())
        hung.wait(5)
        return len(asked) > 2   # (hung twice, then back)
    monkeypatch.setattr(traycalls, "explorer_answers", answers)
    tray, t0 = Tray(), time.monotonic()
    traycalls.say(tray, "a", "b", ms=5000)
    assert time.monotonic() - t0 < 1 and not tray.said
    hung.set()
    assert process_events(qapp, lambda: tray.said, timeout=10)
    (words, thread), = tray.said
    assert words[:2] == ("a", "b") and words[3] == 5000
    assert thread is threading.main_thread() and threading.main_thread() not in asked


def test_a_change_is_dropped_when_explorer_stays_hung_or_the_tray_goes(qapp, monkeypatch):
    monkeypatch.setattr(traycalls.QGuiApplication, "platformName", lambda: "windows")
    monkeypatch.setattr(traycalls, "RETRY_S", 0.01)
    monkeypatch.setattr(traycalls, "GIVE_UP_S", 0.05)
    up = []
    monkeypatch.setattr(traycalls, "explorer_answers", lambda: bool(up))
    tray, done = Tray(), []
    traycalls.run(tray, lambda: done.append("hung"))
    process_events(qapp, lambda: False, timeout=0.4)
    up.append(1)
    gone = Tray()
    traycalls.run(gone, lambda: done.append("gone"))
    traycalls.run(tray, lambda: done.append("ok"))
    import shiboken6
    shiboken6.delete(gone)
    assert process_events(qapp, lambda: "ok" in done, timeout=10)
    assert done == ["ok"]


def test_every_tray_message_goes_through_it():
    from pathlib import Path

    import soundboard
    root = Path(soundboard.__file__).parent
    direct = {p.name for p in root.rglob("*.py")
              if ".showMessage(" in p.read_text(encoding="utf-8")}
    # (discordnotify: a process of its own, with nothing to hold up)
    assert direct == {"traycalls.py", "discordnotify.py"}


@pytest.mark.parametrize("how", ["close", "end task"])
def test_a_hung_explorer_never_holds_the_quit(window, monkeypatch, how):  # noqa: F811
    """tray.hide() waited 7-21 s for it, before anything was saved."""
    from soundboard.core import app
    from soundboard.sounds import library
    monkeypatch.setattr(traycalls, "_native", lambda: True, raising=False)
    asked, hid, ended = [], [], []
    monkeypatch.setattr(traycalls, "explorer_answers", lambda ms: asked.append(ms))
    monkeypatch.setattr(window, "tray", SimpleNamespace(
        hide=lambda: hid.append(1), isVisible=lambda: True))
    monkeypatch.setattr(window, "_quitting", True)
    monkeypatch.setattr(app, "end_process", ended.append)
    window.cfg.mon_vol = 0.37
    if how == "close":
        window.close()
    else:
        window.end_now()
    assert not hid and len(asked) == 1 and asked[0] <= 300   # (End task leaves ~400 ms)
    assert json.loads(library.CONFIG_PATH.read_text("utf-8"))["mon_vol"] == 0.37
    assert ended == ([0] if how == "end task" else [])
    monkeypatch.setattr(traycalls, "explorer_answers", lambda ms: True)
    traycalls.hide_to_quit(window.tray)
    assert hid   # Explorer is fine: the icon goes
