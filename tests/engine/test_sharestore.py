"""A long song's cut shares are saved next to its cache file and reused next start."""
import gc
import json
import os
import threading

import numpy as np
import pytest

from engine.mic import destination
from engine.playback import sharestore, soundcache
from engine.playback.engine import SR, Engine

PRESS_WAIT_S = soundcache.SHARES_WAIT_S   # the app's own


@pytest.fixture(autouse=True)
def _the_answer_is_waited_for(monkeypatch):
    """A press gives the worker 0.2 s, then plays without the shares: on a busy PC these
    tests got {} now and then. They ask what the answer is, not how soon it's in."""
    monkeypatch.setattr(soundcache, "SHARES_WAIT_S", 60.0)


def _mapped(path, seconds=3.0, amp=0.3):
    t = np.arange(int(seconds * SR)) / SR
    x = (amp * 32767 * np.sin(2 * np.pi * 50 * t)).astype(np.int16)
    np.save(path, np.stack([x, x], 1))
    return np.asarray(np.load(path, mmap_mode="r"))


def _counting(monkeypatch):
    calls = []
    real = destination.cut_shares
    monkeypatch.setattr(destination, "cut_shares",
                        lambda d, r, *a, **k: calls.append(1) or real(d, r, *a, **k))
    return calls


def _fresh_start():
    sharestore.save()
    sharestore._dirs.clear()   # what a new app run sees: only the file


def test_saved_shares_are_reused_next_start(tmp_path, monkeypatch):
    calls = _counting(monkeypatch)
    song = _mapped(tmp_path / "s.npy")
    first = Engine().cut_shares("s", song)
    assert calls == [1] and first
    _fresh_start()
    assert json.loads((tmp_path / sharestore.NAME).read_text())["files"]["s.npy"]
    again = Engine().cut_shares("s", np.asarray(np.load(tmp_path / "s.npy", mmap_mode="r")))
    assert calls == [1]                     # read back, not worked out
    assert again == first


def test_a_changed_file_is_worked_out_again(tmp_path, monkeypatch):
    calls = _counting(monkeypatch)
    e = Engine()
    e.cut_shares("s", _mapped(tmp_path / "s.npy"))
    _fresh_start()
    gc.collect()                            # unmapped: Windows can replace it now
    song = _mapped(tmp_path / "s.npy", seconds=4.0, amp=0.1)   # an effects re-bake
    Engine().cut_shares("s", song)
    assert len(calls) == 2


def test_sounds_in_ram_are_not_saved(tmp_path, monkeypatch):
    calls = _counting(monkeypatch)
    Engine().cut_shares("c", np.full((SR, 2), 100, np.int16))
    _fresh_start()
    assert calls == [1] and not (tmp_path / sharestore.NAME).exists()


def test_a_broken_or_old_file_is_ignored(tmp_path, monkeypatch):
    calls = _counting(monkeypatch)
    song = _mapped(tmp_path / "s.npy")
    st = os.stat(tmp_path / "s.npy")
    (tmp_path / sharestore.NAME).write_text(json.dumps({
        "version": 0, "cuts": list(destination.LOWCUTS),
        "files": {"s.npy": [st.st_size, st.st_mtime_ns, SR, {"60": 9.0}]}}))
    sharestore._dirs.clear()
    assert Engine().cut_shares("s", song).get(60) != 9.0 and calls == [1]
    (tmp_path / sharestore.NAME).write_text("{not json")
    sharestore._dirs.clear()
    Engine().cut_shares("s2", song)
    assert len(calls) == 2


def test_files_that_are_gone_are_left_out(tmp_path):
    a = _mapped(tmp_path / "a.npy")
    Engine().cut_shares("a", a)
    (table,) = [t for t in sharestore._dirs.values() if "a.npy" in t]
    table["gone.npy"] = [1, 2, SR, {}]
    _fresh_start()
    files = json.loads((tmp_path / sharestore.NAME).read_text())["files"]
    assert set(files) == {"a.npy"}


