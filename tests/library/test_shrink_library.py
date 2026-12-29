"""Shrink sounds I already have (soundboard.sounds.storage.shrink): what it picks, the swap, the
Recycle Bin, Cancel."""
import shutil
import sys
import threading

import numpy as np
import pytest
import soundfile as sf
from conftest import held_open

from soundboard.online.network import quality
from soundboard.sounds.decode import decoding
from soundboard.sounds.soundfiles import files, sourceinfo
from soundboard.sounds import library
from soundboard.sounds.storage import shrink
from soundboard.sounds.config import SoundMeta
from soundboard.win import recyclebin

pytestmark = pytest.mark.skipif(not decoding._CAN_MP3, reason="libsndfile without MP3")

SECS = 3


@pytest.fixture(autouse=True)
def fresh_prefs():
    quality.load({})
    yield
    quality.load({})


@pytest.fixture
def bin_(monkeypatch, tmp_path):
    """A stand-in Recycle Bin: a folder the old files are moved into."""
    where = tmp_path / "bin"
    where.mkdir()
    took = []

    def to_bin(p):
        took.append(p)
        shutil.move(str(p), str(where / f"{len(took)}_{p.name}"))
        return True
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", True)
    monkeypatch.setattr(recyclebin, "to_bin", to_bin)
    return took


def _noise(secs=SECS, rate=library.SR, ch=2):
    rng = np.random.default_rng(1)
    return (rng.standard_normal((int(secs * rate), ch)) * 0.2).astype(np.float32)


def _mp3(path, level, mode, secs=SECS):
    with sf.SoundFile(path, "w", library.SR, 2, format="MP3", compression_level=level,
                      bitrate_mode=mode) as f:
        f.write(_noise(secs))


@pytest.fixture
def board(app_dir, tmp_path):
    """Sounds in the library: a WAV (renamed to .mp3 when shrunk), a big MP3 (same
    name), an already small MP3, a linked WAV from the PC, and a sound with a file
    that's gone."""
    mine = library.SOUNDS_DIR / "My sounds"
    yt = library.SOUNDS_DIR / "YouTube"
    mine.mkdir(parents=True)
    yt.mkdir(parents=True)
    sf.write(mine / "Wave.wav", _noise(rate=44100, ch=1), 44100, subtype="PCM_16")
    _mp3(yt / "Loud.mp3", 0.0, "CONSTANT")                  # 320 kbps
    _mp3(mine / "Tiny.mp3", 0.95, "CONSTANT")               # already small
    pc = tmp_path / "pc"
    pc.mkdir()
    sf.write(pc / "Linked.wav", _noise(), library.SR, subtype="PCM_16")
    sounds = [
        SoundMeta(id="aaaaaaaaaa", name="Wave", file=str(mine / "Wave.wav"), volume=0.5,
                  tags=["Memes"], fx={"start": 0.5, "end": 2.0, "speed": 1.5}),
        SoundMeta(id="bbbbbbbbbb", name="Loud", file=str(yt / "Loud.mp3"),
                  source={"url": "https://example.com/v"}),
        SoundMeta(id="cccccccccc", name="Tiny", file=str(mine / "Tiny.mp3")),
        SoundMeta(id="dddddddddd", name="Linked", file=str(pc / "Linked.wav")),
        SoundMeta(id="eeeeeeeeee", name="Gone", file=str(mine / "Gone.wav")),
    ]
    sourceinfo.sidecar(yt / "Loud.mp3").write_text("https://example.com/v", "utf-8")
    for m in sounds[:2]:   # as an import leaves them: decoded in the cache
        library.store_cached(m.id, decoding.decode(m.file))
    quality.change(**quality.quality_fields("small"))
    return sounds


def _by(sounds, sid):
    return next(m for m in sounds if m.id == sid)


def _run(sounds, **kw):
    cands = shrink.find(sounds)
    s = shrink.Shrinker(cands, lambda o, n: shrink.repoint_sounds(sounds, o, n), **kw)
    s.start()
    assert s.wait(60)
    return s.outcome


