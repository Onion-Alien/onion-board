"""Links, searches and downloads that failed though they needn't have."""
import urllib.error

import pytest

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.core.reports.usagetags import SEARCH_SITES
from soundboard.features.sounds.youtube import ytsearch
from soundboard.online.network import net
from soundboard.online.services import sites
from soundboard.online.youtube import ytdl, ytfetch, ytworker

LONG = ("https://www.myinstants.com/media/sounds/a-very-long-name-that-somebody-gave-the-"
        "sound-they-shared-on-the-site-in-description.mp3")


def _refuse(code):
    def urlopen(req, **kw):
        raise urllib.error.HTTPError(req.full_url, code, "Not Found", {}, None)
    return urlopen


def test_a_myinstants_search_that_finds_nothing_is_no_error(monkeypatch):
    """Myinstants answers 404 when nothing matches: the search said it didn't answer."""
    monkeypatch.setattr(net, "urlopen", _refuse(404))
    assert ytdl.search("zzzzqqqqxxxx", source="myinstants") == []
    assert sites.browse("myinstants", "zzzzqqqqxxxx", 0, "us") == ([], False)
    with pytest.raises(ytdl.FetchError):   # a chart that's gone is one
        sites.browse("myinstants", "", 0, "us")
    monkeypatch.setattr(net, "urlopen", _refuse(503))
    with pytest.raises(ytdl.FetchError):
        ytdl.search("boom", source="myinstants")


def test_a_long_myinstants_name_keeps_its_ending(monkeypatch, tmp_path):
    """Cut to 80 letters it lost its .mp3 and was refused as no Myinstants sound."""
    class Reply:
        headers = {"Content-Length": "8"}
        left = [b"ID3\x04\x00\x00\x00\x00", b""]

        def read(self, n):
            return self.left.pop(0)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(net, "urlopen", lambda *a, **kw: Reply())
    path, title = ytdl.download_audio(LONG, dest=tmp_path)
    assert path.suffix == ".mp3" and len(path.name) <= 80 and path.is_file()
    assert title.startswith("A very long name")
    assert ytfetch._direct_leaf("https://x.com/short-name.mp3") == "short-name.mp3"


def test_a_channel_link_lists_its_newest_videos(monkeypatch):
    """A channel's page lists its tabs, not videos: it was called an empty playlist."""
    tab = "https://www.youtube.com/@Someone/videos"
    video = {"id": "abcdefghijk", "title": "One", "ie_key": "Youtube", "duration": 5}

    def extract(url, opts, full=False):
        entries = [video] if url == tab else [
            {"ie_key": "YoutubeTab", "url": tab, "id": "UC1"},
            {"ie_key": "YoutubeTab", "url": tab.replace("videos", "shorts"), "id": "UC1"}]
        return {"_type": "playlist", "title": "Someone", "entries": entries}, None
    monkeypatch.setattr(ytfetch, "_extract", extract)
    got = ytdl.lookup_all("https://www.youtube.com/@Someone")
    assert [r.id for r in got] == ["abcdefghijk"] and got.title == "Someone"


def test_a_site_that_only_takes_browsers_says_so():
    """Cloudflare's check on a page was "The site refused the download (403)"."""
    raw = ("ERROR: [generic] Got HTTP Error 403 caused by Cloudflare anti-bot challenge; "
           'try again with  --extractor-args "generic:impersonate"')
    p = errors.describe(ytdl.DownloadError(raw), downloader=True)
    assert "only lets web browsers in" in p.text and not p.reportable
    assert errors.download_reason(raw) == "unsupported"   # (no Try again: errors.NO_RETRY)


@pytest.mark.parametrize("link, name", [
    ("", "search-failed-on-youtube"),
    ("https://vm.tiktok.com/abc/", "link-failed-on-tiktok"),
    ("https://example.com/a-private-page", "link-failed-on-other")])
def test_a_failure_counts_the_site_and_never_the_link(qapp, monkeypatch, link, name):
    used = []
    monkeypatch.setattr(usage, "used", used.append)
    panel = ytsearch.SearchResults()
    panel.link, panel._why = link, "unsupported"
    panel._fail("Can't use this link", "That page has no sound Onion Board can add.")
    assert name in used and "search-failed-why-unsupported" in used
    assert all(k in usage.FEATURES for k in used)
    assert panel.oops.btn_retry.isHidden() == bool(link)   # the same page never works
    panel.deleteLater()


