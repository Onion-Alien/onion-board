"""The board features in the real MainWindow (offscreen, no devices or hotkeys):
categories, undo after Remove, export / import, the trim control, the tray."""
from pathlib import Path

from conftest import loose_look, process_events, said, unsay, windows_cant_read
from soundboard.core.userdata import backup
from soundboard.features.sounds.editor.dialogs import EditDialog
from soundboard.ui.kit import toast
import pytest
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen
from soundboard.ui.kit.dialogs import modalframe


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


def _visible(w):
    return [m.id for m in w.cfg.sounds if not w.pads[m.id].property("filtered")]


def test_categories_filter_the_pads_and_the_overlay(window):
    assert window.catctl.new_category(name="Memes") == "Memes"
    assert window.cfg.category == "Memes" and _visible(window) == []   # new, empty page
    window.catctl.toggle_tag("s1", "Memes")
    assert _visible(window) == ["s1"] and window.overlay.sounds()[0].id == "s1"
    window.catctl.set_category("")
    assert _visible(window) == ["s0", "s1"] and len(window.overlay.sounds()) == 2
    window.search.setText("mem")                   # the search box finds categories too
    assert _visible(window) == ["s1"]
    window.search.setText("")
    # the overlay's category key walks All -> Memes -> All, and the tab follows
    window.overlay.next_category()
    assert window.cfg.category == "Memes" and window.catctl.cat_tabs.currentIndex() == 1
    window.overlay.next_category()
    assert window.cfg.category == "" and window.catctl.cat_tabs.currentIndex() == 0


def test_plus_opens_a_name_box_right_after_the_tabs(window):
    """The "+" swaps itself for a box where the new tab will show: Enter adds the
    category, Esc and an empty Enter just put the "+" back. No pop-up."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    cat = window.catctl
    box = cat.cat_name_box
    cat.btn_cat_add.click()
    QApplication.processEvents()
    assert box.isVisible() and not cat.btn_cat_add.isVisible()
    last = cat.cat_tabs.tabRect(cat.cat_tabs.count() - 1)
    assert box.x() - (cat.cat_tabs.x() + last.right()) < 16   # right after the last tab
    QTest.keyClicks(box, "Memes")
    QTest.keyClick(box, Qt.Key.Key_Escape)           # Esc: nothing added
    assert not box.isVisible() and cat.btn_cat_add.isVisible()
    assert "Memes" not in window.cfg.categories
    cat.btn_cat_add.click()
    assert box.text() == ""                          # starts empty again
    QTest.keyClick(box, Qt.Key.Key_Return)           # empty Enter: nothing either
    assert not box.isVisible() and window.cfg.categories == []
    cat.btn_cat_add.click()
    QTest.keyClicks(box, "Memes")
    QTest.keyClick(box, Qt.Key.Key_Return)
    assert window.cfg.categories == ["Memes"] and window.cfg.category == "Memes"
    assert not box.isVisible() and cat.btn_cat_add.isVisible()


def test_web_results_put_a_back_button_in_place_of_the_category_tabs(window, monkeypatch):
    """The category tabs pick pads, so they step aside while web results take the
    pads' place; the results' own back button brings both back. The new-category
    button is a "+" right after the last tab, not across the window."""
    window.catctl.new_category(name="Memes")
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    cat = window.catctl
    assert cat.btn_cat_add.text() == "" and cat.btn_cat_add.toolTip()
    assert cat.btn_cat_add.x() < cat.cat_tabs.geometry().right() + 40
    last = cat.cat_tabs.tabRect(cat.cat_tabs.count() - 1)
    assert cat.btn_cat_add.x() - (cat.cat_tabs.x() + last.right()) < 16   # no gap
    monkeypatch.setattr(window.ytresults, "available", lambda: True)
    monkeypatch.setattr(window.ytresults, "search", lambda q: window.ytresults.show() or True)
    window.search.setText("test tone")
    window.searchctl.search_youtube()
    assert not window.catctl._cat_row.isVisibleTo(window) and window.ytresults.isVisibleTo(window)
    window.ytresults.btn_back.click()
    assert window.catctl._cat_row.isVisibleTo(window) and window._pads_scroll.isVisibleTo(window)
    assert window.ytresults.isHidden()


def test_a_dragged_category_tab_is_drawn_once(window):
    """Qt floats a picture of a dragged tab over the bar, which draws the tab too; with
    our see-through tabs both showed and the name looked doubled."""
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QWidget
    from PySide6.QtGui import QPaintEvent
    tabs = window.catctl.cat_tabs
    floating = QWidget(tabs)   # the kind of child Qt makes for the dragged tab
    assert tabs.eventFilter(floating, QPaintEvent(floating.rect()))
    assert not tabs.eventFilter(floating, QEvent(QEvent.Type.Show))


def test_my_sounds_shows_all_the_pads_not_the_ones_matching_the_web_search(
        window, monkeypatch):
    """The search box filters the pads too: back from a web search, the query still in
    it hid every pad that didn't match it."""
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    shown = lambda: sum(p.isVisibleTo(window) for p in window.grid.pads)  # noqa: E731
    everything = shown()
    assert everything
    monkeypatch.setattr(window.ytresults, "available", lambda: True)

    def search(q):
        window.ytresults.query = q
        window.ytresults.show()
        return True
    monkeypatch.setattr(window.ytresults, "search", search)
    window.search.setText("cat meow")
    window.searchctl.search_youtube()
    window.ytresults.btn_back.click()
    assert window.search.text() == "" and shown() == everything
    window.search.setText("cat meow")
    window.searchctl.search_youtube()
    window.search.setText("boom")            # typed something else since: it stays
    window.ytresults.btn_back.click()
    assert window.search.text() == "boom"