def _plays(m):
    library.unlink_cache(m.id)   # from its file, not the old decode in the cache
    return len(library.load_original(m)) / library.SR


def test_finds_only_the_librarys_own_big_files(board):
    got = shrink.find(board)
    assert {c.file.name for c in got} == {"Wave.wav", "Loud.mp3"}
    assert all(c.saves > 0 for c in got)
    assert shrink.room_saved(got) == sum(c.saves for c in got)
    assert got[0].saves >= got[1].saves                        # biggest saving first


@pytest.mark.parametrize("q", ["original", "high"])
def test_nothing_to_shrink_at_original_or_high(board, q):
    quality.change(**quality.quality_fields(q))
    assert shrink.find(board) == []


def test_a_file_two_sounds_share_is_listed_once(board):
    twin = SoundMeta(id="ffffffffff", name="Twin", file=board[0].file)
    got = shrink.find([*board, twin])
    assert next(c for c in got if c.file.name == "Wave.wav").ids == ["aaaaaaaaaa", "ffffffffff"]


def test_shrinks_and_every_sound_still_plays(board, bin_):
    keep = {m.id: (m.name, m.tags, m.volume, m.fx) for m in board}
    sizes = {m.id: shrink.Path(m.file).stat().st_size for m in board[:3]}
    seen = []
    out = _run(board, progress=seen.append)
    assert out.shrunk == 2 and not out.failed and not out.cancelled
    wave, loud, tiny, linked = (_by(board, s) for s in ("aaaaaaaaaa", "bbbbbbbbbb",
                                                       "cccccccccc", "dddddddddd"))
    assert wave.file.endswith("My sounds\\Wave.mp3") or wave.file.endswith("My sounds/Wave.mp3")
    assert loud.file.endswith("Loud.mp3")                       # same name, new audio
    for m in (wave, loud):
        assert shrink.Path(m.file).stat().st_size < sizes[m.id] / 2
        assert _plays(m) == pytest.approx(SECS, abs=shrink.LENGTH_SLACK_S)
    assert shrink.Path(tiny.file).stat().st_size == sizes["cccccccccc"]   # untouched
    assert shrink.Path(linked.file).is_file()
    assert {m.id: (m.name, m.tags, m.volume, m.fx) for m in board} == keep
    assert out.saved == sum(sizes[s] for s in ("aaaaaaaaaa", "bbbbbbbbbb")) - sum(
        shrink.Path(m.file).stat().st_size for m in (wave, loud))
    # the old files went to the bin, nothing half-written is left
    assert sorted(p.name for p in bin_) == ["Loud.mp3", "Wave.wav"]
    assert not list(library.SOUNDS_DIR.rglob("*.shrinking.mp3"))
    assert not (library.SOUNDS_DIR / "My sounds" / "Wave.wav").exists()
    assert sourceinfo.sidecar(loud.file).is_file()
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)
    assert shrink.find(board) == []                             # nothing left to do


def test_a_renamed_file_keeps_its_source_text(board, bin_):
    wave = _by(board, "aaaaaaaaaa")
    side = sourceinfo.sidecar(wave.file)
    side.write_text("from example.com", encoding="utf-8")
    _run(board)
    assert wave.file.endswith(".mp3")
    assert sourceinfo.sidecar(wave.file).read_text(encoding="utf-8") == "from example.com"


def test_a_taken_name_gets_a_number(board, bin_):
    """...and its text file follows it."""
    (library.SOUNDS_DIR / "My sounds" / "Wave.txt").write_text("w", encoding="utf-8")
    (library.SOUNDS_DIR / "My sounds" / "Wave.mp3").write_bytes(b"someone else's")
    _run(board)
    wave = _by(board, "aaaaaaaaaa")
    assert shrink.Path(wave.file).name == "Wave (2).mp3"
    assert (library.SOUNDS_DIR / "My sounds" / "Wave (2).txt").read_text(encoding="utf-8") == "w"
    assert (library.SOUNDS_DIR / "My sounds" / "Wave.mp3").read_bytes() == b"someone else's"
    assert _plays(wave) == pytest.approx(SECS, abs=shrink.LENGTH_SLACK_S)


