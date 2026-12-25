"""Saved clips and voice recordings become sounds without the window standing still: a
5-minute one takes seconds to encode."""
import threading

import numpy as np
import pytest

from engine.playback.engine import SR
from soundboard.core.diagnostics import errors
from soundboard.features.sounds import soundscontrol
from soundboard.ui.kit import busy, slowsave, toast

from conftest import process_events
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def _tone(level):
    return np.full((SR // 2, 2), level, np.float32)


@pytest.fixture(params=["voice", "apps"])
def shelf(window, request):  # noqa: F811
    if request.param == "voice":
        return window.voice.recordings
    return window.tabctl.load_tab("apps").shelf


def _pick(sh, names):
    clips = [sh.shelf.add(_tone(0.1 + i / 10), n, "Test") for i, n in enumerate(names)]
    sh.list.clearSelection()
    for c in clips:
        sh._items[c.id].setSelected(True)
    return clips


@pytest.fixture
def slow_save(monkeypatch):
    """save_clip waits for `go`; `threads` are the ones it ran on."""
    go, threads, real = threading.Event(), [], soundscontrol.save_clip

    def save(*a):
        threads.append(threading.current_thread())
        assert go.wait(20)
        return real(*a)
    monkeypatch.setattr(soundscontrol, "save_clip", save)
    yield go, threads
    go.set()


def test_the_window_goes_on_while_a_clip_is_saved(window, shelf, slow_save, qapp):  # noqa: F811
    go, threads = slow_save
    threading.Timer(3, go.set).start()   # (saved on the window's thread, it still ends)
    before = len(window.cfg.sounds)
    clip, = _pick(shelf, ["Take"])
    shelf.add_picked()
    assert not go.is_set() and len(window.cfg.sounds) == before
    assert process_events(qapp, lambda: threads, timeout=10)
    assert threads[0] is not threading.main_thread()
    shelf.add_picked()   # pressed again meanwhile: not added twice
    go.set()
    assert process_events(qapp, lambda: shelf._adding is None, timeout=20)
    assert [m.name for m in window.cfg.sounds[before:]] == ["Take"]
    meta = window.cfg.sounds[-1]
    assert meta.id in window.audio and meta.id in window.pads
    assert shelf.shelf.get(clip.id) is not None   # still in the list too


def test_several_clips_all_come_in_with_one_message(window, shelf, monkeypatch, qapp):  # noqa: F811
    said = []
    monkeypatch.setattr(busy, "toast", lambda _w, text, *a, **k: said.append(text))
    before = len(window.cfg.sounds)
    _pick(shelf, ["One", "Two", "Three"])
    order = [c.name for c in shelf._picked()]
    shelf.add_picked()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == before + 3
                          and shelf._adding is None, timeout=30)
    new = window.cfg.sounds[before:]
    assert [m.name for m in new] == order
    assert len({m.color for m in new}) == 3   # each its own colour, as before
    assert sum("Added 3 clips" in t for t in said) == 1


def test_a_clip_that_cant_be_saved_says_so_and_the_next_try_works(
        window, shelf, monkeypatch, qapp):  # noqa: F811
    told, real = [], soundscontrol.save_clip
    monkeypatch.setattr(errors, "warn", lambda _w, title, e: told.append((title, str(e))))

    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(soundscontrol, "save_clip", full)
    before = len(window.cfg.sounds)
    _pick(shelf, ["One", "Two"])
    shelf.add_picked()
    assert process_events(qapp, lambda: bool(told), timeout=20)
    assert len(told) == 1 and told[0][0] == "Couldn't add it to your Sounds"
    assert len(window.cfg.sounds) == before and shelf._adding is None and not shelf._to_add
    monkeypatch.setattr(soundscontrol, "save_clip", real)
    shelf.add_picked()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == before + 2, timeout=20)


def test_a_damaged_clip_among_several_is_skipped_and_said(
        window, shelf, monkeypatch, qapp):  # noqa: F811
    told = []
    monkeypatch.setattr(errors, "warn", lambda _w, title, e: told.append(title))
    before = len(window.cfg.sounds)
    clips = _pick(shelf, ["One", "Two", "Three"])
    clips[1].path.write_bytes(b"not a sound")
    shelf.add_picked()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == before + 2
                          and shelf._adding is None, timeout=20)
    assert {m.name for m in window.cfg.sounds[before:]} == {"One", "Three"}
    assert told == ["Couldn't open that clip"]


@pytest.mark.parametrize("fails", [False, True])
def test_a_long_clip_says_its_being_saved_until_it_is(
        window, slow_save, monkeypatch, qapp, fails):  # noqa: F811
    go, _threads = slow_save
    monkeypatch.setattr(slowsave, "SAY_MS", 0)
    monkeypatch.setattr(errors, "warn", lambda *_a: None)
    if fails:
        held = soundscontrol.save_clip

        def full(*a):
            held(*a)
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(soundscontrol, "save_clip", full)
    recs = window.voice.recordings
    _pick(recs, ["Take"])

    def saving():
        return [t for t in toast.shown(window) if t.key == slowsave.KEY]
    recs.add_picked()
    assert process_events(qapp, saving, timeout=10)
    assert [t.kind for t in saving()] == ["busy"]
    go.set()
    assert process_events(qapp, lambda: recs._adding is None and not saving(), timeout=20)
