"""A sound's own file goes to the Recycle Bin or stays: where Windows would delete it for
good (no bin on its drive, the bin off or too small), it's left alone."""
import contextlib
import ctypes
import sys
from ctypes import c_long, c_ulong, c_void_p

import pytest

from soundboard.sounds.soundfiles import files
from soundboard.win import recyclebin

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' Recycle Bin")


@pytest.mark.parametrize("flags, answer", [
    (recyclebin._TSF_DELETE_RECYCLE_IF_POSSIBLE | 0x2, 0),   # it would go to the bin: go on
    (0x2, recyclebin._E_ABORT)])                             # deleted for good: stop
def test_windows_is_stopped_before_it_deletes_for_good(flags, answer):
    sink, alive, refused = recyclebin._sink()
    vtable = ctypes.cast(ctypes.cast(sink, ctypes.POINTER(c_void_p))[0],
                         ctypes.POINTER(c_void_p))
    pre_delete = ctypes.WINFUNCTYPE(c_long, c_void_p, c_ulong, c_void_p)(
        vtable[3 + recyclebin._PRE_DELETE])
    assert pre_delete(ctypes.addressof(sink), flags, None) == answer
    assert refused == ([flags] if answer else [])
    assert len(alive[0]) == 19   # IUnknown's 3 + IFileOperationProgressSink's 16


def test_bigger_than_the_whole_bin_is_left_alone(tmp_path, monkeypatch):
    import winreg
    old = tmp_path / "Song.wav"
    old.write_bytes(b"x" * ((1 << 20) + 1))
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: (1, winreg.REG_DWORD))
    monkeypatch.setattr(winreg, "OpenKey", lambda *a: contextlib.nullcontext())
    assert not recyclebin.to_bin(old) and old.exists()


def test_a_file_open_for_a_moment_is_still_saved_over(tmp_path, monkeypatch):
    """Undo loads the sound again while its file is being replaced: the bin said no once,
    and the save was given up."""
    old, new = tmp_path / "Song.wav", tmp_path / "Song.saving-1234.mp3"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    asked = []

    def to_bin(p):
        asked.append(p)
        if len(asked) < 3:
            return False
        p.unlink()
        return True
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", True)
    monkeypatch.setattr(recyclebin, "to_bin", to_bin)
    assert files.put_over(old, new) == tmp_path / "Song.mp3"
    assert (tmp_path / "Song.mp3").read_bytes() == b"new" and not old.exists()


def test_saving_over_keeps_both_files_when_there_is_no_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", True)
    monkeypatch.setattr(files, "BIN_AGAIN_S", (0.0,))
    monkeypatch.setattr(recyclebin, "to_bin", lambda p: False)
    old, new = tmp_path / "Song.wav", tmp_path / "Song.saving-1234.mp3"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    with pytest.raises(OSError, match="Recycle Bin"):
        files.put_over(old, new)
    assert old.read_bytes() == b"old" and new.exists() and not (tmp_path / "Song.mp3").exists()
