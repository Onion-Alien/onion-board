"""The log of every saved change to a sound (soundboard/sounds/storage/edithistory.py), and
Edit sound's History, which takes the sound back to any of them."""
import json
import threading

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from soundboard.features.sounds.editor import historydialog
from soundboard.features.sounds.editor.dialogs import EditDialog
from soundboard.sounds import library, saving
from soundboard.sounds.library import Config, SoundMeta
from soundboard.sounds.storage import edithistory
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


def _cfg(**kw):
    return {"sounds": [{"id": "a", "name": "Horn", "volume": 1.0, "fx": {}, **kw}]}


@pytest.fixture
def log(app_dir):
    edithistory._size.clear()
    yield app_dir / edithistory.FOLDER
    edithistory._size.clear()


# ------------------------------------------------------------------ the log
def test_each_change_is_a_version_after_the_first_state(log):
    edithistory.note(_cfg(), _cfg(volume=0.5))
    edithistory.note(_cfg(volume=0.5), _cfg(volume=0.5, fx={"speed": 1.5}))
    got = edithistory.read("a")
    assert [v.state["volume"] for v in got] == [1.0, 0.5, 0.5]
    assert got[0].first and not got[1].first
    assert got[2].state["fx"]["speed"] == 1.5
    assert edithistory.usable(got) == [True] * 3


def test_what_isnt_a_change_to_the_sound_is_not_logged(log):
    neutral = {"speed": 1.0, "gain_db": 0.0}
    edithistory.note(_cfg(), _cfg(fx=neutral))      # another spelling of none
    edithistory.note(_cfg(), _cfg(plays=3))         # not a setting of its own
    edithistory.note({"sounds": []}, _cfg())        # a new sound
    edithistory.note(_cfg(), {"sounds": []})        # a removed one
    assert edithistory.read("a") == [] and not log.exists()


def test_bad_input_never_stops_a_save(log):
    edithistory.note({"sounds": "x"}, {"sounds": [1]})
    edithistory.note({"sounds": [{"id": "../up"}]}, {"sounds": [{"id": "../up", "volume": 2}]})
    assert not log.exists() or not list(log.iterdir())
    log.mkdir(exist_ok=True)
    (log / "a.jsonl").write_text('not json\n{"t": 5, "s": {"name": 7, "volume": 1}}\n')
    got = edithistory.read("a")
    assert len(got) == 1 and got[0].state["name"] == "" and got[0].state["volume"] == 1.0


def test_a_replaced_file_makes_the_older_versions_unusable(log):
    edithistory.note(_cfg(), _cfg(fx={"speed": 1.5}, fingerprint="1"))
    edithistory.note(_cfg(fx={"speed": 1.5}, fingerprint="1"), _cfg(fingerprint="2"))
    edithistory.note(_cfg(fingerprint="2"), _cfg(fingerprint="2", volume=0.4))
    assert edithistory.usable(edithistory.read("a")) == [False, False, True, True]


def test_a_file_made_smaller_keeps_its_versions_but_a_cut_deleted_from_it_doesnt(log):
    """A cut that was still a draft leaves the saved settings as they were: only
    file_cut() says the older trims no longer fit."""
    edithistory.note(_cfg(), _cfg(fx={"end": 9.0}, fingerprint="1"))
    edithistory.note(_cfg(fx={"end": 9.0}, fingerprint="1"), _cfg(fingerprint="1"))
    edithistory.note(_cfg(fingerprint="1"), _cfg(fingerprint="2"))   # made smaller
    assert edithistory.usable(edithistory.read("a")) == [True] * 3
    edithistory.file_cut("a", "3")
    edithistory.note(_cfg(fingerprint="2"), _cfg(fingerprint="2", volume=0.5))   # (too early)
    assert edithistory.usable(edithistory.read("a")) == [True] * 4
    edithistory.note(_cfg(fingerprint="2", volume=0.5), _cfg(fingerprint="3", volume=0.5))
    edithistory.note(_cfg(fingerprint="3", volume=0.5), _cfg(fingerprint="3"))
    assert edithistory.usable(edithistory.read("a")) == [False] * 4 + [True] * 2


