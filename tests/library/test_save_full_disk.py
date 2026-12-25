"""Saving the settings when the disk is full, or the folder refuses new files: the old
config.json and its backups stay whole, our own files make room, and nobody loses changes
without being told."""
import errno
import json
import os
import shutil
import time
from pathlib import Path

import pytest
from PySide6.QtGui import QCloseEvent

from soundboard.sounds import library, saving
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.window import windowoptions
from test_mainwindow import window  # noqa: F401 - the fixture

LAZY_TABS = True


class Disk:
    """A disk with `room` bytes left in the app's folder: a write that goes past it fails
    as Windows' does (errno 28, measured on a real full disk)."""

    def __init__(self, folder: Path, monkeypatch):
        self.folder, self.size = folder, None
        real_sync, real_copy = os.fsync, shutil.copy2

        def fsync(fd):
            self.check()
            return real_sync(fd)

        def copy2(src, dst, **kw):
            real_copy(src, dst, **kw)
            try:
                self.check()
            except OSError:
                os.unlink(dst)   # (Windows' copy takes its half away again)
                raise
            return dst
        monkeypatch.setattr(os, "fsync", fsync)
        monkeypatch.setattr(shutil, "copy2", copy2)

    def used(self):
        return sum(p.stat().st_size for p in self.folder.rglob("*") if p.is_file())

    def leave(self, room):
        self.size = self.used() + room

    def check(self):
        if self.size is not None and self.used() > self.size:
            raise OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def disk(app_dir, monkeypatch):
    monkeypatch.setattr(saving, "_rotated", {})
    monkeypatch.setattr(saving, "_written_seq", saving._written_seq)   # (_save's own numbers)
    monkeypatch.setattr(saving, "last_error", None)
    return Disk(app_dir, monkeypatch)


def _save(tag: str, size: int = 40_000, sounds=()) -> bool:
    saving._rotated.clear()   # an hour later: this save rotates the backups
    with saving._write_lock:
        seq = saving._written_seq + 1
    return saving._write((seq, {"tag": tag, "sounds": ["x" * size, *sounds]}, "{}"))


def _tags(folder) -> dict:
    return {p.name.removeprefix("config.json"): json.loads(p.read_text(encoding="utf-8"))["tag"]
            for p in sorted(folder.glob("config.json*"))}


def test_no_room_for_a_new_backup_keeps_the_old_ones(app_dir, disk):
    for i, size in enumerate((100, 100, 100, 40_000)):   # a library that grew
        assert _save(f"old{i}", size)
    disk.leave(50_000)   # room for config.json, not for a copy of it as well
    for i in range(4):
        assert _save(f"new{i}")
    assert _tags(app_dir) == {"": "new3", ".1": "old2", ".2": "old1", ".3": "old0"}


def test_a_full_disk_takes_our_unpacked_audio_first(app_dir, disk):
    assert _save("a") and _save("b") and _save("c")
    library.CACHE_DIR.mkdir()
    # the oldest one's own file is on a drive that's away: this is all there is of it
    library.SOUNDS_DIR.mkdir()
    (library.SOUNDS_DIR / "old.mp3").write_bytes(b"x")
    sounds = [{"id": "lone", "file": str(app_dir / "away" / "lone.mp3")},
              {"id": "old", "file": "old.mp3"}]
    for i, name in enumerate(("lone", "old", "mid", "new")):
        f = library.CACHE_DIR / f"{name}.npy"
        f.write_bytes(bytes(150_000))
        os.utime(f, (i + 1, i + 1))
    disk.leave(0)
    assert _save("d", sounds=sounds)
    assert sorted(p.stem for p in library.CACHE_DIR.iterdir()) == ["lone", "mid", "new"]
    assert _tags(app_dir)[""] == "d" and _tags(app_dir)[".1"] == "c"
    assert saving.last_error is None


def test_with_nothing_else_the_oldest_backup_makes_room(app_dir, disk):
    for i in range(4):
        assert _save(f"s{i}")
    disk.leave(0)
    assert _save("newest")
    tags = _tags(app_dir)
    assert tags[""] == "newest" and tags[".1"] == "s2" and ".3" not in tags


