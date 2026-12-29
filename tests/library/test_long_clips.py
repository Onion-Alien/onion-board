"""A long clip or recording is played, levelled and saved from its file a piece at a time:
at two hours, the longest there is, each whole copy of it is 2.6 GB of memory."""
import tracemalloc

import numpy as np
import pytest
import soundfile as sf

from engine.capture import recorder
from engine.capture.recorder import ArmedRecorder, BothTake, MicTake, Recorder
from engine.playback import mapped
from engine.playback.engine import SR, resample
from soundboard.sounds import library
from soundboard.sounds.clips.clipshelf import PEAKS, Shelf, peaks_of
from soundboard.sounds.decode import decoding, levels
from soundboard.sounds.soundfiles import files


def noise(seconds, level=0.3, seed=1):
    n = int(SR * seconds)
    x = np.random.default_rng(seed).normal(0, level / 3, (n, 2)).astype(np.float32)
    return x * np.linspace(0.2, 1.0, n, dtype=np.float32)[:, None]


def peak_of(fn):
    """(what fn() gives, the most memory it took on the way in MB)"""
    tracemalloc.start()
    try:
        out = fn()
        return out, tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()


def whole_gain(data):
    """level_gain as it was, on the whole sound at once."""
    pk = float(np.max(np.abs(data)))
    if len(data) >= levels.LEVEL_WIN:
        return levels._gain(pk, levels._block_rms(data))
    return levels._gain(pk, np.zeros(0), float(np.sqrt((data.mean(axis=1) ** 2).mean())))


def whole_int16(data):
    """to_int16 as it was."""
    if float(np.max(np.abs(data))) > 1.0:
        data = levels._under_full_scale(data)
    return np.clip(np.rint(data * levels.I16), -32768, 32767).astype(np.int16)


@pytest.mark.parametrize("n", [1, 100, 2399, 2400, 2401, SR - 1, SR, SR + 1, 3 * SR + 2411])
@pytest.mark.parametrize("level", [0.0, 0.01, 0.3, 2.5])
def test_levelling_and_rounding_in_pieces_change_nothing(n, level):
    x = noise(4, level)[-n:]
    assert levels.level_gain(x) == whole_gain(x)
    assert np.array_equal(levels.to_int16(x), whole_int16(x))


def test_levelling_and_rounding_make_no_copy_of_the_sound():
    x = noise(60)   # 22 MB
    assert peak_of(lambda: levels.level_gain(x))[1] < 4
    assert peak_of(lambda: levels.to_int16(x))[1] < x.nbytes / 2**20 / 2 + 4   # (the answer)


@pytest.fixture
def clip(app_dir):
    """A saved clip of 40 s: long enough to be read from its file (15 MB in memory)."""
    return Shelf().add(noise(40), "Long one")


