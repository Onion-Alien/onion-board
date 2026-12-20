"""Import from Soundpad: reading its sound list, and bringing the sounds into the board."""
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtWidgets import QMessageBox

from conftest import process_events
from soundboard.sounds import library
from soundboard import otherboards
from soundboard.otherboards import soundpad
from soundboard.sounds.library import SR
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen
from soundboard.ui.kit.dialogs import modalframe


def _wav(path: Path, freq: float) -> Path:
    t = np.arange(SR // 10) / SR
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.stack([np.sin(2 * np.pi * freq * t)] * 2, 1) * 0.3, SR)
    return path


def _board(tmp_path) -> Path:
    """A Soundpad list like the ones it saves: one absolute path, the rest relative to
    `rel`, one file gone, nested categories and the hidden built-in list."""
    sounds = tmp_path / "My sounds"
    _wav(sounds / "bruh.wav", 300)
    _wav(sounds / "sub" / "vine boom.wav", 500)
    other = _wav(tmp_path / "elsewhere" / "airhorn.wav", 700)
    spl = tmp_path / "Leppsoft" / "soundlist.spl"
    spl.parent.mkdir()
    spl.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<Soundlist rel="{sounds}">
  <Sound hash="1" url="bruh.wav" artist="" title="Bruh" duration="0:01" addedOn="2024-01-01"
         keyModifiers="2" key="49"/>
  <Sound hash="2" url="sub\\vine boom.wav" artist="Vine" title="Boom" keyModifiers="5" key="112"/>
  <Sound hash="3" url="{other}" title="" key="0"/>
  <Sound hash="4" url="gone.mp3" title="Gone"/>
  <Categories>
    <Category name="My Sounds" recordings="true" icon="stock_icon_cat_home">
      <Sound id="0"/><Sound id="1"/><Sound id="2"/><Sound id="3"/>
    </Category>
    <Category type="1" icon="stock_icon_cat_list" hidden="true"><Sound id="0"/></Category>
    <Category name="Memes">
      <Sound id="0"/><Sound id="1"/><Sound id="9"/>
      <Category name="Loud"><Sound id="2"/><Sound id="1"/></Category>
    </Category>
  </Categories>
