"""A sound whose own file is being written, replaced or moved is locked: it plays from
nowhere and doesn't open in Edit sound until that's over, however it ended. And saving an
edit over a file another program has open waits for it, then says so."""
import ctypes
import logging
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from conftest import process_events
from enginemix import block
from test_mainwindow import window  # noqa: F401

from soundboard.control import remotedispatch
from soundboard.sounds import files, library, movejobs, shrink, stream
from soundboard.ui.sounds.shrinkrun import ShrinkRun
from soundboard.ui.triggers.triggershost import BoardHost
from soundboard.ui.window import editcontrol

S = "s0"


@pytest.fixture(autouse=True)
def outputs(window, qapp):  # noqa: F811
    """Headphones and a cable "open": what's played plays."""
    e = window.engine
    e.main_stream = e.mon_stream = object()
    assert process_events(qapp, lambda: all(
        m.id in window.audio and window.pads[m.id].state == "ready"
        for m in window.cfg.sounds), 10)
    yield
    e.main_stream = e.mon_stream = None


@pytest.fixture
def over(window, monkeypatch):  # noqa: F811
    """Saving an edit of s0 over its file, held up (go) while its MP3 is written."""
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)   # (a test has no bin: deleted)
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    window.told = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: window.told.append(text))
    real, window.writing, window.go = files.save_edit_mp3, threading.Event(), threading.Event()

    def slow(src, data):
        window.writing.set()
        assert window.go.wait(20)
        return real(src, data)
    monkeypatch.setattr(files, "save_edit_mp3", slow)
    yield window
    window.go.set()