def test_a_long_clip_plays_from_its_file_and_sounds_the_same(clip):
    whole, src = clip.audio(), clip.source()
    assert mapped.is_stream(src) and len(src) == len(whole)
    assert np.array_equal(np.asarray(src), whole)
    assert np.array_equal(np.asarray(src[SR // 3: 5 * SR + 7]), whole[SR // 3: 5 * SR + 7])
    assert levels.level_gain(src) == whole_gain(whole)
    assert peaks_of(src) == peaks_of(whole) == clip.peaks and len(clip.peaks) == PEAKS
    src.close()


def test_a_short_clip_is_read_in(app_dir):
    c = Shelf().add(noise(2), "Short one")
    assert type(c.source()) is np.ndarray and np.array_equal(c.source(), c.audio())


@pytest.mark.parametrize("fmt", [".flac", ".mp3"])
def test_a_long_clip_added_to_sounds_is_the_same_and_needs_no_copy(clip, monkeypatch, fmt):
    monkeypatch.setattr(files, "stored_ext", lambda: fmt)
    whole = clip.audio()
    before = library.new_file("before", fmt, library.home(library.RECORDINGS))
    decoding.write_stored(before, whole)
    (meta, stored), took = peak_of(lambda: files.save_clip(clip.source(), "Mine", "#fff"))
    assert took < 8, "a copy of the clip was made"
    assert np.array_equal(sf.read(meta.file)[0], sf.read(before)[0])
    assert meta.level_gain == whole_gain(whole) and meta.duration == len(whole) / SR
    assert mapped.is_stream(stored) and len(stored) == len(whole)
    assert not library.cache_path(meta.id).exists()   # (only its small waveform picture)
    stored.close()


def test_a_removed_clip_that_just_played_leaves_no_file(clip):
    shelf = Shelf()
    c = shelf.get(clip.id)
    src = c.source()
    src[:SR].read()   # its file is open
    gone = shelf.remove_many({c.id})
    shelf.discard_files(gone)
    assert not c.path.exists()


# ------------------------------------------------------------------ a recording's own file

def test_a_long_recording_is_saved_from_its_file(app_dir):
    x = noise(40)
    x[:SR], x[-SR:] = 0, 0   # dead air, cut off
    r = Recorder(app_dir / "spool.wav", seconds=0)
    r.start()
    for i in range(0, len(x), 1024):
        r.push(x[i:i + 1024])
    whole = library.trim_silence(sf.read(_copy(r), dtype="float32", always_2d=True)[0])
    rec = r.take()

    def save():
        return Shelf().add(rec(), "Kept")
    c, took = peak_of(save)
    assert took < 9, "a copy of the recording was made"
    assert np.array_equal(c.audio(), whole)
    assert rec.path.exists()   # until it's said to be saved
    rec.let_go()
    assert not rec.path.exists() and not r._unread


def _copy(r):
    """The spool as it is now, closed: what a read of the whole of it gives."""
    r._spool.flush()
    dest = r.spool_path.with_name("copy.wav")
    dest.write_bytes(r.spool_path.read_bytes())
    return str(dest)


def test_a_recording_that_couldnt_be_read_is_still_there(app_dir, monkeypatch):
    rec = ArmedRecorder(app_dir / "spool.wav")
    rec.push(noise(1))
    got, real = rec.take(), sf.read

    def full(*_a, **_k):
        raise MemoryError
    monkeypatch.setattr(sf, "read", full)
    with pytest.raises(MemoryError):
        got()
    monkeypatch.setattr(sf, "read", real)
    assert len(got()) > 0.9 * SR
    got.let_go()
    assert not got.path.exists()


# ------------------------------------------------------------------ copy and paste

def test_a_copied_long_clip_is_pasted_from_its_file(clip, qapp):
    from soundboard.features.apps import clipeditor
    whole = clip.audio()
    try:
        _none, took = peak_of(lambda: clipeditor.set_clipboard(clip.source(), clip=clip))
        assert took < 3, "copying read the clip in"
        shelf = Shelf()
        shelf.discard_files(shelf.remove_many({clip.id}))   # deleted for good meanwhile
        Shelf()   # (another list of the same folder tidies up)
        got = clipeditor.pasted_clip()
        (meta, stored), took = peak_of(lambda: files.save_clip(got, "Pasted", "#fff"))
        assert took < 8 and len(stored) == len(whole) and meta.level_gain == whole_gain(whole)
        stored.close()
        assert np.array_equal(np.asarray(got), whole)
        got.close()
        clipeditor.set_clipboard(noise(1))   # copied something else: the file can go
        assert clip.path.exists()
        Shelf()
        assert not clip.path.exists()
    finally:
        clipeditor.clipboard = None


@pytest.mark.parametrize("n", [1, 7, 599, 3 * SR, 25 * SR + 17])
def test_a_waveform_made_in_pieces_is_the_same(n, monkeypatch):
    x = noise(26, 1.4)[-n:]
    whole = levels.peaks(x, 600)

    class Pieces:   # what a stream is to peaks: not an array, read a slice at a time
        dtype, __len__ = x.dtype, lambda self: len(x)

        def __getitem__(self, s):
            return x[s]
    assert np.array_equal(levels.peaks(Pieces(), 600), whole)


# ------------------------------------------------------------------ the Record window's takes

class Mic:
    """An engine whose mic (and what's playing) sent `x` at `rate`."""
    duck_db = 0.0
    play_take_out = "out"

    def __init__(self, x, sound=None, rate=SR):
        self.rates = {"mic": rate, "out": SR}
        self._x, self._sound = x, sound

    def start_mic_take(self, _processed):
        self._take = [self._x[i:i + 4800] for i in range(0, len(self._x), 4800)]
        return self._take

    def start_play_take(self):
        self._play_take = [self._sound]
        return self._play_take

    def stop_mic_take(self):
        self._take = None

    def stop_play_take(self):
        self._play_take = None


@pytest.mark.parametrize("rate", [SR, 44100])
def test_a_long_mic_take_is_read_from_its_file(app_dir, rate):
    t = MicTake(Mic(noise(40), rate=rate))
    t.pump()
    path = t.spool_path
    whole = resample(sf.read(_flushed(t), dtype="float32")[0], rate, SR)
    got, took = peak_of(t.stop)
    assert took < 3 and mapped.is_stream(got) and len(got) == len(whole)
    assert np.allclose(np.asarray(got), whole, atol=1e-5 if rate != SR else 0)
    # a new one meanwhile doesn't write over it
    other = MicTake(Mic(noise(1)))
    assert other.spool_path != path and path.exists()
    other.cancel()
    t.let_go()
    assert not list(app_dir.glob("mictake*")) and not recorder._in_use


def _flushed(t):
    t._spool.flush()
    dest = t.spool_path.with_name("copy.wav")
    dest.write_bytes(t.spool_path.read_bytes())
    return str(dest)


@pytest.mark.parametrize("level", [0.2, 1.5])   # (1.5: the two together go over full scale)
def test_a_long_take_of_both_is_mixed_the_same_on_disk(app_dir, level):
    voice, sound = noise(40, level), noise(35, level, seed=2)
    voice[5 * SR:20 * SR] = 0
    t = BothTake(Mic(voice, sound))
    t.pump()
    v, s = (sf.read(_flushed(x), dtype="float32")[0] for x in (t.voice, t.sound))
    whole = recorder.mix_voice(v, s, recorder.BOTH_DUCK_DB)
    got, took = peak_of(t.stop)
    assert took < 14, "a take was read in whole"
    assert mapped.is_stream(got) and np.array_equal(np.asarray(got), whole)
    t.let_go()
    assert not list(app_dir.glob("*take*")) and not recorder._in_use


def test_a_mix_the_disk_has_no_room_for_can_be_asked_again(app_dir, monkeypatch):
    t = BothTake(Mic(noise(40), noise(40, seed=2)))
    t.pump()
    real = recorder._mixed

    def full(*a):
        yield next(real(*a))
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(recorder, "_mixed", full)
    with pytest.raises(OSError):
        t.stop()
    assert not list(app_dir.glob("bothtake*"))
    monkeypatch.setattr(recorder, "_mixed", real)
    assert len(t.stop()) == 40 * SR
    t.let_go()


@pytest.mark.parametrize("kind", ["app", "mic"])
def test_a_recording_goes_on_in_memory_when_its_file_is_full(app_dir, monkeypatch, kind):
    """What's in the file so far was read back into memory on the spot, and lost if there
    wasn't enough."""
    x = noise(3)
    if kind == "app":
        r = Recorder(app_dir / "spool.wav", seconds=0)
        r.start()
        push = r.push
    else:
        r = MicTake(Mic(x[:0]), spool_path=app_dir / "spool.wav")
        push = r._write
    push(x[:SR])

    def no(*_a, **_k):
        raise MemoryError
    real = sf.read
    monkeypatch.setattr(sf, "read", no)
    r._spool.close()   # (every write after this fails)
    push(x[SR:2 * SR])
    push(x[2 * SR:])
    got = r.take() if kind == "app" else r.stop
    with pytest.raises(MemoryError):
        got()
    monkeypatch.setattr(sf, "read", real)
    data = got()
    assert abs(len(data) - 3 * SR) < SR // 10
    assert np.allclose(data[-SR:], x[-SR:], atol=1e-4)
    if kind == "app":
        got.let_go()
    assert not (app_dir / "spool.wav").exists()