def test_every_search_site_has_a_name_to_count():
    assert set(SEARCH_SITES) == set(ytdl.SOURCES)


@pytest.mark.parametrize("why", ["age", "private", "members", "sign-in", "unsupported",
                                 "drm", "gone"])
def test_a_link_that_can_never_work_offers_no_second_try(why):
    assert why in errors.NO_RETRY


class _Ydl:
    """yt-dlp's part in a download: `size` bytes in ten pieces, hooks called for each."""
    def __init__(self, folder, size=1000, fmt="bestaudio/best"):
        self.params = {"max_filesize": 100, "format": fmt}
        self.folder, self.size, self.hooks, self.got = folder, size, [], 0
        for old in folder.iterdir():   # (another one's)
            old.unlink()
        self.format_selector = fmt

    def build_format_selector(self, fmt):
        return fmt

    def add_progress_hook(self, hook):
        self.hooks.append(hook)

    def process_ie_result(self, info, download):
        cap = self.params["max_filesize"]
        if cap and self.size > cap:
            return info   # yt-dlp skips it
        part = self.folder / "a.webm.part"
        with open(part, "wb") as f:
            for _n in range(10):
                f.write(b"x" * (self.size // 10))
                f.flush()
                self.got += self.size // 10
                for hook in self.hooks:
                    hook({"status": "downloading", "downloaded_bytes": self.got,
                          "total_bytes": self.size, "tmpfilename": str(part),
                          "filename": str(self.folder / "a.webm"),
                          "info_dict": dict(info, ext="webm")})
        part.replace(self.folder / "a.webm")
        return info


def _info(seconds, site="Youtube"):
    return {"id": "a", "duration": seconds, "extractor_key": site}


@pytest.mark.parametrize("kept", [False, True])
def test_a_ten_hour_video_stops_where_the_app_does(tmp_path, kept):
    """Over the size cap as a whole, it was refused, though only two hours are kept."""
    ydl = _Ydl(tmp_path)
    info = ytworker.fetch(None, ydl, "u", _info(36000), kept, 7200)
    assert info["ext"] == "webm"
    assert (tmp_path / "a.webm").stat().st_size == ydl.got == 300   # of 1000
    assert not list(tmp_path.glob("*.part"))


def test_a_stream_in_pieces_is_stopped_by_its_pieces(tmp_path):
    """Its guessed size is far too small at first: the first piece looked like enough."""
    ydl = _Ydl(tmp_path)
    ydl.params["format"] = "best"
    at = ytworker.trim_long(ydl, _info(36000), 7200)
    piece = {"status": "downloading", "fragment_count": 1000, "downloaded_bytes": 900,
             "total_bytes_estimate": 1000}
    ydl.hooks[0](dict(piece, fragment_index=1))
    ydl.hooks[0](dict(piece, fragment_index=210))
    assert not at
    with pytest.raises(ytworker.Enough):
        ydl.hooks[0](dict(piece, fragment_index=211))


def test_other_downloads_are_left_whole(tmp_path):
    short, video, other = (_Ydl(tmp_path) for _n in range(3))
    ytworker.fetch(None, short, "u", _info(7200), False, 7200)
    ytworker.fetch(None, video, "u", _info(36000), False)        # the video is kept
    ytworker.fetch(None, other, "u", _info(36000, "Generic"), False, 7200)
    assert [y.params["max_filesize"] for y in (short, video, other)] == [100] * 3


def test_a_long_video_for_its_sound_only_is_the_smallest_one(tmp_path):
    """After YouTube's robot check there's no sound on its own: an hour of the 360p
    video is over the cap."""
    fmt = ytfetch._small_video_fallback("bestaudio/best")
    long, short = _Ydl(tmp_path, 100, fmt), _Ydl(tmp_path, 100, fmt)
    ytworker.fetch(None, long, "u", _info(3600), False, 7200)
    ytworker.fetch(None, short, "u", _info(200), False, 7200)
    assert long.format_selector == "bestaudio/best[height<=?144]/best"
    assert short.format_selector == fmt
