"""A failed YouTube download's second try asks other players, and those call some ordinary
videos copy-protected: that mustn't hide why the first try failed. The answers are made up
here: nothing goes online."""
import types

import pytest

from soundboard.core.diagnostics import errors
from soundboard.online.youtube import ytdl, ytfetch, ytsites, ytworker

URL = "https://youtu.be/dQw4w9WgXcQ"
SONG = "https://soundcloud.com/someone/some-song"
DRM = "ERROR: [youtube] dQw4w9WgXcQ: This video is DRM protected"
NO = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
SLOW = "ERROR: [youtube] dQw4w9WgXcQ: The read operation timed out"
ROBOT = "ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot"
GONE = "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable"


@pytest.fixture
def ask(monkeypatch, tmp_path):
    """Downloads a link while the helper fails with each of `said` in turn; gives back the
    error's reason and the players that were asked."""
    monkeypatch.setattr(ytworker, "enabled", True)
    monkeypatch.setattr(ytdl, "RETRY_PAUSE_S", 0)
    monkeypatch.setattr(ytsites, "_robot", (0.0, ()))

    def go(url, *said):
        left, asked = list(said), []

        def run(op, _url, opts, *a, **kw):
            args = (opts.get("extractor_args") or {}).get("youtube", {})
            asked.append(tuple(args.get("player_client") or ()))
            raise ytworker.RemoteError("yt_dlp.utils.DownloadError", left.pop(0),
                                       "ExtractorError")
        monkeypatch.setattr(ytworker, "run", run)
        with pytest.raises(ytdl.FetchError) as got:
            ytdl.download_audio(url, tmp_path, auto_update=False)
        assert not left
        return types.SimpleNamespace(why=errors.download_reason(got.value), asked=asked,
                                     words=str(got.value))
    return go


@pytest.mark.parametrize("first, why", [(NO, "403"), (SLOW, "timeout")])
def test_copy_protected_from_the_other_players_doesnt_hide_the_reason(ask, first, why):
    got = ask(URL, first, DRM)
    assert got.why == why and "copy-protected" not in got.words
    assert got.asked == [(), ytdl.RETRY_CLIENTS]


def test_nor_youtubes_robot_check(ask):
    got = ask(URL, ROBOT, DRM, DRM)
    assert got.why == "bot" and "robot" in got.words


def test_nor_the_robot_check_when_the_other_player_was_asked_first(ask, monkeypatch):
    """After a robot check the player that passed it is asked first for some days."""
    monkeypatch.setattr(ytfetch, "robot_players", lambda: ytdl.ROBOT_PLAYER)
    got = ask(URL, DRM, ROBOT, DRM)
    assert got.why == "bot" and got.asked == [ytdl.ROBOT_PLAYER, (), ytdl.RETRY_CLIENTS]


def test_a_video_that_is_protected_still_says_so(ask):
    got = ask(URL, DRM)           # YouTube's usual players: believed, no second try
    assert got.why == "drm" and "copy-protected" in got.words and got.asked == [()]


def test_a_track_on_another_site_too_after_a_refusal(ask):
    """The players are YouTube's: another site's second answer is the site's own."""
    assert ask(SONG, NO, DRM.replace("youtube", "soundcloud")).why == "drm"


def test_another_reason_from_the_second_try_still_counts(ask):
    assert ask(URL, NO, GONE).why == "gone"
