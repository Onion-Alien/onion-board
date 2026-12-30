"""Sound files read in pieces (soundboard.sounds.decode.sfread): the same audio as one read. An
MP3 of a plain tone came out with silent frames after every piece and every seek."""
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from soundboard.core.userdata import backup
from soundboard.sounds.decode import decoding, stream
from soundboard.sounds import library
from soundboard.sounds.decode import sfread
from soundboard.sounds.decode.sfread import SoundReader

SR = library.SR
pytestmark = pytest.mark.skipif(not decoding._CAN_MP3, reason="libsndfile without MP3")


def _tone(path, secs=4, rate=SR, ch=2, **kw):
    t = np.arange(int(secs * rate)) / rate
    x = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    with sf.SoundFile(path, "w", rate, ch, **kw) as f:
        f.write(np.repeat(x[:, None], ch, axis=1))
    return sf.read(path, dtype="float32", always_2d=True)[0]


@pytest.fixture
def mp3(tmp_path):
    p = tmp_path / "tone.mp3"
    return str(p), _tone(p, format="MP3")


@pytest.mark.parametrize("name, rate, ch, kw", [
    ("a.mp3", SR, 2, {}), ("b.mp3", 22050, 1, {}),
    ("c.mp3", 44100, 2, {"compression_level": 0.9, "bitrate_mode": "CONSTANT"}),
    ("d.ogg", SR, 2, {}), ("e.flac", 44100, 1, {}), ("f.wav", SR, 2, {})])
def test_pieces_are_one_read(tmp_path, name, rate, ch, kw):
    p = tmp_path / name
    whole = _tone(p, rate=rate, ch=ch, **kw)
    with SoundReader(p) as f:
        got = list(f.pieces(rate))
        assert f.tell() == len(whole)
    assert np.array_equal(np.concatenate(got), whole)


def test_a_seek_gives_what_is_there(mp3):
    path, whole = mp3
    with SoundReader(path) as f:
        for at in (48_000, 1, 77_777, 5_000, 0, 150_000, len(whole) - 10, len(whole)):
            assert f.seek(at) == at == f.tell()
            x = f.read(20_000, dtype="float32", always_2d=True)
            assert x.shape == whole[at:at + 20_000].shape
            assert np.allclose(x, whole[at:at + 20_000], atol=1e-5)
        f.seek(48_000)
        assert len(f.read(dtype="float32")) == len(whole) - 48_000   # the rest of it


@pytest.mark.parametrize("name", ["a.mp3", "b.ogg", "c.flac", "d.wav"])
def test_a_file_read_in_blocks_is_the_same_audio(tmp_path, monkeypatch, name):
    """From the start, after seeks, and across the blocks' edges."""
    monkeypatch.setattr(sfread, "BLOCK", 5000)
    p = tmp_path / name
    whole = _tone(p)
    with SoundReader(p) as ref, SoundReader.in_blocks(p) as f:
        assert f._blocks is not None and f.frames == ref.frames
        assert np.array_equal(np.concatenate(list(f.pieces(SR))), whole)
        for at in (100_000, 5_000, 0, 150_000):
            f.seek(at), ref.seek(at)
            f.ahead()
            assert np.array_equal(f.read(20_000), ref.read(20_000))
        assert len(f._blocks._blocks) <= sfread.BLOCKS
    p.unlink()   # (closed: its file is let go of)


def test_a_failed_read_in_blocks_is_the_end_of_the_file(mp3):
    f = SoundReader.in_blocks(mp3[0])
    f._blocks._blocks.clear()
    f._blocks._f.close()
    assert len(f.read(SR)) < SR
    f.close()


def test_a_file_only_its_name_tells_is_opened_by_its_name(mp3, monkeypatch):
    real = sf.SoundFile.__init__

    def init(self, file, *a, **kw):
        if isinstance(file, sfread.BlockFile):
            raise sf.LibsndfileError(1)
        real(self, file, *a, **kw)
    monkeypatch.setattr(sf.SoundFile, "__init__", init)
    with SoundReader.in_blocks(mp3[0]) as f:
        assert f._blocks is None and len(f.read(SR)) == SR


def test_an_mp3_is_imported_whole(mp3):
    path, whole = mp3
    assert np.array_equal(library.decode(path), whole)


def test_a_long_mp3_has_no_holes_as_it_plays(mp3):
    path, whole = mp3
    r = stream._Reader(stream._Plan(path, SR, len(whole), None))
    try:
        for at in (0, 96_000, 50_000):
            assert np.allclose(np.concatenate(list(r.run(at))), whole[at:], atol=1e-5)
            r.index()
    finally:
        r.close()


def test_an_exported_mp3_is_whole(mp3, tmp_path):
    path, whole = mp3
    with zipfile.ZipFile(tmp_path / "z.zip", "w") as z:
        backup._add_as_flac(z, Path(path), "s.flac")
    with zipfile.ZipFile(tmp_path / "z.zip") as z, z.open("s.flac") as f:
        got = sf.read(f, dtype="float32", always_2d=True)[0]
    assert len(got) == len(whole)
    assert np.abs(got - whole).max() < 1e-3
