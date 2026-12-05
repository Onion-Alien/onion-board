"""The card the main window shows when the native audio engine didn't load."""
from conftest import said
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.audio import nativeengine


def test_a_failed_engine_gets_one_card_that_stays(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nativeengine, "failed", lambda: "it's version 1, this app needs 3")
    window._tell_engine_failed()
    window._tell_engine_failed()   # (one key: never two of them)
    text = said(window)
    assert text.count("The audio engine didn't start") == 1
    assert "Reinstalling Onion Board" in text


def test_no_card_while_the_engine_runs_or_before_it_is_tried(monkeypatch):
    monkeypatch.setattr(nativeengine, "_TRIED", False)
    monkeypatch.setattr(nativeengine, "_WHY", "it's version 1, this app needs 3")
    assert nativeengine.failed() is None   # (not tried yet)
    monkeypatch.setattr(nativeengine, "_TRIED", True)
    monkeypatch.setattr(nativeengine, "_ONE", object())
    assert nativeengine.failed() is None   # (running)
    monkeypatch.setattr(nativeengine, "_ONE", None)
    assert nativeengine.failed() == "it's version 1, this app needs 3"
