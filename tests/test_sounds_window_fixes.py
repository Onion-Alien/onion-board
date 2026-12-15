"""The Sounds tab's categories, copies and imports in the real MainWindow (offscreen):
a renamed / deleted category's hotkey follows it, Undo doesn't bring an old category
back, "Save as new sound" stays in its category, a backup restores sounds that were
just removed, and imported settings a control can't show don't stop the window."""
import json
import threading
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from conftest import process_events, said
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QMessageBox

from soundboard.core import backup, errors
from soundboard.audio import engine
from soundboard.sounds import library
from soundboard.control import winkeys
from soundboard.sounds.library import SR, Config, SoundMeta
from soundboard.ui.window import hotkeycontrol
from soundboard.ui.window import mainwindow as main
from soundboard.ui.sounds.dialogs import EditDialog
from soundboard.ui.kit import modalframe


def _tone(path, seconds=0.1):
    t = np.arange(int(SR * seconds)) / SR
    sf.write(str(path), np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1) * 0.3, SR)
    return path


def _close(qapp, w):
    w.close()
    if w.soundctl._load_thread:
        w.soundctl._load_thread.join(15)
    w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture
def quiet(monkeypatch):
    """No real devices; the hotkeys each register() call would grab, newest last."""
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n, _k=name: None)
    registered = []
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: registered.append(dict(m)))
    return registered


@pytest.fixture
def window(qapp, app_dir, quiet):
    sounds = [SoundMeta(id=f"s{i}", name=name, file=str(_tone(app_dir / f"{name}.wav")))
              for i, name in enumerate(("Boom", "Airhorn", "Crash"))]
    Config(sounds=sounds).save()
    w = main.MainWindow()
    w._registered = quiet
    w.soundctl._load_thread.join(15)
    process_events(qapp, lambda: all(p.state == "ready" for p in w.pads.values()), 5)
    yield w
    _close(qapp, w)


def _pack(path, entry, wav):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("s/sound.json", json.dumps({"audio": "a.wav", **entry}))
        z.writestr("s/a.wav", wav)
    return path


# ------------------------------------------------------------------ categories

def test_a_renamed_category_keeps_its_random_hotkey(window):
    window.catctl.new_category("s0", name="Memes")
    window.hkctl.set_category_hotkey("Memes", "f7")
    window.catctl.rename_category("Memes", "Jokes")
    assert window._registered[-1].get("f7") == hotkeycontrol.RANDOM + "Jokes"
    played = []
    window.playctl.play = played.append
    window.hkctl.on_hotkey(window._registered[-1]["f7"])
    assert played == ["s0"]


def test_a_deleted_category_lets_go_of_its_hotkey(window, monkeypatch):
    window.catctl.new_category("s0", name="Memes")
    window.hkctl.set_category_hotkey("Memes", "f7")
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    window.catctl.delete_category("Memes")
    assert "f7" not in window._registered[-1]


def test_undo_after_a_rename_or_delete_does_not_bring_the_old_category_back(window,
                                                                           monkeypatch):
    window.catctl.new_category("s0", name="Memes")
    window.catctl.new_category("s1", name="Loud")
    window.rmctl.remove_sound("s0")
    window.catctl.rename_category("Memes", "Jokes")
    window.rmctl.undo_remove()
    assert window.cfg.categories == ["Jokes", "Loud"]
    assert window.meta("s0").tags == ["Jokes"]
    window.rmctl.remove_sound("s1")
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    window.catctl.delete_category("Loud")
    window.rmctl.undo_remove()
    assert window.cfg.categories == ["Jokes"] and window.meta("s1").tags == []


def test_save_as_new_sound_stays_in_the_category(window, monkeypatch, qapp):
    window.catctl.new_category("s0", name="Memes")
    window.catctl.set_category("Memes")
    window.meta("s0").fade_in = 1.5

    d = window.editctl.edit("s0")
    d.as_copy = True
    d.done(1)
    new = window.cfg.sounds[1]
    assert new.name == "Boom (edit)" and new.tags == ["Memes"] and new.fade_in == 1.5
    assert not window.pads[new.id].property("filtered")
    process_events(qapp, lambda: window.pads[new.id].state == "ready", 5)