def test_rename_and_delete_category_keep_the_sounds(window, monkeypatch):
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    window.catctl.new_category("s0", name="Game")
    assert window.meta("s0").tags == ["Game"] and window.cfg.category == ""
    window.catctl.set_category("Game")
    window.catctl.rename_category("Game", "Game 1")
    assert window.meta("s0").tags == ["Game 1"] and window.cfg.category == "Game 1"
    assert window.catctl.cat_tabs.tabText(1) == "Game 1"
    window.catctl.delete_category("Game 1")
    assert window.cfg.categories == [] and window.meta("s0").tags == []
    assert window.cfg.category == "" and len(window.cfg.sounds) == 2


def test_a_deleted_category_comes_back_with_undo(window, monkeypatch):
    """Deleting a category said nothing and had no way back: its toast's Undo brings
    it back in its place, with its sounds, colour and hotkey."""
    from soundboard.ui.kit import toast
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    window.catctl.new_category("s0", name="Memes")
    window.catctl.new_category("s1", name="Quotes")
    window.cfg.category_colors["Memes"] = "#ff0000"
    window.cfg.category_hotkeys["Memes"] = "ctrl+alt+9"
    window.catctl.delete_category("Memes")
    assert window.cfg.categories == ["Quotes"] and window.meta("s0").tags == []
    card = [t for t in toast.shown(window) if t.key == "category-deleted"]
    assert card and "Memes" in card[0].text()
    card[0].card.action.click()
    assert window.cfg.categories == ["Memes", "Quotes"]
    assert window.meta("s0").tags == ["Memes"]
    assert window.cfg.category_colors["Memes"] == "#ff0000"
    assert window.cfg.category_hotkeys["Memes"] == "ctrl+alt+9"


def test_a_sound_played_while_muted_says_only_you_hear_it(window, qapp, monkeypatch):
    """Live off: a hotkey or the control API played into your headphones only, with
    nothing saying why nobody else heard it. Once per mute."""
    _loaded(window, qapp)
    monkeypatch.setattr(window.routectl, "_main_name", lambda: "CABLE Input")
    monkeypatch.setattr(window.engine, "play", lambda *a, **k: object())
    window.cfg.route = "device"
    window.set_sending(False)
    window.playctl.play("s0")
    assert "only you hear" in said(window)
    unsay(window)
    window.playctl.play("s1")
    assert "only you hear" not in said(window)   # once per mute
    window.set_sending(True)
    window.playctl.play("s0")
    assert "only you hear" not in said(window)


def test_new_sounds_land_in_the_category_on_show(window):
    from soundboard.sounds.library import SoundMeta
    window.catctl.new_category(name="Clips")
    m = SoundMeta(id="n1", name="new", file="x.wav")
    window.impctl._pending_imports = 1
    window.impctl.on_imported(m, None, "")
    assert m.tags == ["Clips"] and "n1" in _visible(window)


def _loaded(window, qapp):
    assert process_events(qapp, lambda: all(m.id in window.audio for m in window.cfg.sounds))


def _undo_card(w):
    from soundboard.ui.kit import toast
    return [t for t in toast.shown(w) if t.key == "undo-sounds"]