def test_the_oldest_changes_go_first_past_the_limit(log, monkeypatch):
    monkeypatch.setattr(edithistory, "MAX_BYTES", 4000)
    clock = iter(range(1000, 9000))
    monkeypatch.setattr(edithistory.time, "time", lambda: float(next(clock)))
    for i in range(60):
        for sid in ("a", "b"):
            was, now = _cfg(volume=i / 100), _cfg(volume=(i + 1) / 100)
            was["sounds"][0]["id"] = now["sounds"][0]["id"] = sid
            edithistory.note(was, now)
        assert sum(p.stat().st_size for p in log.iterdir()) <= 4000
    a, b = edithistory.read("a"), edithistory.read("b")
    assert a[-1].state["volume"] == b[-1].state["volume"] == 0.6   # the newest stay
    assert abs(len(a) - len(b)) <= 1 and not a[0].first
    assert edithistory.MAX_BYTES == 4000


def test_the_limit_is_50_mb():
    assert edithistory.MAX_BYTES == 50_000_000


def test_logs_of_sounds_gone_for_good_are_deleted(log):
    edithistory.note(_cfg(), _cfg(volume=0.5))
    edithistory.tidy({"a"})
    assert edithistory.read("a")
    edithistory.tidy({"other"})
    assert not edithistory.read("a")


class SlowDisk:
    """The first save sits on the disk (an antivirus scan) until `go`; `fail`: it fails."""

    def __init__(self, monkeypatch, fail=False):
        self.on_it, self.go = threading.Event(), threading.Event()
        real, first = saving._config_tmp, [True]

        def config_tmp(*a):
            if first:
                first.clear()
                self.on_it.set()
                assert self.go.wait(10)
                if fail:
                    raise PermissionError("in use")
            return real(*a)
        monkeypatch.setattr(saving, "_config_tmp", config_tmp)


@pytest.fixture
def horn(log):
    """(its sound, its saver): saved once, before the disk gets slow"""
    cfg = Config(sounds=[SoundMeta(id="a", name="Horn", file="a.wav", fingerprint="1")])
    assert cfg.save()
    s = library.Saver(cfg)
    yield cfg.sounds[0], s
    s.stop()


def _change(saver, m, **kw):
    for k, v in kw.items():
        setattr(m, k, v)
    saver.save()


def test_changes_made_while_a_save_is_on_the_disk_are_all_logged(horn, monkeypatch):
    """Only the newest settings are written, and the ones before it weren't in History."""
    m, saver = horn
    disk = SlowDisk(monkeypatch)
    _change(saver, m, volume=0.9)
    assert disk.on_it.wait(10)
    _change(saver, m, fx={"speed": 1.5})
    _change(saver, m, fx={"speed": 2.0}, name="Loud horn")
    _change(saver, m, fx={})
    disk.go.set()
    assert saver.flush()
    got = [v.state for v in edithistory.read("a")]
    assert [(v["volume"], v["name"], v["fx"].get("speed")) for v in got] == [
        (1.0, "Horn", None), (0.9, "Horn", None), (0.9, "Horn", 1.5),
        (0.9, "Loud horn", 2.0), (0.9, "Loud horn", None)]


def test_a_change_taken_back_before_it_was_written_is_logged(horn, monkeypatch):
    m, saver = horn
    disk = SlowDisk(monkeypatch)
    _change(saver, m, volume=0.9)
    assert disk.on_it.wait(10)
    _change(saver, m, volume=0.2)
    _change(saver, m, volume=0.9)   # (the file is as it was: nothing to write)
    disk.go.set()
    assert saver.flush()
    assert [v.state["volume"] for v in edithistory.read("a")] == [1.0, 0.9, 0.2, 0.9]


def test_a_change_whose_save_failed_is_logged_with_the_next(horn, monkeypatch):
    m, saver = horn
    disk = SlowDisk(monkeypatch, fail=True)
    _change(saver, m, volume=0.9)
    assert disk.on_it.wait(10)
    disk.go.set()
    assert saver.flush()
    assert not edithistory.read("a")
    _change(saver, m, volume=0.2)
    assert saver.flush()
    assert [v.state["volume"] for v in edithistory.read("a")] == [1.0, 0.9, 0.2]