@pytest.mark.parametrize("yes", [False, True])
def test_first_audio_edit_asks_once_and_keeps_sources(window, qapp, modal_answers, yes):
    assert not window.cfg.save_edits_on_disk
    modal_answers.add("confirm", yes)
    for sid in ("s0", "s1"):
        source = Path(window.meta(sid).file)
        original = source.read_bytes()
        dest = source.with_name(f"{source.stem} (edit).wav")
        dest.write_bytes(b"existing")
        other = dest.with_name(f"{source.stem} (edit) (2).wav")
        d = window.editctl.edit(sid, "trim")
        d.effects.trim.set_values(0.02, 0.09, True)
        d.btn_save.click()
        process_events(qapp, lambda sid=sid: window.pads[sid].state == "ready")
        if yes:
            process_events(qapp, lambda path=other: path.exists() and path.stat().st_size > 44)
            assert sf.info(other).frames == round(0.07 * SR)
        assert other.exists() == yes
        assert dest.read_bytes() == b"existing" and source.read_bytes() == original
        assert window.meta(sid).fx["start"] == 0.02
        cfg = Config.from_raw(window.cfg.to_raw())
        assert cfg.asked_save_edits and cfg.save_edits_on_disk == yes


def test_clicking_save_a_copy_keeps_the_original(window, qapp):
    """Save's ▾ → Save a copy: the edits go onto a new pad, never onto the original
    (once, the box's accepted ran before the button's own clicked and they did)."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    n = len(window.cfg.sounds)
    d = window.editctl.edit("s0", "trim")
    d.effects.speed.set_value(2.0)
    d.effects._edited()
    QTest.mouseClick(d.btn_save_more, Qt.MouseButton.LeftButton)   # the menu opens
    assert d._save_menu.isVisible()
    d._save_menu.close()
    d.btn_copy.trigger()
    assert window.meta("s0").fx == {}
    assert len(window.cfg.sounds) == n + 1
    new = window.cfg.sounds[1]
    assert new.name == "Boom (edit)" and new.fx["speed"] == 2.0
    # the same window reused: a plain Save goes onto the sound again
    d = window.editctl.edit("s1")
    d.vol.setValue(50)
    QTest.mouseClick(d.btn_save, Qt.MouseButton.LeftButton)
    assert len(window.cfg.sounds) == n + 1 and window.meta("s1").volume == 0.5


def test_the_edit_dialog_does_not_nudge_the_volume(window):
    m = window.meta("s0")
    # the percentages int() used to read one lower (0.29 * 100 = 28.999…)
    drifting = [p for p in range(201) if int(p / 100 * 100) != p]
    assert drifting
    for pct in drifting[:6]:
        m.volume = pct / 100
        d = EditDialog(m, window.hotkeys, window.playctl.preview, window)
        d.apply()
        d.deleteLater()
        assert round(m.volume * 100) == pct


# ------------------------------------------------------------------ imports

def test_a_backup_restores_sounds_removed_a_moment_ago(window, tmp_path, qapp, monkeypatch):
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Yes)   # "Remove?"
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    process_events(qapp, lambda: all(m.fingerprint for m in window.cfg.sounds), 5)
    out = tmp_path / "b.zip"
    backup.export(out, list(window.cfg.sounds))
    window.selection.select_all()
    window.selection.delete()
    assert window.cfg.sounds == []
    window.impctl.import_package(str(out))   # still inside the Undo window
    process_events(qapp, lambda: said(window).startswith("Imported"), 10)
    window.rmctl._finish_removals()
    assert [m.name for m in window.cfg.sounds] == ["Boom", "Airhorn", "Crash"]


def test_an_imported_tag_joins_the_category_spelled_differently(window, tmp_path, qapp):
    window.catctl.new_category("s0", name="Memes")
    wav = _tone(tmp_path / "w.wav").read_bytes()
    window.impctl.import_package(str(_pack(tmp_path / "p.zip", {"name": "x", "tags": ["memes"]},
                                    wav)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 4, 10)
    assert window.cfg.categories == ["Memes"]
    assert window.cfg.sounds[-1].tags == ["Memes"]


def test_an_imported_hotkey_does_not_take_a_categorys(window, tmp_path, qapp):
    window.catctl.new_category("s0", name="Memes")
    window.hkctl.set_category_hotkey("Memes", "f7")
    wav = _tone(tmp_path / "w.wav").read_bytes()
    window.impctl.import_package(str(_pack(tmp_path / "p.zip", {"name": "x", "hotkey": "f7"}, wav)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 4, 10)
    assert window.cfg.sounds[-1].hotkey == ""
    assert window.cfg.category_hotkeys == {"Memes": "f7"}
    assert window._registered[-1]["f7"] == hotkeycontrol.RANDOM + "Memes"


@pytest.mark.parametrize("take", [False, True])
def test_a_pack_asks_before_taking_a_sounds_hotkey(window, tmp_path, qapp, monkeypatch,
                                                   take):
    window.meta("s0").hotkey = "f8"
    asked = []
    monkeypatch.setattr(window.impctl, "_take_pack_hotkeys",
                        lambda clashes, name: asked.append(clashes) or take)
    wav = _tone(tmp_path / "w.wav").read_bytes()
    window.impctl.import_package(str(_pack(tmp_path / "p.zip", {"name": "x", "hotkey": "f8"}, wav)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 4, 10)
    assert [(k, o.name, n.name) for k, o, n in asked[0]] == [("f8", "Boom", "x")]
    assert window.meta("s0").hotkey == ("" if take else "f8")
    assert window.cfg.sounds[-1].hotkey == ("f8" if take else "")


def test_a_pack_with_no_clashing_hotkeys_asks_nothing(window, tmp_path, qapp, monkeypatch):
    monkeypatch.setattr(window.impctl, "_take_pack_hotkeys", lambda *a: pytest.fail("asked"))
    wav = _tone(tmp_path / "w.wav").read_bytes()
    window.impctl.import_package(str(_pack(tmp_path / "p.zip", {"name": "x", "hotkey": "f9"}, wav)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 4, 10)
    assert window.cfg.sounds[-1].hotkey == "f9"


def _three_pack(tmp_path, fingerprints=True):
    path = tmp_path / "Dungeon pack.zip"
    with zipfile.ZipFile(path, "w") as z:
        for i, name in enumerate(("Door", "Dragon", "Coins")):
            wav = tmp_path / f"{i}.wav"   # a pitch of its own: not a sound already here
            t = np.arange(int(SR * 0.1)) / SR
            sf.write(str(wav), np.sin(2 * np.pi * (300 + 100 * i) * t) * 0.3, SR)
            z.writestr(f"{i} {name}/sound.json", json.dumps(
                {"audio": "a.wav", "name": name, "hotkey": f"f{i + 1}", "volume": 0.5,
                 "fingerprint": library.fingerprint(str(wav)) if fingerprints else ""}))
            z.writestr(f"{i} {name}/a.wav", wav.read_bytes())
    return path


def _import_three(window, tmp_path, qapp):
    window.impctl.import_package(str(_three_pack(tmp_path)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 6, 10)
    return window.cfg.sounds[3:]


def test_a_sound_pack_is_kept_and_its_sounds_know_it(window, tmp_path, qapp):
    door, dragon, coins = _import_three(window, tmp_path, qapp)
    (pid, name), = backup.packs().items()
    assert name == "Dungeon pack"
    assert [(m.pack, m.pack_item) for m in (door, dragon, coins)] == [
        (pid, "0 Door"), (pid, "1 Dragon"), (pid, "2 Coins")]
    # imported again: kept once, nothing added
    window.impctl.import_package(str(_three_pack(tmp_path)))
    process_events(qapp, lambda: "already" in said(window), 10)
    assert len(backup.packs()) == 1 and len(window.cfg.sounds) == 6


def test_an_exported_category_is_a_pack_and_a_full_backup_is_not(window, tmp_path):
    cat, full = tmp_path / "cat.zip", tmp_path / "full.zip"
    backup.export(cat, window.cfg.sounds[:2])
    backup.export(full, window.cfg.sounds, window.cfg)
    assert backup.read(cat).is_pack and not backup.read(full).is_pack


def test_a_hand_made_pack_imported_twice_adds_nothing(window, tmp_path, qapp):
    window.impctl.import_package(str(_three_pack(tmp_path, fingerprints=False)))
    process_events(qapp, lambda: len(window.cfg.sounds) == 6, 10)
    window.impctl.import_package(str(_three_pack(tmp_path, fingerprints=False)))
    process_events(qapp, lambda: "already" in said(window), 10)
    assert len(window.cfg.sounds) == 6


def test_a_sound_pack_resets_to_how_it_came(window, tmp_path, qapp):
    door, dragon, coins = _import_three(window, tmp_path, qapp)
    pid = door.pack
    door.name, door.hotkey, door.volume, door.tags = "My door", "f9", 1.5, ["Mine"]
    window.rmctl.remove_sounds([dragon.id])
    window.rmctl._finish_removals()
    assert [m.name for m in window.cfg.sounds[3:]] == ["My door", "Coins"]
    window.impctl.reset_pack(pid, ask=False)
    process_events(qapp, lambda: len(window.cfg.sounds) == 6, 10)
    # put back in its place, with its own settings; my other sounds untouched
    assert [m.name for m in window.cfg.sounds] == ["Boom", "Airhorn", "Crash",
                                                    "Door", "Dragon", "Coins"]
    door = window.cfg.sounds[3]
    assert (door.hotkey, door.volume, door.tags) == ("f1", 0.5, [])
    assert window.cfg.sounds[4].pack == pid and window.cfg.sounds[4].hotkey == "f2"


def test_a_reset_asks_before_taking_a_key_given_to_another_sound(window, tmp_path, qapp,
                                                                 monkeypatch):
    door, *_rest = _import_three(window, tmp_path, qapp)
    door.hotkey = ""
    window.meta("s0").hotkey = "f1"
    asked = []
    monkeypatch.setattr(window.impctl, "_take_pack_hotkeys",
                        lambda clashes, name: asked.append(name) or False)
    window.impctl.reset_pack(door.pack, ask=False)
    assert process_events(qapp, lambda: asked, 10)
    assert asked == ["Dungeon pack"]
    assert window.meta("s0").hotkey == "f1" and door.hotkey == ""


def _held(monkeypatch, name):
    """backup.<name> made to wait for go.set(), noting the thread it ran on."""
    import threading
    go, ran, real = threading.Event(), [], getattr(backup, name)

    def slow(*a, **k):
        ran.append(threading.current_thread())
        assert go.wait(10)
        return real(*a, **k)
    monkeypatch.setattr(backup, name, slow)
    return go, ran


def test_a_backup_is_read_off_the_ui_thread(window, tmp_path, qapp, monkeypatch):
    import threading
    go, ran = _held(monkeypatch, "read")
    window.impctl.import_package(str(_three_pack(tmp_path)))   # returns while it's still read
    assert process_events(qapp, lambda: ran, 5)
    assert ran[0] is not threading.main_thread() and len(window.cfg.sounds) == 3
    go.set()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == 6, 10)


def test_a_zip_is_looked_into_off_the_ui_thread(window, tmp_path, qapp, monkeypatch):
    import threading
    go, ran = _held(monkeypatch, "loose_audio")
    window.impctl.import_files([str(_three_pack(tmp_path))])
    assert process_events(qapp, lambda: ran, 5)
    assert ran[0] is not threading.main_thread() and len(window.cfg.sounds) == 3
    go.set()
    assert process_events(qapp, lambda: len(window.cfg.sounds) == 6, 10)


def test_a_pack_reset_reads_and_puts_back_off_the_ui_thread(window, tmp_path, qapp,
                                                            monkeypatch):
    import threading
    door, *_rest = _import_three(window, tmp_path, qapp)
    door.name = "My door"
    go, ran = _held(monkeypatch, "reset_sounds")
    window.impctl.reset_pack(door.pack, ask=False)
    assert process_events(qapp, lambda: ran, 5)
    assert ran[0] is not threading.main_thread() and door.name == "My door"
    go.set()
    assert process_events(qapp, lambda: door.name == "Door", 10)


def test_a_pack_gone_while_the_reset_reads_it_is_said(window, tmp_path, qapp, monkeypatch):
    door, *_rest = _import_three(window, tmp_path, qapp)
    warned = []
    monkeypatch.setattr(errors, "warn", lambda parent, title, e: warned.append(title))
    backup.forget_pack(door.pack)
    window.impctl.reset_pack(door.pack, ask=False)
    assert process_events(qapp, lambda: warned, 10)
    assert warned == ["Can't reset the sound pack"]


def test_a_sound_pack_is_removed_in_one_go_and_undone(window, tmp_path, qapp):
    door, *_rest = _import_three(window, tmp_path, qapp)
    pid = door.pack
    window.impctl.remove_pack(pid, ask=False)
    assert [m.name for m in window.cfg.sounds] == ["Boom", "Airhorn", "Crash"]
    window.rmctl.undo_remove()
    assert len(window.cfg.sounds) == 6
    window.rmctl._finish_removals()
    window.rmctl._wait_bin()
    assert pid in backup.packs()   # undone: still kept
    window.impctl.remove_pack(pid, ask=False)
    window.rmctl._finish_removals()
    window.rmctl._wait_bin()
    assert backup.packs() == {}


def test_import_without_provenance_stays_independent(window, tmp_path, qapp):
    door, *_rest = _import_three(window, tmp_path, qapp)
    for m in window.cfg.sounds[3:]:   # imported before packs were kept
        m.pack = m.pack_item = ""
    backup.forget_pack(door.pack)
    window.impctl.import_package(str(_three_pack(tmp_path)))
    process_events(qapp, lambda: "already" in said(window), 10)
    pid, = backup.packs()
    assert [m.pack for m in window.cfg.sounds[3:]] == [""] * 3
    window.impctl.remove_pack(pid, ask=False)
    assert len(window.cfg.sounds) == 6


def test_the_same_hotkeys_box_keeps_mine_on_escape(window, qapp, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    m = window.meta("s0")
    shown, click = [], [None]

    def exec_(dlg):   # the box as it opens: its title and buttons, then one pressed or Esc
        made = [b for b in dlg.frame.findChildren(QPushButton) if b is not dlg.frame.close_btn]
        shown.append((dlg.windowTitle(), [b.text() for b in made]))
        for b in made:
            if b.text() == click[0]:
                b.click()
                return dlg.result()
        dlg.reject()
        return dlg.result()
    monkeypatch.setattr(modalframe.ModalDialog, "exec", exec_)
    monkeypatch.setattr(modalframe, "_opened", lambda dlg: None)   # (answered in exec)
    assert window.impctl._take_pack_hotkeys([("f8", m, m)], "p.zip") is False   # Esc
    assert shown == [("Same hotkeys", ["Keep mine", "Use the new ones"])]
    click[0] = "Use the new ones"
    assert window.impctl._take_pack_hotkeys([("f8", m, m)], "p.zip") is True


# ------------------------------------------------------------------ settings

@pytest.mark.parametrize("pad_width", [0, 5000])
def test_pads_are_built_at_a_size_the_slider_can_show(qapp, app_dir, quiet, monkeypatch,
                                                      pad_width):
    cfg = Config(sounds=[SoundMeta(id="a", name="A", file=str(_tone(app_dir / "a.wav")))])
    cfg.pad_width = pad_width
    cfg.save()
    assert Config.load().pad_width == (110 if pad_width < 110 else 240)
    # and the window checks it too, whatever handed it the settings
    monkeypatch.setattr(main.Config, "load", classmethod(lambda cls: cfg))
    w = main.MainWindow()
    try:
        w.soundctl._load_thread.join(10)
        assert 110 <= w.grid.pad_w <= 240   # (the pads stretch from it to the edge)
        assert w.cfg.pad_width == (110 if pad_width < 110 else 240)
    finally:
        _close(qapp, w)


def test_a_backup_with_damaged_settings_still_opens(qapp, app_dir, quiet, tmp_path):
    """Settings a backup carries that pass the type check but no control can show
    (and voice settings of the wrong shape) mustn't stop the next start."""
    cfg = Config()
    out = tmp_path / "b.zip"
    backup.export(out, [], cfg)
    with zipfile.ZipFile(out) as z:
        files = {n: z.read(n) for n in z.namelist()}
    settings = json.loads(files[backup.SETTINGS])
    settings.update({"sound_vol": 1e9, "mon_vol": 1e300, "pad_width": 0,
                     "eq_enabled": True, "eq_gains": [1e300] * 7,
                     "dest": {"mode": 3, "custom": "nope"},
                     "voice_fx": {"enabled": "yes", "effects": {"robot": "on", "echo": {
                         "on": 1, "mix": "loud"}}},
                     "speech": {"rate": 1e300, "gain": "x", "voice": 3, "model": "evil/x"}})
    files[backup.SETTINGS] = json.dumps(settings)
    with zipfile.ZipFile(out, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    pkg = backup.read(out)
    cfg = Config()
    backup.apply_settings(cfg, pkg.settings)
    assert cfg.sound_vol == 10.0 and cfg.eq_gains == [12.0] * 7 and cfg.pad_width == 110
    assert "model" not in cfg.speech and "voice" not in cfg.speech
    cfg.save()
    w = main.MainWindow()
    try:
        w.soundctl._load_thread.join(10)
        for _ in range(3):
            w.tickctl.tick()
        assert w.vol_sound.value() == 10.0
    finally:
        _close(qapp, w)


def test_save_over_the_original_puts_an_mp3_in_its_place(window, qapp, monkeypatch):
    """Save edited copies on disk + Save over the original as MP3: the edit replaces the
    sound's file as an MP3 (the old one binned) and the pad plays it with no effects."""
    from soundboard.sounds import files
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)   # (a test has no bin: deleted)
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    source = Path(window.meta("s0").file)
    d = window.editctl.edit("s0", "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    mp3 = source.with_suffix(".mp3")
    process_events(qapp, lambda: window.meta("s0").file == str(mp3)
                   and window.pads["s0"].state == "ready", 10)
    m = window.meta("s0")
    assert m.fx == {} and not source.exists() and mp3.exists()
    assert abs(sf.info(mp3).duration - 0.07) < 0.06   # (an MP3 pads its ends a little)
    assert not list(source.parent.glob(f"*{files.EDIT_TMP}*"))
    assert Config.from_raw(window.cfg.to_raw()).sounds[0].file == str(mp3)


def test_save_over_the_original_takes_a_sound_trimmed_before_it_was_on(window, qapp, monkeypatch):
    """A pad trimmed earlier (the FX tag on it): the option turned on since, then Save
    with nothing else changed puts its trim into the file too."""
    from soundboard.sounds import files
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = False
    source = Path(window.meta("s0").file)
    d = window.editctl.edit("s0", "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    process_events(qapp, lambda: window.pads["s0"].state == "ready", 10)
    assert window.meta("s0").fx and source.exists()
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    old_print = window.meta("s0").fingerprint = files.fingerprint(str(source))
    window.editctl.edit("s0", "trim").btn_save.click()
    mp3 = source.with_suffix(".mp3")
    process_events(qapp, lambda: window.meta("s0").file == str(mp3)
                   and window.pads["s0"].state == "ready", 10)
    m = window.meta("s0")
    assert m.fx == {} and not source.exists()
    assert abs(m.duration - 0.07) < 0.06 and abs(sf.info(mp3).duration - 0.07) < 0.06
    assert m.fingerprint not in ("", old_print)   # the old file can be added again


def test_save_over_the_original_waits_for_an_open_window(window, qapp, monkeypatch):
    """Edit sound opened again before its MP3 was written: the file is replaced once that
    window closes, so the trim on show is never put on the trimmed file."""
    from soundboard.sounds import files
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    source = Path(window.meta("s0").file)
    d = window.editctl.edit("s0", "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    real, writing, go = files.save_edit_mp3, threading.Event(), threading.Event()

    def slow(src, data):
        writing.set()
        go.wait(10)
        return real(src, data)
    monkeypatch.setattr(files, "save_edit_mp3", slow)
    d.btn_save.click()
    process_events(qapp, writing.is_set, 10)
    again = window.editctl.edit("s0", "trim")
    go.set()
    process_events(qapp, lambda: "s0" in window.editctl._over_wait, 10)
    assert source.exists() and window.meta("s0").fx
    again.reject()
    mp3 = source.with_suffix(".mp3")
    process_events(qapp, lambda: window.meta("s0").file == str(mp3)
                   and window.pads["s0"].state == "ready", 10)
    assert window.meta("s0").fx == {} and not source.exists()
    assert not list(source.parent.glob(f"*{files.EDIT_TMP}*"))


@pytest.mark.parametrize("lets_go", [True, False])
def test_save_over_the_original_of_a_sound_that_plays(window, qapp, monkeypatch, lets_go):
    """What plays keeps the old file's cache in use for a moment: the pad waits for it
    (it played the whole old sound from that cache, with its file cut). Never let go of:
    nothing is replaced, and it says so."""
    from soundboard.sounds import files
    from soundboard.ui.window import editcontrol
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    monkeypatch.setattr(editcontrol, "LET_GO_MS", 10)
    told = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: told.append(text))
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    real, held = library.unlink_cache, [True]
    monkeypatch.setattr(library, "unlink_cache",
                        lambda sid: False if held else real(sid))
    m = window.meta("s0")
    source = Path(m.file)
    d = window.editctl.edit("s0", "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    process_events(qapp, lambda: "s0" not in window.editctl._renders, 10)
    process_events(qapp, lambda: False, 0.2)
    assert source.exists() and m.fx   # (still in use: as it was)
    if lets_go:
        held.clear()
    process_events(qapp, lambda: told and window.pads["s0"].state == "ready", 10)
    if lets_go:
        assert m.fx == {} and m.file.endswith(".mp3") and not source.exists()
        assert len(window.audio["s0"]) / SR < 0.095
    else:
        assert m.fx and m.file == str(source) and source.exists() and "save" in told[-1]
    assert not list(source.parent.glob(f"*{files.EDIT_TMP}*"))


def test_save_over_the_original_copies_a_file_another_sound_uses(window, qapp, monkeypatch):
    from soundboard.sounds import files
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    window.cfg.asked_save_edits = True
    window.cfg.save_edits_on_disk = window.cfg.save_edits_over_original = True
    source = Path(window.meta("s0").file)
    window.meta("s1").file = str(source)
    original = source.read_bytes()
    d = window.editctl.edit("s0", "trim")
    d.effects.trim.set_values(0.02, 0.09, True)
    d.btn_save.click()
    copy = source.with_name(f"{source.stem} (edit).wav")
    process_events(qapp, lambda: copy.exists() and copy.stat().st_size > 44, 10)
    assert source.read_bytes() == original and window.meta("s0").fx["start"] == 0.02
