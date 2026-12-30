"""Settings' Fade between songs in the whole app, on the real engine: a non-stop autoplay
(shuffled, in order), Up next's sounds and a web search's songs, what comes out measured."""
import numpy as np
import pytest
from PySide6.QtWidgets import QComboBox

from autoplay_board import board  # noqa: F401
from engine.playback.enginedevices import LaneOut
from engine.playback.engine import SR
from enginemix import mix
from soundboard.core.reports import usage
from soundboard.features.autoplay.model import Autoplay
from soundboard.sounds.library import Config
from soundboard.sounds.linkids import PLAY_ID

pytestmark = pytest.mark.parametrize("board", ["native"], indirect=True)
TICK = 5   # blocks of 10 ms between two ticks
SIDS = ("s0", "s1", "s2")   # 6 s each here


def tone(freq, seconds=6.0):
    t = np.arange(int(seconds * SR)) / SR
    x = (np.sin(2 * np.pi * freq * t) * 0.3 * 32767).astype(np.int16)
    return np.stack([x, x], 1)


@pytest.fixture
def app(board, monkeypatch):  # noqa: F811
    """The board heard on one output, its first three sounds 6 s tones of their own."""
    e = board.engine
    e.main_stream = LaneOut()
    e.names["main"] = "send"
    e.limiter_on = e.send_mono = False
    board.used = []
    monkeypatch.setattr(usage, "used", board.used.append)
    for sid, freq in zip(SIDS, (440, 660, 880)):
        board.audio[sid] = tone(freq)
        board.meta(sid).level_gain = 1.0
    board.set_option("song_fade", 2.0)
    return board


def run(w, seconds, until=None):
    """The app's ticks and the engine's blocks, `seconds` of sound (or until `until()`)."""
    out = []
    clock = w.autoplay.run
    for _ in range(int(seconds * 100 / TICK)):
        for _i in range(TICK):
            out.append(mix(w.engine, "main", np.zeros((480, 2), np.float32), 480)[:, 0].copy())
        clock._last -= TICK / 100   # (this long has gone by for the autoplays)
        if clock.running():
            clock.tick()
        w.tickctl.tick()
        if until is not None and until():
            break
    return np.concatenate(out)