def test_a_file_replaced_meanwhile_still_ends_the_older_versions(horn, monkeypatch):
    """Saved over, then given the same speed again before that was on the disk: its older
    versions (for the file that's gone) could be restored."""
    m, saver = horn
    _change(saver, m, fx={"speed": 1.5})
    assert saver.flush()
    disk = SlowDisk(monkeypatch)
    _change(saver, m, loop=True)
    assert disk.on_it.wait(10)
    _change(saver, m, fx={}, fingerprint="2")
    _change(saver, m, fx={"speed": 1.5})
    disk.go.set()
    assert saver.flush()
    assert edithistory.usable(edithistory.read("a")) == [False] * 3 + [True] * 2


def test_a_long_wait_for_the_disk_keeps_only_so_many(horn, monkeypatch):
    m, saver = horn
    disk = SlowDisk(monkeypatch)
    _change(saver, m, volume=0.9)
    assert disk.on_it.wait(10)
    for i in range(saving.KEEP_SKIPPED + 30):
        _change(saver, m, delay=i / 100)
    disk.go.set()
    assert saver.flush()
    got = edithistory.read("a")
    assert len(got) == saving.KEEP_SKIPPED + 3   # (the first state, 0.9 and the newest)
    assert got[-1].state["delay"] == m.delay


def test_saving_the_settings_logs_the_change(log):
    cfg = Config(sounds=[SoundMeta(id="a", name="Horn", file="a.wav")])
    s = library.Saver(cfg)
    s.save()
    assert s.flush(10) and edithistory.read("a") == []
    cfg.sounds[0].name = "Airhorn"
    s.save()
    assert s.flush(10)
    assert [v.state["name"] for v in edithistory.read("a")] == ["Horn", "Airhorn"]


# ------------------------------------------------------------------ in words
def _state(**kw):
    return {**edithistory._defaults(), "name": "Horn", **kw}


def test_a_change_in_words():
    was = _state()
    say = lambda **kw: historydialog.describe(was, _state(**kw))   # noqa: E731
    assert say(volume=0.8) == ["Volume 100% → 80%"]
    assert say(name="Airhorn") == ["Name “Horn” → “Airhorn”"]
    assert say(fx={"speed": 1.5}) == ["Speed 1x → 1.5x"]
    assert say(fx={"end": 3.0}) == ["Trim"]
    assert say(fx={"splices": [[1, 2]], "names": ["Drop"]}) == ["Splices: Drop"]
    assert say(fx={"effects": {"echo": {"on": True}}}) == ["Effects: Echo"]
    assert say(fade_in=1.0, volume_line=[[0.0, 0.0], [1.0, 1.0]]) == ["Fade in 0.0 s → 1.0 s"]
    assert say(volume_line=[[0.0, 0.0], [1.0, 1.0]]) == ["Volume line"]
    assert say(loop=True, color="#ff5c8a") == ["Colour", "Loop until stopped"]


# ------------------------------------------------------------------ the window
def _open(w, versions, monkeypatch, **kw):
    monkeypatch.setattr(edithistory, "read", lambda sid: versions)
    d = EditDialog(w.meta("s0"), w.hotkeys, lambda *a: None, w,
                   others=lambda: list(w._meta.values()), **kw)
    d.show()
    return d


def _history(d, n=0):
    d.btn_history.click()
    for _i in range(200):
        QApplication.processEvents()
        if d.history.isVisible():
            break
        QApplication.instance().thread().msleep(10)
    assert d.history.isVisible() and len(d.history.rows) >= n
    return d.history


def _versions(w, *states):
    base = {k: getattr(w.meta("s0"), k) for k in edithistory.FIELDS}
    return [edithistory.Version(1.7e9 + i * 60, {**base, **s}, first=i == 0)
            for i, s in enumerate(states)]


def _restore_buttons(h):
    return [b for r in h.rows for b in r.findChildren(QPushButton)]