def test_remove_can_be_undone_then_goes_for_good(window, qapp):
    _loaded(window, qapp)
    m1 = window.meta("s1")
    data = window.audio["s1"]
    window.rmctl.remove_sound("s1")
    assert window.meta("s1") is None and _undo_card(window)
    assert Path(m1.file).exists()                  # nothing deleted yet
    window.rmctl.undo_remove()
    assert [m.id for m in window.cfg.sounds] == ["s0", "s1"]
    assert window.audio["s1"] is data and not _undo_card(window)
    window.rmctl.remove_sound("s0")
    window.rmctl.remove_sound("s1")                      # the first removal is final now
    assert len(window.rmctl._removed) == 1 and window.cfg.sounds == []
    window.rmctl._finish_removals()
    assert window.rmctl._removed == [] and not _undo_card(window)


def test_undo_says_the_sounds_are_back(window, qapp):
    """The pad coming back may be off screen: a card says it, for one or several."""
    _loaded(window, qapp)
    window.rmctl.remove_sound("s0")
    next(t for t in toast.shown(window) if t.key == "undo-sounds").card.action.click()
    back = [t for t in toast.shown(window) if t.text() == "“Boom” is back."]
    assert back and back[0].kind == "ok" and not _undo_card(window)
    unsay(window)
    window.rmctl.remove_sounds(["s0", "s1"])
    window.rmctl.undo_remove()   # Ctrl+Z
    assert said(window) == "2 sounds are back."


def test_remove_is_finished_on_close(window):
    window.rmctl.remove_sound("s0")
    window.close()
    assert window.rmctl._removed == []


def test_missing_fingerprints_are_read_off_the_ui_thread(window, qapp, monkeypatch):
    """Sounds imported before fingerprints existed get one as they load, worked out
    by the load thread: the UI thread reads no sound file for it while the window
    comes up."""
    import threading
    from soundboard.features.sounds import soundscontrol
    _loaded(window, qapp)
    on_ui = []
    real = soundscontrol.fingerprint

    def fp(path):
        on_ui.append(threading.current_thread() is threading.main_thread())
        return real(path)
    monkeypatch.setattr(soundscontrol, "fingerprint", fp)
    for m in window.cfg.sounds:
        m.fingerprint = ""
        window.audio.pop(m.id, None)
    window.soundctl._load_all()
    _loaded(window, qapp)
    assert all(m.fingerprint == real(m.file) for m in window.cfg.sounds)
    assert on_ui and not any(on_ui)
    assert window.soundctl._fingerprints == {}


def test_export_then_import_through_the_window(window, qapp, tmp_path):
    _loaded(window, qapp)   # loading fills in the fingerprints the import compares
    out = tmp_path / "pack.zip"
    window.impctl._export(str(out), list(window.cfg.sounds), with_settings=False)
    assert process_events(qapp, lambda: "Exported" in said(window))
    assert len(backup.read(out).sounds) == 2
    window.impctl.import_package(str(out))                # all already here: nothing added
    assert process_events(qapp, lambda: "Imported" in said(window))
    assert "2 already" in said(window) and len(window.cfg.sounds) == 2
    for sid in ("s0", "s1"):
        window.rmctl.remove_sound(sid)
    window.rmctl._finish_removals()
    unsay(window)
    window.impctl.import_package(str(out))
    assert process_events(qapp, lambda: "Imported" in said(window))
    assert [m.name for m in window.cfg.sounds] == ["Boom", "Airhorn"]
    _loaded(window, qapp)


def test_export_leaves_out_an_unreadable_sound_and_says_so(window, qapp, tmp_path,
                                                          monkeypatch):
    import builtins
    real_open, locked = builtins.open, window.cfg.sounds[0].file

    def fake_open(file, *a, **kw):   # held open by another program
        if str(file) == locked:
            raise PermissionError(13, "The process cannot access the file", locked)
        return real_open(file, *a, **kw)
    monkeypatch.setattr(builtins, "open", fake_open)
    out = tmp_path / "pack.zip"
    window.impctl._export(str(out), list(window.cfg.sounds), with_settings=False)
    assert process_events(qapp, lambda: "Exported" in said(window))
    assert "Exported 1 sound" in said(window)
    assert "1 sound couldn't be read and was left out" in said(window)
    assert len(backup.read(out).sounds) == 1