def test_songs_mapped_by_load_are_saved_and_reused(tmp_path, monkeypatch):
    """What a real start loads: mapped.load(), which on Windows maps through its own
    _View rather than np.memmap. Its shares must be found next start too."""
    from engine.playback import mapped
    calls = _counting(monkeypatch)
    _mapped(tmp_path / "s.npy", seconds=mapped.MAP_MIN_BYTES / mapped.FRAME_BYTES / SR + 2)
    song = mapped.load(tmp_path / "s.npy")
    assert mapped.is_mapped(song)
    first = Engine().cut_shares("s", song)
    _fresh_start()
    assert json.loads((tmp_path / sharestore.NAME).read_text())["files"]["s.npy"]
    again = Engine().cut_shares("s", mapped.load(tmp_path / "s.npy"))
    assert calls == [1] and again == first   # read back, not worked out


def test_a_press_never_reads_a_song_on_disk_on_its_own_thread(tmp_path, monkeypatch):
    """Working out a mapped song's shares reads it from disk: on the pressing thread
    (the window's) a disk waking up froze it for 10-30 s. A worker reads it; the press
    waits a moment for the answer, and plays without the make-up if it isn't in yet."""
    real, me = destination.cut_shares, threading.current_thread()
    readers, disk = [], threading.Event()
    disk.set()

    def reading(d, r, *a, **k):
        readers.append(threading.current_thread())
        if readers[-1] is not me:   # (the press itself would wait here for good)
            disk.wait(60)
        return real(d, r, *a, **k)
    monkeypatch.setattr(destination, "cut_shares", reading)
    assert Engine().cut_shares("s", _mapped(tmp_path / "s.npy"))
    assert readers and me not in readers
    # a disk that doesn't answer until the press is over: the press goes on without them.
    # No clock: a press that waited for the disk would come back with the shares
    monkeypatch.setattr(soundcache, "SHARES_WAIT_S", PRESS_WAIT_S)
    e, song = Engine(), _mapped(tmp_path / "s2.npy")
    disk.clear()
    try:
        assert e.cut_shares("s2", song) == {} and me not in readers
        read = e._share_jobs["s2"]   # still being read
    finally:
        disk.set()   # (the worker is every engine's: held, the next test would wait on it)
    assert read.wait(60) and e.cut_shares("s2", song)   # in for the next press
    assert len(readers) == 2 and me not in readers


def test_a_save_writes_only_what_changed(tmp_path):
    """Every folder ever used was written again each time: after hundreds of tests, each in
    a folder of its own, one save took seconds and the next began beside it."""
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        Engine().cut_shares("s", _mapped(tmp_path / name / "s.npy"))
    sharestore.save()
    (tmp_path / "one" / sharestore.NAME).unlink()
    Engine().cut_shares("t", _mapped(tmp_path / "two" / "t.npy"))
    sharestore.save()
    assert not (tmp_path / "one" / sharestore.NAME).exists()
    files = json.loads((tmp_path / "two" / sharestore.NAME).read_text())["files"]
    assert set(files) == {"s.npy", "t.npy"}


def test_a_save_on_a_slow_disk_never_undoes_the_next_one(tmp_path, monkeypatch):
    """The first one's older table was written last."""
    from soundboard.sounds import library
    real, slow, going = library.atomic_write_text, threading.Event(), threading.Event()

    def write(path, text):
        if not going.is_set():
            going.set()
            slow.wait(10)
        real(path, text)
    monkeypatch.setattr(library, "atomic_write_text", write)
    monkeypatch.setattr(sharestore, "SAVE_AFTER_S", 3600)   # only the saves below
    Engine().cut_shares("a", _mapped(tmp_path / "a.npy"))
    first = threading.Thread(target=sharestore.save)
    first.start()
    assert going.wait(10)
    Engine().cut_shares("b", _mapped(tmp_path / "b.npy"))
    second = threading.Thread(target=sharestore.save)
    second.start()
    second.join(0.5)
    slow.set()
    first.join(10)
    second.join(10)
    files = json.loads((tmp_path / sharestore.NAME).read_text())["files"]
    assert set(files) == {"a.npy", "b.npy"}


def test_a_save_that_failed_is_made_up_for(tmp_path, monkeypatch):
    from soundboard.sounds import library
    Engine().cut_shares("s", _mapped(tmp_path / "s.npy"))

    def full(path, text):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(library, "atomic_write_text", full)
        sharestore.save()
    sharestore.save()
    assert (tmp_path / sharestore.NAME).exists()
