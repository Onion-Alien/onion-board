"""The Sounds tab's "Sounds folder": it opens the folder the sounds are kept in, and
sound files dragged into that folder in Explorer join the board by themselves."""
import numpy as np
import pytest
import soundfile as sf
from conftest import loose_look, process_events, windows_cant_read
from PySide6.QtGui import QDesktopServices
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen

from soundboard.sounds import library
from soundboard.sounds.library import SR, Config, SoundMeta
from soundboard.features.sounds.imports import importcontrol


@pytest.fixture
def window(main_window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(importcontrol, "LOOSE_WAIT_MS", 50)
    main_window.impctl._loose_timer.setInterval(50)
    return main_window


def _wav(path, ms=300):
    t = np.arange(SR * ms // 1000) / SR
    sf.write(path, np.stack([np.sin(2 * np.pi * 330 * t)] * 2, 1) * 0.3, SR)


def test_loose_sounds_are_only_files_put_there_by_hand(app_dir):
    library.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
    ours = library.SOUNDS_DIR / "0123456789_Boom.wav"     # the library's own name
    mine = library.SOUNDS_DIR / "Bruh.wav"
    other = library.SOUNDS_DIR / "notes.txt"
    used = library.SOUNDS_DIR / "Kept.mp3"
    for p in (ours, mine, other, used):
        p.write_bytes(b"x")
    cfg = Config(sounds=[SoundMeta(id="a", name="Kept", file=str(used))])
    assert library.loose_sounds(cfg) == [mine]


def test_a_file_windows_cant_read_doesnt_stop_the_sounds_folders_walks(app_dir, monkeypatch):
    from soundboard.sounds.config import _library_audio
    (library.SOUNDS_DIR / "kept").mkdir(parents=True, exist_ok=True)
    mine = library.SOUNDS_DIR / "Bruh.wav"
    ours = library.SOUNDS_DIR / "kept" / "Boom.wav"
    for p in (mine, ours, library.SOUNDS_DIR / "bad.wav", library.SOUNDS_DIR / "kept" / "bad.wav"):
        p.write_bytes(b"x")
    windows_cant_read(monkeypatch, "bad.wav")
    assert library.loose_sounds(Config()) == [mine]
    assert _library_audio() == [ours]


def test_a_sound_dragged_into_the_folder_joins_the_board(window, qapp):
    dropped = library.SOUNDS_DIR / "Vine boom.wav"
    _wav(dropped)
    window.impctl._loose_timer.start()           # what the folder watcher does on a change
    assert process_events(qapp, lambda: any(m.name == "Vine boom" for m in window.cfg.sounds))
    m = next(m for m in window.cfg.sounds if m.name == "Vine boom")
    assert m.id in window.pads and m.duration > 0
    assert library.Path(m.file).is_file() and not dropped.exists()   # kept once, as ours
    assert process_events(qapp, lambda: not window.impctl._pending_imports)
    loose_look(window)
    assert [s.name for s in window.cfg.sounds].count("Vine boom") == 1


def test_a_file_still_copying_in_waits(window, qapp):
    loose_look(window)                    # (none still going from the start)
    dropped = library.SOUNDS_DIR / "Big.wav"
    _wav(dropped)
    loose_look(window)                    # first look: noted, not taken yet
    assert dropped in window.impctl._loose_sizes and not window.impctl._pending_imports
    _wav(dropped, 600)                    # it grew meanwhile
    loose_look(window)
    assert dropped in window.impctl._loose_sizes and not window.impctl._pending_imports
    loose_look(window)                    # the same twice: done copying
    assert process_events(qapp, lambda: any(m.name == "Big" for m in window.cfg.sounds))


def test_the_folder_is_listed_off_the_ui_thread(window, qapp, monkeypatch):
    """Each look listed and checked the sounds folder on the UI thread, set off by
    anything changing in it: a big folder, or one on OneDrive or a sleeping drive,
    froze the window. It's listed on a thread, one look at a time, and the window
    only takes the answer."""
    import threading
    import time
    loose_look(window)
    gate, threads, real = threading.Event(), [], importcontrol.loose_sounds

    def slow(cfg):
        threads.append(threading.current_thread())
        gate.wait(3)
        return real(cfg)
    monkeypatch.setattr(importcontrol, "loose_sounds", slow)
    _wav(library.SOUNDS_DIR / "Slow.wav")
    t0 = time.monotonic()
    window.impctl._take_loose()
    assert time.monotonic() - t0 < 0.5
    assert process_events(qapp, lambda: threads, 3)
    window.impctl._take_loose()                  # while it's still listing: no second one
    assert len(threads) == 1 and threads[0] is not threading.main_thread()
    gate.set()
    assert process_events(qapp, lambda: any(m.name == "Slow" for m in window.cfg.sounds))


def test_the_button_opens_the_sounds_folder(window, monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u))
    window.btn_folder.click()
    assert opened and library.Path(opened[0].toLocalFile()) == library.SOUNDS_DIR


def test_with_no_folders_by_source_a_dropped_sound_is_used_where_it_is(window, qapp,
                                                                       monkeypatch):
    """Copied in, it came out "Name (2)" beside the one dropped there (deleted then)."""
    from soundboard.sounds.soundfiles import files
    monkeypatch.setattr(files, "ORGANIZE_BY_SOURCE", False)
    dropped = library.SOUNDS_DIR / "Bonk.wav"
    _wav(dropped)
    window.impctl._loose_timer.start()
    assert process_events(qapp, lambda: any(m.name == "Bonk" for m in window.cfg.sounds))
    m = next(m for m in window.cfg.sounds if m.name == "Bonk")
    assert library.Path(m.file) == dropped and dropped.is_file() and library.owns(m.file)
    assert process_events(qapp, lambda: not window.impctl._pending_imports)
    assert not (library.SOUNDS_DIR / "Bonk (2).wav").exists()
