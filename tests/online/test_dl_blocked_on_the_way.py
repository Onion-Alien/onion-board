"""A site whose name leads to this PC or the home network (a web filter's or an ad blocker's
answer): the app's relay refuses it with a 403, which was said and counted as the site's."""
import socket
import sys
import time
import types
import urllib.error

import pytest

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.online.network import net
from soundboard.online.youtube import ytdl, ytfetch, ytsearch

LAN = ".".join(map(str, (192, 168, 1, 1)))


@pytest.fixture
def filtered(monkeypatch):
    """Every site's name answers `ip`, as a filter's DNS does; the relay itself is reached."""
    real = socket.getaddrinfo

    def set_to(ip):
        def look(host, port=None, *a, **k):
            if host in ("127.0.0.1", "localhost"):
                return real(host, port, *a, **k)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]
        monkeypatch.setattr(socket, "getaddrinfo", look)
    monkeypatch.setattr(ytfetch.ytworker, "enabled", False)
    monkeypatch.setattr(ytdl, "RETRY_PAUSE_S", 0, raising=False)
    net.configure(net.DIRECT)
    return set_to


def is_our_refusal(e):
    assert errors.download_reason(e) == "home" and "home" in usage.DL_FAILS
    assert "blocked the secure connection" in str(e) and "403" not in str(e)
    assert "Report it" not in errors.html(e)
    assert not ytfetch._worth_another_try(e)


@pytest.mark.parametrize("ip", ["0.0.0.0", "127.0.0.1", LAN])
def test_yt_dlp_told_403_by_our_own_relay_isnt_the_sites_refusal(filtered, ip):
    """The whole way: yt-dlp, the relay, its look-up, the words and the count."""
    filtered(ip)
    with pytest.raises(ytdl.FetchError) as got:
        ytfetch._extract("https://soundcloud.com/someone/some-song",
                         ytfetch._opts(feature="sounds_web.soundcloud"))
    is_our_refusal(got.value)


def test_a_plain_http_link_our_relay_refused_isnt_the_sites_refusal(filtered):
    """No tunnel there, so yt-dlp only said "HTTP Error 403: Forbidden", as a site would."""
    filtered(LAN)
    with pytest.raises(ytdl.FetchError) as got:
        ytfetch._extract("http://media.example/sound.mp3", ytfetch._opts())
    is_our_refusal(got.value)


@pytest.mark.parametrize("url", ["https://soundcloud.com/someone/some-song", None])
def test_a_403_that_can_be_the_sites_isnt_blamed_on_an_https_refusal(filtered, monkeypatch, url):
    """Only an http:// address our relay refused reads as a plain 403."""
    began = time.monotonic()
    monkeypatch.setattr(net._relay_start(), "failures", type(net._relay_start().failures)())
    if url:
        filtered(LAN)
        with pytest.raises(ytdl.FetchError):
            ytfetch._extract(url, ytfetch._opts(feature="sounds_web.soundcloud"))
        assert net.relay_failure("sounds_web", 0.0).kind == "home"
    e = ytfetch._readable(ytdl.DownloadError("ERROR: HTTP Error 403: Forbidden"), began)
    assert errors.download_reason(e) == "403" and "(403)" in str(e)


def test_a_download_isnt_tried_again_and_no_newer_yt_dlp_is_fetched(filtered, tmp_path,
                                                                    monkeypatch):
    filtered("0.0.0.0")
    monkeypatch.setattr(ytfetch, "update", lambda *a, **k: pytest.fail("updated"))
    monkeypatch.setattr(ytfetch, "due", lambda *a: True)
    asked = len(net.relay_seen())
    with pytest.raises(ytdl.FetchError) as got:
        ytfetch.download_audio("https://soundcloud.com/someone/some-song", tmp_path)
    is_our_refusal(got.value)
    assert {s[2] for s in net.relay_seen()[asked:]} <= {"local"}


def test_myinstants_too_for_its_search_and_its_sounds(filtered, tmp_path):
    filtered(LAN)
    with pytest.raises(ytdl.FetchError) as got:
        ytsearch._myinstants("horn", 5)
    is_our_refusal(got.value)
    with pytest.raises(ytdl.DownloadError) as got2:
        ytfetch.download_audio("https://www.myinstants.com/media/sounds/horn.mp3", tmp_path)
    is_our_refusal(got2.value)


def test_a_sites_own_403_still_is_one():
    e = ytfetch._readable(ytdl.DownloadError("ERROR: HTTP Error 403: Forbidden"))
    assert errors.download_reason(e) == "403" and "(403)" in str(e)
    e = ytsearch._no_answer(urllib.error.HTTPError("https://x.example", 403, "Forbidden", {}, None))
    assert errors.download_reason(e) == "403"


@pytest.mark.parametrize("op", ["lookup", "download"])
@pytest.mark.parametrize("helper", [True, False])
def test_a_refused_link_isnt_blamed_for_the_next_sites_own_403(filtered, monkeypatch, tmp_path,
                                                               op, helper):
    """The relay's refusal of an http:// link was remembered for a minute: any site's own
    403 in that time read as "something blocked the connection", with no second try."""
    test_a_plain_http_link_our_relay_refused_isnt_the_sites_refusal(filtered)
    assert net.relay_failure("sounds_web", 0.0).plain
    time.sleep(0.05)   # (monotonic() can move in steps of 16 ms)
    no = "ERROR: unable to download video data: HTTP Error 403: Forbidden"

    def refused(*a, **k):
        raise (ytfetch.ytworker.RemoteError("yt_dlp.utils.DownloadError", no) if helper
               else Exception(no))

    class YDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
        extract_info = refused
    monkeypatch.setattr(ytfetch.ytworker, "enabled", helper)
    monkeypatch.setattr(ytfetch.ytworker, "run", refused)
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YDL))
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    with pytest.raises(ytdl.FetchError) as got:
        if op == "lookup":
            ytfetch._extract(url, ytfetch._opts())
        else:
            ytfetch._download(url, tmp_path, None)
    assert errors.download_reason(got.value) == "403" and "(403)" in str(got.value)
    assert ytfetch._worth_another_try(got.value)
