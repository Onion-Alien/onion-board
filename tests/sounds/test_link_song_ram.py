"""A web search's song cut off by a sound from the board (one at a time): the player
moved on to that sound, but the song's whole download stayed in RAM for good, and
Release RAM couldn't free it (a few minutes of song is tens of MB)."""
import numpy as np

from engine.playback.engine import SR
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from test_link_loop import FakeEngine
from test_mainwindow import window  # noqa: F401 - the real window, offscreen

URL = "https://www.youtube.com/watch?v=xyz"


def _web_song(window, monkeypatch):  # noqa: F811
    fake = FakeEngine(window, monkeypatch)
    data = np.zeros((SR * 5, 2), dtype=np.float32)
    window.linkbar.url = URL
    window.engine.play(LINK_ID, data, 1.0, mode="restart")
    window.searchctl.on_link_played("Song", data, 1.0, URL)
    window.audio["s0"] = np.zeros((SR, 2), dtype=np.float32)
    return fake


def test_a_web_song_cut_off_by_a_board_sound_leaves_ram(window, monkeypatch):  # noqa: F811
    fake = _web_song(window, monkeypatch)
    window.playctl.select("s0")
    fake.voices.pop(LINK_ID)   # the board sound stopped it
    window.tickctl.tick()
    assert LINK_ID not in window.audio and window.current == "s0"


def test_a_web_song_still_in_the_player_keeps_its_download(window, monkeypatch):  # noqa: F811
    fake = _web_song(window, monkeypatch)
    fake.voices.pop(LINK_ID)   # it came to its end: ▶ plays it again
    window.tickctl.tick()
    assert LINK_ID in window.audio and window.current == LINK_ID


def test_a_web_song_still_playing_keeps_its_download(window, monkeypatch):  # noqa: F811
    _web_song(window, monkeypatch)
    window.playctl.select("s0")   # picked, but the song plays on
    window.tickctl.tick()
    assert LINK_ID in window.audio
