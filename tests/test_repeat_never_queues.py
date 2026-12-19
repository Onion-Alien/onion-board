"""The player's Repeat never turns a pick into a wait in Up next, and it stays on until
its button turns it off. Repeat's song loops until it's stopped, so it never
ends: a pad set to Queue, a Play next or a web search's Play that waited for it waited for
ever, the old song looping on with the new one stuck in Up next. A new pick takes over
from Repeat's song instead, as a solo pad press does, and the new song loops in its place."""
import numpy as np
import pytest

from soundboard.audio.engine import SR
from soundboard.features.sounds.linkbar import PLAY_ID as LINK_ID
from test_mainwindow import window  # noqa: F401 - the real window, offscreen


class FakeEngine:
    """The engine's voices, without audio devices. A Solo press stops the board's other
    sounds, as the real one: not the web search's song (play() stops that one itself) and
    not a looping one (a background the real engine leaves playing)."""

    def __init__(self, mw, monkeypatch):
        self.voices, self.plays, self.swaps = {}, [], []
        e = mw.engine
        monkeypatch.setattr(e, "state", lambda sid: (0.0, False) if sid in self.voices else None)
        monkeypatch.setattr(e, "playing", lambda: {s: (0.0, False) for s in self.voices})
        monkeypatch.setattr(e, "play", self._play)
        monkeypatch.setattr(e, "stop", lambda sid: self.voices.pop(sid, None))
        monkeypatch.setattr(e, "stop_all", lambda: self.voices.clear())
        monkeypatch.setattr(e, "swap", self._swap)

    def _swap(self, sid, data, at=None, loop=None):
        self.swaps.append((sid, loop))
        if sid in self.voices and loop is not None:
            self.voices[sid] = dict(self.voices[sid], loop=loop)
        return sid in self.voices

    def _play(self, sid, data, gain=1.0, **kw):
        if kw.get("mode") in ("solo", "toggle-solo"):
            for s in [s for s, v in self.voices.items()
                      if s != LINK_ID and not v.get("loop")]:
                del self.voices[s]
        self.voices[sid] = kw
        self.plays.append((sid, kw.get("loop")))
        return object()


SONG = np.zeros((SR * 5, 2), dtype=np.float32)


@pytest.fixture
def board(window, monkeypatch):  # noqa: F811
    """Two songs on the board, "s0" playing with Repeat on (looping for ever)."""
    for sid in ("s0", "s1"):
        window.audio[sid] = SONG
    fake = FakeEngine(window, monkeypatch)
    window.playctl.clicked("s0")
    window.btn_repeat.click()
    window.playctl._repeat_tick(window.engine.playing())   # it plays: seen
    assert window.playctl.repeats("s0") and ("s0", True) in fake.swaps
    return fake


def still_repeating(window, sid):  # noqa: F811
    """Repeat is on (button lit) and loops `sid`, after the player's tick has seen it."""
    window.playctl._repeat_tick(window.engine.playing())
    return (window.playctl.repeat and window.btn_repeat.isChecked()
            and window.playctl.repeats(sid))


@pytest.mark.parametrize("mode", ["restart", "solo", "queue"])
def test_a_click_with_repeat_on_stops_the_song_and_loops_the_new_one(window, board, mode):  # noqa: F811
    window.meta("s1").mode = mode
    window.playctl.clicked("s1")
    assert "s1" in board.voices and "s0" not in board.voices
    assert not window.playctl._queue                     # nothing waits in Up next
    assert board.plays[-1] == ("s1", True) and still_repeating(window, "s1")


def test_play_next_with_repeat_on_plays_now_and_loops(window, board):  # noqa: F811
    assert window.playctl.queue_sound("s1")               # a store row's Play next
    assert "s1" in board.voices and "s0" not in board.voices
    assert not window.playctl._queue
    assert board.plays[-1] == ("s1", True) and still_repeating(window, "s1")


