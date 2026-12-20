"""Files and logs under load: the 8.3 home-folder lookup the log scrubber makes, trimming
silence a second at a time, retrying a file something holds for a moment, and moving a
file into the bin across drives without ever losing it."""
from __future__ import annotations

import errno
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest


def test_short_path_skips_unc_and_empty():
    from soundboard.core.diagnostics import applog

    assert applog._short_path(r"\\server\share\profile") == ""
    assert applog._short_path("") == ""


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 names are Windows'")
def test_short_path_asks_again_for_a_folder_that_wasnt_there(tmp_path, monkeypatch):
    from soundboard.core.diagnostics import applog

    monkeypatch.setattr(applog, "_short_paths", {})
    later = tmp_path / "a folder with a long name"
    assert applog._short_path(str(later)) == ""   # not there: no answer kept
    assert str(later) not in applog._short_paths
    later.mkdir()
    applog._short_path(str(later))
    assert str(later) in applog._short_paths   # there now: remembered


def _old_silence_bounds(data, threshold=0.002, pad_s=0.05):
    """silence_bounds before it went a second at a time (stereo only)."""
    from soundboard.sounds.decode.levels import SR
    loud = np.flatnonzero(np.max(np.abs(data), axis=1) > threshold)
    if not len(loud):
        return 0, 0
    pad = int(pad_s * SR)
    return max(int(loud[0]) - pad, 0), min(int(loud[-1]) + pad, len(data))


def test_silence_bounds_matches_the_whole_array_version():
    from soundboard.sounds.decode import levels

    sr, rng = levels.SR, np.random.default_rng(7)
    cases = [np.zeros((0, 2), np.float32), np.zeros((sr * 2, 2), np.float32),
             np.zeros((5, 2), np.float32)]
    for length in (1, 7, sr - 1, sr, sr + 1, 3 * sr, 3 * sr + 123):
        for _ in range(6):
            buf = np.zeros((length, 2), np.float32)
            for _ in range(rng.integers(0, 4)):   # a few loud bursts, some none
                a = int(rng.integers(0, length))
                b = min(length, a + int(rng.integers(1, sr // 2)))
                buf[a:b, int(rng.integers(0, 2))] = rng.choice([0.5, -0.5, 0.0025, -0.0025])
            cases.append(buf)
    edge = np.zeros((3 * sr + 10, 2), np.float32)
    edge[sr - 1, 0] = edge[sr, 1] = -0.5   # either side of a chunk edge
    edge[-1, 0] = 0.5   # the last frame, in a short last chunk
    at = np.zeros((2 * sr, 2), np.float32)
    at[sr, 0] = 0.002   # exactly at the threshold: not loud
    cases += [edge, at]
    for buf in cases:
        assert levels.silence_bounds(buf) == _old_silence_bounds(buf), buf.shape
        assert levels.silence_bounds(buf, 0.3, 0.0) == _old_silence_bounds(buf, 0.3, 0.0)


def test_silence_bounds_takes_mono_too():
    from soundboard.sounds.decode import levels

    mono = np.zeros(levels.SR * 2, np.float32)
    mono[levels.SR + 5] = 0.5
    assert levels.silence_bounds(mono, pad_s=0.0) == (levels.SR + 5, levels.SR + 5)


def test_retry_locked_waits_out_a_short_lock_but_not_other_errors(monkeypatch):
    from soundboard.sounds import saving

    monkeypatch.setattr(saving.time, "sleep", lambda s: None)
    tries = []

    def locked_twice():
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "in use")
        return "done"

    assert saving.retry_locked(locked_twice, 0.5) == "done" and len(tries) == 3
    with pytest.raises(PermissionError):
        saving.retry_locked(lambda: (_ for _ in ()).throw(PermissionError(13, "x")), 0.2)
    calls = []
    with pytest.raises(FileNotFoundError):
        saving.retry_locked(lambda: calls.append(1) or open(Path("nope") / "x"), 0.5)
    assert len(calls) == 1   # not a lock: no second try


def _cross_drive(monkeypatch):
    """Renames refused as they are from one drive to another."""
    def refuse(*args):
        raise OSError(errno.EXDEV, "not the same device")
    monkeypatch.setattr(Path, "replace", refuse)
    monkeypatch.setattr(shutil.os, "rename", refuse)   # shutil.move tries a rename first


def test_bin_move_across_drives_copies_then_removes(tmp_path, monkeypatch):
    from soundboard.core.userdata import trash

    src = tmp_path / "a.wav"
    src.write_bytes(b"audio")
    _cross_drive(monkeypatch)
    dest = trash._move(src, tmp_path / "bin")
    assert dest.read_bytes() == b"audio" and not src.exists()


@pytest.mark.parametrize("fails", ["copy", "remove"])
def test_bin_move_that_fails_keeps_the_original(tmp_path, monkeypatch, fails):
    from soundboard.core.userdata import trash

    src = tmp_path / "a.wav"
    src.write_bytes(b"audio")
    _cross_drive(monkeypatch)

    def move(a, b):   # shutil.move between drives: copy, then remove the original
        Path(b).write_bytes(b"au" if fails == "copy" else b"audio")
        raise OSError(errno.ENOSPC if fails == "copy" else errno.EACCES, "no")
    monkeypatch.setattr(trash.shutil, "move", move)
    with pytest.raises(OSError):
        trash._move(src, tmp_path / "bin")
    assert src.read_bytes() == b"audio"   # the user's file is untouched
    assert list((tmp_path / "bin").iterdir()) == []   # and no second copy in the bin