def _save(w, qapp):
    d = w.editctl.edit(S, "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    assert process_events(qapp, w.writing.is_set, 10)


def _open(w):
    """Unlocked, ready, and it plays."""
    w.playctl.play(S)
    return not w.lockctl.locked(S) and not w.pads[S].saving and S in w.engine.playing()


def _no_leftovers(w):
    return not list(Path(w.meta(S).file).parent.glob(f"*{files.EDIT_TMP}*"))


def _hold_open(path: Path):
    """`path` opened as a media player does: no one may move or delete it meanwhile."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    h = k.CreateFileW(str(path), 0x80000000, 1, None, 3, 0, None)   # read, share read only
    assert h not in (None, ctypes.c_void_p(-1).value)
    return lambda: k.CloseHandle(ctypes.c_void_p(h))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' file locks")
@pytest.mark.parametrize("lets_go", [True, False])
def test_saving_over_a_file_another_program_has_open(over, qapp, monkeypatch, caplog, lets_go):
    """It gave up at once, and only a toast said so: the trim never got into the file.
    Let go of: it's replaced. Not let go of: the sound and its edit stay as they were, and
    the message and the log say why."""
    monkeypatch.setattr(editcontrol.EditControl._put_over, "__defaults__",
                        (editcontrol.LET_GO_TRIES if lets_go else 20,))
    caplog.set_level(logging.INFO)
    source = Path(over.meta(S).file)
    let_go = _hold_open(source)
    try:
        _save(over, qapp)
        over.go.set()
        if lets_go:
            process_events(qapp, lambda: False, 0.5)
            assert source.exists() and over.meta(S).fx and over.lockctl.locked(S)
            let_go()
        assert process_events(qapp, lambda: not over.lockctl.locked(S)
                              and over.pads[S].state == "ready", 15)
        m = over.meta(S)
        if lets_go:
            assert m.fx == {} and m.file == str(source.with_suffix(".mp3"))
            assert not source.exists() and Path(m.file).exists()
        else:
            assert m.fx["start"] == 0.02 and m.file == str(source) and source.exists()
            assert "another program" in over.told[-1]
            assert "couldn't save over s0: another program has its file open" in caplog.text
        assert _no_leftovers(over) and _open(over)
    finally:
        if not lets_go:
            let_go()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' file locks")
def test_our_own_readers_let_go_of_the_file(over, qapp):
    """Edit sound's waveform of a long song, still being read from its file when the MP3
    was ready, kept the file open: the app refused its own save."""
    source = over.meta(S).file
    wave = stream.open_stream(over.meta(S), original=True)
    assert wave is not None
    stop, ended = threading.Event(), []

    def read():
        try:
            while not stop.wait(0.005):
                wave.read(0, 1000)
        except OSError as e:
            ended.append(e)
    t = threading.Thread(target=read, daemon=True)
    t.start()
    try:
        _save(over, qapp)
        over.go.set()
        assert process_events(qapp, lambda: not over.lockctl.locked(S)
                              and over.pads[S].state == "ready", 15)
    finally:
        stop.set()
        t.join(5)
    assert ended and over.meta(S).fx == {}, over.told
    assert over.meta(S).file == str(Path(source).with_suffix(".mp3"))
    assert _open(over) and _no_leftovers(over)


def test_it_plays_from_nowhere_while_its_file_is_saved(over, qapp):
    w, e = over, over.engine
    w.playctl.select(S)
    w.playctl.play(S)
    e.play(f"{S}:ring:x", w.audio[S], 1.0, loop=True)
    w.playctl._queue = [S]
    _save(w, qapp)
    assert w.lockctl.locked(S) and w.pads[S].saving and w.pads[S].look == "saving"
    assert not [v for v in e.playing() if v.startswith(S)] and w.playctl._queue == []

    def silent(route):
        w.told.clear()
        got = route()
        qapp.processEvents()
        assert not [v for v in e.playing() if v.startswith(S)]
        return got
    silent(lambda: QTest.mouseClick(w.pads[S], Qt.MouseButton.LeftButton))
    assert "being saved" in w.told[-1]
    silent(lambda: w.hkctl.on_hotkey(S))
    silent(w.playctl.toggle_play_pause)
    assert "being saved" in w.told[-1]
    silent(lambda: w.playctl.queue_sound(S))
    silent(lambda: w.playctl.preview_pad(S))
    assert silent(lambda: w.playctl.preview(S)) == "missing"
    host = BoardHost(w)
    silent(lambda: host.play(S, loop=True, tag="t"))
    silent(lambda: host.play(S, tag="hear:t"))
    w.playctl._queue = [S, "s1"]
    silent(w.playctl._next_in_queue)
    assert "s1" in e.playing()   # (the queue goes past it)
    for _i in range(20):
        assert w.playctl.play_random("") != S
    status, body = silent(lambda: remotedispatch.dispatch(w, "play", {"id": S}))
    assert status == 409 and "being saved" in body["error"]
    assert w.editctl.edit(S) is None and "being saved" in w.told[-1]
    w._rebuild_pads()
    assert w.pads[S].saving
    w.go.set()

    def saved():
        for out in ("main", "mon"):   # (no device asks for audio here: what stopped goes)
            block(e, out)
        return w.meta(S).fx == {} and w.pads[S].state == "ready"
    assert process_events(qapp, saved, 20)
    assert _open(w)


def test_it_comes_off_when_the_mp3_cant_be_written(over, qapp, monkeypatch, caplog):
    def full(src, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(files, "save_edit_mp3", full)
    d = over.editctl.edit(S, "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    assert process_events(qapp, lambda: over.told and not over.lockctl.locked(S)
                          and over.pads[S].state == "ready", 10)
    assert "couldn't write the edited copy of s0" in caplog.text
    assert over.meta(S).fx and _open(over)


def test_it_comes_off_when_the_bin_says_no(over, qapp, monkeypatch, caplog):
    monkeypatch.setattr(files, "_gone", lambda p: False)
    _save(over, qapp)
    over.go.set()
    assert process_events(qapp, lambda: not over.lockctl.locked(S)
                          and over.pads[S].state == "ready", 10)
    assert "Recycle Bin" in over.told[-1] and "couldn't save over s0" in caplog.text
    assert over.meta(S).fx and _no_leftovers(over) and _open(over)


def test_it_comes_off_when_the_sound_is_removed(over, qapp):
    _save(over, qapp)
    m = over.meta(S)
    over.rmctl.remove_sound(S)
    over.go.set()
    assert process_events(qapp, lambda: not over.lockctl.locked(S), 10)
    assert not list(Path(m.file).parent.glob(f"*{files.EDIT_TMP}*"))


def _library(w, tmp_path, monkeypatch):
    """One long-enough WAV of the library's own, and the moves and Shrink ready."""
    src = Path(w.meta(S).file)
    m, data = library.import_file(str(src), "#1", name="Boom", folder="YouTube")
    w.soundctl.add_to_board(m)
    w.audio[m.id] = data
    w.pads[m.id].state = "ready"
    return m


@pytest.mark.parametrize("ends", ["done", "fails", "cancelled"])
def test_shrink_locks_the_sound_it_works_on(window, qapp, tmp_path, monkeypatch,  # noqa: F811
                                            ends):
    m = _library(window, tmp_path, monkeypatch)
    inside, go = threading.Event(), threading.Event()

    def one(self, c, step):
        inside.set()
        assert go.wait(20)
        if ends == "fails":
            raise OSError("no")
        if ends == "cancelled":
            raise shrink.Cancelled
    monkeypatch.setattr(shrink.Shrinker, "_one", one)
    cand = shrink.Candidate(Path(m.file), [m.id], 10, 1.0, 5)
    run, ended = ShrinkRun(window, cands=[cand], parent=window), []
    run.done.connect(ended.append)
    window.playctl.play(m.id)
    run.start()
    assert process_events(qapp, inside.is_set, 10)
    assert window.lockctl.locked(m.id) and m.id not in window.engine.playing()
    assert not window.lockctl.locked(S)
    go.set()
    assert process_events(qapp, lambda: bool(ended), 10)
    assert not window.lockctl.locked(m.id) and not window.pads[m.id].saving
    # one whose file is being changed already is left alone
    window.lockctl.lock([m.id])
    inside.clear()
    again = ShrinkRun(window, cands=[cand], parent=window)
    again.done.connect(ended.append)
    again.start()
    assert process_events(qapp, lambda: len(ended) == 2, 10)
    assert ended[1].failed and not inside.is_set() and window.lockctl.locked(m.id)
    window.lockctl.unlock([m.id])


def test_a_move_locks_the_sound_and_waits_for_one_being_saved(window, qapp,  # noqa: F811
                                                              tmp_path, monkeypatch):
    m = _library(window, tmp_path, monkeypatch)
    old = Path(m.file)
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    real, seen = movejobs._move_file, []

    def move(a, b):
        seen.append(window.lockctl.locked(m.id))
        real(a, b)
    monkeypatch.setattr(movejobs, "_move_file", move)
    window.lockctl.lock([m.id])   # (its edit is being saved)
    job = window.movectl.to_sort()
    assert [i.old for i in job.items] == [str(old)]
    window.movectl.mover.add(job)
    process_events(qapp, lambda: False, 0.5)
    assert old.exists() and not seen
    window.lockctl.unlock([m.id])
    assert process_events(qapp, lambda: job.state == movejobs.DONE
                          and not window.lockctl.locked(m.id), 10)
    assert seen and all(seen) and m.file == str(library.SOUNDS_DIR / "Boom.wav")
    assert not old.exists() and Path(m.file).exists()