def test_zip_files_go_to_the_importer(window, qapp, monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(window.impctl, "import_package", got.append)
    window.impctl.import_files([str(tmp_path / "board.zip")])   # looked into on a worker
    assert process_events(qapp, lambda: got)
    assert got == [str(tmp_path / "board.zip")]


def _wav_bytes(tmp_path, freq):
    import numpy as np
    import soundfile as sf
    from soundboard.sounds.library import SR
    t = np.arange(SR // 10) / SR
    p = tmp_path / f"{freq}.wav"
    sf.write(p, np.stack([np.sin(2 * np.pi * freq * t)] * 2, 1) * 0.3, SR)
    return p.read_bytes()


def test_a_zip_of_sounds_imports_like_dropped_files(window, qapp, tmp_path):
    import zipfile
    z = tmp_path / "memes.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Bruh.wav", _wav_bytes(tmp_path, 300))
        f.writestr("more/Vine boom.wav", _wav_bytes(tmp_path, 500))
        f.writestr("readme.txt", "hi")
    loose = tmp_path / "Oof.wav"
    loose.write_bytes(_wav_bytes(tmp_path, 700))
    window.impctl.import_files([str(z), str(loose)])     # a multi-select: a zip and a file
    assert process_events(qapp, lambda: not window.impctl._pending_imports
                          and len(window.cfg.sounds) == 5)
    assert [m.name for m in window.cfg.sounds[2:]] == ["Oof", "Bruh", "Vine boom"]
    assert all(Path(m.file).is_file() and m.duration > 0 for m in window.cfg.sounds[2:])
    assert not window.impctl._import_errors


def test_dropped_folders_open_up_into_sounds_and_zips(tmp_path):
    from soundboard.ui.kit.widgets import expand_dropped
    d = tmp_path / "pack"
    (d / "sub").mkdir(parents=True)
    for n in ("a.mp3", "sub/b.wav", "c.zip", "notes.txt"):
        (d / n).write_bytes(b"x")
    got = expand_dropped([str(d), str(tmp_path / "x.wav")])
    assert [Path(f).name for f in got] == ["a.mp3", "c.zip", "b.wav", "x.wav"]


def test_a_dropped_folder_opens_up_past_260_letters(tmp_path):
    """With Windows' setting for long paths off (as it comes), what's in there wasn't seen."""
    from soundboard.ui.kit.widgets import expand_dropped
    from soundboard.win import winpath
    d = tmp_path / "pack"
    deep = d / ("artist " * 14).strip() / ("album " * 16).strip() / ("disc " * 16).strip()
    Path(winpath.long(deep)).mkdir(parents=True)
    for f in (d / "a.mp3", deep / "b.wav"):
        Path(winpath.long(f)).write_bytes(b"x")
    assert len(str(deep)) > 260
    got = expand_dropped([str(d)])
    assert sorted(got) == sorted([str(d / "a.mp3"), str(deep / "b.wav")])
    assert all(winpath.usable(f).read_bytes() == b"x" for f in got)   # as an import opens it


def test_a_dropped_folder_skips_an_entry_windows_cant_read(tmp_path, monkeypatch, caplog):
    from soundboard.ui.kit.widgets import expand_dropped
    d = tmp_path / "pack"
    (d / "sub").mkdir(parents=True)
    for n in ("a.mp3", "bad.wav", "sub/b.wav"):
        (d / n).write_bytes(b"x")
    windows_cant_read(monkeypatch, "bad.wav")
    with caplog.at_level("WARNING"):
        got = expand_dropped([str(d)])
    assert [Path(f).name for f in got] == ["a.mp3", "b.wav"]
    assert [r for r in caplog.records if "bad.wav" in r.getMessage()]


def _walks_off_the_window(monkeypatch) -> list[bool]:
    """Each time a folder is looked through: True when it was on the window's thread."""
    import threading
    on_window, rglob = [], Path.rglob

    def watched(self, *a, **k):
        on_window.append(threading.current_thread() is threading.main_thread())
        return rglob(self, *a, **k)
    monkeypatch.setattr(Path, "rglob", watched)
    return on_window


def test_adding_a_folder_looks_through_it_off_the_window(window, qapp, tmp_path, monkeypatch):
    """A whole folder was looked through on the window's thread before anything else:
    a big one (a drive, Music on OneDrive) froze the window for 10-30 s (2.8.1's
    padgrid.py:451 from importcontrol.py:216)."""
    from PySide6.QtWidgets import QFileDialog
    d = tmp_path / "songs"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "Deep.wav").write_bytes(_wav_bytes(tmp_path, 300))
    on_window = _walks_off_the_window(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(d))
    next(a for a in window._add_menu.actions() if a.text() == "A whole folder").trigger()
    assert process_events(qapp, lambda: not window.impctl._pending_imports
                          and len(window.cfg.sounds) == 3)
    assert window.cfg.sounds[2].name == "Deep"
    assert on_window == [False]


