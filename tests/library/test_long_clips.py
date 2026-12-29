"""A long clip or recording is played, levelled and saved from its file a piece at a time:
at two hours, the longest there is, each whole copy of it is 2.6 GB of memory."""
import tracemalloc

import numpy as np
import pytest
import soundfile as sf

from engine.capture.recorder import ArmedRecorder, Recorder
from engine.playback import mapped
from engine.playback.engine import SR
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