def test_a_web_search_play_with_repeat_on_plays_now_and_loops(window, board):  # noqa: F811
    window.linkbar._play(SONG, 1.0, "Song", "https://www.youtube.com/watch?v=abc")
    assert LINK_ID in board.voices and "s0" not in board.voices
    assert not window.linkbar.up_next()
    assert board.swaps[-1] == (LINK_ID, True) and still_repeating(window, LINK_ID)


def test_a_web_search_play_over_a_repeating_web_song_plays_now(window, board):  # noqa: F811
    window.linkbar._play(SONG, 1.0, "One", "https://www.youtube.com/watch?v=one")
    assert still_repeating(window, LINK_ID)
    n = len(board.plays)
    window.linkbar._play(SONG, 1.0, "Two", "https://www.youtube.com/watch?v=two")
    assert len(board.plays) == n + 1 and board.plays[-1][0] == LINK_ID
    assert not window.linkbar.up_next() and still_repeating(window, LINK_ID)


def test_a_pad_click_over_a_repeating_web_song_loops_the_pad(window, board):  # noqa: F811
    window.linkbar._play(SONG, 1.0, "One", "https://www.youtube.com/watch?v=one")
    window.playctl.clicked("s1")
    assert LINK_ID not in board.voices and board.plays[-1] == ("s1", True)
    assert still_repeating(window, "s1")


def test_stop_all_leaves_repeat_on_and_the_next_song_loops(window, board):  # noqa: F811
    """Repeat is a toggle: only its button turns it off, Stop all only stops the sounds."""
    window.playctl.stop_all()
    assert not board.voices and window.playctl.repeat and window.btn_repeat.isChecked()
    window.playctl.clicked("s1")
    assert board.plays[-1] == ("s1", True) and still_repeating(window, "s1")


def test_the_repeat_button_turns_it_off_and_the_song_ends_at_its_end(window, board):  # noqa: F811
    window.btn_repeat.click()
    assert not window.playctl.repeat and board.swaps[-1] == ("s0", False)


def test_a_sound_played_over_the_repeat_song_plays_once(window, board):  # noqa: F811
    """An airhorn set to Overlap plays over Repeat's song once; the song loops on."""
    window.meta("s1").mode = "overlap"
    window.playctl.clicked("s1")
    assert "s0" in board.voices and board.plays[-1] == ("s1", False)
    assert still_repeating(window, "s0")


# --- Repeat off: Queue and Up next keep waiting for the song playing, as ever

def test_a_queue_pad_still_waits_with_repeat_off(window, board):  # noqa: F811
    window.btn_repeat.click()
    assert not window.playctl.repeat
    window.meta("s1").mode = "queue"
    window.playctl.clicked("s1")
    assert window.playctl._queue == ["s1"] and "s0" in board.voices


def test_a_web_search_play_still_waits_with_repeat_off(window, board):  # noqa: F811
    window.btn_repeat.click()
    window.linkbar._play(SONG, 1.0, "Song", "https://www.youtube.com/watch?v=abc")
    assert window.linkbar.up_next() == ["Song"] and LINK_ID not in board.voices



def test_clicking_song_after_song_with_repeat_on_plays_one_at_a_time(window, board):  # noqa: F811
    """Each new song loops, so the real engine's Solo (which leaves loops alone) would
    stack them: every click must stop the song Repeat was looping."""
    for sid in ("s1", "s0", "s1", "s0"):
        window.playctl.clicked(sid)
        window.playctl._repeat_tick(window.engine.playing())
        assert list(board.voices) == [sid] and board.voices[sid]["loop"]
        assert not window.playctl._queue and still_repeating(window, sid)


def test_a_pad_set_to_loop_keeps_playing_under_a_new_song(window, monkeypatch):  # noqa: F811
    """A pad set to loop (rain, a hum) is a background: with Repeat on, a song started
    over it doesn't stop it."""
    for sid in ("s0", "s1"):
        window.audio[sid] = SONG
    fake = FakeEngine(window, monkeypatch)
    window.meta("s1").loop = True
    window.playctl.clicked("s1")
    window.btn_repeat.click()
    window.playctl._repeat_tick(window.engine.playing())
    window.playctl.clicked("s0")
    assert set(fake.voices) == {"s0", "s1"}
