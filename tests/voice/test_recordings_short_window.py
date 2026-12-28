"""The Voice tab's Recordings never turn a short window into the mini player: the window
keeps room for every tab, showing or not, so their list gives way instead."""
import time

import pytest
from PySide6.QtWidgets import QApplication

from soundboard.sounds.clips.clipshelf import Clip, VoiceClip
from soundboard.ui.rail.tabinfo import TAB_KEYS
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def _settle():
    for _ in range(4):
        QApplication.processEvents()


def _show(w, key):
    w.tabs.setCurrentIndex(TAB_KEYS.index(key))
    _settle()


def _fill(shelf, kind):
    shelf.shelf.clips = [kind(id=f"c{i}", name=f"Take {i}", file=f"c{i}.wav", seconds=3.0,
                              made=time.time() - i, last_used=time.time())
                         for i in range(6)]
    for c in shelf.shelf.clips:   # (Apps tidies away a clip with no file)
        c.path.parent.mkdir(parents=True, exist_ok=True)
        c.path.touch()
    shelf.title.setChecked(True)
    shelf.reload()


@pytest.fixture
def filled(window):  # noqa: F811
    _fill(window.voice.recordings, VoiceClip)
    _fill(window.apps.shelf, Clip)
    window.resize(1008, 900)
    window.show()
    _settle()
    return window


def _hop(w, h):
    """Every tab and back to Sounds, at this height."""
    w.resize(1008, h)
    _settle()
    for key in ("sounds", "voice", "sounds", "apps", "setup", "sounds"):
        _show(w, key)
        assert not w.fitctl.is_mini(), (h, key)
        assert not w.apps.shelf.isHidden(), (h, key)


def test_opening_voice_and_going_back_keeps_the_window(filled):
    w, recs = filled, filled.voice.recordings
    for h in (672, 600, 640, 700, 760):
        _hop(w, h)
        _show(w, "voice")
        assert recs.isVisible() and recs.list.height() >= 72, h
    w.resize(1008, 1000)   # room again: all its rows
    _settle()
    assert recs.list.height() == recs._fit_height


def test_a_tall_dragged_list_and_every_voice_on(filled, monkeypatch):
    w, v = filled, filled.voice
    _show(w, "voice")
    v.recordings.resize_clips(600)
    monkeypatch.setattr(v, "_show_problem", lambda why: None)   # no mic on a test PC
    v.fx._tile["Robot"].click()
    v.ai.b_start.blockSignals(True)   # on without the add-on's helper
    v.ai.b_start.setChecked(True)
    v.ai.b_start.blockSignals(False)
    v.ai.show_picked_row()
    monkeypatch.setattr(v.lang_bar, "_is_on", lambda: True)
    v.lang_bar.show_picked_row(True)
    v._emit_active()
    v._update_bar()
    _settle()
    for h in (640, 672, 720):   # (640: what the three bars need with no recordings)
        _hop(w, h)
    _show(w, "voice")
    assert v.recordings.isVisible()   # it was away only while there was no room
    w.resize(1008, 640)
    _settle()
    assert not w.fitctl.is_mini() and not v.recordings.isVisible()
    w.resize(1008, 900)
    _settle()
    assert v.recordings.isVisible()


def test_too_small_is_still_the_mini_player_and_back(filled):
    w = filled
    w.resize(1008, 300)
    _settle()
    assert w.fitctl.is_mini()
    w.resize(1008, 672)
    _settle()
    assert not w.fitctl.is_mini()
