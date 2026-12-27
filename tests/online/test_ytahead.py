"""YouTube songs that start sooner: the way past its robot check kept across restarts,
the video's page skipped for Play once, and a card looked up while the mouse is on it."""
import threading
import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from soundboard.features.sounds.youtube import ytahead
from soundboard.online.network import net, quality
from soundboard.online.youtube import ytdl, ytfetch, ytsites, ytupdate

URL = "https://www.youtube.com/watch?v=abcdefghijk"
BOT = "Sign in to confirm you\u2019re not a bot"


def _error(words):
    e = ytdl.FetchError(words)
    e.raw = words
    return e


@pytest.fixture
def counted(monkeypatch):
    got = []
    monkeypatch.setattr(ytfetch, "_count_used", got.append)
    return got


@pytest.fixture(autouse=True)
def _nothing_kept():
    ytfetch._kept.clear()
    yield
    ytfetch._kept.clear()


@pytest.mark.parametrize("saved", [
    "x", {"until": "soon", "players": ["web_embedded"]}, {"until": 9e99, "players": "tv"},
    {"until": time.time() + 60, "players": ["made_up"]},
    {"until": time.time() + 400 * 24 * 3600, "players": ["web_embedded"]}])   # clock was wrong
def test_a_damaged_robot_note_is_ignored(monkeypatch, saved):
    monkeypatch.setattr(ytupdate, "_state", lambda: {"robot": saved})
    ytsites._robot = None
    assert ytsites.robot_players() == ()


def test_a_video_the_remembered_player_cant_show_is_got_the_usual_way(monkeypatch, tmp_path):
    ytsites.robot_passed(ytdl.ROBOT_PLAYER)
    asked = []

    def download(url, dest, progress, feature="", again=(), **more):
        asked.append(again)
        if again:
            raise _error("Playback on other websites has been disabled")
        return tmp_path / "a.webm", "Song"
    monkeypatch.setattr(ytfetch, "_download", download)
    assert ytdl.download_audio(URL, tmp_path, auto_update=False)[1] == "Song"
    assert asked == [ytdl.ROBOT_PLAYER, ()]
    assert ytsites.robot_players() == ytdl.ROBOT_PLAYER   # still right for the next one


def test_a_private_video_says_so_not_the_robot_check(monkeypatch, tmp_path):
    ytsites.robot_passed(ytdl.ROBOT_PLAYER)

    def download(url, dest, progress, feature="", again=(), **more):
        raise _error("Private video" if again else BOT)
    monkeypatch.setattr(ytfetch, "_download", download)
    with pytest.raises(ytdl.FetchError, match="Private video"):
        ytdl.download_audio(URL, tmp_path, auto_update=False)


def test_only_play_once_skips_the_videos_page(tmp_path):
    def skips(*args, **kw):
        opts = ytfetch._opts(*args, again=ytdl.ROBOT_PLAYER, **kw)
        return "player_skip" in opts["extractor_args"]["youtube"]
    assert skips(tmp_path, thumbnail=False)
    assert not skips(tmp_path, thumbnail=True)                # Add keeps the video's date
    assert not skips(tmp_path, thumbnail=False, video=True)
    assert not skips()                                        # a look-up shows its counts


