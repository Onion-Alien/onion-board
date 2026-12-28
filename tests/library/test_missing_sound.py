"""A sound whose file was moved, deleted or can't be read says so in plain words, not
ffmpeg's, and plays once the file is back."""
import logging

import numpy as np
import pytest
import soundfile as sf
from conftest import process_events

from soundboard.features.sounds.imports import importreport
from soundboard.sounds import library
from soundboard.sounds.decode import decoding
from soundboard.sounds.library import SoundMeta
from test_mainwindow import window  # noqa: F401 - the real window, offscreen


def test_a_missing_sound_file_says_its_gone_and_where_it_was(qapp, window, tmp_path):  # noqa: F811
    gone = str(tmp_path / "moved away.wav")
    window.cfg.sounds.append(SoundMeta(id="gone", name="Gone", file=gone))
    window._rebuild_pads()
    window.soundctl._load_all()
    window.soundctl._load_thread.join(15)
    pad = window.pads["gone"]
    assert process_events(qapp, lambda: pad.state == "error")
    said = []
    window.toast = lambda text, *a, **k: said.append(text)
    window.playctl.play("gone")   # (tried again first: it may be back)
    assert process_events(qapp, lambda: bool(said))
    assert f"its file is gone (it was at {gone})" in said[0]
    assert "ffmpeg" not in said[0].lower() and "Error opening" not in said[0]


def test_reading_a_missing_file_never_asks_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "_ffmpeg_source", lambda *a: (_ for _ in ()).throw(
        AssertionError("asked ffmpeg")))
    try:
        library.decode(str(tmp_path / "nope.mp3"))
    except RuntimeError as e:
        assert str(e) == f"its file is gone (it was at {tmp_path / 'nope.mp3'})"
    else:
        raise AssertionError("decoded a file that isn't there")


def _failed(qapp, window, file, **meta) -> list[str]:  # noqa: F811
    """A board with one sound that didn't load; what's said from now on."""
    window.cfg.sounds.append(SoundMeta(id="gone", name="Gone", file=str(file), **meta))
    window._rebuild_pads()
    window.soundctl._load_all()
    window.soundctl._load_thread.join(15)
    said: list[str] = []
    window.toast = lambda text, *a, **k: said.append(text)
    return said


def _wav(path):
    sf.write(path, np.full((4800, 2), 0.1), 48000)
    return path


def test_a_press_tries_it_again_once_its_file_is_back(qapp, window, tmp_path, monkeypatch):  # noqa: F811
    """A drive plugged in after the start: its pads stayed "can't load" until a restart."""
    said = _failed(qapp, window, tmp_path / "s.wav")
    pad = window.pads["gone"]
    assert process_events(qapp, lambda: pad.state == "error")
    played = []
    monkeypatch.setattr(window.engine, "play", lambda sid, *a, **k: played.append(sid))
    _wav(tmp_path / "s.wav")
    window.playctl.play("gone")
    assert process_events(qapp, lambda: played == ["gone"])
    assert pad.state == "ready" and not any("Can't play" in s for s in said)


def test_a_long_sound_asleep_says_why_its_press_did_nothing(qapp, window, tmp_path):  # noqa: F811
    """It only looked ready: nobody had tried its file, and the press was silent."""
    said = _failed(qapp, window, tmp_path / "long.m4a", duration=90.0)
    assert process_events(qapp, lambda: "gone" in window.cachectl.sleeping)
    window.playctl.play("gone")
    window.playctl._drop_wanted("gone")   # a held key let go
    assert process_events(qapp, lambda: any("its file is gone" in s for s in said))


def test_a_preview_of_a_broken_pad_says_why(qapp, window, tmp_path):  # noqa: F811
    said = _failed(qapp, window, tmp_path / "s.wav")
    assert process_events(qapp, lambda: window.pads["gone"].state == "error")
    window.playctl.preview_pad("gone")
    assert process_events(qapp, lambda: any("its file is gone" in s for s in said))


@pytest.mark.parametrize("code, why, words", [
    (32, "locked", "Another program is using that file. Close it and try again"),
    (5, "no-access", "Windows denied access"), (362, "cloud", "only in the cloud")])
def test_a_file_windows_wont_open_says_so_not_get_ffmpeg(qapp, window, tmp_path, monkeypatch,  # noqa: F811
                                                         caplog, code, why, words):
    """The decoders only see that they can't read it: it said to get FFmpeg, or showed
    ffmpeg's own error with the path in it."""
    monkeypatch.setattr(library, "_ffmpeg", lambda: None)
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: None)
    f = tmp_path / "s.wav"
    f.write_bytes(b"\0\1junk")

    def refused(p):
        e = PermissionError(13, "no") if code != 362 else OSError(22, "no")
        e.winerror = code
        raise e
    from soundboard.win import winpath
    monkeypatch.setattr(winpath, "check_readable", refused)
    with caplog.at_level(logging.WARNING):
        said = _failed(qapp, window, f)
        assert process_events(qapp, lambda: window.pads["gone"].state == "error")
    (rec,) = [r for r in caplog.records if r.getMessage().startswith("can't load")]
    assert (rec.why, rec.kind) == (why, "wav")
    window.playctl.play("gone")
    assert process_events(qapp, lambda: bool(said))
    assert words in said[0] and "FFmpeg" not in said[0] and ".." not in said[0]


def test_a_drive_that_isnt_there_is_said_and_counted(monkeypatch):
    there = set()
    with monkeypatch.context() as mp:
        mp.setattr(decoding.os.path, "splitdrive", lambda p: (p[:2], p[2:]))
        mp.setattr(decoding.os.path, "exists", lambda p: p[:2] in there)
        off = decoding.Gone("Q:/music/a.wav")
        there.add("Q:")
        on = decoding.Gone("Q:/music/a.wav")
    assert "drive" in str(off) and importreport.why_word("a.wav", off) == "no-drive"
    assert "gone" in str(on) and importreport.why_word("a.wav", on) == "gone"


def test_every_word_for_a_sound_that_didnt_load_is_one_the_count_may_send(tmp_path):
    from soundboard.core.reports import usagelog
    f = _wav(tmp_path / "a.wav")
    for e in (decoding.Gone(str(tmp_path / "x.wav")), PermissionError(13, "no"),
              decoding.NeedsFFmpeg("x"), MemoryError(), ValueError("x")):
        got = importreport.words(str(f), e)
        assert got["why"] in usagelog.EXTRA["why"] and got["kind"] == "wav"