def test_a_folder_dropped_on_the_window_is_looked_through_off_it(window, qapp, tmp_path,
                                                                 monkeypatch):
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent
    on_window = _walks_off_the_window(monkeypatch)
    for target, name, freq in ((window, "On the window", 500), (window.grid, "On the pads", 700)):
        d = tmp_path / name
        d.mkdir()
        (d / f"{name}.wav").write_bytes(_wav_bytes(tmp_path, freq))
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(str(d))])
        ev = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, md,
                        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        before = len(window.cfg.sounds)
        target.dropEvent(ev)
        assert process_events(qapp, lambda n=before + 1: not window.impctl._pending_imports
                              and len(window.cfg.sounds) == n)
    assert [m.name for m in window.cfg.sounds[2:]] == ["On the window", "On the pads"]
    assert on_window == [False, False]


def test_add_a_whole_folder_with_an_entry_windows_cant_read(window, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    d = tmp_path / "songs"
    d.mkdir()
    (d / "Good.wav").write_bytes(_wav_bytes(tmp_path, 300))
    (d / "bad.wav").write_bytes(b"x")
    windows_cant_read(monkeypatch, "bad.wav")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(d))
    next(a for a in window._add_menu.actions() if a.text() == "A whole folder").trigger()
    assert process_events(qapp, lambda: not window.impctl._pending_imports
                          and len(window.cfg.sounds) == 3)
    assert window.cfg.sounds[2].name == "Good"
    assert not window.impctl._import_errors


def test_picking_a_file_windows_cant_read_is_one_problem_and_the_rest_import(
        window, qapp, tmp_path, monkeypatch):
    bad, good = tmp_path / "bad.wav", tmp_path / "Good.wav"
    bad.write_bytes(b"x")
    good.write_bytes(_wav_bytes(tmp_path, 300))
    windows_cant_read(monkeypatch, "bad.wav")
    window.impctl.import_files([str(bad), str(good)])
    assert process_events(qapp, lambda: not window.impctl._pending_imports)
    assert [m.name for m in window.cfg.sounds[2:]] == ["Good"]


def test_effects_tab_has_the_trim(window):
    d = EditDialog(window.meta("s0"), window.hotkeys, lambda *a: None, window, tab="effects")
    tp = d.effects.trim
    assert not tp.isHidden() and abs(tp.length - 0.1) < 1e-3
    # it only picks the part that plays, and says so: someone hunted for the cut file
    assert not d.effects.trim_kept.isHidden() and "whole" in d.effects.trim_kept.text()
    assert d.effects.trim_hint.isHidden()
    tp.set_values(0.02, 0.08, emit=True)
    fx = d.effects.fx()
    assert fx["start"] == 0.02 and fx["end"] == 0.08
    d.effects.preset.setCurrentText("Nightcore")   # a preset keeps the trim
    assert d.effects.fx()["start"] == 0.02 and d.effects.preset.currentText() == "Nightcore"
    d.reject()


def test_a_maximised_window_stays_maximised(window, qapp):
    """Maximised, it opens maximised next time, and comes back from minimised (the
    taskbar, the tray) maximised: it used to come back as a normal window both times."""
    from PySide6.QtCore import QEvent
    from soundboard.sounds.library import Config
    from soundboard.ui.window import mainwindow
    window.show()
    window.showMaximized()
    qapp.processEvents()
    assert window.cfg.window_maximized
    window.showMinimized()
    qapp.processEvents()
    assert window.cfg.window_maximized   # minimised remembers what it was
    window.show_from_tray()
    qapp.processEvents()
    assert window.isMaximized()
    window.cfg.save()
    assert Config.load().window_maximized
    again = mainwindow.MainWindow()   # the next start
    try:
        again.soundctl._load_thread.join(15)
        again.show()
        qapp.processEvents()
        assert again.isMaximized()
    finally:
        again.close()
        again.soundctl._load_thread.join(15)
        again.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    window.showNormal()
    qapp.processEvents()
    assert not window.cfg.window_maximized


