"""A sound whose own file is being written, replaced or moved is locked: it plays from
nowhere and doesn't open in Edit sound until that's over, however it ended. And saving an
edit over a file another program has open waits for it, then says so."""
import ctypes
import logging
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from conftest import process_events
from enginemix import block
from test_mainwindow import window  # noqa: F401

from soundboard.control.api import remotedispatch
from soundboard.sounds.soundfiles import files
from soundboard.sounds import library
from soundboard.sounds.storage import movejobs, shrink
from soundboard.sounds.decode import stream
from soundboard.features.sounds.library.shrinkrun import ShrinkRun
from soundboard.features.triggers.triggershost import BoardHost
from soundboard.features.sounds.editor import editcontrol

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


@pytest.fixture
def slow_swap(over, monkeypatch):
    """Windows takes its time to replace the file (a virus scanner, a slow drive): the swap
    waits for `swap` (15 s at most, for a window that waits for it)."""
    real = files.put_over
    over.swapping, over.swap, over.swapped_on = threading.Event(), threading.Event(), []

    def slow(source, tmp):
        over.swapped_on.append(threading.current_thread())
        over.swapping.set()
        over.swap.wait(15)
        return real(source, tmp)
    monkeypatch.setattr(files, "put_over", slow)
    over.go.set()   # (the MP3 itself is written at once)
    yield over
    over.swap.set()


def test_the_window_works_while_the_file_is_replaced(slow_swap, qapp):
    """The old file went to the Recycle Bin and the new one took its name on the window's
    own thread: it froze for 42 s when Windows was slow to."""
    w = slow_swap
    _save(w, qapp)
    assert process_events(qapp, w.swapping.is_set, 10)
    assert threading.main_thread() not in w.swapped_on
    assert w.lockctl.locked(S) and w.pads[S].saving
    w.playctl.play("s1")   # another sound plays, this one says why it doesn't
    assert "s1" in w.engine.playing()
    w.playctl.play(S)
    assert "being saved" in w.told[-1] and S not in w.engine.playing()
    w.swap.set()
    assert process_events(qapp, lambda: not w.lockctl.locked(S)
                          and w.pads[S].state == "ready", 15)
    m = w.meta(S)
    assert m.fx == {} and m.file.endswith(".mp3") and Path(m.file).exists()
    assert _open(w) and _no_leftovers(w)


@pytest.mark.parametrize("undo", [True, False])
def test_a_sound_removed_while_its_file_is_replaced(slow_swap, qapp, undo):
    """Undo brings it back with the new file; not undone, the new file is what goes to
    Recently deleted."""
    from soundboard.core.userdata import trash
    w = slow_swap
    _save(w, qapp)
    assert process_events(qapp, w.swapping.is_set, 10)
    m = w.meta(S)
    folder = Path(m.file).parent
    w.rmctl.remove_sound(S)
    if undo:
        w.rmctl.undo_remove()
    else:
        w.rmctl._finish_removals()
    w.swap.set()
    assert process_events(qapp, lambda: not w.lockctl.locked(S), 15)
    if undo:
        assert process_events(qapp, lambda: w.pads[S].state == "ready", 15)
        m = w.meta(S)
        assert m.fx == {} and m.file.endswith(".mp3") and Path(m.file).exists()
        assert _open(w)
    else:
        w.rmctl._wait_bin()
        (item,) = trash.items(trash.SOUND)
        back = trash.meta_of(item)
        assert back is not None and back.fx == {} and back.file.endswith(".mp3")
    assert not list(folder.glob(f"*{files.EDIT_TMP}*"))


def test_closing_waits_for_the_file_being_replaced(slow_swap, qapp):
    """Closed halfway, the old file would be in the Recycle Bin, the new one nowhere, and
    the saved settings would name a file that's gone."""
    from soundboard.sounds.config import Config
    w = slow_swap
    _save(w, qapp)
    assert process_events(qapp, w.swapping.is_set, 10)
    threading.Timer(0.5, w.swap.set).start()
    w.shutdown()
    saved = next(m for m in Config.load().sounds if m.id == S)
    assert saved.fx == {} and saved.file.endswith(".mp3") and Path(saved.file).exists()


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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' file locks")
def test_what_still_has_the_old_audio_doesnt_stop_the_save(over, qapp, caplog):
    """The engine (or a preview) holding on to the old audio kept its cache file from being
    deleted: after 10 s the save gave up with "access denied". It goes at once now, and
    what holds the audio still has all of it."""
    caplog.set_level(logging.INFO)
    held = library.load_cached(S)
    assert held is not None
    before = held.copy()
    _save(over, qapp)
    over.go.set()
    assert process_events(qapp, lambda: not over.lockctl.locked(S)
                          and over.pads[S].state == "ready", 5)
    assert over.meta(S).fx == {} and over.meta(S).file.endswith(".mp3"), over.told
    assert "still open" not in caplog.text
    assert (held == before).all()
    assert len(over.audio[S]) < len(before)   # the pad has the trimmed one
    assert _open(over) and _no_leftovers(over)


