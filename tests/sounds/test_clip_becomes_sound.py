"""A recording from the Radio tab or the Sounds tab's Record, an instant replay and a pasted
clip become pads without the window standing still (10 minutes of sound took 10 s to
encode), and none is lost when the app closes, starts again or updates meanwhile."""
import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from engine.playback.engine import SR
from soundboard.core.diagnostics import errors, exitwatch
from soundboard.core.upkeep import updates
from soundboard.features.apps import clipeditor
from soundboard.features.sounds import soundscontrol
from soundboard.sounds import library
from soundboard.ui.bun.brand import splash
from soundboard.ui.kit import toast

from conftest import process_events
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def tone(seconds=0.5):
    return np.full((int(SR * seconds), 2), 0.3, np.float32)


@pytest.fixture
def slow(monkeypatch):
    """Encoding a sound waits for `go`; `threads` are the ones it ran on."""
    go, threads, real = threading.Event(), [], soundscontrol.save_clip

    def save(*a):
        threads.append(threading.current_thread())
        assert go.wait(30)
        return real(*a)
    monkeypatch.setattr(soundscontrol, "save_clip", save)
    late = threading.Timer(4, go.set)   # (on the window's thread it still ends)
    late.start()
    yield go, threads
    go.set()
    late.cancel()


def start_radio(w):
    r = w.tabctl.load_tab("radio")
    r.btn_rec.setChecked(True)
    r.recorder.push(tone())
    return r


def radio(w, _mp):
    start_radio(w).btn_rec.setChecked(False)


def record(w, _mp):
    w.soundctl.record_dialog()
    d = w.soundctl._record_dlg
    d.data = tone()
    d.name.setText("Take")
    d.save()


def replay(w, mp):
    mp.setattr(w.replay, "clip", tone)
    w.hkctl.save_replay()


def paste(w, _mp):
    clipeditor.set_clipboard(tone())
    w.padctl.paste_picture()


WAYS = [radio, record, replay, paste]


def on_disk():
    """The sounds the next start finds."""
    return [m for m in library.Config.load().sounds if Path(m.file).is_file()]


@pytest.mark.parametrize("way", WAYS, ids=lambda f: f.__name__)
def test_the_window_goes_on_while_it_is_saved(window, slow, monkeypatch, qapp, way):  # noqa: F811
    go, threads = slow
    before = len(window.cfg.sounds)
    way(window, monkeypatch)
    assert not go.is_set(), "the window stood still until the sound was written"
    assert process_events(qapp, lambda: threads, timeout=10)
    assert threads[0] is not threading.main_thread() and len(window.cfg.sounds) == before
    saving = lambda: [t for t in toast.shown(window) if "Saving the clip" in t.words()]  # noqa: E731
    assert process_events(qapp, saving, timeout=3)
    way(window, monkeypatch) if way is not record else None   # a second one meanwhile
    go.set()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == before + (way is not record)
                          + 1 and not saving(), timeout=10)
    for m in window.cfg.sounds[before:]:
        assert m.id in window.pads and round(m.duration, 1) == 0.5 and Path(m.file).is_file()
    assert getattr(window.soundctl, "_record_dlg", None) is None   # (closed: saved)


@pytest.mark.parametrize("way", WAYS, ids=lambda f: f.__name__)
def test_quitting_during_the_save_keeps_it(window, slow, monkeypatch, qapp, way):  # noqa: F811
    go, threads = slow
    before = len(on_disk())
    way(window, monkeypatch)
    assert process_events(qapp, lambda: threads, timeout=10)
    threading.Timer(0.5, go.set).start()
    window.shutdown()
    assert len(on_disk()) == before + 1


@pytest.mark.parametrize("off", [False, True], ids=["quit", "tab off"])
def test_a_radio_recording_still_running_is_kept(window, qapp, off):  # noqa: F811
    before = len(on_disk())
    start_radio(window)
    if off:
        window.tabctl.set_tab_on("radio", False)
        assert process_events(qapp, lambda: len(window.cfg.sounds) == before + 1, timeout=10)
    window.shutdown()
    assert len(on_disk()) == before + 1


def test_a_failed_save_says_why(window, monkeypatch, qapp):  # noqa: F811
    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(soundscontrol, "save_clip", full)
    before, warned = len(window.cfg.sounds), []
    monkeypatch.setattr(errors, "warn", lambda _w, title, e, *a, **k: warned.append(
        (title, str(e))))
    for way in (record, replay, paste):
        way(window, monkeypatch)
        assert process_events(qapp, lambda: warned, timeout=10), way
        title, why = warned.pop()
        assert title == "Couldn't save clip" and why
    d = window.soundctl._record_dlg   # the take is still there, to try again
    assert d is not None and len(d.data) and d.btn_save.isEnabled() and not d.saving
    d.discard()
    r = window.tabctl.load_tab("radio")
    said = []
    monkeypatch.setattr(r, "_say", lambda text, kind="", again=None: said.append((text, kind)))
    radio(window, monkeypatch)
    assert process_events(qapp, lambda: said, timeout=10)
    assert said[0][0].startswith("Couldn't save the clip: ") and said[0][1] == "error"
    assert len(window.cfg.sounds) == before


