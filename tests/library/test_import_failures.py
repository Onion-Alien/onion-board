"""Files that wouldn't import, or were turned down with the wrong reason, through the real
window's import (offscreen): each is brought in, or says plainly why not, and one bad file
never stops the rest."""
import os
import shutil
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from conftest import process_events
from test_soundpad import main_window  # noqa: F401

from engine.dsp import nativedsp
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage, usagelog
from soundboard.features.sounds.imports import importreport
from soundboard.online.tools import ffmpegget
from soundboard.sounds.boards import thumbs
from soundboard.sounds.decode import decoding, levels
from soundboard.sounds.library import SR
from soundboard.win import winpath

GARBAGE = b"\xff" * 5000
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own file errors")
ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs FFmpeg")


def _noise(path: Path, seed: int = 1, seconds: float = 0.2, loud: float = 0.05) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    x = np.random.default_rng(seed).normal(0, loud, (int(SR * seconds), 2)).astype(np.float32)
    sf.write(str(path), x, SR, **({"subtype": "FLOAT"} if path.suffix == ".wav" else {}))
    return path


@pytest.fixture
def damaged(monkeypatch):
    """FFmpeg is here and can't make anything of the file (CI has none)."""
    def cant(path, cause=None):
        raise decoding.DecodeError("It isn't a sound file that can be read, or it's damaged.",
                                   dl_why="unsupported")
    monkeypatch.setattr(decoding, "_ffmpeg_source", cant)


@pytest.fixture
def add(main_window, qapp, monkeypatch):  # noqa: F811
    """add(files): imports them, and gives (the sounds added, those skipped, the toasts)."""
    w = main_window
    toasts, answers = [], []
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: toasts.append(text))
    real = w.impctl.on_imported

    def answered(meta, data, err):
        answers.append((meta, err))
        real(meta, data, err)
    w.bridge.imported.disconnect()
    w.bridge.imported.connect(answered)

    def run(*files, wait=lambda: False):
        toasts.clear()
        answers.clear()
        w.impctl.import_files([str(f) for f in files])
        assert process_events(qapp, lambda: wait() or (answers and
                                                       not w.impctl._pending_imports), 20)
        return [m for m, _e in answers if m], [e for _m, e in answers if e], toasts
    run.window, run.answers, run.toasts = w, answers, toasts
    yield run
    w.bridge.imported.disconnect(answered)   # (else it keeps the window, and is kept by it)
    run.window = None
    answers.clear()


@windows
def test_a_file_another_program_holds_says_so_and_goes_in_once_its_free(add, tmp_path):
    import _winapi
    f = _noise(tmp_path / "in" / "held.mp3")
    held = _winapi.CreateFile(str(f), 0x80000000, 0, 0, 3, 0, 0)   # shared with nobody
    try:
        got, skipped, _t = add(f)
    finally:
        _winapi.CloseHandle(held)
    assert not got and skipped[0].group == "unreadable"
    assert skipped[0].reason == errors._winerr(32) and skipped[0].why == "locked"
    assert len(add(f)[0]) == 1


@windows
def test_a_cloud_file_that_cant_be_fetched_isnt_called_damaged(add, tmp_path, monkeypatch):
    """A OneDrive file that's only online, with OneDrive not running: Windows' error 362."""
    f = _noise(tmp_path / "in" / "online.mp3")

    def offline(path):
        raise OSError(22, "The cloud file provider is not running", str(path), 362)
    monkeypatch.setattr(winpath, "check_readable", offline)
    _got, skipped, _t = add(f)
    assert skipped[0].group == "unreadable" and skipped[0].why == "cloud"
    assert "OneDrive" in skipped[0].reason


def test_an_empty_file_says_its_empty(add, tmp_path):
    f = tmp_path / "zero.mp3"
    f.write_bytes(b"")
    _got, skipped, _t = add(f)
    assert skipped[0].reason == "That file is empty." and skipped[0].why == "empty"


def test_a_bad_files_copy_isnt_called_already_added(add, tmp_path, damaged):
    a, b = tmp_path / "bad.mp3", tmp_path / "bad copy.mp3"
    a.write_bytes(GARBAGE)
    b.write_bytes(GARBAGE)
    got, skipped, _t = add(a, b, _noise(tmp_path / "in" / "good.wav"))
    assert [s.group for s in skipped] == ["not_sound", "not_sound"]
    assert [m.name for m in got] == ["good"]   # and the good one after them is in