</Soundlist>""", encoding="utf-8")
    return spl


@pytest.mark.windows   # Windows paths
def test_reads_names_paths_categories_and_hotkeys(tmp_path):
    entries = soundpad.read(_board(tmp_path))
    assert [e.name for e in entries] == ["Bruh", "Vine - Boom", "airhorn", "Gone"]
    assert [e.exists for e in entries] == [True, True, True, False]
    assert Path(entries[1].path) == tmp_path / "My sounds" / "sub" / "vine boom.wav"
    assert [e.tags for e in entries] == [["Memes"], ["Memes", "Loud"], ["Loud"], []]
    # keyModifiers are RegisterHotKey's: 2 = ctrl, 5 = alt + shift; key 0 = none
    assert [e.hotkey for e in entries] == ["ctrl+1", "alt+shift+f1", "", ""]
    ok, bad = otherboards.importable(entries)
    assert len(ok) == 3 and [e.name for e in bad] == ["Gone"]


# keyModifiers checked against Soundpad 4.0.35 itself (its Hotkey column): 1 Alt, 2 Ctrl,
# 4 Shift, 8 Win, 6 Ctrl+Shift
@pytest.mark.parametrize("key,mods,want", [
    ("49", "1", "alt+1"), ("50", "2", "ctrl+2"), ("51", "4", "shift+3"),
    ("52", "8", "windows+4"), ("53", "6", "ctrl+shift+5"), ("13", "0", "enter"),
    ("96", "8", "windows+num 0"), ("16", "0", ""),   # bare shift
    ("1", "0", ""), ("x", "0", ""), (None, None, "")])                    # mouse, junk
def test_hotkeys(key, mods, want):
    assert soundpad.hotkey(key, mods) == want


def test_not_a_sound_list(tmp_path):
    p = tmp_path / "x.spl"
    p.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(ValueError):
        soundpad.read(p)
    p.write_text("not xml at all", encoding="utf-8")
    with pytest.raises(ValueError):
        soundpad.read(p)


def test_finds_soundpads_list_only_when_its_there(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert soundpad.default_list() is None
    spl = _board(tmp_path)
    assert soundpad.default_list() == spl


@pytest.mark.windows   # Windows paths
def test_import_brings_the_board_over(main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    w.cfg.sounds[0].hotkey = "alt+shift+f1"    # already used here: left off the import
    w.cfg.copy_local_sounds = False   # "Copy into library" off: linked to its files
    asked, toasts = [], []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a) or QMessageBox.No)
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: toasts.append(text))
    w.impctl.import_other(soundpad.SOURCE)
    # picking "Import from Soundpad" was the yes: no "are you sure?" box, the missing
    # file is a toast
    assert process_events(qapp, lambda: any("Gone" in t for t in toasts))   # read on a thread
    assert not asked
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)
    new = {m.name: m for m in w.cfg.sounds[2:]}
    assert set(new) == {"Bruh", "Vine - Boom", "airhorn"}
    assert new["Bruh"].hotkey == "ctrl+1" and new["Vine - Boom"].hotkey == ""
    # each in a "Soundpad" category too, so they're easy to find, as well as its own
    assert new["Vine - Boom"].tags == ["Soundpad", "Memes", "Loud"]
    assert all(m.tags[0] == "Soundpad" for m in new.values())
    assert {"Soundpad", "Memes", "Loud"} <= set(w.cfg.categories)
    assert {n: Path(m.file) for n, m in new.items()} == {   # linked to Soundpad's files
        "Bruh": tmp_path / "My sounds" / "bruh.wav",
        "Vine - Boom": tmp_path / "My sounds" / "sub" / "vine boom.wav",
        "airhorn": tmp_path / "elsewhere" / "airhorn.wav"}
    assert not any(library.SOUNDS_DIR in Path(m.file).parents for m in new.values())
    assert (tmp_path / "My sounds" / "bruh.wav").is_file()   # Soundpad's own stay put
    assert not w.impctl._import_errors

    w.impctl.import_other(soundpad.SOURCE)                   # again: nothing doubled, no error list
    assert process_events(qapp, lambda: not w.impctl._pending_imports)
    assert len(w.cfg.sounds) == 5 and not w.impctl._import_errors


def test_reading_the_board_doesnt_block_the_window(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The board file can be tens of MB and its sounds on a network drive that's gone
    (seconds a file): import_other returns at once, the entries come back through a
    signal, and only the import runs on the UI thread."""
    w = main_window
    wav = _wav(tmp_path / "far" / "bruh.wav", 300)
    release, threads = threading.Event(), []

    def slow_read(_path):
        threads.append(threading.current_thread())
        release.wait(3)
        return [otherboards.Entry(name="Bruh", path=str(wav), exists=True)]
    src = otherboards.Source("slow", "Slowpad", (".slow",), lambda: None, slow_read)
    got = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    start = time.monotonic()
    w.impctl.import_other(src, str(tmp_path / "board.slow"))
    assert time.monotonic() - start < 1   # didn't wait for the read
    w.board_read.connect(lambda *a: got.append(a))   # it comes back through this
    release.set()
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 3)
    assert threads and threads[0] is not threading.main_thread()
    assert len(got) == 1
    assert w.cfg.sounds[-1].name == "Bruh"


def test_a_board_read_after_the_window_closed_is_dropped(main_window, monkeypatch):  # noqa: F811
    w = main_window
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(w, "_shut_down", True)
    entry = otherboards.Entry(name="x", path="C:/x.wav", exists=True)
    w.impctl._board_read(soundpad.SOURCE, "C:/b.spl", True, ([entry], [], [entry]))
    assert len(w.cfg.sounds) == 2


