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
from soundboard.sounds.storage import edithistory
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


def test_permanently_deleting_one_cut_keeps_the_other_and_draft_effects(
        song_window, qapp, modal_answers, monkeypatch):
    w = song_window
    toasts: list[str] = []
    monkeypatch.setattr(w, "toast", lambda msg, *a, **kw: toasts.append(msg))
    source = Path(w.meta("s0").file)
    d = w.editctl.edit("s0", "trim")
    trim = d.effects.trim
    for span in ((1.0, 2.0), (2.4, 2.6)):
        trim.wave.selection = span
        trim._show_range()
        trim.cut_out.click()
    d.effects.set_own_speed(1.25)
    # an older version in History, and nothing saved but the file itself after it
    w.meta("s0").fx = {"end": 2.9}
    w._save_now()
    w.meta("s0").fx = {}
    w._save_now()
    assert w._saver.flush(10)
    assert edithistory.usable(edithistory.read("s0")) == [True] * 3
    # cancelling keeps the file and both cuts intact
    modal_answers.add("confirm", False)
    w.editctl.confirm_delete_cut(d, 1.0, 2.0)
    assert source.exists() and len(d.effects.trim.wave.splices) == 3
    # confirming removes only [1.0, 2.0] from the file, shifting [2.4, 2.6] -> [1.4, 1.6]
    modal_answers.add("confirm", True)
    w.editctl.confirm_delete_cut(d, 1.0, 2.0)
    mp3 = source.with_suffix(".mp3")
    process_events(qapp, lambda: w.meta("s0").file == str(mp3)
                   and w.pads["s0"].state == "ready"
                   and len(d.effects.trim.wave.splices) == 2, 15)
    assert not source.exists()
    data, sr = sf.read(str(mp3))
    assert sr == SR
    mono = data.mean(axis=1)
    assert abs(len(mono) / SR - 2.0) < 0.08
    assert _loud(mono).all()   # silence is physically gone from the file
    assert d.effects.trim.wave.cut_view()
    assert d.effects.trim.wave.splices == [[0.0, 1.4], [1.6, 2.0]]
    assert len(d.effects.trim.wave._cut_tags()) == 1
    assert d.effects.fx()["speed"] == pytest.approx(1.25)
    assert w.meta("s0").fx == {}   # unsaved draft speed was not baked into the file
    # the trims in History were for the longer file
    assert w._saver.flush(10)
    assert edithistory.usable(edithistory.read("s0")) == [False] * 3 + [True]
    assert any("Removed 0:01.0 from “Song”." in t for t in toasts), toasts


def test_shared_file_disables_permanent_cut_delete(song_window, qapp):
    w = song_window
    other = SoundMeta(id="s1", name="Twin", file=w.meta("s0").file)
    w.cfg.sounds.append(other)
    w._meta["s1"] = other
    d = w.editctl.edit("s0", "trim")
    assert "Another sound" in w.editctl.cut_delete_reason(d)


def test_locked_and_in_flight_cut_delete_reasons_and_not_swapped_clears_status(
        song_window, qapp):
    from soundboard.features.sounds.editor.editcontrol import CutDelete, Swap
    w = song_window
    d = w.editctl.edit("s0", "trim")
    assert w.editctl.cut_delete_reason(d) == ""
    d.set_locked(True)
    assert "Unlock" in w.editctl.cut_delete_reason(d)
    d.set_locked(False)
    w.editctl._deleting_cuts.add("s0")
    try:
        assert "Wait until" in w.editctl.cut_delete_reason(d)
    finally:
        w.editctl._deleting_cuts.discard("s0")
    # _not_swapped clears the persistent "Deleting..." message on the dialog
    d._say("Deleting 1.0 s from the file…", 0)
    tmp = Path(w.meta("s0").file).with_suffix(".tmp.mp3")
    tmp.write_bytes(b"")
    swap = Swap(w.meta("s0"), Path(w.meta("s0").file), tmp, "", 0,
                cut=CutDelete(span=(1.0, 2.0), old_length=3.0, dialog=d))
    swap.busy = True
    w.editctl._not_swapped(swap)
    assert "Couldn't remove it" in d.fx_note.text()