def test_a_cover_that_cant_be_kept_doesnt_lose_the_sound(add, tmp_path, monkeypatch):
    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(thumbs, "extract_art", full)
    got, skipped, _t = add(_noise(tmp_path / "in" / "song.wav"))
    assert [m.name for m in got] == ["song"] and not skipped


@pytest.mark.parametrize("seconds", (0.2, 20))   # whole in memory, and streamed
def test_loud_sounds_import_with_the_audio_maths_blocked(add, tmp_path, monkeypatch, seconds):
    """Windows' Smart App Control blocks obdsp.dll on some PCs: a sound over full scale or
    over 15 seconds "couldn't be added" there."""
    monkeypatch.setattr(nativedsp, "LIB", None)
    got, skipped, _t = add(_noise(tmp_path / "in" / "loud.wav", seconds=seconds, loud=0.3))
    assert not skipped and got[0].duration == pytest.approx(seconds, abs=0.01)
    peaks = np.abs(np.asarray(add.window.audio[got[0].id][:]).astype(np.int32))
    assert 8000 < peaks.max() <= 32767
    assert np.count_nonzero(peaks >= 32767) < 5   # turned down, not clipped


def test_the_quieter_stand_in_only_turns_down():
    x = np.array([[2.0, -2.0], [0.5, 0.0]], np.float32)
    y = levels.Quieter(2.0).process(x)
    assert np.abs(y).max() <= 1.0 and y[1, 0] == pytest.approx(0.25, abs=0.01)


def test_what_isnt_a_sound_never_asks_for_ffmpeg(add, tmp_path, monkeypatch):
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: None)
    page, songs, pic = tmp_path / "page.mp3", tmp_path / "songs.m3u", tmp_path / "pic.jpg"
    page.write_bytes(b"<!DOCTYPE html><html><body>Not found</body></html>")
    songs.write_text("#EXTM3U\nsong.mp3\n", encoding="utf-8")
    pic.write_bytes(b"\xff\xd8\xff\xe0" + bytes(100))
    _got, skipped, _t = add(page, songs, pic)
    assert len(skipped) == 3 and not any("FFmpeg" in s.reason for s in skipped)
    assert {s.why for s in skipped} == {"not-sound"}


@pytest.mark.parametrize("start, plain", (
    (b"not audio" * 50, True), (b"404: Not Found", True),
    (("Привет, это не звук. " * 60).encode(), True),
    (b"\xff\xfb\x90\x64" + bytes(60), False), (GARBAGE, False), (b"#!AMR\n\x3c\x91\x17", False),
    (b"\xff\xf1\x50\x80\x2e\x7f\xfc", False)))
def test_text_is_no_sound_whatever_its_called(tmp_path, start, plain):
    """"Not found" saved as song.mp3 said it needed FFmpeg, on a PC without it."""
    f = tmp_path / "song.mp3"
    f.write_bytes(start)
    assert decoding.not_a_sound(str(f)) is plain


@ffmpeg
def test_an_aac_file_named_mp3_comes_in_whole(add, tmp_path):
    """libsndfile took it for a broken MP3 and gave a tenth of a second of it."""
    import subprocess
    f = tmp_path / "voice.mp3"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                    "sine=duration=1", "-f", "adts", str(f)], check=True, timeout=30)
    got, _s, _t = add(f)
    assert got[0].duration == pytest.approx(1.0, abs=0.1)


@ffmpeg
@pytest.mark.parametrize("args", (("-ac", "2"), ("-ac", "1", "-ar", "22050")))
def test_aac_copied_into_a_wav_comes_in_whole(add, tmp_path, args):
    """`ffmpeg -i video.mp4 -c:a copy sound.wav`: 0.2 s of a second came in, or nothing."""
    import subprocess
    m4a, f = tmp_path / "in.m4a", tmp_path / "sound.wav"
    for cmd in (("-f", "lavfi", "-i", "anoisesrc=a=0.3:duration=3", *args, "-c:a", "aac", str(m4a)),
                ("-i", str(m4a), "-c:a", "copy", str(f))):
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", *cmd], check=True, timeout=30)
    got, skipped, _t = add(f)
    assert not skipped and got[0].duration == pytest.approx(3.0, abs=0.1)
    sound = np.asarray(add.window.audio[got[0].id][:]).astype(np.float32)
    assert all(np.abs(part).mean() > 100 for part in np.array_split(sound[4800:-9600], 20))


