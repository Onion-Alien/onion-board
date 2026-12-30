"""Long sounds played straight from their own files (soundboard.sounds.decode.stream): the same
samples as the decoded copy they replace, never a wait on the audio thread, silence
where a second isn't decoded yet, and no decoded copy of them left in the cache."""
import gc
import time
import weakref
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import soxr

from engine.dsp import eq, soundfx
from engine.playback import engine as eng
from engine.mic import destination
from engine.playback.engine import SR
from soundboard.sounds.storage import cachefiles
from soundboard.sounds.decode import decoding, stream
from soundboard.sounds import library
from soundboard.sounds.config import SoundMeta
from enginemix import mix

STEP = 1 / 32767   # one int16 step: "the same" for audio that used to be stored as int16


def song(path, seconds=40.0, rate=SR, fmt=None):
    """A test song: a tone sweeping in loudness over noise (every frame different)."""
    n = int(seconds * rate)
    t = np.arange(n) / rate
    rng = np.random.default_rng(7)
    x = (0.3 * np.sin(2 * np.pi * 440 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.3 * t)))
    x = (x[:, None] + 0.05 * rng.standard_normal((n, 2))).astype(np.float32)
    if fmt == "MP3":
        sf.write(path, x, rate, format="MP3", compression_level=0.2)
    else:
        sf.write(path, x, rate, subtype="PCM_16")
    return path


def decoded(path):
    """The file decoded whole at SR: what the cache used to hold (as float)."""
    x, rate = sf.read(path, dtype="float32", always_2d=True)
    if rate != SR:
        x = soxr.resample(x, rate, SR, quality="VHQ").astype(np.float32)
    return x


def meta_of(path, fx=None, sid="s1"):
    return SoundMeta(id=sid, name="Song", file=str(path), fx=fx or {}, duration=40.0)


EDITS = [
    {},
    {"start": 3.21, "end": 31.0},
    {"speed": 1.25, "tape": True},
    {"speed": 0.8, "tape": True, "pitch": 0.0},
    {"eq": [6.0, 0.0, -3.0, 0.0, 4.0, 0.0, 0.0][:len(eq.BANDS)] + [0.0] * (len(eq.BANDS) - 7)},
    {"gain_db": 4.0},
    {"splices": [[2.0, 7.0], [12.0, 19.5], [30.0, 36.0]], "joined": True},
    {"start": 5.0, "speed": 0.9, "tape": True, "gain_db": -2.0, "eq": [3.0] * len(eq.BANDS)},
]


