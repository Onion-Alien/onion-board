"""Removing an AI voices / clip / trainer / Pocket TTS add-on deletes its Python
environment (gigabytes): that runs on a worker thread, so the window keeps answering,
with the pill saying "Removing…" and the ⋯ menu off until it's over."""
import threading

from PySide6.QtCore import QTimer

from soundboard.features.voice.ai import aivoicesections
from soundboard.features.voice.ai.aivoicesections import SourceSection
from tests.conftest import process_events


def _section():
    return SourceSection("Onion voices", "onion", "words")


def test_remove_runs_off_the_ui_thread_and_the_window_keeps_answering(qapp):
    s = _section()
    release, ran, calls = threading.Event(), [], []

    def go():
        ran.append(threading.current_thread())
        release.wait(5)   # a slow delete (the trainer's .venv is ~3 GB)

    s.removing(go, lambda: calls.append("done"), lambda: calls.append("after"))
    assert s.pill.text() == "Removing…" and not s.more.isEnabled()
    ticked = []
    QTimer.singleShot(0, lambda: ticked.append(True))
    # the event loop turns while the delete is still going: the window isn't frozen
    assert process_events(qapp, lambda: ticked and ran, timeout=3)
    assert not release.is_set() and ran[0] is not threading.main_thread()
    s.removing(go, lambda: calls.append("done2"), lambda: None)   # a second pick
    assert len(ran) == 1 and not calls and not s.more.isEnabled()
    release.set()
    assert process_events(qapp, lambda: calls == ["done", "after"])
    assert s.more.isEnabled()
    s.deleteLater()


def test_a_failed_remove_says_so_and_brings_the_menu_back(qapp, monkeypatch):
    s = _section()
    toasts, calls = [], []
    monkeypatch.setattr(aivoicesections.busy, "toast",
                        lambda w, text, kind="", **k: toasts.append((text, kind)))

    def go():
        raise OSError("in use")

    s.removing(go, lambda: calls.append("done"), lambda: calls.append("after"))
    assert process_events(qapp, lambda: calls == ["after"])
    assert toasts == [("Didn't work, try again", "error")] and s.more.isEnabled()
    s.deleteLater()