def test_a_radio_recording_that_couldnt_be_saved_can_be_tried_again(
        window, monkeypatch, qapp):  # noqa: F811
    real, before = soundscontrol.save_clip, len(window.cfg.sounds)

    def full(*_a):
        raise MemoryError
    monkeypatch.setattr(soundscontrol, "save_clip", full)
    r = start_radio(window)
    path = r.recorder.spool_path
    r.btn_rec.setChecked(False)
    said = lambda: [t for t in toast.shown(window) if "Couldn't save the clip" in t.words()]  # noqa: E731
    assert process_events(qapp, said, timeout=10)
    assert "Ran out of memory" in said()[0].words() and path.exists()
    monkeypatch.setattr(soundscontrol, "save_clip", real)
    said()[0].card.action.click()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == before + 1, timeout=10)
    assert round(window.cfg.sounds[-1].duration, 1) == 0.5 and not path.exists()


def test_a_radio_recording_of_nothing_says_so(window, monkeypatch, qapp):  # noqa: F811
    r = window.tabctl.load_tab("radio")
    said, before = [], len(window.cfg.sounds)
    monkeypatch.setattr(r, "_say", lambda text, kind="": said.append(text))
    r.btn_rec.setChecked(True)
    r.btn_rec.setChecked(False)
    assert process_events(qapp, lambda: said, timeout=10)
    assert said == ["Nothing was playing on the radio while you recorded."]
    assert len(window.cfg.sounds) == before


# ------------------------------------------------------------------ the quit, as it's watched

def test_a_long_save_at_a_quit_is_shown_and_is_no_crash(
        window, app_dir, slow, monkeypatch, qapp):  # noqa: F811
    """The black box (exitwatch) sees the quit wait on the clip, nothing cuts it short, and
    the next start finds a run that closed itself."""
    go, threads = slow
    monkeypatch.setattr(exitwatch, "QUITTING_BEAT_S", 0.1)
    black_box = exitwatch.start(app_dir)
    shown, steps, real = [], [], splash.show
    monkeypatch.setattr(splash, "show", lambda: shown.append(time.monotonic()) or real())
    paste(window, monkeypatch)
    assert process_events(qapp, lambda: threads, timeout=10)
    go.clear()

    def look():
        time.sleep(1.5)
        state = json.loads((app_dir / exitwatch.STATE).read_text("utf-8"))
        steps.append((state["quitting"], state["quit_step"], splash._status, on_disk()))
        go.set()
    before = len(on_disk())
    threading.Thread(target=look).start()
    window.shutdown()
    quitting, step, status, meanwhile = steps[0]
    assert quitting and step == "MainWindow._finish_clips" and len(meanwhile) == before
    assert len(shown) == 1 and status == "Saving the clip…" and splash._splash is None
    assert len(on_disk()) == before + 1
    assert black_box._done and not (app_dir / exitwatch.STATE).exists()   # nothing to explain


def test_a_save_that_fails_at_a_quit_says_why(window, slow, monkeypatch, qapp):  # noqa: F811
    from soundboard.ui.window import mainwindow
    go, threads = slow
    said = []
    monkeypatch.setattr(mainwindow, "say_after_closing", said.append)
    paste(window, monkeypatch)
    assert process_events(qapp, lambda: threads, timeout=10)
    monkeypatch.setattr(library, "SoundMeta", None)
    monkeypatch.setattr("soundboard.sounds.soundfiles.files.write_stored",
                        lambda *_a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    go.set()
    window.shutdown()
    assert len(said) == 1 and said[0].startswith("Couldn't save clip\n\n")


def test_starting_again_waits_for_the_save(window, slow, monkeypatch, qapp):  # noqa: F811
    go, threads = slow
    started, quits = [], []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(len(on_disk())))
    monkeypatch.setattr(window, "quit_app", lambda: quits.append(1))
    before = len(on_disk())
    start_radio(window)   # (still recording)
    window.restart_app()
    assert process_events(qapp, lambda: threads, timeout=10)
    assert not started and not quits   # the new copy gives up on this one after 30 s
    go.set()
    assert process_events(qapp, lambda: quits, timeout=10)
    assert started and len(window.cfg.sounds) == before + 1


def test_an_update_waits_for_the_save(window, slow, monkeypatch, qapp, tmp_path):  # noqa: F811
    go, threads = slow
    started = []
    monkeypatch.setattr(updates, "start_install", lambda *a: started.append(len(
        window.cfg.sounds)))
    monkeypatch.setattr(window, "quit_app", lambda: None)
    before = len(window.cfg.sounds)
    setup = tmp_path / "setup.exe"
    setup.write_bytes(b"x")
    paste(window, monkeypatch)
    window.updctl._start_install(SimpleNamespace(version="9.9.9", sha256=""), setup)
    assert process_events(qapp, lambda: threads, timeout=10)
    process_events(qapp, lambda: started, timeout=0.5)
    assert not started   # the installer closes the app, and ends it if that takes long
    go.set()
    assert process_events(qapp, lambda: started, timeout=10)
    assert started == [before + 1]