def test_place_window_rect_dual_horizontal_and_vertical_monitors():
    """Horizontal + vertical dual monitors (including negative coordinates), disconnected
    monitor fallback, resized monitor clamping, and maximized-on-other-monitor restore."""
    from PySide6.QtCore import QRect
    from soundboard.ui.window import mainwindow

    class _Screen:
        def __init__(self, name, x, y, w, h):
            self._name = name
            self._room = QRect(x, y, w, h)

        def name(self):
            return self._name

        def availableGeometry(self):  # noqa: N802 - Qt API
            return QRect(self._room)

    horiz = _Screen("HORIZ", 0, 0, 1920, 1040)
    vert_right = _Screen("VERT", 1920, -420, 1080, 1880)
    vert_left = _Screen("VERTL", -1080, -300, 1080, 1880)

    # Fits cleanly on the vertical monitor (negative top coordinate preserved verbatim).
    bounds = {"x": 2000, "y": -350, "w": 900, "h": 1600, "top": 31}
    rect, screen = mainwindow.place_window_rect(bounds, [horiz, vert_right], horiz)
    assert rect == QRect(2000, -350, 900, 1600) and screen is vert_right

    # Fits cleanly on a vertical monitor placed to the left (negative x preserved verbatim).
    left_bounds = {"x": -960, "y": -200, "w": 840, "h": 1500, "top": 31}
    rect, screen = mainwindow.place_window_rect(left_bounds, [horiz, vert_left], horiz)
    assert rect == QRect(-960, -200, 840, 1500) and screen is vert_left

    # Seam-spanning window with reachable title bar stays untouched.
    span = {"x": 1700, "y": 100, "w": 900, "h": 700, "top": 31}
    rect, screen = mainwindow.place_window_rect(span, [horiz, vert_right], horiz)
    assert rect == QRect(1700, 100, 900, 700) and screen is vert_right

    # Vertical monitor unplugged: falls back to primary, clamps height, keeps width, centered.
    rect, screen = mainwindow.place_window_rect(bounds, [horiz], horiz)
    assert screen is horiz
    assert rect.width() == 900 and rect.height() == 1040 - mainwindow.FRAME_ROOM
    assert rect.left() == 510 and rect.top() >= 31
    assert rect.bottom() <= horiz.availableGeometry().bottom()

    # Only a tiny sliver on primary after unplugging: treated as off-screen and centered.
    sliver = {"x": 1880, "y": 100, "w": 900, "h": 700, "top": 31}
    rect, screen = mainwindow.place_window_rect(sliver, [horiz], horiz)
    assert screen is horiz and rect == QRect(510, 170, 900, 700)

    # Resolution shrunk / title bar above taskbar: clamped back inside available area.
    too_big = {"x": 100, "y": 10, "w": 2200, "h": 1400, "top": 31}
    rect, screen = mainwindow.place_window_rect(too_big, [horiz], horiz)
    assert screen is horiz
    assert rect == QRect(0, 31, 1920, 1040 - 31)

    # Maximized window moved onto the vertical monitor (normalGeometry still on horizontal,
    # including a seam sliver overlapping vertical): opens on the vertical monitor.
    max_moved = {"x": 100, "y": 100, "w": 1180, "h": 720, "top": 31, "screen": "VERT"}
    rect, screen = mainwindow.place_window_rect(
        max_moved, [horiz, vert_right], horiz, maximized=True)
    assert screen is vert_right and vert_right.availableGeometry().contains(rect)

    max_sliver = {"x": 1000, "y": 100, "w": 1100, "h": 720, "top": 31, "screen": "VERT"}
    rect, screen = mainwindow.place_window_rect(
        max_sliver, [horiz, vert_right], horiz, maximized=True)
    assert screen is vert_right and vert_right.availableGeometry().contains(rect)

    # When not maximized, "screen" is ignored and normal coords win.
    rect, screen = mainwindow.place_window_rect(
        max_moved, [horiz, vert_right], horiz, maximized=False)
    assert screen is horiz and rect == QRect(100, 100, 1180, 720)

    # No screens at all or malformed bounds: caller falls back to start_size().
    assert mainwindow.place_window_rect(bounds, [], None) is None
    assert mainwindow.place_window_rect({"x": 0, "y": 0, "w": 10, "h": 10}, [horiz], horiz) is None


