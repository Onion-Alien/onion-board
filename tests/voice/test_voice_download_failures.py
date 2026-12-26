"""A voice's recordings (Cat, Farm, Drum kit...) that don't download: one line in the log
for them all, with why, no long wait, and one more try for a file that only failed on the
way."""
import hashlib
import io
import logging
import socket
import threading
import urllib.error
from pathlib import Path

import numpy as np
import pytest
import soundfile

from engine.dsp.voicefx import critters
from soundboard.core.reports import usagelog
from soundboard.online.network import net

REAL_STATE = critters.state   # (conftest makes every download count as in)
REAL_SOURCES = dict(critters.SOURCES)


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
        reply = None   # reply(url): what the site sends, when it isn't the whole body

    s = Site()
    s.asked = []

    def urlopen(req, timeout=0, feature=None):
        url = req.full_url
        s.asked.append(url)
        err = s.fail(url, s.asked.count(url))
        if err is not None:
            raise err
        r = s.reply(url) if s.reply else io.BytesIO(s.body)
        r.headers = {"Content-Length": str(len(s.body))}
        return r
    good = hashlib.sha256(wav).hexdigest()
    monkeypatch.setitem(critters.SOURCES, "cat", tuple(
        critters.Source(f"https://example.com/{k}.wav", good, ((0.0, 0.5),)) for k in "abc"))
    monkeypatch.setattr(critters, "cache_dir", lambda: tmp_path / "calls")
    monkeypatch.setattr(critters, "RETRY_S", 0.0, raising=False)
    for name, new in (("_calls", {}), ("_failed", {}), ("_done", {}), ("_busy", set()),
                      ("_backup", {}), ("_backup_first", False)):
        monkeypatch.setattr(critters, name, new, raising=False)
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


@pytest.mark.parametrize("err, why", [
    (PermissionError(13, "Access is denied"), "no-access"),
    (OSError(28, "No space left on device"), "disk-full")])
def test_a_cache_that_cant_be_written_costs_no_voice(site, caplog, monkeypatch, err, why):
    def replace(self, to):
        raise err
    monkeypatch.setattr(critters.Path, "replace", replace)
    said = load(caplog)
    assert len(critters._calls["cat"]) == 3
    assert [r.why for r in said] == [why]              # said once, not once a file
    assert not list(critters.cache_dir().iterdir())    # nothing half-written left behind


def test_a_bad_file_in_the_cache_is_downloaded_again(site, caplog):
    load(caplog)
    (critters.cache_dir() / "b.wav").write_bytes(site.body[:9000])
    critters._calls.clear()
    site.asked.clear()
    assert load(caplog) == []
    assert site.asked == ["https://example.com/b.wav"]
    assert (critters.cache_dir() / "b.wav").read_bytes() == site.body
    assert len(critters._calls["cat"]) == 3


class Stops(io.BytesIO):
    """A reply that sends its start, then nothing more (or the end, for `quiet` False)."""
    def __init__(self, body, quiet=True):
        super().__init__(body)
        self.quiet = quiet

    def read(self, *a):
        got = super().read(*a)
        if not got and self.quiet:
            raise TimeoutError("The read operation timed out")
        return got


def test_a_file_cut_short_is_not_called_changed(site, caplog):
    """A connection closed early reads as the end of the file: it's tried once more."""
    site.reply = lambda url: (Stops(site.body[:9000], quiet=False)
                              if site.asked.count(url) == 1 else io.BytesIO(site.body))
    assert load(caplog) == [] and len(critters._calls["cat"]) == 3
    site.reply = lambda url: Stops(site.body[:9000], quiet=False)
    critters._calls.clear()
    for f in critters.cache_dir().iterdir():
        f.unlink()
    said = load(caplog)
    assert [r.why for r in said] == ["cut-off"]


def test_a_small_file_still_comes_when_the_big_ones_stop(site, caplog):
    """One file that stops partway says nothing about the next, unlike no answer at all."""
    site.reply = lambda url: (io.BytesIO(site.body) if "c.wav" in url
                              else Stops(site.body[:9000]))
    said = load(caplog)
    assert [r.why for r in said] == ["stalled"] and "stalled" in usagelog.EXTRA["why"]
    assert len(site.asked) == 3 and len(critters._calls["cat"]) == 1


@pytest.fixture
def ours(site, monkeypatch):
    """`site`, its files on our own site, so each has a backup too."""
    monkeypatch.setitem(critters.SOURCES, "cat", tuple(
        critters.Source(critters._OURS + s.url[-5:], s.sha256, s.cuts)
        for s in critters.SOURCES["cat"]))
    return site


def at_backup(url):
    return url.startswith("https://raw.githubusercontent.com/")


def test_a_site_that_stops_partway_is_made_up_for_by_the_backup(ours, caplog):
    """Many of Russia's providers let 16 KB of a file through from our site's host."""
    ours.reply = lambda url: io.BytesIO(ours.body) if at_backup(url) else Stops(ours.body[:9000])
    assert load(caplog) == []
    assert len(critters._calls["cat"]) == 3
    # only the first file waits for our site: the backup is asked first from then on
    assert [at_backup(u) for u in ours.asked] == [False, True, True, True]
    assert critters.backup_why(["cat"]) == "stalled"


@pytest.mark.parametrize("fail, why", [
    (offline("", 1), "offline"), (TimeoutError("timed out"), "timeout"),
    (ConnectionResetError(10054, "reset"), "cut-off"),
    (urllib.error.HTTPError("u", 403, "Forbidden", {}, None), "403")])   # type: ignore[arg-type]
def test_the_backup_gives_what_our_site_wont(ours, caplog, fail, why):
    ours.fail = lambda url, n: None if at_backup(url) else fail
    assert load(caplog) == [] and len(critters._calls["cat"]) == 3
    assert critters.backup_why(["cat"]) == why
    assert len(ours.asked) == 4


def test_our_site_is_all_thats_asked_when_it_works(ours, caplog):
    assert load(caplog) == [] and not any(map(at_backup, ours.asked))
    assert critters.backup_why(["cat"]) == ""


def test_no_connection_asks_each_place_once(ours, caplog):
    ours.fail = offline
    said = load(caplog)
    assert [at_backup(u) for u in ours.asked] == [False, True]
    assert [r.why for r in said] == ["offline"]


def test_a_blocked_download_says_what_may_block_it(ours, caplog):
    """A web filter's own page in place of the file, at both places."""
    ours.body = b"<html>blocked</html>"
    assert [r.why for r in load(caplog)] == ["changed"]
    assert "antivirus" in critters.error(["cat"]) and "Wi-Fi" in critters.error(["cat"])


def test_every_recording_has_its_copy_in_the_repo():
    root = Path(__file__).resolve().parents[2]
    folder = "https://raw.githubusercontent.com/Onion-Alien/onion-board/main/"
    for kind, sources in REAL_SOURCES.items():
        for src in sources:
            _site, backup = critters._places(src)
            data = (root / backup.removeprefix(folder)).read_bytes()
            assert hashlib.sha256(data).hexdigest() == src.sha256, (kind, src.url)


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
