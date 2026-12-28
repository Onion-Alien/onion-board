"""The board loads before the FFmpeg check has an answer. Pads that a dead FFmpeg (or none)
couldn't read load by themselves once a working one is known, and only those."""
import io
import subprocess

import numpy as np
import pytest
from conftest import process_events

from soundboard.online.tools import ffmpegget
from soundboard.sounds import library
from soundboard.sounds.decode import decoding
from soundboard.sounds.library import SoundMeta
from test_mainwindow import window  # noqa: F401 - the real window, offscreen

REAL_CHECK = ffmpegget.check
DEAD, GOOD = "C:/scoop/shims/ffmpeg.exe", "C:/ffmpeg/bin/ffmpeg.exe"
SHIM_SAYS = b"Shim: Could not create process"


class _Ran:
    """FFmpeg as started for one file: the dead one stops with exit code 1."""

    def __init__(self, args, stderr, works):
        self.args, self.returncode = args, 0 if works else 1
        self.stdout = io.BytesIO(np.full((4800, 2), 0.1, np.float32).tobytes() if works else b"")
        if not works:
            stderr.write(SHIM_SAYS)

    def poll(self):
        return self.returncode

    wait = poll


@pytest.fixture
def pc(monkeypatch):
    """The FFmpegs on this PC, in order; `works`: those that start; `ran`: each file read."""
    class PC:
        found, works, ran = [DEAD, GOOD], {GOOD}, []
    PC.ran = []

    def popen(args, **kw):
        PC.ran.append(args[0])
        return _Ran(args, kw["stderr"], args[0] in PC.works)
    monkeypatch.setattr(decoding, "_ffmpegs", lambda: iter(PC.found))
    monkeypatch.setattr(decoding, "_skipped", frozenset())
    monkeypatch.setattr(decoding.subprocess, "Popen", popen)
    monkeypatch.setattr(ffmpegget, "_run_version", lambda exe: subprocess.CompletedProcess(
        [exe], int(exe not in PC.works), b"ffmpeg version 9.1 x", SHIM_SAYS))
    monkeypatch.setattr(ffmpegget, "check", REAL_CHECK)
    return PC


def _start(qapp, w, tmp_path):
    """The board loads its M4A, as at a start: before FFmpeg was checked."""
    f = tmp_path / "s.m4a"
    f.write_bytes(b"\0\0\0\x18ftypM4A \0\1junk")
    w.cfg.sounds.append(SoundMeta(id="m4a", name="M4A", file=str(f)))
    w._rebuild_pads()
    w.soundctl._load_all()
    w.soundctl._load_thread.join(15)
    pad = w.pads["m4a"]
    assert process_events(qapp, lambda: pad.state != "loading")
    return pad


def test_a_dead_ffmpeg_first_doesnt_leave_its_pads_unloaded(qapp, window, tmp_path, pc):  # noqa: F811
    pad = _start(qapp, window, tmp_path)
    assert pad.state == "error" and pc.ran == [DEAD]
    window.check_ffmpeg()
    assert process_events(qapp, lambda: pad.state == "ready")
    assert pc.ran == [DEAD, GOOD] and "m4a" in window.audio and not pad.error


def test_with_only_a_dead_ffmpeg_the_pad_still_says_why(qapp, window, tmp_path, pc):  # noqa: F811
    pc.found = [DEAD]
    pad = _start(qapp, window, tmp_path)
    why = pad.error
    window.check_ffmpeg()
    assert process_events(qapp, lambda: window.ffmpeg is not None)
    assert window.ffmpeg.state == ffmpegget.BROKEN
    process_events(qapp, lambda: False, 0.3)
    assert pad.state == "error" and why and pad.error == why and pc.ran == [DEAD]


def test_a_file_the_working_ffmpeg_cant_read_isnt_read_again(qapp, window, tmp_path, pc):  # noqa: F811
    pc.found, pc.works = [GOOD], set()   # (it says no to this file)
    pad = _start(qapp, window, tmp_path)
    window.ffctl.on_answer(ffmpegget.Health(ffmpegget.OK, "9.1", GOOD), None)
    process_events(qapp, lambda: False, 0.3)
    assert pad.state == "error" and pc.ran == [GOOD]


@pytest.mark.parametrize("before", [[], [GOOD]])
def test_getting_or_repairing_ffmpeg_loads_the_pads(qapp, window, tmp_path, pc, before):  # noqa: F811
    pc.found, pc.works = before, set()
    pad = _start(qapp, window, tmp_path)
    assert pad.state == "error"
    pc.found, pc.works = [GOOD], {GOOD}
    window.ffctl.on_answer(ffmpegget.Health(ffmpegget.OK, "9.1", GOOD), "")
    assert process_events(qapp, lambda: pad.state == "ready")


def test_a_load_that_fails_just_after_the_check_is_read_again_once(qapp, window, tmp_path, pc):  # noqa: F811
    """A slow load was still with the dead one as the check found the other."""
    window.ffctl.health = ffmpegget.Health(ffmpegget.OK, "9.1", GOOD)
    pad = _start(qapp, window, tmp_path)   # (nothing is skipped: the dead one, both times)
    assert process_events(qapp, lambda: pc.ran == [DEAD, DEAD] and pad.state == "error")
    process_events(qapp, lambda: False, 0.3)
    assert pc.ran == [DEAD, DEAD]          # never round and round
    library.skip_ffmpeg([DEAD])
    window.ffctl.on_answer(window.ffmpeg, None)
    assert process_events(qapp, lambda: pad.state == "ready")