@pytest.mark.parametrize("maximized", [False, True])
@pytest.mark.parametrize("other_screen", [False, True])
def test_restarts_keep_the_exact_window_size(window, qapp, monkeypatch, other_screen, maximized):
    """The window has its saved place before Windows makes it. Made first, it got the main
    screen's title bar and borders: on a second screen with another scaling it came back
    2 px wider at every start. (Offscreen has no such borders, so `windowHandle()` is what
    tells the two apart here.)"""
    from PySide6.QtCore import QEvent, QRect
    from PySide6.QtWidgets import QApplication
    from soundboard.ui.window import mainwindow

    room = qapp.primaryScreen().availableGeometry()
    want = QRect(room.left() + 20, room.top() + 40, room.width() - 60, room.height() - 90)
    bounds = {"x": want.x(), "y": want.y(), "w": want.width(), "h": want.height(), "top": 31}
    if other_screen:   # the only screen there is isn't the main one
        monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: None))
    made = []   # at each placing: had Windows made the window already?
    place = mainwindow.MainWindow.setGeometry

    def placed(self, *a):
        made.append(self.windowHandle() is not None)
        place(self, *a)
    monkeypatch.setattr(mainwindow.MainWindow, "setGeometry", placed)
    for _start in range(3):
        made.clear()
        window.cfg.window_bounds, window.cfg.window_maximized = bounds, maximized
        window.cfg.save()
        again = mainwindow.MainWindow()
        try:
            again.soundctl._load_thread.join(15)
            assert made and not made[0]   # placed first, then made
            again.show()
            qapp.processEvents()
            assert again.isMaximized() == maximized
            assert (again.normalGeometry() if maximized else again.geometry()) == want
            bounds = dict(again.cfg.window_bounds)
        finally:
            again.close()
            again.soundctl._load_thread.join(15)
            again.deleteLater()
            qapp.sendPostedEvents(None, QEvent.DeferredDelete)
    assert QRect(*(bounds[k] for k in "xywh")) == want


def test_window_bounds_persist_and_survive_minimize_and_backup(window, qapp):
    """Normal size/position persists across restarts, minimizing never overwrites it,
    and corrupted configs or backups cannot poison window placement."""
    from PySide6.QtCore import QEvent, QRect
    from soundboard.core.userdata import backup
    from soundboard.sounds.library import Config
    from soundboard.ui.window import mainwindow

    assert {"window_bounds", "window_maximized"} <= backup.LOCAL_SETTINGS
    assert "window_bounds" in window.SETTINGS_PRINT_SKIP

    # Config validation rejects corrupt / undersized / bool values.
    assert Config.from_raw(
        {"window_bounds": {"x": 10, "y": 20, "w": 50, "h": 50}}).window_bounds == {}
    assert Config.from_raw(
        {"window_bounds": {"x": True, "y": 0, "w": 900, "h": 700}}).window_bounds == {}
    assert Config.from_raw(
        {"window_bounds": {"x": 200_000, "y": 0, "w": 900, "h": 700}}).window_bounds == {}
    loaded = Config.from_raw(
        {"window_bounds": {"x": 40, "y": 50, "w": 920, "h": 640, "top": 31, "screen": 123}})
    assert loaded.window_bounds == {"x": 40, "y": 50, "w": 920, "h": 640, "top": 31}
    assert "screen" not in Config.from_raw(
        {"window_bounds": {"x": 40, "y": 50, "w": 920, "h": 640, "top": 999,
                           "screen": "S" * 300}}).window_bounds
    assert "top" not in Config.from_raw(
        {"window_bounds": {"x": 40, "y": 50, "w": 920, "h": 640, "top": 999}}).window_bounds

    room = qapp.primaryScreen().availableGeometry()
    want_w = min(920, room.width() - 40)
    want_h = min(640, room.height() - 80)
    want_x = room.left() + 20
    want_y = room.top() + 30
    window.show()
    window.showNormal()
    window.setGeometry(QRect(want_x, want_y, want_w, want_h))
    qapp.processEvents()
    saved = dict(window.cfg.window_bounds)
    assert saved["x"] == want_x and saved["y"] == want_y
    assert saved["w"] == want_w and saved["h"] == want_h

    window.showMinimized()
    qapp.processEvents()
    assert window.cfg.window_bounds == saved   # minimised keeps the last normal bounds

    window.cfg.save()
    assert Config.load().window_bounds == saved

    # Backup import ignores another PC's window bounds and maximized flag.
    fresh = Config()
    backup.apply_settings(fresh, {"window_bounds": saved, "window_maximized": True})
    assert fresh.window_bounds == {} and not fresh.window_maximized

    again = mainwindow.MainWindow()
    try:
        again.soundctl._load_thread.join(15)
        assert again.geometry() == QRect(want_x, want_y, want_w, want_h)
        again.show()
        qapp.processEvents()
        assert again.geometry() == QRect(want_x, want_y, want_w, want_h)
    finally:
        again.close()
        again.soundctl._load_thread.join(15)
        again.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_without_a_tray_close_quits_and_never_starts_hidden(window):
    if window.tray is None:
        assert not window.can_hide()
    window.cfg.setup_done = False
    assert not window.can_hide()


