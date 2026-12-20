"""The card the main window shows when the native audio engine didn't load."""
import time

from conftest import said
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from engine.dsp import nativedsp
from engine.playback import nativeengine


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


def test_the_card_comes_up_when_only_the_audio_maths_is_missing(qapp, app_dir, monkeypatch,
                                                                request):
    """Its DLL blocked or gone, the engine's fine: no sound either, and nothing said why."""
    monkeypatch.setattr(nativedsp, "LIB", None)
    monkeypatch.setattr(nativeengine, "failed", lambda: None)
    w = request.getfixturevalue("window")
    until = time.monotonic() + 10
    while "The audio engine" not in said(w) and time.monotonic() < until:
        qapp.processEvents()
        time.sleep(0.01)
    assert "The audio engine didn't start" in said(w)