def test_a_disk_that_stays_full_leaves_everything_whole(app_dir, disk):
    assert _save("a") and _save("b")
    disk.leave(-10 ** 9)   # another program takes whatever is freed
    assert not _save("c")
    assert _tags(app_dir) == {"": "b", ".1": "a"} and not list(app_dir.glob("*.tmp"))
    assert saving.disk_full(saving.last_error)


def test_another_error_deletes_nothing(app_dir, disk, monkeypatch):
    assert all(_save(f"s{i}") for i in range(4))

    def gone(*_a):
        raise OSError(errno.EINVAL, "Invalid argument")
    monkeypatch.setattr(os, "fsync", gone)
    before = _tags(app_dir)
    assert not _save("x") and _tags(app_dir) == before


@pytest.mark.parametrize("wait_s", [0.0, 0.2])
def test_a_folder_that_refuses_new_files_fails_instead_of_trying_for_ever(app_dir, monkeypatch,
                                                                          wait_s):
    """tempfile takes "access denied" on Windows for a name that's taken: 2 billion tries,
    so the save (and quitting, which waits for it) never ended."""
    tries, real = [], os.open

    def refuse(path, flags, *a, **kw):
        if flags & os.O_CREAT and Path(path).parent == app_dir:
            tries.append(path)
            if len(tries) > 2000:
                pytest.fail("still trying")
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real(path, flags, *a, **kw)
    monkeypatch.setattr(os, "open", refuse)
    with pytest.raises(PermissionError):
        saving._durable_tmp(library.CONFIG_PATH, "{}", wait_s)
    assert len(tries) < 50


def test_python_s_own_temp_files_give_up_too(app_dir):
    import tempfile

    from soundboard.core.startup import bootmark
    assert bootmark.tempfile is tempfile and tempfile.TMP_MAX <= 1000


# ------------------------------------------------------------------ what the user hears

@pytest.fixture
def full(window, monkeypatch):  # noqa: F811
    """Every save finds the disk full while full[0]."""
    held, real = [True], saving._durable_tmp

    def durable_tmp(path, *a):
        if held[0] and path == library.CONFIG_PATH:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *a)
    monkeypatch.setattr(saving, "_durable_tmp", durable_tmp)
    window._save_again.setInterval(10 ** 7)
    window.told = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: window.told.append(text))
    return held


def _fail(w, qapp):
    n = w._save_fails
    w.cfg.sound_vol = 0.1 + n / 100
    w._save_now()
    end = time.monotonic() + 10
    while w._save_fails == n:
        assert time.monotonic() < end
        qapp.processEvents()
        time.sleep(0.005)


def test_it_says_the_disk_is_full_once_the_window_is_seen(window, qapp, full):  # noqa: F811
    window.hide()   # in the tray: nobody would see it
    for _i in range(windowoptions.SAVE_TRIES + 1):
        _fail(window, qapp)
    assert not window.told
    window.show()
    _fail(window, qapp)
    _fail(window, qapp)
    [text] = window.told
    assert "Couldn't save your settings" in text and "The disk is full." in text


def _quit(w, monkeypatch, answer):
    asked = []
    monkeypatch.setattr(modalframe, "confirm",
                        lambda _p, title, text, *a, **k: asked.append(text) or answer)
    monkeypatch.setattr(w, "shutdown", lambda: None)
    w._quitting = True
    ev = QCloseEvent()
    w.closeEvent(ev)
    return ev.isAccepted(), asked


def test_quitting_with_unsaved_changes_asks(window, qapp, full, monkeypatch):  # noqa: F811
    _fail(window, qapp)
    closed, asked = _quit(window, monkeypatch, False)
    assert not closed and len(asked) == 1 and "The disk is full." in asked[0]
    assert not window._quitting and window._save_again.isActive()   # still trying
    assert _quit(window, monkeypatch, True)[0]
    full[0] = False   # there's room again: saved, no question
    assert _quit(window, monkeypatch, False) == (True, [])
    on_disk = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    assert on_disk["sound_vol"] == window.cfg.sound_vol


def test_no_question_when_windows_ends_the_session(window, qapp, full, monkeypatch):  # noqa: F811
    _fail(window, qapp)
    window._on_session_end()
    assert _quit(window, monkeypatch, False) == (True, [])


def test_a_normal_quit_asks_nothing(window, qapp, monkeypatch):  # noqa: F811
    window.cfg.sound_vol = 0.42
    window._save_now()
    assert _quit(window, monkeypatch, False) == (True, [])
