"""Settings > Storage > Sounds folder > Change: the library moves to a folder the user
picks (another drive, a synced folder) and back, without losing a sound when it stops
half-way."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from conftest import process_events
from test_mainwindow import window  # noqa: F401

from engine.playback.engine import SR
from soundboard.sounds.soundfiles import files
from soundboard.sounds import library, paths
from soundboard.sounds.storage import movejobs, relocate
from soundboard.sounds.library import Config


@pytest.fixture
def out(tmp_path_factory):
    """Somewhere outside the app folder (the tests' app folder is tmp_path)."""
    return tmp_path_factory.mktemp("elsewhere")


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


def _run(job, cfg, more=()):
    """One move to its end, as the window runs it (the switch on the mover's thread)."""
    mover = None

    def moved(_j, pairs):
        movejobs.apply([*cfg.sounds, *more], pairs)

    def switch(j):
        done = {} if j.rename else {i.old: i.new for i in j.items if i.done}
        mover.switched(relocate.commit(cfg, list(more), done, Path(j.new_root)))
    mover = movejobs.Mover(paths.APP_DIR, moved, switch, lambda _j: None)
    mover.add(job)
    assert mover.wait(10)
    return mover


@pytest.mark.parametrize("copy", [False, True], ids=["same drive", "another drive"])
def test_the_sounds_move_and_the_next_start_finds_them(app_dir, tmp_path, out, monkeypatch,
                                                         copy):
    if copy:
        monkeypatch.setattr(movejobs, "_same_drive", lambda a, b: False)
    cfg = _library(tmp_path)
    a, b, linked = cfg.sounds
    old = library.SOUNDS_DIR
    new = relocate.check(out / "Sound Effects")
    job = movejobs.plan_folder(cfg.sounds, new)
    assert len(job.items) == 2 and job.rename is not copy
    _run(job, cfg)
    assert job.state == movejobs.DONE
    assert library.SOUNDS_DIR == new == paths.SOUNDS_DIR
    assert a.file == str(new / "YouTube" / "Boom.wav")
    assert b.file == str(new / "My sounds" / "Bonk.wav")
    assert (new / "YouTube" / "Boom.txt").is_file()   # where it came from, too
    assert linked.file == str(tmp_path / "mine" / "c.wav")   # a file on the PC stays
    assert not (old / "YouTube").exists() and not (old / "My sounds").exists()
    # the next start: the pointer file names the folder, the settings are relative to it
    assert (paths.APP_DIR / paths.LIBRARY_POINTER).read_text(encoding="utf-8") == str(new)
    assert paths._picked_sounds_dir() == new
    again = Config.from_raw(cfg.to_raw())
    assert [m.file for m in again.sounds] == [m.file for m in cfg.sounds]
    # and back to the default folder: the pointer goes
    back = relocate.check(paths.default_sounds_dir())
    _run(movejobs.plan_folder(cfg.sounds, back), cfg)
    assert not (paths.APP_DIR / paths.LIBRARY_POINTER).exists()
    assert a.file == str(back / "YouTube" / "Boom.wav")


def test_not_organized_by_source_they_land_straight_in_the_folder(app_dir, tmp_path, out,
                                                                    monkeypatch):
    cfg = _library(tmp_path)
    new = relocate.check(out / "flat")
    (new / "Boom.wav").write_bytes(b"theirs")   # a file of the user's already there
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    _run(movejobs.plan_folder(cfg.sounds, new), cfg)
    assert cfg.sounds[0].file == str(new / "Boom (2).wav")
    assert (new / "Boom.wav").read_bytes() == b"theirs"
    assert cfg.sounds[1].file == str(new / "Bonk.wav")
    assert not [p for p in new.iterdir() if p.is_dir()]


@pytest.mark.parametrize("copy", [False, True], ids=["same drive", "another drive"])
def test_stopped_or_failed_nothing_changes(app_dir, tmp_path, out, monkeypatch, copy):
    if copy:
        monkeypatch.setattr(movejobs, "_same_drive", lambda a, b: False)
    cfg = _library(tmp_path)
    before = [m.file for m in cfg.sounds]
    new = relocate.check(out / "x")
    # Cancel half-way: the first file went, then it's stopped
    job = movejobs.plan_folder(cfg.sounds, new)
    mover = None
    real = movejobs._move_file if not copy else movejobs.shutil.copy2

    def first_then_stop(a, b):
        mover.cancel(job.id)
        return real(a, b)
    if copy:
        monkeypatch.setattr(movejobs.shutil, "copy2", first_then_stop)
    else:
        monkeypatch.setattr(movejobs, "_move_file", first_then_stop)
    mover = movejobs.Mover(paths.APP_DIR, lambda j, p: movejobs.apply(cfg.sounds, p),
                           lambda j: None, lambda j: None)
    mover.add(job)
    assert mover.wait(10)
    if copy:   # (the real copy again for the rest)
        monkeypatch.setattr(movejobs.shutil, "copy2", real)
    else:
        monkeypatch.setattr(movejobs, "_move_file", real)
    assert job.state == movejobs.STOPPED and not job.can_undo()
    assert [m.file for m in cfg.sounds] == before and all(Path(f).is_file() for f in before)
    assert not list(new.rglob("*.wav"))
    # settings that can't be saved: everything goes back too
    monkeypatch.setattr(Config, "save", lambda self: False)
    job = _run(movejobs.plan_folder(cfg.sounds, new), cfg).jobs[-1]
    assert job.state == movejobs.FAILED
    assert [m.file for m in cfg.sounds] == before and library.SOUNDS_DIR != new
    assert all(Path(f).is_file() for f in before) and not list(new.rglob("*.wav"))
    assert not (paths.APP_DIR / paths.LIBRARY_POINTER).exists()


def test_folders_that_cant_be_the_library(app_dir, out):
    here = library.SOUNDS_DIR
    here.mkdir(parents=True, exist_ok=True)
    for bad in (here, here / "inner", paths.APP_DIR, paths.APP_DIR / "cache",
                Path(here.anchor), Path("relative")):
        with pytest.raises(relocate.Refused):
            relocate.check(bad)
    assert relocate.check(out / "fine") == out / "fine"


def test_change_in_settings_moves_the_library(window, qapp, tmp_path, out, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QFileDialog

    from soundboard.ui.kit.dialogs import modalframe
    m, _ = library.import_file(str(_wav(tmp_path / "src" / "a.wav")), "#1", name="Boom")
    window.cfg.sounds.append(m)
    target = out / "Sound Effects"
    asked = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(target)))
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: asked.append(a) or True)
    d = window.setctl.open_settings("storage")
    assert not d.library_default.isVisibleTo(d)   # in the default folder already
    d.library_change.click()  # Move to another folder…
    assert asked and str(target) in asked[0][2]
    assert process_events(qapp, lambda: library.SOUNDS_DIR == target, 5)
    assert m.file == str(target / "My sounds" / "Boom.wav") and Path(m.file).is_file()
    assert process_events(qapp, lambda: not window.movectl.busy(), 5)
    assert not (paths.default_sounds_dir() / "My sounds").exists()
    assert window.movectl.window is not None   # the Moves window showed it
    assert process_events(qapp, lambda: d.library_folder.toolTip() == str(target), 5)
    assert d.library_default.isVisibleTo(d)
    window.setctl.close_settings()
