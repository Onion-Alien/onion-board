"""Settings > Storage > Move my sounds to match: the sounds you have move to where the
Sounds folder choices put them, on a thread, written down first so a move the app was
closed in the middle of carries on; and each move can be cancelled or undone."""
import json
from pathlib import Path

import numpy as np
import soundfile as sf
from conftest import process_events
from test_mainwindow import window  # noqa: F401

from engine.playback.engine import SR
from soundboard.sounds.soundfiles import files
from soundboard.sounds import library, paths
from soundboard.sounds.storage import movejobs
from soundboard.sounds.library import Config


def _wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros((SR // 10, 2), np.float32), SR, subtype="PCM_16")
    return path


def _library(tmp_path):
    a, _ = library.import_file(str(_wav(tmp_path / "src" / "a.wav")), "#1", name="Boom",
                               folder="YouTube")
    files.sourceinfo.sidecar(a.file).write_text("https://youtu.be/dQw4w9WgXcQ", "utf-8")
    b, _ = library.import_file(str(_wav(tmp_path / "src" / "b.wav")), "#1", name="Bonk")
    linked, _ = library.import_file(str(_wav(tmp_path / "mine" / "c.wav")), "#1",
                                    copy=False)
    return Config(sounds=[a, b, linked])


def _mover(cfg):
    return movejobs.Mover(paths.APP_DIR, lambda _j, p: movejobs.apply(cfg.sounds, p),
                          lambda _j: None, lambda _j: None)


def test_all_in_one_folder_then_sorted_again_and_undo(app_dir, tmp_path, monkeypatch):
    cfg = _library(tmp_path)
    a, b, linked = cfg.sounds
    here = library.SOUNDS_DIR
    assert not movejobs.plan_sort(cfg.sounds).items   # already where the choices say
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    monkeypatch.setattr(files, "OWN_FOLDERS", {"YouTube"})   # YouTube keeps its folder
    job = movejobs.plan_sort(cfg.sounds)
    assert [Path(i.new).name for i in job.items] == ["Bonk.wav"]
    monkeypatch.setattr(files, "OWN_FOLDERS", set())
    job = movejobs.plan_sort(cfg.sounds)
    assert len(job.items) == 2   # the file on the PC isn't the app's: it stays
    mover = _mover(cfg)
    mover.add(job)
    assert mover.wait(10) and job.state == movejobs.DONE and job.moved == 2
    assert a.file == str(here / "Boom.wav") and Path(a.file).is_file()
    assert (here / "Boom.txt").is_file()   # where it came from goes along
    assert b.file == str(here / "Bonk.wav")
    assert linked.file == str(tmp_path / "mine" / "c.wav")
    assert not (here / "YouTube").exists() and not (here / "My sounds").exists()
    # sorted into folders again: each one knows where it came from
    assert movejobs.origin_of(a) == "YouTube" and movejobs.origin_of(b) == "My sounds"
    # Undo: the files go back where they were
    assert job.can_undo()
    back = mover.undo(job.id)
    assert back is not None and mover.wait(10) and back.state == movejobs.DONE
    assert job.state == movejobs.UNDONE and not job.can_undo()
    assert a.file == str(here / "YouTube" / "Boom.wav") and Path(a.file).is_file()
    assert b.file == str(here / "My sounds" / "Bonk.wav")


def test_cancel_keeps_what_moved_and_the_rest_stays(app_dir, tmp_path, monkeypatch):
    cfg = _library(tmp_path)
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    job = movejobs.plan_sort(cfg.sounds)
    mover = _mover(cfg)
    real = movejobs._move_file

    def one_then_cancel(a, b):
        mover.cancel(job.id)
        real(a, b)
    monkeypatch.setattr(movejobs, "_move_file", one_then_cancel)
    mover.add(job)
    assert mover.wait(10)
    assert job.state == movejobs.STOPPED and job.moved == 1 and job.can_undo()
    assert all(Path(m.file).is_file() for m in cfg.sounds)


def test_a_move_the_app_was_closed_in_carries_on(app_dir, tmp_path, monkeypatch):
    cfg = _library(tmp_path)
    a, b, _linked = cfg.sounds
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    job = movejobs.plan_sort(cfg.sounds)
    # the app closed after the first file moved, before the journal or settings heard
    job.state = movejobs.RUNNING
    first = job.items[0]
    Path(first.new).parent.mkdir(parents=True, exist_ok=True)
    Path(first.old).replace(first.new)
    (paths.APP_DIR / movejobs.JOURNAL).write_text(json.dumps({"jobs": [job.to_raw()]}),
                                                  encoding="utf-8")
    mover = _mover(cfg)
    mover.load()
    assert mover.busy() and len(mover.resume()) == 1
    assert mover.wait(10)
    again = mover.jobs[0]
    assert again.state == movejobs.DONE and again.moved == 2
    assert a.file == first.new or b.file == first.new
    assert all(Path(m.file).is_file() for m in cfg.sounds)
    # and nothing to carry on with next time
    mover = _mover(cfg)
    mover.load()
    assert not mover.busy() and mover.jobs[0].state == movejobs.DONE


def test_storage_shows_the_button_and_the_moves_window(window, qapp, tmp_path):  # noqa: F811
    m, _ = library.import_file(str(_wav(tmp_path / "src" / "a.wav")), "#1", name="Boom")
    window.cfg.sounds.append(m)
    d = window.setctl.open_settings("storage")
    assert not d.library_sort.isVisibleTo(d)   # nothing to move
    d.organize_flat.setChecked(True)
    assert d.library_sort.isVisibleTo(d) and "1 sound" in d.library_sort_words.text()
    d.library_sort.click()   # Move my sounds to match
    assert process_events(qapp, lambda: m.file == str(library.SOUNDS_DIR / "Boom.wav"), 5)
    assert process_events(qapp, lambda: not d.library_sort.isVisibleTo(d), 5)
    w = window.movectl.window
    assert w is not None and w.isVisible() and w.table.rowCount() == 1
    assert process_events(qapp, lambda: w.button(0).text() == "Undo", 5)
    w.button(0).click()
    assert process_events(qapp, lambda: m.file.endswith(str(Path("My sounds") / "Boom.wav")),
                          5)
    assert process_events(qapp, lambda: w.table.rowCount() == 2, 5)
    w.dlg.reject()
    window.setctl.close_settings()