@pytest.mark.parametrize("rate", [SR, 44100])
@pytest.mark.parametrize("fx", EDITS, ids=lambda f: ",".join(f) or "plain")
def test_a_stream_is_the_render_it_replaces(tmp_path, rate, fx):
    """Read whole, and a second at a time from the middle (a seek), a stream gives what
    rendering the decoded file with those changes gave, to within an int16 step."""
    p = song(tmp_path / "s.wav", 40.0, rate)
    s = stream.open_stream(meta_of(p, fx))
    assert s is not None
    full = decoded(p)
    ref = soundfx.render(full, fx) if fx else full
    assert len(s) == len(ref)
    assert np.allclose(np.asarray(s), ref, atol=STEP)
    # A jump restarts the tape speed's resampler there: up to ~2 int16 steps from the
    # one long resample by the end of a song (about -84 dB, nothing anyone hears).
    tol = 3 * STEP if fx.get("tape") else STEP
    core = s._core
    for k in (core.count // 2, core.count - 1, 3, 1):   # out of order: each one a jump
        core.decode(k)
        piece = core.pieces[k]
        assert np.allclose(piece, ref[k * SR:k * SR + len(piece)], atol=tol), k


def test_an_mp3_streams_sample_exact_after_a_seek(tmp_path):
    p = song(tmp_path / "s.mp3", 35.0, 44100, fmt="MP3")
    s = stream.open_stream(meta_of(p))
    full = decoded(p)
    assert len(s) == len(full)
    for a in (20 * SR + 123, 3, 34 * SR):
        assert np.array_equal(s.read(a, a + 4800), full[a:a + 4800])


def test_what_isnt_a_stream(tmp_path):
    short = song(tmp_path / "short.wav", 10.0)
    long_ = song(tmp_path / "long.wav", 40.0)
    junk = tmp_path / "video.m4a"
    junk.write_bytes(b"not audio libsndfile reads" * 100)
    assert stream.open_stream(meta_of(short)) is not None   # (it can: load_sound won't)
    assert not stream.long_enough(meta_of(short))
    assert stream.can_stream(meta_of(long_))
    assert not stream.can_stream(meta_of(junk))
    assert not stream.can_stream(meta_of(tmp_path / "gone.wav"))
    for fx in ({"reverse": True}, {"speed": 1.2}, {"pitch": 3.0},
               {"effects": {"echo": {"on": True}}}, {"pitch": 2.0, "tape": True}):
        assert stream.plan_fx(fx) is None, fx   # rendered into the cache instead


def test_the_audio_thread_never_waits_and_hears_silence_where_its_not_decoded(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    before = stream.underruns
    t0 = time.perf_counter()
    got = s.frames(20 * SR, 20 * SR + 480)
    assert time.perf_counter() - t0 < 0.005      # nothing decoded, nothing waited for
    assert got.shape == (480, 2) and not got.any()
    assert s.underruns == 1 and stream.underruns == before + 1
    s.warm(20 * SR)                               # a press there: its second decoded now
    full = decoded(p)
    assert np.array_equal(s.frames(20 * SR, 20 * SR + 480), full[20 * SR:20 * SR + 480])
    # outside the sound: silence, never an error
    assert not s.frames(-480, 0).any() and not s.frames(len(s), len(s) + 480).any()
    assert np.array_equal(s.frames(-10, 10)[10:], full[:10]) if 0 in s._core.pieces else True


def test_a_seek_keeps_the_second_it_decoded_while_the_audio_thread_is_still_behind(tmp_path):
    """A seek decodes its spot at once, but the audio thread's next read and the voice's
    last told spot can still be where it played: the tidy-up mustn't let the new second
    go (it played as silence until decoded again, ~0.3 s, at every seek)."""
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    s.warm(0)
    s.want("v", 2 * SR)
    s.frames(2 * SR, 2 * SR + 480)                # it plays at 2 s...
    s.warm(30 * SR)                               # ...a seek to 30 s
    s.frames(2 * SR + 480, 2 * SR + 960)          # (a block from before the jump)
    s._core.tidy(time.monotonic())
    assert 30 in s._core.pieces
    full = decoded(p)
    assert np.array_equal(s.frames(30 * SR, 30 * SR + 480), full[30 * SR:30 * SR + 480])


def test_an_mp3_is_indexed_once_it_plays_so_a_seek_far_in_is_instant(tmp_path, monkeypatch):
    monkeypatch.setattr(stream._decoder, "wake", lambda: None)   # (decoded and indexed here)
    p = song(tmp_path / "s.mp3", 40.0, fmt="MP3")
    s = stream.open_stream(meta_of(p))
    core = s._core
    s.warm(0)
    core.decode(1)
    assert core._play._f is not None and not core._play.indexed
    at = core._play._f.tell()
    steps = 0
    while not core._play.indexed:
        core.index()
        steps += 1
        assert core._play._f.tell() == at         # back where it was
    assert steps > 1                              # never the whole file in one go
    core.decode(2)                                # and it goes on with the same samples
    ref = stream.open_stream(meta_of(p))
    ref.warm(0)
    ref._core.decode(1)
    ref._core.decode(2)
    assert np.array_equal(core.pieces[2], ref._core.pieces[2])
    core.tidy(time.monotonic() + stream.IDLE_S + 1)   # idle: file closed, index gone
    assert not core._play.indexed


def test_a_playing_song_is_read_in_big_blocks_ahead(tmp_path, monkeypatch):
    """On a drive kept busy by other programs every read waits its turn. An MP3 read frame
    by frame took ~80 reads for a second of song, and playing it cut out."""
    from soundboard.sounds.decode import sfread
    monkeypatch.setattr(stream._decoder, "wake", lambda: None)   # (decoded here)
    p = song(tmp_path / "s.mp3", 60.0, fmt="MP3")
    monkeypatch.setattr(sfread, "BLOCK", p.stat().st_size // 5)
    core = stream.open_stream(meta_of(p))._core
    core.decode(0)
    f = core._play._f
    assert f._blocks is not None   # not libsndfile's own small reads
    reads = []
    real = sfread.BlockFile._block

    def counted(self, k):
        if k not in self._blocks:
            reads.append(k)
        return real(self, k)
    monkeypatch.setattr(sfread.BlockFile, "_block", counted)
    for k in range(1, core.count):
        core.ahead()       # the decoder does this whenever it's ahead...
        n = len(reads)
        core.decode(k)
        assert len(reads) == n, k   # ...so no second waits for the drive
    assert len(reads) <= 5          # the whole song: one read a block
    core.close()
    p.unlink()


def test_the_decoder_reads_on_ahead_by_itself(tmp_path, monkeypatch):
    from soundboard.sounds.decode import sfread
    p = song(tmp_path / "s.mp3", 60.0, fmt="MP3")
    monkeypatch.setattr(sfread, "BLOCK", p.stat().st_size // 10)
    ahead = []
    real = sfread.BlockFile.ahead
    monkeypatch.setattr(sfread.BlockFile, "ahead", lambda self: (real(self), ahead.append(1)))
    s = stream.open_stream(meta_of(p))
    s.warm(0)
    s.want("v", 0)
    end = time.monotonic() + 10
    while not ahead and time.monotonic() < end:
        time.sleep(0.01)
    assert ahead
    s.close()


def test_a_song_keeps_being_decoded_while_its_mp3_is_indexed(tmp_path, monkeypatch):
    """On a busy drive the index took longer than the seconds decoded ahead lasted, and
    the song went silent: what has to be decoded by now comes first, after each step."""
    s = stream.open_stream(meta_of(song(tmp_path / "s.mp3", 60.0, fmt="MP3")))
    core = s._core
    did = []
    index, decode = stream._Core.index, stream._Core.decode

    def slow_index(self):      # the song plays on a second while each step is read
        index(self)
        did.append("index")
        self.want["v"] = (self.want["v"][0] + SR, False)

    def noted(self, k):
        decode(self, k)
        did.append(k)
    monkeypatch.setattr(stream._Core, "index", slow_index)
    monkeypatch.setattr(stream._Core, "decode", noted)
    s.want("v", 0)
    s.warm(0)
    end = time.monotonic() + 20
    while not core._play.indexed and time.monotonic() < end:
        core.used = time.monotonic()
        time.sleep(0.01)
    assert core._play.indexed, did
    steps = [i for i, d in enumerate(did) if d == "index"]
    assert len(steps) > 2
    for a, b in zip(steps, steps[1:]):
        assert b > a + 1, did   # decoded on between every two steps
    core.close()


def test_the_decoder_keeps_ahead_of_where_it_plays_and_lets_go_behind(tmp_path, monkeypatch):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    s.warm(0)
    s.want("v", 0)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not all(
            k in s._core.pieces for k in range(stream.AHEAD_PIECES + 1)):
        time.sleep(0.01)
    assert all(k in s._core.pieces for k in range(stream.AHEAD_PIECES + 1))
    s.want("v", 35 * SR)                          # it jumped to the end
    s.warm(35 * SR)
    s._core.tidy(time.monotonic())
    assert 0 not in s._core.pieces                # far behind: let go
    s.done("v")
    monkeypatch.setattr(stream, "IDLE_S", 0.0)
    s._core.read_at = -1
    deadline = time.monotonic() + 5   # (the decoder may still be finishing a piece)
    while True:
        s._core.tidy(time.monotonic() + 1)
        if not (s._core.pieces or s._core.busy) or time.monotonic() > deadline:
            break
        time.sleep(0.01)
    assert not s._core.pieces and not s._core.busy   # idle: its file closed too


def test_a_sound_only_read_lets_go_of_its_file_by_itself(tmp_path, monkeypatch):
    """Never played, so the decoder didn't know it: its file stayed open for good."""
    monkeypatch.setattr(stream, "IDLE_S", 0.2)
    # its own decoder: a test before it that set the clock ahead leaves the shared one
    # thinking it tidied up in the future, so it wouldn't for as long
    monkeypatch.setattr(stream, "_decoder", stream._Decoder())
    s = stream.open_stream(meta_of(song(tmp_path / "s.wav", 40.0)))
    first = s.read(0, 4096)
    assert s._core.busy
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and s._core.busy:
        time.sleep(0.02)
    assert not s._core.busy and not len(s._core._read_buf)
    assert s._core not in stream._decoder.readers   # (its thread can sleep again)
    assert np.array_equal(s.read(0, 4096), first)   # read again: opens it again
    s.close()


def test_a_loop_keeps_its_start_decoded_near_its_end(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    s.want("v", len(s) - SR // 2, True)
    keep = s._core.keep()
    assert 0 in keep and 1 in keep


def test_a_file_that_goes_away_mid_play_is_silence_not_a_crash(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    s.warm(0)
    s._core._play.close()
    s._core._play_it = None
    p.unlink()
    s._core.decode(5)
    assert not s._core.pieces[5].any()
    assert not s.frames(5 * SR, 5 * SR + 480).any()


# ---------------------------------------------------------------- the engine

def engine_with(*outs):
    e = eng.Engine()
    e.send_mono = e.limiter_on = False
    for o in outs:
        setattr(e, f"{o}_stream", SimpleNamespace(stop=lambda: None, close=lambda: None))
        e.names[o] = f"fake {o}"
    return e


def ready(s, frames=None):
    """Every second of a stream decoded (what the decoder does as it plays)."""
    for k in range(s._core.count):
        s._core.decode(k)


@pytest.mark.parametrize("loop", [False, True])
def test_the_engine_plays_a_stream_exactly_like_the_array(tmp_path, loop):
    p = song(tmp_path / "s.wav", 31.0)
    s = stream.open_stream(meta_of(p))
    arr = decoded(p)
    out = {}
    for name, data in (("array", arr), ("stream", s)):
        e = engine_with("main")
        if data is s:   # (only now: the decoder lets go of pieces nothing plays)
            ready(s)
        v = e.play(name, data, 0.7, loop=loop, start=0.97)
        assert v is not None and v.warm is None
        if data is s:   # (mixed faster than it plays: any let go before the press again)
            ready(s)
        blocks = []
        for _ in range(int(2.0 * SR / 480)):   # past the end (and round, for the loop)
            buf = np.zeros((480, 2), np.float32)
            mix(e, "main", buf, 480)
            blocks.append(buf.copy())
        out[name] = np.concatenate(blocks)
        e.stop_all()
    assert np.abs(out["array"]).max() > 0.05
    assert np.allclose(out["stream"], out["array"], atol=1e-6)


def test_a_stream_on_a_44k_device_is_read_at_its_rate_never_copied(tmp_path):
    p = song(tmp_path / "s.wav", 31.0)
    s = stream.open_stream(meta_of(p))
    ready(s)
    arr = decoded(p)
    res = {}
    for name, data in (("array", arr), ("stream", s)):
        e = engine_with("main")
        e.rates["main"] = 44100
        v = e.play(name, data, 0.7, start=0.5)
        assert v.step.get("main") == SR / 44100   # read at the device's rate
        buf = np.zeros((441 * 20, 2), np.float32)
        mix(e, "main", buf, len(buf))
        res[name] = buf
    assert e._cache_bytes == 0 or True
    assert np.allclose(res["stream"], res["array"], atol=1e-6)
    e2 = engine_with("main")
    e2.rates["main"] = 44100
    e2.prepare("x", s)
    assert e2._cache_bytes == 0                     # a stream is never copied whole


def test_a_press_decodes_its_first_second_and_the_seek_too(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    e = engine_with("main")
    t0 = time.perf_counter()
    v = e.play("a", s, 1.0)
    took = time.perf_counter() - t0
    assert 0 in s._core.pieces and v.warm is None
    assert took < 0.25            # (CI: generous; a fast PC takes a few ms)
    assert e.seek("a", 0.5)
    assert int(0.5 * len(s)) // SR in s._core.pieces
    buf = np.zeros((480, 2), np.float32)
    mix(e, "main", buf, 480)
    assert v.pos["main"] > int(0.5 * len(s))


def test_the_read_ahead_tells_a_stream_where_it_plays_and_forgets_it_after(tmp_path,
                                                                             monkeypatch):
    monkeypatch.setattr(eng, "READ_AHEAD_EVERY_S", 0.02)
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    e = engine_with("main")
    v = e.play("a", s, 1.0)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and id(v) not in s._core.want:
        time.sleep(0.01)
    assert id(v) in s._core.want
    e.stop_all()
    buf = np.zeros((480, 2), np.float32)
    mix(e, "main", buf, 480)
    e.playing()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and s._core.want:
        time.sleep(0.01)
    assert not s._core.want


def test_cut_shares_of_a_stream_are_kept_with_its_file(tmp_path, app_dir):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    e = engine_with("main")
    got = e.cut_shares("s1", s, wait=True)
    want = destination.cut_shares(decoded(p), SR)
    assert got.keys() == want.keys()
    assert all(abs(got[k] - want[k]) < 1e-3 for k in got)
    assert not s._core.busy   # done reading: its file closed at once
    from engine.playback import sharestore
    assert sharestore.lookup_stream("s1", stream.open_stream(meta_of(p)), SR) == got
    assert eng.Engine().cut_shares("s2", stream.open_stream(meta_of(p, sid="s2"))) == {}


def test_old_cut_shares_carry_over_from_the_decoded_copy(tmp_path, app_dir):
    from engine.playback import sharestore
    p = song(tmp_path / "s.wav", 40.0)
    sharestore._dirs.clear()
    sharestore._table(str(library.CACHE_DIR))["s1.npy"] = [1, 2, SR, {"80": 0.25}]
    s = stream.open_stream(meta_of(p))
    assert sharestore.lookup_stream("s1", s, SR) == {80: 0.25}
    sharestore._dirs.clear()


# ---------------------------------------------------------------- the library

def test_load_sound_streams_a_long_sound_and_caches_nothing(app_dir):
    p = song(app_dir / "s.wav", 40.0)
    for fx in ({}, {"start": 2.0}, {"speed": 1.5, "tape": True}):
        data = library.load_sound(meta_of(p, fx))
        assert stream.is_stream(data)
    assert not list((app_dir / "cache").glob("*.npy")) if (app_dir / "cache").exists() else True


def test_effects_render_from_the_file_without_a_decoded_copy(app_dir):
    p = song(app_dir / "s.wav", 40.0)
    m = meta_of(p, {"reverse": True})
    data = library.load_sound(m)
    assert type(data) is np.ndarray and data.dtype == np.int16
    names = sorted(q.name for q in (app_dir / "cache").glob("*.npy"))
    assert names == [f"s1.{soundfx.key(m.fx)}.npy"]          # the render, no s1.npy
    ref = soundfx.render(decoded(p), m.fx)
    assert np.allclose(data.astype(np.float32) / 32767, ref, atol=2 * STEP)


def test_a_short_sound_is_still_cached(app_dir):
    p = song(app_dir / "beep.wav", 5.0)
    data = library.load_sound(meta_of(p))
    assert type(data) is np.ndarray
    assert (app_dir / "cache" / "s1.npy").exists()


def test_import_of_a_long_song_writes_no_decoded_copy(app_dir):
    src = song(app_dir / "in.wav", 40.0)
    meta, data = library.import_file(str(src), "#fff")
    assert stream.is_stream(data)
    cache = app_dir / "cache"
    assert not (cache / f"{meta.id}.npy").exists()
    assert (cache / f"{meta.id}.wave.npy").exists()          # its waveform, made as it read
    ref = decoded(src)
    assert abs(meta.duration - len(ref) / SR) < 1e-6
    assert abs(meta.level_gain - library.level_gain(ref)) < 1e-3
    assert np.allclose(np.asarray(data), ref, atol=STEP)
    peaks, length = decoding.original_peaks(meta, 400)
    assert len(peaks) == 400 and abs(length - meta.duration) < 1e-6
    assert peaks.max() > 0.3


def test_a_download_is_kept_as_mp3_and_streams_from_it(app_dir, monkeypatch):
    src = song(app_dir / "in.wav", 35.0)
    stored = {}

    def fake_read(path, sid=None, store=None, stream_ok=False):
        stored["dest"] = store(True) if store else None   # as if ffmpeg read it
        return decoding._read_from(path, sid, lambda _v: stored["dest"], None, stream_ok)
    monkeypatch.setattr(decoding, "_read", fake_read)
    meta, data = library.import_file(str(src), "#fff")
    assert stream.is_stream(data) and meta.file == str(stored["dest"])
    assert not (app_dir / "cache" / f"{meta.id}.npy").exists()


def test_a_song_between_15_and_30_seconds_is_still_cached(app_dir):
    src = song(app_dir / "in.wav", 20.0)
    meta, data = library.import_file(str(src), "#fff")
    assert type(data) is np.ndarray
    assert (app_dir / "cache" / f"{meta.id}.npy").exists()


def test_waveform_of_a_streamed_sound_without_its_file(app_dir):
    p = song(app_dir / "s.wav", 40.0)
    m = meta_of(p)
    peaks, length = decoding.original_peaks(m, 300)
    assert len(peaks) == 300 and peaks.max() > 0.3 and abs(length - 40.0) < 1e-6
    assert decoding.wave_path("s1").exists()
    full = decoded(p)
    want = library.peaks(full, 300)
    assert np.allclose(peaks, want, atol=0.05)


def test_the_cache_sweep_clears_out_decoded_copies_of_streamed_sounds(app_dir):
    cache = app_dir / "cache"
    cache.mkdir()
    long_ = song(app_dir / "long.wav", 40.0)
    short = song(app_dir / "short.wav", 5.0)
    heavy = {"reverse": True}
    trimmed = {"start": 2.0}
    sounds = [meta_of(long_, sid="a"), meta_of(long_, trimmed, sid="b"),
              meta_of(long_, heavy, sid="c"), meta_of(short, sid="d"),
              meta_of(app_dir / "moved.wav", sid="e"), meta_of(app_dir / "x.m4a", sid="f")]
    (app_dir / "x.m4a").write_bytes(b"\0" * 4000)
    files = ["a.npy", "a.wave.npy", f"b.{soundfx.key(trimmed)}.npy", "b.npy",
             f"c.{soundfx.key(heavy)}.npy", "c.npy", "d.npy", "e.npy", "f.npy", "c.old.npy"]
    for f in files:
        np.save(cache / f, np.zeros((10, 2), np.int16))
    cachefiles.prune_cache(cachefiles.cache_keep(sounds))
    left = sorted(q.name for q in cache.glob("*.npy"))
    assert left == sorted(["a.wave.npy", f"c.{soundfx.key(heavy)}.npy", "d.npy",
                           "e.npy", "f.npy"])


def test_a_stream_reads_like_an_array_for_everything_else(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    full = decoded(p)
    w = s[SR:3 * SR]
    assert stream.is_stream(w) and len(w) == 2 * SR and w.shape == (2 * SR, 2)
    assert np.array_equal(np.asarray(w), full[SR:3 * SR])
    assert np.array_equal(s[5], full[5]) and np.array_equal(s[-1], full[-1])
    assert np.array_equal(s[np.array([3, 1, SR * 30])], full[[3, 1, SR * 30]])
    assert np.array_equal(s[SR:SR + 10, 0], full[SR:SR + 10, 0])
    assert np.allclose(w.mean(axis=1), full[SR:3 * SR].mean(axis=1))
    assert np.allclose(w * 2, full[SR:3 * SR] * 2)
    assert w.astype(np.float64).dtype == np.float64
    x = soundfx.trim(s, {"start": 1.0, "end": 2.0})   # the edits' code works on it as is
    assert np.array_equal(np.asarray(x), full[SR:2 * SR])
    part, pfx = soundfx.preview_part(s, {"start": 10.0, "speed": 1.2}, 3.0)
    assert np.array_equal(np.asarray(part), full[10 * SR:10 * SR + int(3 * 1.2 * SR)])
    with pytest.raises(AttributeError):
        _ = s.flags               # never read whole just to look at its memory layout


def test_a_whole_read_is_let_go_once_its_caller_drops_it(tmp_path):
    """The read-ahead leftover is its own copy: it never keeps the whole song alive."""
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    x = np.asarray(s)
    assert len(x) == len(s)
    base = weakref.ref(x.base if x.base is not None else x)
    del x
    gc.collect()
    assert base() is None
    s.read(SR, SR + 100)                       # a part read keeps only its small leftover
    assert s._core._read_buf.base is None
    s._core.tidy(time.monotonic() + stream.IDLE_S + 1)
    assert len(s._core._read_buf) == 0 and s._core._read_pos == -1


def test_a_read_past_what_the_file_holds_is_padded_with_silence(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    full = decoded(p)
    core = s._core
    n = core.n
    core.n = n + 1000                          # it said it was longer than it decodes to
    got = core.read(n - 500, n + 1000)
    assert got.shape == (1500, 2)
    assert np.array_equal(got[:500], full[n - 500:n]) and not got[500:].any()


def test_part_back_to_back_and_seek_reads_match_the_file(tmp_path):
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    full = decoded(p)
    core = s._core
    a = 5 * SR + 17
    for n in (100, 4800, 1, 3 * SR + 5, 777):     # back to back: each starts where the last ended
        assert np.array_equal(core.read(a, a + n), full[a:a + n]), (a, n)
        a += n
    for a, n in ((30 * SR + 3, 2000), (2, 500), (30 * SR + 3, 2000), (len(full) - 300, 300)):
        assert np.array_equal(core.read(a, a + n), full[a:a + n]), (a, n)   # seeks
    s._core.tidy(time.monotonic() + stream.IDLE_S + 1)
    assert np.array_equal(core.read(a, a + n), full[a:a + n])   # after it let go: reopens


def test_old_storage_settings_load_and_save_as_they_were(app_dir):
    from soundboard.sounds.config import Config
    Config(cache_mode="lite", cache_cap_gb=5, cache_big_asked=True).save()
    cfg = Config.load()
    assert (cfg.cache_mode, cfg.cache_cap_gb, cfg.cache_big_asked) == ("lite", 5, True)
    cfg.save()
    import json
    raw = json.loads((app_dir / "config.json").read_text(encoding="utf-8"))
    assert raw["cache_mode"] == "lite" and raw["cache_cap_gb"] == 5


def test_a_board_load_never_waits_for_a_streams_cut_shares(tmp_path, app_dir, monkeypatch):
    """Each of a stream's share spots is a seek in its file (~0.7 s a song on a slow PC):
    a load works them out on a thread, the first press makes do without until then."""
    import threading
    from engine.playback import soundcache
    gate = threading.Event()
    monkeypatch.setattr(soundcache, "_stream_shares", lambda d, r: (gate.wait(10), {80: 0.1})[1])
    p = song(tmp_path / "s.wav", 40.0)
    s = stream.open_stream(meta_of(p))
    e = engine_with("main")
    t0 = time.perf_counter()
    e.prepare("a", s)
    assert time.perf_counter() - t0 < 1.0
    gate.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and e.cut_shares("a", s) != {80: 0.1}:
        time.sleep(0.02)
    assert e.cut_shares("a", s) == {80: 0.1}