def _wav(tag: int, body: bytes) -> bytes:
    fmt = struct.pack("<HHIIHH", tag, 2, 44100, 16000, 768, 16)
    chunks = (b"fmt " + struct.pack("<I", 16) + fmt + b"LIST" + struct.pack("<I", 3) + b"abc\0"
              + b"data" + struct.pack("<I", len(body)) + body)
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


def test_only_loose_aac_in_a_wav_is_read_in_one_piece(tmp_path, monkeypatch):
    f = tmp_path / "a.wav"
    for data, size in ((_wav(0xFF, b"\x21\x10" * 50), 100), (_wav(1, b"\x21\x10" * 50), 0),
                       (_wav(0xFF, b"\xff\xf1\x50\x80" * 25), 0),   # each frame says its length
                       (_wav(0xFF, b"\x21\x10" * 50)[:30], 0), (b"RIFF", 0), (b"", 0)):
        f.write_bytes(data)
        assert decoding._loose_aac(str(f)) == size
    f.write_bytes(_wav(0xFF, b"\x21\x10" * 50))
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(decoding, "WHOLE", 80)   # more than FFmpeg takes at once: not half of it
    with pytest.raises(decoding.DecodeError) as e, decoding._ffmpeg_source(str(f)):
        pass
    assert e.value.dl_why == "unsupported"


@pytest.mark.parametrize("head, aac", (
    (b"\xff\xf1\x50\x80", True), (b"\xff\xf9\x50\x80", True),
    (b"\xff\xfb\x90\x64", False), (b"\xff\xf3\x40\xc4", False), (b"RIFF", False), (b"", False),
    (b"ID3\x04\0\0\0\0\0\x05" + b"x" * 5 + b"\xff\xf1", True),
    (b"ID3\x04\0\0\0\0\0\x05" + b"x" * 5 + b"\xff\xfb", False)))
def test_bare_aac_is_told_from_an_mp3(tmp_path, head, aac):
    f = tmp_path / "a.mp3"
    f.write_bytes(head)
    assert decoding._is_aac(str(f)) is aac


def test_files_that_needed_ffmpeg_go_in_once_its_here(add, tmp_path, monkeypatch, qapp):
    """The installer's "bring my sounds over" runs at the first start, while FFmpeg is
    still downloading: its M4A files failed and were never tried again."""
    w = add.window
    there = []
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: there[0] if there else None)
    w.ffctl.getting = True
    f = tmp_path / "talk.m4a"
    f.write_bytes(b"\0\0\0\x20ftypM4A " + os.urandom(3000))
    _got, skipped, _t = add(f)
    assert skipped[0].why == "no-ffmpeg" and "downloaded" in skipped[0].reason
    assert skipped[0].group == "unreadable"   # not "Not a sound we can play"

    def pieces(path, cause=None):
        import contextlib
        x = np.random.default_rng(5).normal(0, 0.05, (SR // 5, 2)).astype(np.float32)
        return contextlib.nullcontext((SR, iter([x])))
    monkeypatch.setattr(decoding, "_ffmpeg_source", pieces)
    there.append("ffmpeg.exe")
    add.answers.clear()
    w.ffctl.on_answer(ffmpegget.Health(ffmpegget.OK, "7.1", "ffmpeg.exe"), "")
    assert process_events(qapp, lambda: add.answers and not w.impctl._pending_imports, 20)
    assert [m.name for m, _e in add.answers if m] == ["talk"]
    add.answers.clear()
    w.ffctl.on_answer(ffmpegget.Health(ffmpegget.OK, "7.1", "ffmpeg.exe"), None)
    process_events(qapp, lambda: False, 0.3)
    assert not add.answers   # once only


def test_an_ffmpeg_that_wont_start_isnt_blamed_on_the_file(add, tmp_path, monkeypatch):
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: str(tmp_path / "gone" / "ffmpeg.exe"))
    f = tmp_path / "talk.m4a"
    f.write_bytes(b"\0\0\0\x20ftypM4A " + os.urandom(3000))
    _got, skipped, _t = add(f)
    assert "FFmpeg" in skipped[0].reason and "WinError" not in skipped[0].reason
    assert skipped[0].why == "ffmpeg-broken"


def test_a_folder_with_no_sounds_says_so(add, tmp_path):
    d = tmp_path / "pictures"
    d.mkdir()
    (d / "a.jpg").write_bytes(b"x")
    _g, _s, toasts = add(d, wait=lambda: bool(add.toasts))
    assert "pictures" in toasts[0] and "no sound files" in toasts[0]


@ffmpeg
def test_a_folders_less_usual_kinds_come_in(add, tmp_path):
    import subprocess
    d = tmp_path / "phone"
    d.mkdir()
    for i, (name, fmt) in enumerate((("ring.m4r", "mp4"), ("book.m4b", "mp4"),
                                     ("clip.avi", "avi"), ("note.oga", "ogg"))):
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                        f"sine=frequency={300 + i * 50}:duration=0.3", "-f", fmt,
                        str(d / name)], check=True, timeout=30)
    got, skipped, _t = add(d)
    assert sorted(m.name for m in got) == ["book", "clip", "note", "ring"] and not skipped


