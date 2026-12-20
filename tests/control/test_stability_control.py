"""Regression tests for the control and download fixes: a MIDI device that won't open is
tried again with a growing wait and warned about once, yt-dlp's MemoryError from its
helper comes back as a real one, and the FFmpeg download stops at a local disk error
but still tries the other source after a refusal from the first."""
from __future__ import annotations

import logging

import pytest


def test_midi_apply_backs_off_and_deduplicates_non_busy_errors(qapp, caplog):
    from soundboard.control.hotkeys import midi

    calls = 0

    class _FailingBackend:
        def devices(self):
            return ["BrokenPad"]

        def open(self, idx, key):
            nonlocal calls
            calls += 1
            raise OSError("driver failed")

        def close(self, h):
            pass

    m = midi.MidiIn(backend=_FailingBackend())
    m._wanted = {"BrokenPad"}
    try:
        with caplog.at_level(logging.WARNING, logger="soundboard.control.hotkeys.midi"):
            m._apply()
            m._apply()   # within backoff window: should not retry or warn again
        assert calls == 1
        assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    finally:
        m.close_all()


def test_ytfetch_remote_reconstructs_real_memory_error():
    from soundboard.online.youtube import ytfetch, ytworker

    err = ytfetch._remote(ytworker.RemoteError("builtins.MemoryError", "oom"))
    assert isinstance(err, MemoryError)


def test_ffmpegget_download_stops_immediately_on_non_retryable_permission_error(
    tmp_path, monkeypatch
):
    from soundboard.online.tools import ffmpegget

    attempts = 0

    def _fail_once(*_a, **_kw):
        nonlocal attempts
        attempts += 1
        raise ffmpegget.GetError("Access denied", "own-err-5")

    monkeypatch.setattr(ffmpegget, "_download_once", _fail_once)
    with pytest.raises(ffmpegget.GetError) as exc:
        ffmpegget.download(tmp_path / "ffmpeg.zip")
    assert exc.value.fault == "own-err-5"
    assert attempts == 1


def test_midi_backoff_ends_when_hotkeys_are_set_again(qapp):
    from soundboard.control.hotkeys import midi

    calls = 0

    class _FailingBackend:
        def devices(self):
            return ["BrokenPad"]

        def open(self, idx, key):
            nonlocal calls
            calls += 1
            raise OSError("driver failed")

        def close(self, h):
            pass

    m = midi.MidiIn(backend=_FailingBackend())
    try:
        m.want({"BrokenPad"})
        m._apply()   # backing off
        assert calls == 1
        m.want({"BrokenPad"})   # the user set hotkeys again: tried at once
        assert calls == 2
    finally:
        m.close_all()


def test_ffmpegget_download_tries_the_other_source_after_a_404(tmp_path, monkeypatch):
    from soundboard.online.tools import ffmpegget

    tried = []

    def _once(url, *_a, **_kw):
        tried.append(url)
        if url == ffmpegget.URLS[0]:
            raise ffmpegget.GetError("github.com said 404 Not Found.", "own-http-404")

    monkeypatch.setattr(ffmpegget, "_download_once", _once)
    ffmpegget.download(tmp_path / "ffmpeg.zip")
    assert tried == [ffmpegget.URLS[0], ffmpegget.URLS[1]]   # no retries of the 404