def test_cancel_midway_leaves_everything_working(board, bin_):
    before = {m.id: (m.file, shrink.Path(m.file).read_bytes()) for m in board[:3]}
    gate = threading.Event()
    cands = shrink.find(board)
    s = shrink.Shrinker(cands, lambda o, n: shrink.repoint_sounds(board, o, n))

    def progress(f):
        gate.set()
        s.cancel()                       # Cancel while the first file is being written
    s.progress = progress
    s.start()
    assert s.wait(60) and gate.is_set()
    assert s.outcome.cancelled and s.outcome.shrunk == 0
    assert {m.id: (m.file, shrink.Path(m.file).read_bytes()) for m in board[:3]} == before
    assert bin_ == []
    assert not list(library.SOUNDS_DIR.rglob("*.shrinking.mp3"))
    for m in board[:2]:
        assert _plays(m) == pytest.approx(SECS, abs=0.05)


def test_a_file_in_use_is_left_as_it_was(board, monkeypatch):
    """The bin refuses the old file (a sound playing it keeps it open): it stays, and
    so does its sound."""
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", True)
    monkeypatch.setattr(recyclebin, "to_bin", lambda p: False)
    loud = _by(board, "bbbbbbbbbb")
    before = shrink.Path(loud.file).read_bytes()
    out = _run(board)
    assert shrink.Path(loud.file).read_bytes() == before
    assert any(f.endswith("Loud.mp3") for f, _ in out.failed)
    assert _plays(loud) == pytest.approx(SECS, abs=0.05)
    # the renamed one already plays its new file: only the old one's room isn't freed
    wave = _by(board, "aaaaaaaaaa")
    assert wave.file.endswith(".mp3") and (library.SOUNDS_DIR / "My sounds" / "Wave.wav").exists()
    assert _plays(wave) == pytest.approx(SECS, abs=shrink.LENGTH_SLACK_S)
    assert not list(library.SOUNDS_DIR.rglob("*.shrinking.mp3"))


def test_a_new_file_that_doesnt_play_back_is_never_swapped_in(board, bin_, monkeypatch):
    monkeypatch.setattr(shrink, "_plays", lambda dest, frames: False)
    before = {m.id: (m.file, shrink.Path(m.file).read_bytes()) for m in board[:2]}
    out = _run(board)
    assert out.shrunk == 0 and len(out.failed) == 2
    assert {m.id: (m.file, shrink.Path(m.file).read_bytes()) for m in board[:2]} == before
    assert bin_ == [] and not list(library.SOUNDS_DIR.rglob("*.shrinking.mp3"))


def test_leftovers_from_a_closed_run_are_dropped(board):
    left = library.SOUNDS_DIR / "My sounds" / "Wave.shrinking.mp3"
    left.write_bytes(b"half")
    assert shrink.drop_leftovers() == 1 and not left.exists()
    assert (library.SOUNDS_DIR / "My sounds" / "Wave.wav").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses")
def test_a_scanner_in_the_new_file_never_costs_the_sound(board, bin_, monkeypatch):
    """The old file is in the Recycle Bin by then: refused once, the sound had no file."""
    real, holds = shrink.origintag.carry, []

    def carry(old, tmp):
        real(old, tmp)
        holds.append(held_open(tmp, 0.5))
        holds[-1].__enter__()
    monkeypatch.setattr(shrink.origintag, "carry", carry)
    out = _run(board)
    for h in holds:
        h.__exit__(None, None, None)
    assert out.shrunk == 2 and not out.failed
    assert all(shrink.Path(m.file).is_file() for m in board[:2])