def test_the_tray_menu_offers_the_discord_and_feedback(window, monkeypatch):
    """Near the bottom, above Quit: the Discord in the browser, the forms in the app."""
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon

    from soundboard.core.community import feedback
    from soundboard.ui.kit import busy
    opened = []
    monkeypatch.setattr(busy.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()))
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    old, quits = window.tray, QApplication.instance().quitOnLastWindowClosed()
    try:
        window._init_tray()
        acts = [a for a in window.tray.contextMenu().actions()]
        texts = [a.text() for a in acts if not a.isSeparator()]
        assert texts[-4:] == ["Join the Discord", "Send feedback", "Report a problem", "Quit"]
        next(a for a in acts if a.text() == "Join the Discord").trigger()
        next(a for a in acts if a.text() == "Send feedback").trigger()
        box = window.aboutctl.feedback_box
        assert box.isVisible()
        box.close()
        next(a for a in acts if a.text() == "Report a problem").trigger()
        box = window.aboutctl.report_box
        assert box.isVisible() and opened == [feedback.DISCORD_URL]
        box.close()
    finally:
        window.tray.hide()
        window.tray = old
        QApplication.instance().setQuitOnLastWindowClosed(quits)


def test_a_sound_on_the_undo_bar_isnt_taken_back_in_as_a_loose_file(window, qapp):
    """Its file is still in the sounds folder while Undo is up: the folder scan
    (set off by anything changing that folder, e.g. Recently deleted bringing one
    back) imported it again as a new sound, without its hotkey, and the bin's entry
    for it then pointed at a file that was gone."""
    import numpy as np
    import soundfile as sf

    from soundboard.sounds import library
    from soundboard.sounds.library import SR
    _loaded(window, qapp)
    m = window.meta("s1")
    library.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
    plain = library.SOUNDS_DIR / "Airhorn.wav"   # a plain name: an older or hand-put one
    t = np.arange(SR // 10) / SR   # its own sound: not a twin of Boom's
    sf.write(plain, np.stack([np.sin(2 * np.pi * 660 * t)] * 2, 1) * 0.3, SR)
    m.file, m.hotkey = str(plain), "ctrl+alt+2"
    window.rmctl.remove_sound("s1")
    for _ in range(3):   # two looks at the same size = "done copying in"
        loose_look(window)
    # an import runs on a thread: give one the time to land
    assert not process_events(qapp, lambda: len(window.cfg.sounds) > 1, timeout=3)
    assert [s.name for s in window.cfg.sounds] == ["Boom"]
    window.rmctl.undo_remove()
    assert [(s.name, s.hotkey) for s in window.cfg.sounds] == [("Boom", ""),
                                                               ("Airhorn", "ctrl+alt+2")]


def test_adding_a_sound_you_have_shows_it_ringed(window, qapp):
    """Add refused as already in the library: the board switches to a tab that shows
    that sound, picks it and a yellow ring pulses round its pad, then goes."""
    from soundboard.ui.kit import reveal
    window.cfg.sounds[0].fingerprint = "fp-boom"
    window.catctl.new_category(name="Memes")
    window.catctl.toggle_tag("s1", "Memes")
    assert window.cfg.category == "Memes" and window.pads["s0"].property("filtered")
    window.linkbar._on_msg("dup", window.linkbar.url, "fp-boom")
    process_events(qapp, lambda: window.findChild(reveal._Ring) is not None)
    ring = window.findChild(reveal._Ring)
    assert window.cfg.category == "" and not window.pads["s0"].property("filtered")
    assert ring.parentWidget() is window.pads["s0"] and window.current == "s0"
    process_events(qapp, lambda: window.findChild(reveal._Ring) is None, timeout=8)
    # a sound only in a category hidden from All: its own tab
    window.catctl.toggle_tag("s0", "Memes")
    window.catctl.set_hidden_from_all("Memes", True)
    window.catctl.new_category(name="Other")
    window.linkbar._on_msg("dup", window.linkbar.url, "fp-boom")
    assert window.cfg.category == "Memes"