def test_take_back_is_a_draft_that_undo_takes_off(window, monkeypatch):  # noqa: F811
    m = window.meta("s0")
    name, fx = m.name, dict(m.fx)
    vs = _versions(window, {"name": "Old name", "volume": 0.5, "fx": {"speed": 1.5},
                            "fade_in": 1.0}, {})
    d = _open(window, vs, monkeypatch, advanced=True)
    h = _history(d, 2)
    assert len(h.rows) == 2 and len(_restore_buttons(h)) == 1   # (the newest is Now)
    _restore_buttons(h)[0].click()
    assert d.name.text() == "Old name" and d.vol.value() == 50
    assert d.effects.fx()["speed"] == 1.5 and d.fade_in.value() == 10
    assert m.name == name and m.fx == fx            # nothing saved yet
    assert d.adv.btn_undo.isEnabled()
    d.undo()
    assert d.name.text() == name and d.vol.value() == round(m.volume * 100)
    assert d.effects.fx().get("speed", 1.0) == 1.0 and d.fade_in.value() == 0
    d.redo()
    assert d.name.text() == "Old name" and d.effects.fx()["speed"] == 1.5
    d.apply()
    assert m.name == "Old name" and m.volume == 0.5 and m.fx["speed"] == 1.5
    d.close()


def test_a_hotkey_another_sound_has_now_stays_there(window, monkeypatch):  # noqa: F811
    window.meta("s1").hotkey = "ctrl+alt+k"
    d = _open(window, _versions(window, {"hotkey": "ctrl+alt+k", "name": "Old"}, {}),
              monkeypatch)
    _restore_buttons(_history(d, 2))[0].click()
    assert d.name.text() == "Old" and d.hotkey == window.meta("s0").hotkey
    d.close()


def test_locked_or_replaced_versions_cant_be_restored(window, monkeypatch):  # noqa: F811
    vs = _versions(window, {"volume": 0.1}, {"volume": 0.2}, {"volume": 0.3}, {})
    vs[2].file = True
    d = _open(window, vs, monkeypatch)
    h = _history(d, 4)
    assert [b.isEnabled() for b in _restore_buttons(h)] == [True, False, False]
    h.reject()
    d.btn_lock.click()
    h = _history(d, 4)
    assert not any(b.isEnabled() for b in _restore_buttons(h))
    h.reject()
    d.close()


def test_no_changes_yet_and_a_long_log(window, monkeypatch):  # noqa: F811
    d = _open(window, [], monkeypatch)
    h = _history(d)
    assert not h.empty.isHidden() and h.area.isHidden()
    h.reject()
    vs = _versions(window, *({"volume": i / 100} for i in range(120)))
    monkeypatch.setattr(edithistory, "read", lambda sid: vs)
    h = _history(d, historydialog.PAGE)
    assert len(h.rows) == historydialog.PAGE and not h.more.isHidden()
    h.more.click()
    h.more.click()
    assert len(h.rows) == 120 and h.more.isHidden()
    h.reject()
    d.close()


def test_the_log_stays_on_this_pc(log):
    """The log is a plain folder in the app's data: nothing that leaves the PC names it."""
    edithistory.note(_cfg(), _cfg(volume=0.5))
    line = json.loads((log / "a.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert set(line) == {"t", "s"} and set(line["s"]) == set(edithistory.FIELDS)


def test_edit_save_and_restore_for_real(window):  # noqa: F811
    """Nothing stood in for: two saves in Edit sound, reopened, taken back, saved."""
    m = window.meta("s0")
    window._save_now()
    assert window._saver.flush(10)
    first = m.name
    for name, volume in (("One", 80), ("Two", 60)):
        window.editctl.edit("s0")
        d = window.editctl._editors["s0"]
        d.name.setText(name)
        d.vol.setValue(volume)
        d.btn_save.click()
        QApplication.processEvents()
        window._save_now()
        assert window._saver.flush(10)
    window.editctl.edit("s0")
    d = window.editctl._editors["s0"]
    h = _history(d, 3)
    assert [v.state["name"] for v in h.versions] == [first, "One", "Two"]
    _restore_buttons(h)[0].click()          # the newest that isn't Now: "One"
    d.btn_save.click()
    QApplication.processEvents()
    window._save_now()
    assert window._saver.flush(10)
    assert (m.name, m.volume) == ("One", 0.8)
    assert [v.state["name"] for v in edithistory.read("s0")] == [first, "One", "Two", "One"]
