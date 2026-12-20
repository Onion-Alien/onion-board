"""A sound pressed while it's still being read in (asleep after Release RAM, a long
one in Save space mode, or the board still loading at start): what stops it before
it's in keeps it from starting once it is, the press isn't lost, ▶ starts from where
the seek bar was dragged to, and a press that plays nothing isn't counted as a play.
Offscreen, fake devices."""
import os
import numpy as np
import pytest

from soundboard.features.triggers.triggershost import BoardHost
from soundboard.features.sounds.editor import editcontrol

import test_mainwindow

window = test_mainwindow.window   # the real MainWindow fixture


def _data():
    return np.zeros((100, 2), np.float32)


@pytest.fixture
def played(window, monkeypatch):
    """engine.play recorded (sid, start) instead of played."""
    out = []

    def play(sid, *a, **k):
        out.append((sid, k.get("start", 0.0)))
        return object()
    monkeypatch.setattr(window.engine, "play", play)
    return out


@pytest.fixture
def asleep(window, monkeypatch):
    """s0 asleep (Release RAM); a wake is recorded, the read in done by _load()."""
    woke = []

    def wake(sid):
        if sid not in window.cachectl.sleeping:
            return False
        window.cachectl.sleeping.discard(sid)
        woke.append(sid)
        return True
    monkeypatch.setattr(window.cachectl, "wake", wake)
    window.audio.pop("s0", None)
    window.cachectl.sleeping.add("s0")
    return woke


def _load(window, sid="s0"):
    window.soundctl.on_loaded(sid, _data(), "")


def test_a_hold_key_let_go_before_its_sound_is_in_doesnt_start_it(window, played, asleep):
    window.meta("s0").hold = True
    window.meta("s0").loop = True
    window.playctl.play("s0")
    window.hkctl.on_hotkey_released("s0")
    _load(window)
    assert played == []


def test_api_stop_of_a_sound_being_read_in(window, played, asleep):
    from soundboard.control.api import remotedispatch
    window.playctl.play("s0")
    code, _body = remotedispatch.dispatch(window, "stop", {"id": "s0"})
    assert code == 200
    _load(window)
    assert played == []


def test_a_trigger_stopped_before_its_sound_is_in(window, played, asleep):
    host = BoardHost(window)
    assert host.play("s0", tag="t1")
    host.stop_tag("t1")
    _load(window)
    assert played == []


def test_a_toggle_pads_second_press_while_its_read_in_keeps_it_off(window, played, asleep):
    window.meta("s0").mode = "toggle"
    window.playctl.play("s0")
    window.playctl.play("s0")
    _load(window)
    assert played == []
    window.playctl.play("s0")   # a third press: on again
    assert played == [("s0", 0.0)]


def test_stop_button_on_a_sound_being_read_in(window, played, asleep):
    window.playctl.play("s0")
    window.playctl._stop_sound("s0")
    _load(window)
    assert played == []


def test_a_press_still_plays_when_nothing_stopped_it(window, played, asleep):
    window.playctl.play("s0")
    assert asleep == ["s0"]
    _load(window)
    assert played == [("s0", 0.0)]


def test_a_press_before_the_start_up_load_reached_it_wakes_it(window, played, monkeypatch):
    """Save space: a long sound pressed while the board still loads is left asleep by
    the load; the press read it in all the same."""
    woke = []

    def wake(sid):
        if sid not in window.cachectl.sleeping:
            return False
        window.cachectl.sleeping.discard(sid)
        woke.append(sid)
        return True
    monkeypatch.setattr(window.cachectl, "wake", wake)
    window.audio.pop("s0", None)
    window.audio.pop("s1", None)
    window.soundctl._loading.add("s0")
    window.playctl.play("s0")   # (still loading: wanted once it's in)
    window.cachectl.on_slept("s0")
    assert woke == ["s0"] and "s0" not in window.soundctl._loading
    window.cachectl.on_slept("s1")   # not pressed: stays asleep
    assert woke == ["s0"]


def test_edit_sound_reads_an_asleep_sound_in(window, asleep):
    d = window.editctl.edit("s0")
    try:
        assert asleep == ["s0"]
    finally:
        d.close()


def test_a_press_that_plays_nothing_isnt_counted(window, monkeypatch):
    monkeypatch.setattr(window.engine, "play", lambda *a, **k: None)   # a toggle's stop
    window.audio["s0"] = _data()   # loaded
    m = window.meta("s0")
    before = m.plays
    window.playctl.play("s0")
    assert m.plays == before
    monkeypatch.setattr(window.engine, "play", lambda *a, **k: object())
    window.playctl.play("s0")
    assert m.plays == before + 1


def test_play_button_after_a_seek_on_an_asleep_sound_starts_there(window, played, asleep):
    window.playctl.select("s0")
    window.start_frac = 0.5   # the seek bar dragged to the middle while it's stopped
    window.playctl.toggle_play_pause()
    assert played == []
    _load(window)
    assert played == [("s0", 0.5)]


@pytest.mark.skipif(os.name != "nt", reason="Explorer is Windows only")
def test_open_file_location_runs_explorer_by_its_full_path(window, monkeypatch):
    ran = []
    monkeypatch.setattr(editcontrol.subprocess, "Popen", lambda args, *a, **k: ran.append(args))
    window.editctl.show_sound_file("s0")
    exe = ran[0][0]
    assert os.path.isabs(exe) and exe.lower().endswith("\\explorer.exe")
    assert os.path.isfile(exe)
