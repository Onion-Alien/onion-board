"""An answer from YouTube that yt-dlp can't read (a piece missing, cut short or changed on
the way): tried once more, plain words, and a count that says where in yt-dlp
it broke. The download helper's answers are made up here: nothing goes online."""
import types

import pytest

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.online.youtube import ytdl, ytfetch, ytworker

URL = "https://youtu.be/dQw4w9WgXcQ"
BROKE = ("yt_dlp.utils.DownloadError",
         "ERROR: [youtube] dQw4w9WgXcQ: An extractor error has occurred. (caused by "
         "KeyError('captions')); please report this issue on  https://github.com/yt-dlp/"
         "yt-dlp/issues?q= , filling out the appropriate issue template.",
         "KeyError", "ytdlp-extractor.youtube._video-_real_extract-4419")
NOTHING = ("yt_dlp.utils.DownloadError",
           "ERROR: [youtube] dQw4w9WgXcQ: Failed to extract any player response",
           "ExtractorError", "ytdlp-extractor.youtube._video-_extract_player_responses-3303")


@pytest.fixture
def helper(monkeypatch, tmp_path):
    """The download helper answers with each of `answers` in turn (its error's parts, or
    None: it works); gives back what it was asked with."""
    asked: list = []
    answers: list = []

    def run(op, url, opts, *a, **kw):
        asked.append((opts.get("extractor_args") or {}).get("youtube", {}).get("player_client"))
        said = answers.pop(0)
        if said is not None:
            raise ytworker.RemoteError(*said)
        f = tmp_path / "a.m4a"
        f.write_bytes(b"audio")
        return {"title": "Boom", "duration": 3, "id": "a", "ext": "m4a"}, str(f)
    monkeypatch.setattr(ytworker, "enabled", True)
    monkeypatch.setattr(ytworker, "run", run)
    monkeypatch.setattr(ytdl, "RETRY_PAUSE_S", 0)
    return types.SimpleNamespace(asked=asked, answers=answers)


@pytest.mark.parametrize("said", [BROKE, NOTHING, ("builtins.TypeError", "'NoneType'")])
def test_it_is_tried_once_more_with_the_usual_players(helper, tmp_path, said):
    """Not YouTube's other players, as after a refusal: they call some ordinary videos
    copy-protected, which would then be what the user reads."""
    helper.answers += [said, None]
    assert ytdl.download_audio(URL, tmp_path, auto_update=False)[1] == "Boom"
    assert helper.asked == [None, None]


def test_twice_says_it_plainly_and_never_goes_on_trying(helper, tmp_path):
    helper.answers += [BROKE, NOTHING]
    with pytest.raises(ytdl.FetchError) as got:
        ytdl.download_audio(URL, tmp_path, auto_update=False)
    assert len(helper.asked) == 2
    e = got.value
    assert str(e).startswith("The site sent an answer that couldn't be read. Try again")
    assert "Error" not in str(e) and "extractor" not in str(e)
    assert "Report it" in errors.html(e)          # a site that changed looks the same
    assert errors.download_reason(e) == "other"   # (its words name a proxy)


def test_the_count_says_where_in_yt_dlp_it_broke(monkeypatch):
    e = ytfetch._readable(ytfetch._remote(ytworker.RemoteError(*BROKE)))
    noted: list = []
    monkeypatch.setattr(usage, "note", noted.append)
    monkeypatch.setattr(usage, "_failed", set())
    usage.failed("dl-other", *usage.error_detail(e)[:3], "site-youtube")
    text = str(noted)
    assert "KeyError" in text and BROKE[3] in text and "site-youtube" in text
    assert "'ytdlp': 'extractor.youtube._video-_real_extract-4419'" in text
    assert "dQw4w9WgXcQ" not in text and "captions" not in text


def test_words_that_say_what_is_wrong_stay():
    """A private video or a site's own refusal isn't an unreadable answer."""
    for text in ("ERROR: [youtube] x: Private video", "ERROR: [x] y: Some new refusal"):
        e = ytfetch._readable(ytfetch._remote(ytworker.RemoteError(
            "yt_dlp.utils.DownloadError", text, "ExtractorError")))
        assert not e.odd and not ytfetch._worth_another_try(e)
        assert "couldn't be read" not in str(e)


def _real_error(monkeypatch, broken):
    """What the real yt-dlp raises when `broken` runs inside its YouTube code."""
    yt_dlp = pytest.importorskip("yt_dlp")
    from yt_dlp.extractor.youtube import YoutubeIE
    monkeypatch.setattr(YoutubeIE, "initialize", lambda self: None)
    monkeypatch.setattr(YoutubeIE, "_real_extract", broken)
    opts = {"quiet": True, "logger": ytfetch._yt_quiet_logger()}
    with yt_dlp.YoutubeDL(opts) as ydl, pytest.raises(yt_dlp.utils.DownloadError) as got:
        ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
    return got.value


def test_the_place_comes_from_yt_dlps_own_error(monkeypatch):
    e = _real_error(monkeypatch, lambda self, url: self._get_default_ytcfg("no-such-player"))
    kind, _text, cause, place = ytworker._error(e)
    assert (kind, cause) == ("yt_dlp.utils.DownloadError", "KeyError")
    head, _dash, line = place.rpartition("-")
    assert head == "ytdlp-extractor.youtube._base-_get_default_ytcfg" and line.isdigit()
    assert usage._DETAIL.fullmatch(place) and "no-such" not in place
    assert ytfetch._readable(e).place == place    # the same in the app's own process
    assert ytfetch._readable(e).odd


def test_the_place_is_the_sites_code_not_the_shared_parts(monkeypatch):
    site: dict = {"__name__": "yt_dlp.extractor.somesite"}   # a site's code, as yt-dlp's own
    exec("def _real_extract(self, url):\n    return self._parse_json('{', 'x')", site)
    e = _real_error(monkeypatch, site["_real_extract"])
    assert ytworker._error(e)[3] == "ytdlp-extractor.somesite-_real_extract-2"
    assert ytfetch._readable(e).odd
    assert ytworker.yt_place(ValueError("x")) == ""
