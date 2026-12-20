"""Cut out and Put back with Save over the original on: what's saved into the file is
the sound as it plays, the parts cut out gone and the ones put back kept."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from conftest import process_events
from test_sounds_window_fixes import _close, quiet  # noqa: F401  (its fixture)

from soundboard.sounds.soundfiles import files
from soundboard.sounds.library import SR, Config, SoundMeta
from soundboard.ui.window import mainwindow as main


def _song(path: Path) -> Path:
    """3 s: a tone, a second of silence, a tone."""
    t = np.arange(SR) / SR
    tone = np.sin(2 * np.pi * 440 * t) * 0.3
    mono = np.concatenate([tone, np.zeros(SR), tone])
    sf.write(str(path), np.stack([mono] * 2, 1), SR)
    return path


@pytest.fixture
def song_window(qapp, app_dir, quiet, monkeypatch):  # noqa: F811
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)   # (a test has no bin: deleted)
    Config(sounds=[SoundMeta(id="s0", name="Song", file=str(_song(app_dir / "Song.wav")))]
           ).save()
    w = main.MainWindow()
    w.soundctl._load_thread.join(15)
    process_events(qapp, lambda: all(p.state == "ready" for p in w.pads.values()), 5)
    w.cfg.asked_save_edits = True
    w.cfg.save_edits_on_disk = w.cfg.save_edits_over_original = True
    yield w
    _close(qapp, w)


def _save_over(w, qapp, d) -> tuple[np.ndarray, Path]:
    source = Path(w.meta("s0").file)
    d.btn_save.click()
    mp3 = source.with_suffix(".mp3")
    process_events(qapp, lambda: w.meta("s0").file == str(mp3)
                   and w.pads["s0"].state == "ready", 15)
    assert w.meta("s0").fx == {} and not source.exists()
    data, sr = sf.read(str(mp3))
    assert sr == SR
    return data.mean(axis=1), mp3


def _loud(mono: np.ndarray) -> np.ndarray:
    """Loud or not, per tenth of a second (an MP3's padded ends left out)."""
    n = len(mono) // (SR // 10)
    rms = np.sqrt((mono[:n * (SR // 10)].reshape(n, -1) ** 2).mean(axis=1))
    return rms[1:-1] > 0.05


def test_a_cut_out_part_is_gone_from_the_saved_file(song_window, qapp):
    w = song_window
    d = w.editctl.edit("s0", "trim")
    trim = d.effects.trim
    trim.wave.selection = (1.0, 2.0)   # the silence
    trim._show_range()
    trim.cut_out.click()
    assert trim.wave.cut_view()
    mono, _mp3 = _save_over(w, qapp, d)
    assert abs(len(mono) / SR - 2.0) < 0.08
    assert _loud(mono).all()           # tone straight into tone: no silence left
    again = w.editctl.edit("s0", "trim").effects.trim.wave
    assert not again.splices and not again.joined and abs(again.length - 2.0) < 0.08


def test_a_part_put_back_is_in_the_saved_file(song_window, qapp):
    w = song_window
    d = w.editctl.edit("s0", "trim")
    trim = d.effects.trim
    for span in ((1.0, 2.0), (2.4, 2.6)):
        trim.wave.selection = span
        trim._show_range()
        trim.cut_out.click()
    trim.wave.rejoin(0)                # the silence back, the short cut stays out
    assert trim.wave.splices == [[0.0, 2.4], [2.6, 3.0]]
    mono, _mp3 = _save_over(w, qapp, d)
    assert abs(len(mono) / SR - 2.8) < 0.08
    loud = _loud(mono)
    assert not loud[11:18].any() and loud[:8].all() and loud[21:].all()


def test_every_cut_put_back_leaves_the_file_alone(song_window, qapp):
    w = song_window
    source = Path(w.meta("s0").file)
    before = source.read_bytes()
    d = w.editctl.edit("s0", "trim")
    trim = d.effects.trim
    trim.wave.selection = (1.0, 2.0)
    trim._show_range()
    trim.cut_out.click()
    trim.wave.rejoin(0)
    assert not trim.wave.joined and trim.values() == (0.0, 0.0)
    d.btn_save.click()
    process_events(qapp, lambda: w.pads["s0"].state == "ready", 5)
    process_events(qapp, lambda: False, 0.5)
    assert w.meta("s0").file == str(source) and source.read_bytes() == before
    assert not w.meta("s0").fx
