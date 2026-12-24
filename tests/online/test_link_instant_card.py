"""A pasted YouTube link's card shows at once (picture from the id, a quick name), its
length comes from the full look-up into the same card, and Play / Add start from that
look-up instead of asking the site a second time."""
import threading
import types

import pytest

from conftest import process_events
from soundboard.online.network import net, quality
from soundboard.online.youtube import ytdl, ytfetch, ytworker
from test_ytdl import fake_link_download  # noqa: F401
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)

VID = "dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def no_pictures(monkeypatch):
    """No thumbnail requests to i.ytimg.com from a test."""
    monkeypatch.setattr(quality.current, "web_extras", False)


@pytest.mark.parametrize("url, vid", [
    (f"https://www.youtube.com/watch?v={VID}", VID),
    (f"https://youtu.be/{VID}?si=x", VID),
    (f"https://www.youtube.com/shorts/{VID}", VID),
    (f"https://music.youtube.com/watch?v={VID}&list=RD1", VID),
    ("https://youtu.be/abc", None),                       # not a video id
    ("https://www.youtube.com/playlist?list=PL123", None),
    ("https://soundcloud.com/a/b", None),
])
def test_quick_result_only_for_a_youtube_video(url, vid):
    r = ytdl.quick_result(url)
    if vid is None:
        assert r is None
    else:
        assert r.id == vid and r.url == url
        assert r.thumb == f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def test_quick_name_reads_oembed_and_fails_quietly(monkeypatch):
    import io
    import json
    asked = []

    def opened(req, timeout=0, feature=None):
        asked.append((req.full_url, feature))
        return io.BytesIO(json.dumps({"title": "Song", "author_name": "Chan"}).encode())
    monkeypatch.setattr(net, "urlopen", opened)
    url = f"https://youtu.be/{VID}"
    assert ytdl.quick_name(url) == ("Song", "Chan")
    assert asked[0][0].startswith(ytfetch.OEMBED + "?") and asked[0][1] == ytdl.site_feature(url)

    def broken(*a, **k):
        raise OSError("no route")
    monkeypatch.setattr(net, "urlopen", broken)
    assert ytdl.quick_name(url) == ("", "")


def test_a_pasted_youtube_link_shows_its_card_before_the_look_up(
        qapp, window, monkeypatch, tmp_path):  # noqa: F811
    calls = fake_link_download(monkeypatch, tmp_path)
    url = f"https://www.youtube.com/watch?v={VID}"
    release = threading.Event()

    def slow_lookup(u, direct=False):
        release.wait(5)
        return ytdl.Result("x", "Full Name", "Full Chan", 61.0, source="link", link=u)
    monkeypatch.setattr(ytdl, "lookup_all", slow_lookup)
    monkeypatch.setattr(ytdl, "quick_name", lambda u: ("Quick Name", "Quick Chan"))
    window.search.setText(url)
    rows = window.ytresults._rows
    assert len(rows) == 1 and rows[0].result.id == VID   # at once: no wait, no look-up
    card = rows[0]
    assert card.btn_play.isEnabled() and card.btn_add.isEnabled()
    assert process_events(qapp, lambda: card.title.full == "Quick Name", 3)
    release.set()
    assert process_events(qapp, lambda: card.title.full == "Full Name", 5)
    assert window.ytresults._rows == [card]            # the same card, filled in
    assert card.thumb.time == "1:01" and calls == []


def test_a_failed_look_up_takes_the_early_card_away(qapp, window, monkeypatch):  # noqa: F811
    def gone(u, direct=False):
        raise ytdl.DownloadError("Video unavailable")
    monkeypatch.setattr(ytdl, "lookup_all", gone)
    monkeypatch.setattr(ytdl, "quick_name", lambda u: ("", ""))
    window.search.setText(f"https://youtu.be/{VID}")
    assert len(window.ytresults._rows) == 1
    assert process_events(qapp, lambda: window.ytresults.failed, 5)
    assert window.ytresults._rows == []                 # no Play on a link that can't play


def _route(monkeypatch, mode):
    monkeypatch.setattr(net, "mode", lambda: mode)


def test_the_look_up_is_kept_for_its_download_only_without_tor(monkeypatch):
    url = f"https://youtu.be/{VID}"
    info = {"id": VID, "title": "T", "duration": 3, "formats": [{"url": "x"}]}
    monkeypatch.setattr(ytfetch, "_kept", {})
    monkeypatch.setattr(ytfetch, "_extract",
                        lambda u, o, keep=False, full=False: (info, dict(info)) if full else info)
    _route(monkeypatch, net.DIRECT)
    ytdl.lookup_all(url)
    assert ytfetch._kept_info(url, False)["formats"] == [{"url": "x"}]
    assert ytfetch._kept_info(url, True) is None        # another way out: not that one
    _route(monkeypatch, net.TOR)
    assert ytfetch._kept_info(url, False) is None
    monkeypatch.setattr(ytfetch, "_kept", {})
    monkeypatch.setattr(ytfetch, "_over_tor", lambda fn, u: fn())
    ytdl.lookup_all(url)
    assert ytfetch._kept == {}                           # over Tor nothing is kept
    _route(monkeypatch, net.DIRECT)
    ytdl.lookup_all(url)
    at, route, kept = ytfetch._kept[url]
    ytfetch._kept[url] = (at - ytfetch.KEEP_INFO_S - 1, route, kept)
    assert ytfetch._kept_info(url, False) is None       # too old: looked up afresh


class _YDL:
    def __init__(self, fail_first):
        self.fail_first, self.done, self.extracted = fail_first, [], 0

    def process_ie_result(self, info, download=True):
        self.done.append(info["from"])
        if self.fail_first and len(self.done) == 1:
            raise _Err("HTTP Error 403: Forbidden")
        return info

    def extract_info(self, url, download=False):
        self.extracted += 1
        return {"from": "fresh"}


class _Err(Exception):
    pass


_FAKE = types.SimpleNamespace(utils=types.SimpleNamespace(DownloadError=_Err))


def test_a_download_from_the_kept_look_up_needs_no_second_look_up():
    ydl = _YDL(fail_first=False)
    assert ytworker.fetch(_FAKE, ydl, "u", {"from": "kept"}, True)["from"] == "kept"
    assert ydl.extracted == 0


def test_a_kept_look_up_the_site_refuses_is_looked_up_again_once():
    ydl = _YDL(fail_first=True)
    assert ytworker.fetch(_FAKE, ydl, "u", {"from": "kept"}, True)["from"] == "fresh"
    assert ydl.done == ["kept", "fresh"] and ydl.extracted == 1
    ydl = _YDL(fail_first=True)
    with pytest.raises(_Err):                            # a fresh one's error stands
        ytworker.fetch(_FAKE, ydl, "u", {"from": "fresh"}, False)