def test_a_click_starts_from_the_look_up_that_is_still_running(monkeypatch, tmp_path, counted):
    go, asked = threading.Event(), []

    def extract(url, opts, keep=False, full=False):
        players = (opts.get("extractor_args") or {}).get("youtube", {}).get("player_client")
        asked.append(players)
        if not players:
            raise _error(BOT)
        assert go.wait(5)
        return {"title": "Song", "duration": 3}, {"id": "abcdefghijk", "formats": []}
    monkeypatch.setattr(ytfetch, "_extract", extract)
    started_from = []

    def download(url, dest, progress, feature="", again=(), **more):
        started_from.append((again, ytfetch._kept_info(url, False)))
        return tmp_path / "a.mp4", "Song"
    monkeypatch.setattr(ytfetch, "_download", download)

    ahead = threading.Thread(target=ytdl.look_ahead, args=(URL,))
    ahead.start()
    while len(asked) < 2:
        time.sleep(0.005)
    assert not ytdl.look_ahead(URL.replace("abc", "xyz"))     # one at a time
    click = threading.Thread(target=ytdl.download_audio, args=(URL, tmp_path))
    click.start()
    time.sleep(0.05)
    assert started_from == []                                 # waits, doesn't ask again
    go.set()
    click.join(5)
    ahead.join(5)
    assert asked == [None, ["web_embedded"]]
    assert started_from == [(ytdl.ROBOT_PLAYER, {"id": "abcdefghijk", "formats": []})]
    assert counted == ["dl-ahead"]
    ytdl.download_audio(URL, tmp_path)
    assert counted == ["dl-ahead"]                            # once


def test_looking_ahead_never_asks_for_much(monkeypatch):
    asked = []

    def extract(url, opts, keep=False, full=False):
        asked.append(url)
        return {"title": "Song"}, {"id": url}
    monkeypatch.setattr(ytfetch, "_extract", extract)
    urls = [URL[:-2] + f"{i:02}" for i in range(20)]
    assert ytdl.look_ahead(urls[0])
    assert not ytdl.look_ahead(urls[0])                       # kept already
    for u in urls:
        ytdl.look_ahead(u)
    assert len(asked) == ytfetch.AHEAD_MAX

    ytfetch._ahead_at.clear()
    asked.clear()

    def refused(url, opts, keep=False, full=False):
        asked.append(url)
        raise _error("HTTP Error 429: Too Many Requests")
    monkeypatch.setattr(ytfetch, "_extract", refused)
    for u in urls[10:]:
        assert not ytdl.look_ahead(u)
    assert len(asked) == 1                                    # refused: left alone a while

    ytfetch._ahead_at.clear()
    asked.clear()
    assert not ytdl.look_ahead("https://soundcloud.com/a/b")
    monkeypatch.setattr(net, "mode", lambda: net.TOR)
    assert not ytdl.look_ahead(urls[19])
    monkeypatch.setattr(net, "mode", lambda: "direct")
    monkeypatch.setattr(net, "allowed", lambda feature: False)
    assert not ytdl.look_ahead(urls[19])
    assert asked == []


def test_a_card_is_looked_up_once_the_mouse_rests_on_it(qapp, monkeypatch):
    asked = []
    monkeypatch.setattr(ytdl, "look_ahead", asked.append)
    monkeypatch.setattr(ytahead, "REST_MS", 30)
    card = QWidget()
    ytahead.hover(card, True, URL)
    ytahead.hover(card, False, URL)                           # only passed over
    QTest.qWait(120)
    assert asked == []
    ytahead.hover(card, True, URL)
    QTest.qWait(120)
    assert asked == [URL]
    monkeypatch.setattr(quality.current, "web_extras", False)
    ytahead.hover(card, True, URL)
    QTest.qWait(120)
    assert asked == [URL]


def test_search_and_community_cards_look_ahead(qapp, monkeypatch):
    from soundboard.features.sounds.youtube.ytcard import ResultRow
    from soundboard.features.store.storetab import SoundRow
    from soundboard.online.services import store
    seen = []
    monkeypatch.setattr(ytahead, "hover", lambda card, on, link: seen.append((on, link)))
    row = ResultRow(ytdl.Result("abcdefghijk", "Song", "Me", 3.0))
    row._hover(True)
    row._hover(False)
    row.set_busy("play")
    row._hover(True)                                          # already on its way
    assert seen == [(True, URL), (False, URL), (False, URL)]

    seen.clear()
    link = SoundRow(store.Sound(id="s", name="Song", ext="link", link=URL), object())
    link._hover(True)
    upload = SoundRow(store.Sound(id="t", name="Owl hoot", ext="mp3"), object())
    upload._hover(True)                                       # not a link: nothing to do
    assert seen == [(True, URL)]