@windows
def test_a_dropped_shortcut_adds_what_it_points_at(add, tmp_path):
    from PySide6.QtCore import QFile
    f = _noise(tmp_path / "in" / "real.wav")
    lnk = tmp_path / "real - Shortcut.lnk"
    assert QFile.link(str(f), str(lnk))
    got, _s, _t = add(lnk)
    assert [m.name for m in got] == ["real"]


@windows
def test_a_path_past_260_letters_is_found_with_long_paths_off(monkeypatch):
    """Windows' own setting for them is off unless someone switched it on: the file "isn't
    there any more", though it is."""
    deep = "C:\\" + "\\".join("x" * 50 for _ in range(6)) + "\\a.mp3"
    real = os.stat

    def stat(p, *a, **k):
        s = os.fspath(p)
        if s == winpath.long(deep):
            return real(__file__)
        if s == deep:
            raise FileNotFoundError(2, "The system cannot find the path specified", s, 3)
        return real(p, *a, **k)
    monkeypatch.setattr(os, "stat", stat)
    assert str(winpath.usable(deep)) == winpath.long(deep)


# ------------------------------------------------- what the anonymous count is told

def test_a_failed_import_says_why_and_what_kind(add, tmp_path, monkeypatch, damaged):
    """One word from a fixed list each, never the name or the path; a sound that's
    already on the board isn't a problem and isn't a warning."""
    counter = usagelog._Counter()
    used = []
    monkeypatch.setattr(usage, "used", used.append)
    import logging
    logging.getLogger().addHandler(counter)
    try:
        bad = tmp_path / "My secret song.mp3"
        bad.write_bytes(GARBAGE)
        odd = tmp_path / "My secret song.zzz"
        odd.write_bytes(GARBAGE + b"1")
        add(bad, odd)
        f = _noise(tmp_path / "in" / "ok.wav")
        add(f)
        add(f)
    finally:
        logging.getLogger().removeHandler(counter)
    lines = [v["attrs"] for v in counter.waiting.values()
             if v["attrs"].get("func") == "import_all"]
    assert {(a["why"], a["kind"]) for a in lines} == {("damaged", "mp3"), ("damaged", "other")}
    assert "secret" not in str(counter.waiting)
    assert used.count("import-dupes") == 1


@pytest.mark.parametrize("error, word", (
    (PermissionError(13, "x", "f", 5), "no-access"), (FileNotFoundError(2, "x"), "gone"),
    (OSError(28, "x"), "disk-full"), (OSError(5, "x"), "system"), (MemoryError(), "memory"),
    (decoding.DecodeError("x", dl_why="no-formats"), "no-audio"),
    (decoding.DecodeError("x", kind="ffmpeg-exit-1"), "ffmpeg-broken"),
    (ValueError("a song's name"), "other")))
def test_each_reason_is_a_word_from_the_list(tmp_path, error, word):
    assert importreport.why_word(str(tmp_path / "a.mp3"), error) == word
    assert word in usagelog.EXTRA["why"]
