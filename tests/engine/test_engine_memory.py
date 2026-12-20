"""The engine mustn't keep audio alive that nothing else holds: an effects preview, a
link's Play once, a TTS clip. The library holds its own sounds, so those stay cached."""
import gc
import weakref

import numpy as np

from soundboard.core.runtime import uigc
from engine.playback import nativeengine
from engine.playback.engine import SR, Engine
from tests.engine.test_engine import FakeStream
from enginemix import block


def _engine(rate=SR):
    e = Engine()
    e.mon_stream = FakeStream()
    e.names["mon"] = "fake mon"
    e.rates["mon"] = rate
    return e


def _song(seconds=2.0):
    t = np.arange(int(seconds * SR)) / SR
    x = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    return np.stack([x, x], 1)


def _finish(e):
    e.stop_all()
    for _ in range(5):   # (the headphones play on: the lane lets go once the stop is played)
        block(e, "mon")
    with e.lock:
        e.voices = ()


def test_effects_preview_audio_is_freed_after_it_stops(monkeypatch):
    monkeypatch.setattr(nativeengine, "PREVIEW_IDLE_S", 0.0)   # (a preview is kept 1 s)
    for rate in (SR, 44100):
        e = _engine(rate)
        data = _song()
        dead = weakref.ref(data)
        assert e.play("pad1~fx:preview", data, 1.0, preview=True) is not None
        e.data_for("pad1~fx:preview", data, rate)
        assert "pad1~fx" in e._shares
        _finish(e)
        del data
        for _ in range(2):   # unloaded, then let go of once every lane has (a block later)
            e.native._reap(force=True)
            for lane in nativeengine.LANES.values():
                e.native.render(lane, 480)
        e.native._reap(force=True)
        uigc.let_go()
        gc.collect()
        e.playing()   # the UI's poll sweeps what died
        assert dead() is None, rate
        assert "pad1~fx" not in e._shares
        assert not e._cache and e._cache_bytes == 0


def _played_long_ago(e, seconds=2.0):
    """Every sound's last press moved `seconds` back (its preview's short wait is over)."""
    for ent in e.native._sounds.values():
        ent[2] -= seconds


def _played_and_stopped(preview):
    e = _engine()
    data = _song()
    dead = weakref.ref(data)
    assert e.play("pad1", data, 1.0, preview=preview) is not None
    for _ in range(3):
        block(e, "mon")
    _finish(e)
    _played_long_ago(e)
    e.native._reap(force=True)          # one look, IDLE_S left at 30 s
    return e, data, dead


def test_a_finished_preview_is_unloaded_at_the_next_look():
    e, data, dead = _played_and_stopped(preview=True)
    assert [ent[2] for ent in e.native._sounds.values()] == [-1.0]   # asked to go
    del data
    for lane in nativeengine.LANES.values():
        e.native.render(lane, 480)       # each lane lets go of it
    e.native._reap(force=True)
    uigc.let_go()
    gc.collect()
    e.playing()
    assert e.native.held() == 0 and dead() is None


def test_a_pad_played_the_same_way_stays_for_its_idle_time():
    e, data, dead = _played_and_stopped(preview=False)
    for lane in nativeengine.LANES.values():
        e.native.render(lane, 480)
    e.native._reap(force=True)
    assert e.native.held() == 1 and [ent[2] >= 0 for ent in e.native._sounds.values()] == [True]
    assert dead() is data


def test_library_sounds_stay_cached_while_the_library_holds_them():
    e = _engine(44100)
    data = _song()
    e.prepare("pad1", data)
    shares = e._shares["pad1"][2]
    gc.collect()
    e.playing()
    assert e.cut_shares("pad1", data) is shares


def test_forget_drops_the_sounds_effects_preview_too():
    e = _engine(44100)
    pad, fx = _song(), _song() * 0.5
    e.prepare("pad1", pad)
    e.cut_shares("pad1~fx", fx)
    e.data_for("pad1~fx:preview", fx, 44100)
    e.forget("pad1")
    assert not e._shares and not e._cache and e._cache_bytes == 0


def _mapped_song(tmp_path, seconds=2.0, name="song"):
    i16 = (_song(seconds) * 32767).astype(np.int16)
    path = tmp_path / f"{name}.npy"   # Windows: a mapped file can't be replaced
    np.save(path, i16)
    return np.asarray(np.load(path, mmap_mode="r"))


def test_a_long_song_on_disk_is_not_copied_into_ram_at_load(tmp_path):
    for rate in (SR, 44100):
        e = _engine(rate)
        song = _mapped_song(tmp_path, name=f"song{rate}")
        e.prepare("song", song)
        assert "song" in e._shares          # cut shares still worked out once
        assert not e._cache and e._cache_bytes == 0, rate


def test_every_press_plays_the_song_from_disk_with_no_copy(tmp_path):
    """The lanes play at 48 kHz and the device converts: a 44.1 kHz headset's copy
    would only sit in RAM."""
    e = _engine(44100)
    song = _mapped_song(tmp_path)
    e.prepare("song", song)
    for _ in range(2):
        v = e.play("song", song, 1.0)
        assert v.data["mon"] is song   # reads the source
        _finish(e)
    assert e._cached("song", song, 44100, SR) is None and e._cache_bytes == 0


def test_the_native_engine_keeps_no_copies_at_another_rate():
    """The lanes play every sound at 48 kHz (the device resamples): a 44.1 kHz headset's
    copy of each song would only sit in RAM."""
    e = _engine(44100)
    data = _song()
    e.prepare("pad1", data)
    assert e._cached("pad1", data, 44100, 48000) is None and e._cache_bytes == 0
    assert e.copy_plays(48000) and not e.copy_plays(44100)
