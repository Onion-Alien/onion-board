"""A voice's recordings (Cat, Farm, Drum kit...) that don't download: one line in the log
for them all, with why, no long wait, and one more try for a file that only failed on the
way."""
import hashlib
import io
import logging
import socket
import threading
import urllib.error

import numpy as np
import pytest
import soundfile

from engine.dsp.voicefx import critters
from soundboard.core.reports import usagelog
from soundboard.online.network import net

REAL_STATE = critters.state   # (conftest makes every download count as in)


@pytest.fixture
def site(monkeypatch, tmp_path):
    """Three made-up files on a made-up site: `site.fail(url)` raises what a request does."""
    y = (0.3 * np.sin(np.arange(critters.RATE) / 20)).astype(np.float32)
    raw = io.BytesIO()
    soundfile.write(raw, y, critters.RATE, format="WAV")
    wav = raw.getvalue()

    class Site:
        asked: list[str] = []
        fail = staticmethod(lambda url, n: None)
        body = wav

    s = Site()
    s.asked = []

    def urlopen(req, timeout=0, feature=None):
        url = req.full_url
        s.asked.append(url)
        err = s.fail(url, s.asked.count(url))
        if err is not None:
            raise err
        r = io.BytesIO(s.body)
        r.headers = {}
        return r
    good = hashlib.sha256(wav).hexdigest()
    monkeypatch.setitem(critters.SOURCES, "cat", tuple(
        critters.Source(f"https://example.com/{k}.wav", good, ((0.0, 0.5),)) for k in "abc"))
    monkeypatch.setattr(critters, "cache_dir", lambda: tmp_path / "calls")
    monkeypatch.setattr(critters, "RETRY_S", 0.0, raising=False)
    for name, new in (("_calls", {}), ("_failed", {}), ("_done", {}), ("_busy", set())):
        monkeypatch.setattr(critters, name, new)
    monkeypatch.setattr(net, "urlopen", urlopen)
    # (each made-up file has the same sum, so the same place: one of its own each)
    monkeypatch.setattr(critters, "_path", lambda src: tmp_path / "calls" / src.url[-5:],
                        raising=False)
    return s


def load(caplog):
    caplog.clear()
    with caplog.at_level(logging.INFO, critters.log.name):
        critters._busy.add("cat")
        critters._load("cat")
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def offline(_url, _n):
    return urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))


@pytest.mark.parametrize("fail, why", [
    (offline, "offline"),
    (lambda u, n: TimeoutError("timed out"), "timeout"),
    (lambda u, n: urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate "
                                        "verify failed"), "tls")])
def test_no_connection_is_asked_once_and_said_once(site, caplog, fail, why):
    site.fail = fail
    said = load(caplog)
    assert len(site.asked) == 1   # (the other two would only wait and fail the same)
    assert len(said) == 1 and said[0].why == why
    assert why in usagelog.EXTRA["why"]
    assert REAL_STATE(["cat"]) == critters.FAILED and critters.error(["cat"])
    assert critters.progress(["cat"]) == 1.0


def test_what_is_already_here_plays_with_no_connection(site, caplog):
    load(caplog)
    (critters.cache_dir() / "a.wav").unlink()
    critters._calls.clear()
    site.fail = offline
    assert len(load(caplog)) == 1
    assert len(critters._calls["cat"]) == 2


def test_a_file_cut_off_on_the_way_is_tried_once_more(site, caplog):
    site.fail = lambda url, n: (ConnectionResetError(10054, "reset") if n == 1 and "b.wav" in url
                                else None)
    assert load(caplog) == []
    assert len(critters._calls["cat"]) == 3 and len(site.asked) == 4


def test_a_site_that_cuts_every_file_off_is_said_once(site, caplog):
    site.fail = lambda url, n: urllib.error.URLError(ConnectionResetError(10054, "reset"))
    said = load(caplog)
    assert len(said) == 1 and said[0].why == "cut-off" in usagelog.EXTRA["why"]
    assert len(site.asked) == 6


def test_a_file_a_virus_scanner_holds_is_tried_once_more(site, caplog, monkeypatch):
    held = []
    real = critters.Path.replace

    def replace(self, to):
        if not held:
            held.append(to)
            raise PermissionError(13, "Access is denied")
        return real(self, to)
    monkeypatch.setattr(critters.Path, "replace", replace)
    assert load(caplog) == [] and held
    assert len(critters._calls["cat"]) == 3


def test_a_file_that_changed_is_never_used_or_asked_for_again(site, caplog):
    site.body = b"something else"
    said = load(caplog)
    assert len(site.asked) == 3   # (each its own: one can be right when another isn't)
    assert len(said) == 1 and said[0].why == "changed" in usagelog.EXTRA["why"]
    assert "cat" not in critters._calls


def test_switched_off_is_no_warning(site, caplog):
    site.fail = lambda url, n: net.FeatureOff("downloading voices is switched off")
    assert load(caplog) == []
    assert REAL_STATE(["cat"]) == critters.FAILED


def test_the_loader_never_leaves_a_voice_busy(site, monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", threading.Thread.run)
    site.fail = offline
    critters.fetch("cat")
    assert not critters._busy
