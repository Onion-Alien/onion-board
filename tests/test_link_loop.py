"""Loop until stopped on a web search's song that was also added as a sound (its result's
Add and Play both pressed): the player held the download, which has no settings, so its
▶ replayed it without the loop, and saving the loop didn't reach the song playing."""
import numpy as np
import pytest

from soundboard.audio.engine import SR
from soundboard.features.sounds.linkbar import PLAY_ID as LINK_ID
from test_mainwindow import window  # noqa: F401 - the real window, offscreen

URL = "https://www.youtube.com/watch?v=abc"


class FakeEngine:
    """The engine's voices, without audio devices: what each play / swap asked for."""

    def __init__(self, mw, monkeypatch):
        self.voices, self.plays, self.swaps = {}, [], []
        e = mw.engine
        monkeypatch.setattr(e, "state", lambda sid: (0.0, False) if sid in self.voices else None)
        monkeypatch.setattr(e, "playing", lambda: {s: (0.0, False) for s in self.voices})
        monkeypatch.setattr(e, "play", self._play)
        monkeypatch.setattr(e, "stop", lambda sid: self.voices.pop(sid, None))
        monkeypatch.setattr(e, "swap", lambda sid, data, at=None, loop=None:
                            self.swaps.append((sid, loop)) or sid in self.voices)

    def _play(self, sid, data, gain=1.0, **kw):
        self.voices[sid] = kw
        self.plays.append((sid, kw.get("loop")))
        return object()


@pytest.fixture
def song(window, monkeypatch):  # noqa: F811
    """The song played from the web search, and the same song on the board as "s0"."""
    data = np.zeros((SR * 5, 2), dtype=np.float32)
    m = window.meta("s0")
    m.source, m.loop = {"link": URL}, False
    window.audio["s0"] = data
    fake = FakeEngine(window, monkeypatch)
    window.linkbar.url = URL
    window.engine.play(LINK_ID, data, 1.0, mode="restart")
    window.searchctl.on_link_played("Song", data, 1.0, URL)
    return m, fake


def test_play_on_the_ended_web_song_plays_the_saved_sound_with_its_loop(window, song):  # noqa: F811
    m, fake = song
    m.loop = True                       # Loop until stopped, saved on the sound
    fake.voices.pop(LINK_ID)            # the web song came to its end
    window.playctl.toggle_play_pause()  # the player's ▶
    assert fake.plays[-1] == ("s0", True) and window.current == "s0"


def test_play_on_a_web_song_not_on_the_board_plays_it_again(window, song):  # noqa: F811
    m, fake = song
    m.source = {"link": "https://www.youtube.com/watch?v=other"}
    fake.voices.pop(LINK_ID)
    window.playctl.toggle_play_pause()
    assert fake.plays[-1] == (LINK_ID, False) and window.current == LINK_ID


def test_saving_loop_reaches_the_web_song_playing(window, song):  # noqa: F811
    m, fake = song
    d = type("Draft", (), {})()
    d.apply = lambda target: setattr(target, "loop", True)   # the Edit window's Save
    window.editctl._save_edits(m, d)
    assert (LINK_ID, True) in fake.swaps


def test_saving_loop_reaches_the_sound_playing(window, song):  # noqa: F811
    m, fake = song
    window.playctl.play("s0")
    d = type("Draft", (), {})()
    d.apply = lambda target: setattr(target, "loop", True)
    window.editctl._save_edits(m, d)
    assert ("s0", True) in fake.swaps


def test_saving_without_a_loop_change_leaves_the_voices_alone(window, song):  # noqa: F811
    m, fake = song
    d = type("Draft", (), {})()
    d.apply = lambda target: None
    window.editctl._save_edits(m, d)
    assert not fake.swaps


# --- the player's Repeat (the loop button by the speed): one song, until it's replaced

def test_repeat_loops_the_song_playing_and_not_a_sound_played_over_it(window, song):  # noqa: F811
    m, fake = song
    window.playctl.play("s0")
    window.btn_repeat.click()
    assert ("s0", True) in fake.swaps and window.playctl.repeats("s0")
    assert not window.playctl.repeats("other")   # an airhorn over it plays once


def test_repeat_loops_a_web_song(window, song):  # noqa: F811
    m, fake = song
    window.playctl.select(LINK_ID)
    window.btn_repeat.click()
    assert (LINK_ID, True) in fake.swaps


def test_repeat_with_nothing_playing_loops_the_next_song_started(window, song):  # noqa: F811
    m, fake = song
    fake.voices.clear()
    window.btn_repeat.click()
    window.playctl.play("s0")
    assert fake.plays[-1] == ("s0", True)


def test_repeat_stays_on_when_its_song_stops_and_loops_the_next_one(window, song):  # noqa: F811
    m, fake = song
    window.playctl.play("s0")
    window.btn_repeat.click()
    window.playctl._repeat_tick(window.engine.playing())   # it plays: seen
    fake.voices.clear()                                      # its ■: it stopped
    window.playctl._repeat_tick(window.engine.playing())
    assert window.playctl.repeat and window.btn_repeat.isChecked()
    window.audio["s1"] = window.audio["s0"]
    window.playctl.play("s1")                                # the next song loops
    assert fake.plays[-1] == ("s1", True)


def test_repeat_off_by_hand_lets_the_song_end(window, song):  # noqa: F811
    m, fake = song
    window.playctl.play("s0")
    window.btn_repeat.click()
    window.btn_repeat.click()
    assert fake.swaps[-1] == ("s0", False) and not window.playctl.repeat