def test_a_dropped_spl_goes_to_the_soundpad_import(main_window, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(main_window.impctl, "import_other", lambda src, f: got.append((src.key, f)))
    main_window.impctl.import_files(["C:/x/list.SPL"])
    assert got == [("soundpad", "C:/x/list.SPL")]


@pytest.mark.windows   # Windows paths
def test_the_installers_box_imports_on_first_start_with_no_questions(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """Ticked in the installer, it leaves a note; the first start does the import with
    no question before or after (the tick was the yes), and only once."""
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: pytest.fail("asked"))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: pytest.fail("asked to keep"))
    w.impctl.import_queued()
    assert note.exists()                    # kept until they're in: closing now resumes
    w.impctl.import_queued()                # called again meanwhile: not a second import
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)
    assert process_events(qapp, lambda: not note.exists())
    w.impctl.import_queued()                            # no note: nothing happens
    assert not w.impctl._pending_imports and len(w.cfg.sounds) == 5


@pytest.mark.windows   # Windows paths
def test_closing_halfway_through_the_installers_import_carries_on_next_start(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The app closed with only some of the board in: the note is still there, and the
    next start brings in the rest, without the ones already in twice."""
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    w.impctl.import_queued()
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)
    # as if it had closed after the first: two never came in, and the note was left
    del w.cfg.sounds[3:]
    note.write_text("soundpad", encoding="utf-8")
    w.impctl.import_queued()
    assert process_events(qapp, lambda: not w.impctl._pending_imports and not note.exists()
                          and len(w.cfg.sounds) == 5)
    fps = [m.fingerprint for m in w.cfg.sounds[2:]]   # the board's three
    assert len(fps) == len(set(fps))     # none twice


@pytest.mark.windows   # Windows paths
def test_a_board_gets_its_own_category_shown_from_the_start(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The board's category is made and shown before the first sound is in, so each
    one lands there; the category showing before isn't put on them."""
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    w.cfg.categories.append("Old stuff")
    w.catctl.set_category("Old stuff")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    at_first = []
    real = w.impctl.on_imported

    def first(meta, data, err):
        if not at_first:
            at_first.append((w.cfg.category, w.catctl.cat_tabs.tabText(
                w.catctl.cat_tabs.currentIndex())))
        real(meta, data, err)
    toasts = []
    real_toast = w.toast
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: (toasts.append(text),
                                                         real_toast(text, *a, **k))[1])
    w.bridge.imported.disconnect()
    w.bridge.imported.connect(first)
    w.impctl.import_other(soundpad.SOURCE)
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)
    assert at_first == [("Soundpad", "Soundpad")]
    assert "✓ Added 3 sounds to Soundpad" in toasts   # the end says where they went
    new = w.cfg.sounds[2:]
    assert all("Soundpad" in m.tags and "Old stuff" not in m.tags for m in new)
    assert w.cfg.category == "Soundpad" and not w.impctl._boards


@pytest.mark.windows   # Windows paths
def test_a_board_with_nothing_new_leaves_no_empty_category(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    w.impctl.import_other(soundpad.SOURCE)
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)   # the delete's
    w.catctl.delete_category("Soundpad")   # the sounds stay, the tab goes
    assert "Soundpad" not in w.cfg.categories
    w.impctl.import_other(soundpad.SOURCE)   # all already here: nothing to add
    assert process_events(qapp, lambda: not w.impctl._pending_imports
                          and "Soundpad" not in w.cfg.categories)
    assert w.cfg.category == ""


@pytest.mark.windows   # Windows paths
def test_an_import_from_the_menu_is_not_asked_again(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: pytest.fail("asked to keep"))
    w.impctl.import_other(soundpad.SOURCE)
    assert process_events(qapp, lambda: not w.impctl._pending_imports and len(w.cfg.sounds) == 5)


@pytest.mark.windows   # Windows paths
@pytest.mark.parametrize("first", ["installer", "menu"])
def test_no_keep_box_when_they_imported_it_themselves(
        main_window, qapp, tmp_path, monkeypatch, first):  # noqa: F811
    """The installer's import is running (or still waiting) and they import the same
    board from the menu too: no "keep them?" box, and no sound twice."""
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: pytest.fail("asked to keep"))
    if first == "menu":
        w.impctl.import_other(soundpad.SOURCE)
        assert process_events(qapp, lambda: not w.impctl._pending_imports
                              and len(w.cfg.sounds) == 5)
        w.impctl.import_queued()
    else:
        w.impctl.import_queued()
        w.impctl.import_other(soundpad.SOURCE)
    assert process_events(qapp, lambda: not note.exists() and not w.impctl._pending_imports
                          and not w.impctl._boards and len(w.cfg.sounds) == 5)