def test_the_edit_being_saved_isnt_a_new_sound(over, qapp, tmp_path, monkeypatch):
    """Its MP3 sits beside the sound's file while it's written: in the sounds folder it
    was taken in as a sound of its own."""
    from soundboard.sounds import paths
    folder = Path(over.meta(S).file).parent
    monkeypatch.setattr(paths, "SOUNDS_DIR", folder)
    audio = over.audio[S]
    over.go.set()
    tmp = files.save_edit_mp3(Path(over.meta(S).file), audio)
    mine = folder / "Live.saving-the world.mp3"   # (a sound with such a name is a sound)
    mine.write_bytes(tmp.read_bytes())
    loose = files.loose_sounds(over.cfg)
    assert mine in loose and tmp not in loose


def test_edits_left_by_a_save_that_stopped_are_binned(tmp_path, monkeypatch):
    from soundboard.sounds import paths
    from soundboard.sounds.config import Config, SoundMeta
    monkeypatch.setattr(paths, "SOUNDS_DIR", tmp_path)
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    (tmp_path / "YouTube").mkdir()
    names = ["A.saving-1a2b.mp3", "YouTube/B.saving-00ff.mp3",   # left behind
             "C.saving-1a2c.mp3", "D.saving-1a2d.mp3", "E.saving-grace.mp3", "F.mp3"]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
        if not n.startswith("C"):   # (C is being written now)
            os.utime(tmp_path / n, (1, 1))
    cfg = Config(sounds=[SoundMeta(id="d", name="D", file=str(tmp_path / names[3]))])
    files.clear_edits(cfg)
    assert [(tmp_path / n).exists() for n in names] == [False, False, True, True, True, True]


@pytest.mark.parametrize("gain", [0.767, 1.0, 4.0])
def test_an_edit_saved_as_mp3_stays_under_full_scale(tmp_path, gain):
    """A boosted sound's peaks came out of the MP3 encoder over full scale: it crackled in
    anything that plays the file."""
    rng = np.random.default_rng(1)
    t = np.arange(library.SR * 3)
    k = t % (library.SR // 4)
    x = (rng.standard_normal(len(t)) * np.exp(-k / 900)
         + np.sin(k * 2 * np.pi * 60 / library.SR) * np.exp(-k / 4000))
    x = np.clip(x / np.abs(x).max() * gain, -1, 1).astype(np.float32)
    data = library.to_int16(np.stack([x, x], 1))
    y, _sr = sf.read(files.save_edit_mp3(tmp_path / "Drum.wav", data))
    assert 0.6 < np.abs(y).max() <= 1.0


def test_an_edit_saved_as_mp3_sounds_like_the_edit(tmp_path):
    """The encoder scrambled int16 stereo: every edit saved over a file was noise, louder
    than the sound."""
    t = np.arange(library.SR * 2) / library.SR
    x = np.stack([0.5 * np.sin(2 * np.pi * 440 * t), 0.3 * np.sin(2 * np.pi * 660 * t)], 1)
    tmp = files.save_edit_mp3(tmp_path / "Tone.wav", library.to_int16(x.astype(np.float32)))
    y, _sr = sf.read(tmp)
    assert abs(len(y) - len(x)) < 3000
    for c, hz in enumerate((440, 660)):   # the right tone in each ear, as loud, nothing else
        mid = y[20000:68000, c]   # (a second: 1 Hz a bin)
        power = np.abs(np.fft.rfft(mid * np.hanning(len(mid)))) ** 2
        assert power[hz - 3:hz + 4].sum() > 0.999 * power.sum()
        assert mid.std() == pytest.approx(x[:, c].std(), rel=0.03)