def loudness(y, ms=50):
    """Its level every `ms`."""
    n = int(SR * ms / 1000)
    return np.sqrt((y[:len(y) // n * n].reshape(-1, n) ** 2).mean(1))


def fading(w):
    return [v.sid for v in w.engine.voices if v.into is not None]


def even(y):
    """As loud all the way: no gap, no jump."""
    lv = loudness(y)
    return lv.min() > 0.9 * np.median(lv) and lv.max() < 1.12 * np.median(lv)


def autoplay(w, **kw):
    a = Autoplay("Songs", when="nonstop", ids=list(SIDS))
    for k, v in kw.items():
        setattr(a, k, v)
    w.autoplay.add(a)
    w.autoplay.run.start(a)
    run(w, 3, until=lambda: a.heard)
    return a


@pytest.mark.parametrize("order", ["shuffle", "order"])
def test_a_nonstop_autoplay_fades_from_song_to_song(app, order):
    a = autoplay(app, order=order)
    seen, y = [a.now], []
    for _ in range(3):
        was = a.now
        y.append(run(app, 6.5, until=lambda was=was: a.now != was))
        seen.append(a.now)
        assert fading(app) == [was] and set(app.engine.playing()) == {a.now}
    y.append(run(app, 2.0))
    assert even(np.concatenate(y)[SR // 10:])
    assert set(seen[:3]) == set(SIDS) and a.played == 4 and a.running
    assert app.used.count("song-fade") == 3 and app.used.count("autoplay-played") == 4


def test_off_or_a_real_pause_never_overlaps(app):
    app.set_option("song_fade", 0.0)
    a = autoplay(app)
    run(app, 6.2, until=lambda: a.played > 1)
    assert not fading(app)
    app.autoplay.run.stop(a)
    app.set_option("song_fade", 2.0)
    b = Autoplay("Songs", when="same", gap=1, ids=list(SIDS))
    app.autoplay.add(b)
    app.autoplay.run.start(b)
    app.autoplay.run.next_now(b)
    assert b.now
    y = run(app, 7)
    assert b.now == "" and not fading(app) and loudness(y)[-1] == 0
    assert "song-fade" not in app.used


def test_its_sound_limit_and_rules_end_it_unfaded(app):
    a = autoplay(app, rules={"busy": "wait", "count": 1})
    y = run(app, 5.5)
    assert not fading(app) and loudness(y[SR // 2:]).min() > 0.1
    run(app, 1)
    assert not a.running


def test_skip_and_stop_in_the_middle_of_a_fade(app):
    a = autoplay(app)
    was = a.now
    run(app, 6, until=lambda: a.now != was)
    run(app, 0.5)
    assert fading(app)
    app.autoplay.run.next_now(a)
    run(app, 0.1)
    assert not fading(app) and len(app.engine.voices) == 1   # only the one skipped to
    was = a.now
    run(app, 6, until=lambda: a.now != was)
    run(app, 0.5)
    app.playctl.stop_all()
    assert np.all(run(app, 0.3)[SR // 10:] == 0) and not app.engine.voices


def test_a_next_sound_that_isnt_in_or_cant_play_waits_for_the_end(app):
    a = autoplay(app, order="order")
    late = app.audio.pop("s1")
    y = run(app, 5.2)
    assert a.now == "s0" and not fading(app)   # still being read in
    app.audio["s1"] = late
    y = np.concatenate([y, run(app, 0.3)])
    assert a.now == "s1" and fading(app) == ["s0"]   # in time for a shorter one
    y = np.concatenate([y, run(app, 2)])
    assert even(y[SR // 10:])
    real, app.playctl.play_auto = app.playctl.play_auto, lambda *_a, **_k: "no"
    run(app, 3.2)
    assert a.now == "s1" and a.no_fade == "s1" and "s1" in app.engine.playing()
    app.playctl.play_auto = real
    run(app, 4, until=lambda: a.now == "s2" and a.heard)
    assert a.now == "s2" and not fading(app)


def test_up_next_fades_each_song_into_the_next(app):
    for sid in SIDS:
        app.playctl.queue_sound(sid)
    y = [run(app, 6.5, until=lambda: "s1" in app.engine.playing())]
    assert fading(app) == ["s0"] and app.current == "s1" and app.playctl._queue == ["s2"]
    y.append(run(app, 6.5, until=lambda: "s2" in app.engine.playing()))
    y.append(run(app, 3))
    assert even(np.concatenate(y)[SR // 10:]) and app.used.count("song-fade") == 2
    app.playctl.stop_all()
    # ⏭ goes to the next one at once, as ever
    app.playctl.queue_sound("s0")
    app.playctl.queue_sound("s1")
    run(app, 1)
    app.playctl.skip_next()
    run(app, 0.1)
    assert not fading(app) and [v.sid for v in app.engine.voices] == ["s1"]


def test_pausing_the_player_holds_both(app):
    app.playctl.queue_sound("s0")
    app.playctl.queue_sound("s1")
    run(app, 6.5, until=lambda: "s1" in app.engine.playing())
    run(app, 0.5)
    app.playctl.toggle_play_pause()
    assert np.all(run(app, 3)[SR // 10:] == 0) and fading(app) == ["s0"]
    app.playctl.toggle_play_pause()
    assert even(run(app, 2)[SR // 10:]) and not fading(app)


def test_repeat_never_fades_into_the_next(app):
    app.playctl.set_repeat(True)
    app.playctl.queue_sound("s0")
    app.playctl._queue.append("s1")
    y = run(app, 9)
    assert set(app.engine.playing()) == {"s0"} and not fading(app)
    assert even(y[SR // 10:]) and app.playctl._queue == ["s1"]


def test_web_songs_fade_too_and_the_last_one_leaves_the_player(app):
    bar = app.linkbar
    bar._start_playing(tone(440), 1.0, "One", "https://example.com/1")
    bar._up_next.append(("Two", tone(660), 1.0, "https://example.com/2"))
    y = [run(app, 6.5, until=lambda: not bar.up_next())]
    assert fading(app) == [PLAY_ID] and app.meta(PLAY_ID).name == "Two"
    y.append(run(app, 2.5))
    app.playctl.queue_sound("s0")
    y.append(run(app, 6.5, until=lambda: "s0" in app.engine.playing()))
    assert fading(app) == [PLAY_ID] and app.current == "s0"
    y.append(run(app, 2.5))
    assert even(np.concatenate(y)[SR // 10:]) and PLAY_ID not in app.audio


def test_the_setting(app):
    box = next(b for b in app.setctl.open_settings("general").findChildren(QComboBox)
               if b.accessibleName() == "Fade between songs")
    assert [box.itemData(i) for i in range(box.count())] == [0, 2, 4, 6, 8, 12]
    assert box.currentData() == 2.0
    box.setCurrentIndex(box.findData(6.0))
    assert app.cfg.song_fade == 6.0
    assert Config().song_fade == 0.0 == Config.from_raw({}).song_fade
    assert Config.from_raw({"song_fade": 99}).song_fade == 12.0
    assert Config.from_raw({"song_fade": "x"}).song_fade == 0.0