def test_two_imports_together_decode_one_at_a_time(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The installer's import and the menu's, together: no two sounds are read side by
    side (long ones lagged the PC), and every sound still comes in once."""
    import threading
    import time

    from soundboard.features.sounds.imports import importcontrol
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    real = importcontrol.import_file
    lock = threading.Lock()
    now, most = [0], [0]

    def counted(*a, **k):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        try:
            time.sleep(0.05)
            return real(*a, **k)
        finally:
            with lock:
                now[0] -= 1
    monkeypatch.setattr(importcontrol, "import_file", counted)
    w.impctl.import_queued()
    w.impctl.import_other(soundpad.SOURCE)
    assert process_events(qapp, lambda: not note.exists() and not w.impctl._pending_imports
                          and not w.impctl._boards and len(w.cfg.sounds) == 5)
    assert most[0] == 1


@pytest.mark.windows   # Windows paths
def test_the_installers_box_waits_for_the_setup_guide_and_says_where_from(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The first start opens the setup guide: the import only starts once it's closed
    (its card was stuck over the guide), and the card names the other soundboard."""
    from soundboard.features.setup.wizard import setupwizard
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    during = []
    monkeypatch.setattr(setupwizard.SetupWizard, "exec",
                        lambda self: during.append(note.exists() and not w.impctl._pending_imports))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    texts = []
    real_toast = w.toast
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: (texts.append(text),
                                                         real_toast(text, *a, **k))[1])
    w.run_setup()
    assert during == [True] and note.exists()     # nothing started while it was up
    assert process_events(qapp, lambda: not note.exists() and not w.impctl._pending_imports
                          and len(w.cfg.sounds) == 5)
    assert any("Bringing your sounds over from Soundpad" in t for t in texts)


def test_a_queued_import_with_soundpad_gone_does_nothing(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("APPDATA", str(tmp_path))
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getOpenFileName",
                        lambda *a, **k: pytest.fail("opened a file picker"))
    main_window.impctl.import_queued()
    assert process_events(qapp, lambda: not note.exists())   # read on a thread
    assert len(main_window.cfg.sounds) == 2


def test_the_installer_offers_it_only_when_soundpad_is_there():
    iss = (Path(__file__).parent.parent.parent / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text("utf-8")
    assert "if Preview or HasSoundpad then" in iss
    assert r"Leppsoft\soundlist.spl" in iss and otherboards.QUEUED_NAME in iss


@pytest.mark.windows   # Windows paths
def test_the_import_card_stays_on_the_window_with_a_small_box_in_front(
        main_window, qapp, tmp_path, monkeypatch):  # noqa: F811
    """The installer's import running while headphones-or-speakers was up: its card went
    on the box in front and hid both tiles. It belongs to the window behind."""
    from PySide6.QtWidgets import QApplication

    from soundboard.ui.kit import toast
    from soundboard.features.setup.guides import chatguide
    w = main_window
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _board(tmp_path)
    note = library.APP_DIR / otherboards.QUEUED_NAME
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("soundpad", encoding="utf-8")
    box = chatguide.HearOnDialog(w)
    box.open()
    assert QApplication.activeModalWidget() is box
    on_window = []
    real = toast.show

    def seen(*a, **k):
        t = real(*a, **k)
        on_window.append(t is not None and t.parent() is w)
        return t
    monkeypatch.setattr(toast, "show", seen)
    from soundboard.ui.kit import busy
    monkeypatch.setattr(busy.toastmod, "show", seen)
    w.impctl.import_queued()
    assert process_events(qapp, lambda: not note.exists() and not w.impctl._pending_imports)
    assert on_window and all(on_window)   # progress, done, and the "very short" one
    assert not [c for c in box.findChildren(toast._Toast) if c.isVisible()]
    assert box.isVisible()                # and it's still waiting for its answer
    box.reject()
    box.deleteLater()
