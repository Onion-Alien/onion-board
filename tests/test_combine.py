"""Combine with another sound: the window that picks, orders and names, and the new sound."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import uicheck
from engine.playback.engine import SR
from soundboard.sounds.clips import combine
from soundboard.sounds.decode import decoding
from soundboard.sounds import library
from soundboard.sounds.library import SoundMeta
from soundboard.features.sounds.editor.combinedialog import CombineSoundsDialog
from test_board_controls import menu_pick
from test_mainwindow import window as main_window  # noqa: F401


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def tone(name: str, hz: float, secs: float, amp: float = 0.3) -> SoundMeta:
    """A library sound of one steady note."""
    t = np.arange(int(secs * SR)) / SR
    x = (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)
    return library.save_clip(np.stack([x, x], 1), name, "#123456")[0]


def heard(x, a: float, b: float) -> tuple[float, float]:
    """(the note, how loud) in seconds a..b of some audio."""
    x = np.asarray(x[int(a * SR):int(b * SR)]).astype(np.float64)[:, 0]
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spec) * SR / len(x)), float(np.sqrt((x ** 2).mean()))


def until(ok, ms: int = 15000):
    for _i in range(ms // 20):
        if ok():
            return
        QTest.qWait(20)
    raise AssertionError("it never happened")


def test_plays_them_in_order_as_their_pads_do(app_dir):
    a, b, c = tone("A", 440, 1.0), tone("B", 880, 1.0), tone("C", 1760, 2.0)
    c.fx = {"start": 0.5, "end": 1.5}   # trimmed: one second of it
    b.fade_in = 0.5
    meta, data = combine.combine([combine.Part(c, 1.0), combine.Part(a, 0.5),
                                  combine.Part(b, 1.0)], "All three", "#abcdef")
    assert abs(len(data) / SR - 3.0) < 0.02 and abs(meta.duration - 3.0) < 0.02
    (n1, l1), (n2, l2), (n3, l3) = heard(data, .1, .9), heard(data, 1.1, 1.9), heard(data, 2.6, 2.9)
    assert [round(n / 20) for n in (n1, n2, n3)] == [88, 22, 44]
    assert l2 / l1 == pytest.approx(0.5, abs=0.03) and l3 / l1 == pytest.approx(1.0, abs=0.05)
    assert heard(data, 2.0, 2.1)[1] < l3 * 0.3   # (its fade in)
    assert meta.name == "All three" and meta.fx == {} and not meta.hotkey
    assert Path(meta.file).is_file() and abs(sf.info(meta.file).duration - 3.0) < 0.1
    assert all(Path(m.file).is_file() for m in (a, b, c))


def test_a_loud_gain_never_distorts(app_dir):
    a, b = tone("A", 440, 1.0, 0.9), tone("B", 880, 1.0, 0.2)
    _meta, data = combine.combine([combine.Part(a, 1.0), combine.Part(b, 4.0)], "x", "#abcdef")
    assert np.abs(np.asarray(data).astype(np.int32)).max() < 32000
    assert heard(data, .1, .9)[1] / heard(data, 1.1, 1.9)[1] == pytest.approx(0.9 / 0.8, abs=.05)


def test_long_sounds_join_too(app_dir):
    a, b = tone("A", 440, 40.0), tone("B", 880, 20.0)
    meta, data = combine.combine([combine.Part(a, 1.0), combine.Part(b, 1.0)], "Long", "#abcdef")
    assert abs(len(data) / SR - 60) < 0.1 and abs(meta.duration - 60) < 0.1
    for at, hz in ((20, 440), (39, 440), (41, 880), (59, 880)):
        assert heard(data, at, at + 0.5)[0] == pytest.approx(hz, abs=4)


def test_over_two_hours_is_refused_and_leaves_no_file(app_dir, monkeypatch):
    a, b = tone("A", 440, 2.0), tone("B", 880, 2.0)
    monkeypatch.setattr(decoding, "MAX_SECONDS", 3)
    before = set(library.SOUNDS_DIR.rglob("*.*"))
    with pytest.raises(ValueError, match="2 hours"):
        combine.combine([combine.Part(a, 1.0), combine.Part(b, 1.0)], "x", "#abcdef")
    assert set(library.SOUNDS_DIR.rglob("*.*")) == before


def test_the_window_picks_orders_and_names(window, qapp):
    sounds = [SoundMeta(id=f"c{i}", name=n, file="") for i, n in
              enumerate(("Airhorn", "Bruh", "A very long name that can't fit in half a window",
                         *(f"Sound {k}" for k in range(20))))]
    window.resize(800, 600)
    window.show()
    d = CombineSoundsDialog(window, sounds, "c1")
    d.show()
    qapp.processEvents()
    assert d.ids() == ["c1"] and not d.yes_btn.isEnabled()   # one sound: nothing to combine
    for word in ("airhorn", "very long", "sound 19"):
        d.ticks.search.setText(word)
        QTest.keyClick(d.ticks.search, Qt.Key.Key_Return)
    assert d.ids() == ["c1", "c0", "c2", "c22"] and d.yes_btn.isEnabled()
    assert d.name.text().startswith("Bruh + Airhorn + ") and len(d.name.text()) <= 40
    QTest.mouseClick(d._rows[1].up, Qt.MouseButton.LeftButton)
    assert d.ids()[:2] == ["c0", "c1"] and not d._rows[0].up.isEnabled()
    QTest.mouseClick(d._rows[0].down, Qt.MouseButton.LeftButton)
    QTest.mouseClick(d._rows[1].down, Qt.MouseButton.LeftButton)
    assert d.ids() == ["c1", "c2", "c0", "c22"]
    d.name.selectAll()
    QTest.keyClicks(d.name, "My mix")
    QTest.mouseClick(d._rows[3].drop, Qt.MouseButton.LeftButton)
    assert d.ids() == ["c1", "c2", "c0"] == [i for i in d.ids() if i in d.ticks.ids()]
    assert qapp.focusWidget() is d._rows[2].drop   # (not on to Cancel)
    assert d.name.text() == "My mix"   # (typed: the picks don't change it any more)
    qapp.processEvents()
    uicheck.assert_breathing_room(d)
    d.name.clear()
    assert not d.yes_btn.isEnabled()
    d.name.setText("My mix")
    QTest.mouseClick(d.name, Qt.MouseButton.LeftButton)
    QTest.keyClick(d.name, Qt.Key.Key_Return)
    assert d.result() == d.DialogCode.Accepted


def test_combining_adds_a_pad_next_to_the_one_clicked(window):
    w = window
    for m in (a := tone("One", 440, 0.5), b := tone("Two", 880, 0.5)):
        w.soundctl.add_to_board(m)
    w.soundctl.combine([b.id, a.id], "Two then one", a.id)
    until(lambda: any(m.name == "Two then one" for m in w.cfg.sounds))
    i = [m.id for m in w.cfg.sounds].index(a.id)
    new = w.cfg.sounds[i + 1]
    assert new.name == "Two then one" and new.id in w.pads and new.id in w.audio
    assert new.duration == pytest.approx(1.0, abs=0.02)


def test_a_sound_whose_file_is_gone_says_so(window, monkeypatch):
    w, told = window, []
    monkeypatch.setattr(type(w), "tell", lambda self, title, text, kind, *a, **k:
                        told.append((title, kind)))
    for m in (a := tone("One", 440, 0.5), SoundMeta(id="gone", name="Gone", file="C:/no/such.mp3")):
        w.soundctl.add_to_board(m)
    n = len(w.cfg.sounds)
    w.soundctl.combine([a.id, "gone"], "x", a.id)
    until(lambda: told)
    assert told == [("Couldn't combine the sounds", "error")] and len(w.cfg.sounds) == n


def test_the_pad_menu_offers_it_once_there_are_two_sounds(window, monkeypatch):
    w, asked = window, []
    monkeypatch.setattr(type(w.soundctl), "ask_combine", lambda self, sid: asked.append(sid))
    a, b = tone("One", 440, 0.2), tone("Two", 880, 0.2)
    w.cfg.sounds.clear()
    w.soundctl.add_to_board(a)
    w.soundctl.add_to_board(b)
    menu_pick(monkeypatch, ["Combine with another sound"])
    w.padctl.pad_menu(a.id, None)
    assert asked == [a.id]
    w.cfg.sounds.remove(b)
    monkeypatch.setattr(type(w.editctl), "duplicate_sound", lambda self, sid: None)
    shown = menu_pick(monkeypatch, ["Duplicate"])
    w.padctl.pad_menu(a.id, None)
    assert "Combine with another sound" not in shown
