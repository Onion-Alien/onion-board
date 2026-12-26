"""The sound library's space limit (sounds.space): Settings > Storage, the setup guide's
slider, and the "Your library is full" pop-up when an added sound goes over it."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shiboken6
import soundfile as sf
from conftest import clips_saved, process_events
from test_mainwindow import window  # noqa: F401

from soundboard.online.network import quality
from soundboard.sounds.decode import decoding
from soundboard.sounds.soundfiles import files
from soundboard.sounds import library
from soundboard.sounds.storage import space
from soundboard.features.settings.settings import SettingsDialog
from soundboard.ui.kit.librarysize import LimitSlider, limit_words, size_words
from soundboard.features.sounds.library import libraryfull


@pytest.fixture(autouse=True)
def fresh_prefs():
    quality.load({})
    yield
    quality.load({})


def _noise(secs, rate=library.SR):
    rng = np.random.default_rng(3)
    return (rng.standard_normal((int(secs * rate), 2)) * 0.2).astype(np.float32)


# ---------------------------------------------------------------- the numbers

def test_no_limit_is_the_default_and_odd_values_are_no_limit(app_dir):
    assert library.Config().library_cap_gb == 0
    assert library.Config.from_raw({}).library_cap_gb == 0
    cfg = library.Config(library_cap_gb=5)
    assert library.Config.from_raw(cfg.to_raw()).library_cap_gb == 5
    assert space.cap_bytes(cfg) == 5 * space.GIB
    for odd in (3, -1, "5", 5.0, True, None):
        assert space.clean_gb(odd) == 0
    assert space.cap_bytes(library.Config(library_cap_gb=3)) == 0   # hand-edited
    assert not space.over(library.Config(), 10**15)                  # no limit: never over


def test_used_counts_the_library_folders_and_nothing_else(app_dir, tmp_path):
    (library.SOUNDS_DIR / "YouTube").mkdir(parents=True)
    (library.SOUNDS_DIR / "a.wav").write_bytes(b"x" * 1000)
    (library.SOUNDS_DIR / "YouTube" / "b.mp3").write_bytes(b"x" * 500)
    (tmp_path / "on the pc.wav").write_bytes(b"x" * 10**6)   # linked: not ours
    assert space.used() == 1500
    assert space.owned_size(str(library.SOUNDS_DIR / "a.wav")) == 1000
    assert space.owned_size(str(tmp_path / "on the pc.wav")) == 0
    assert space.owned_size("") == 0


def test_the_step_that_fits():
    assert space.step_that_fits(1) == 1
    assert space.step_that_fits(space.GIB + 1) == 2
    assert space.step_that_fits(6 * space.GIB) == 10
    assert space.step_that_fits(51 * space.GIB) == 0   # past 50 GB: no limit


def test_size_and_limit_words():
    assert size_words(0) == "0 MB"
    assert size_words(1) == "1 MB"
    assert size_words(340 * 2**20) == "340 MB"
    assert size_words(int(1.25 * space.GIB)) in ("1.2 GB", "1.3 GB")
    assert limit_words(5) == "5 GB" and limit_words(0) == "No limit"


def test_the_slider_walks_the_steps_and_no_limit_is_last(qapp):
    s = LimitSlider(0)
    got = []
    s.changed.connect(got.append)
    assert s.gb() == 0 and s.slider.value() == s.slider.maximum()
    assert s.value.text() == "No limit"
    s.set_gb(5)             # shown, not "changed"
    assert got == [] and s.value.text() == "5 GB"
    for i, gb in enumerate(space.STEPS_GB):
        s.slider.setValue(i)
        assert s.gb() == gb
    assert got == list(space.STEPS_GB)   # each move said once (5 GB too: it went 2 -> 5)


# ---------------------------------------------------------------- Settings > Storage

def test_storage_page_shows_the_library_and_changes_the_limit(window):  # noqa: F811
    (library.SOUNDS_DIR / "x.wav").parent.mkdir(parents=True, exist_ok=True)
    (library.SOUNDS_DIR / "x.wav").write_bytes(b"x" * (3 * 2**20))
    d = SettingsDialog(window, "storage")
    assert d.storage_used.text() == "3 MB"
    assert not d.storage_bar.isVisibleTo(d) and d.storage_limit.gb() == 0   # No limit
    d.storage_limit.slider.setValue(space.STEPS_GB.index(1))
    assert window.cfg.library_cap_gb == 1
    assert d.storage_of.text() == "of 1 GB" and d.storage_bar.isVisibleTo(d)
    assert 0 < d.storage_bar.fraction < 0.01 and not d.storage_bar.over
    d.storage_limit.slider.setValue(space.STEPS_GB.index(0))
    assert window.cfg.library_cap_gb == 0
    d.close()


def test_storage_page_says_when_its_over(window, monkeypatch):  # noqa: F811
    window.cfg.library_cap_gb = 1
    monkeypatch.setattr(space, "used", lambda folder=None: 2 * space.GIB)
    d = SettingsDialog(window, "storage")
    assert d.storage_bar.over and d.storage_bar.fraction == 1.0
    assert d.storage_note.property("tone") == "warn"
    assert "Over your limit" in d.storage_note.text()
    d.close()


def test_quality_and_copy_moved_from_data_to_storage(window):  # noqa: F811
    d = SettingsDialog(window, "data")
    assert "sound_quality" not in d._data_widgets
    d.close()
    d = SettingsDialog(window, "storage")
    d.storage_quality.setCurrentIndex(d.storage_quality.findData("small"))
    assert quality.current.sound_quality == "small"
    assert window.cfg.data["mp3_quality"] == "small"
    d.copy_local_sounds.setChecked(False)
    assert not window.cfg.copy_local_sounds
    d.close()


def test_storage_is_shown_offline_and_found_by_search(window, monkeypatch):  # noqa: F811
    from soundboard.online.network import net
    monkeypatch.setattr(net, "offline", lambda: True)
    d = SettingsDialog(window, "storage")
    assert d._page_keys[d.tabs.currentIndex()] == "storage"
    d._apply_search("space limit")
    assert d._page_keys[d.tabs.currentIndex()] == "storage"
    d.close()


# ---------------------------------------------------------------- the pop-up

def _add_clip(window, secs=2.0):  # noqa: F811
    before = len(window.cfg.sounds)
    window.soundctl.on_clip(_noise(secs), "Clip")
    clips_saved()
    return window.cfg.sounds[-1] if len(window.cfg.sounds) > before else None


def _full(monkeypatch, window, used=3 * space.GIB):  # noqa: F811
    window.cfg.library_cap_gb = 1
    monkeypatch.setattr(space, "used", lambda folder=None: used)


def test_no_limit_no_pop_up(window):  # noqa: F811
    meta = _add_clip(window)
    assert meta is not None and getattr(window, "_library_full", None) is None


def test_under_the_limit_no_pop_up(window):  # noqa: F811
    window.cfg.library_cap_gb = 1
    assert _add_clip(window) is not None
    assert getattr(window, "_library_full", None) is None


def test_a_recording_over_the_limit_is_kept_and_asked_about(window, monkeypatch):  # noqa: F811
    _full(monkeypatch, window)
    meta = _add_clip(window)
    dlg = window._library_full
    assert dlg is not None and dlg.isVisible()
    assert meta in window.cfg.sounds and Path(meta.file).is_file()   # never dropped
    assert "Clip" in dlg.text.text()
    assert libraryfull.LINK not in dlg.buttons     # a recording has no file on the PC
    assert dlg.buttons[libraryfull.RAISE].text() == "Raise the limit to 5 GB"
    dlg.reject()                                    # ✕: kept as it is
    assert meta in window.cfg.sounds and Path(meta.file).is_file()


def test_raise_the_limit(window, monkeypatch):  # noqa: F811
    _full(monkeypatch, window)
    _add_clip(window)
    window._library_full.buttons[libraryfull.RAISE].click()
    assert window.cfg.library_cap_gb == 5
    assert window._library_full is None


def test_raise_past_50_gb_removes_the_limit(window, monkeypatch):  # noqa: F811
    _full(monkeypatch, window, used=60 * space.GIB)
    _add_clip(window)
    dlg = window._library_full
    assert dlg.buttons[libraryfull.RAISE].text() == "Remove the limit"
    dlg.buttons[libraryfull.RAISE].click()
    assert window.cfg.library_cap_gb == 0


@pytest.mark.parametrize("limit", [0, 1])
def test_import_with_room_skips_dialog_module(window, monkeypatch, tmp_path, qapp, limit):  # noqa: F811
    from soundboard.features import sounds

    window.cfg.library_cap_gb = limit
    # This suite already loaded the module. Catch even an import from the cache.
    import builtins
    original = builtins.__import__
    loads = []

    def track(name, globals=None, locals=None, fromlist=(), level=0):
        if name == sounds.__name__ and "libraryfull" in (fromlist or ()):
            loads.append(name)
        return original(name, globals, locals, fromlist, level)

    src = tmp_path / "Song.wav"
    sf.write(src, _noise(2.0), library.SR, subtype="PCM_16")
    before = len(window.cfg.sounds)
    monkeypatch.setattr(builtins, "__import__", track)
    window.impctl.import_files([str(src)])
    assert process_events(qapp, lambda: len(window.cfg.sounds) > before, timeout=20)
    assert not loads


def test_an_import_from_the_pc_can_be_linked_instead(window, monkeypatch, tmp_path, qapp):  # noqa: F811
    _full(monkeypatch, window)
    src = tmp_path / "Song.wav"
    sf.write(src, _noise(2.0), library.SR, subtype="PCM_16")
    window.impctl.import_files([str(src)])
    assert process_events(qapp, lambda: getattr(window, "_library_full", None) is not None,
                          timeout=20)
    dlg = window._library_full
    meta = dlg.metas[0]
    copy = Path(meta.file)
    assert files.owns(copy) and copy.is_file()
    assert libraryfull.LINK in dlg.buttons
    dlg.buttons[libraryfull.LINK].click()
    assert Path(meta.file) == src.absolute() and not copy.exists()
    assert src.is_file()                            # the PC's file is never touched
    assert window.cfg.sounds[-1].file == str(src.absolute())


def test_a_long_sound_playing_from_its_file_is_linked_too(window, monkeypatch, tmp_path,  # noqa: F811
                                                         qapp):
    """A long sound plays from its file (sounds.stream), which holds the library's copy
    open: Link lets go of it, so the copy is deleted, and plays the PC's file."""
    from soundboard.sounds.decode import stream
    _full(monkeypatch, window)
    src = tmp_path / "Long.wav"
    sf.write(src, _noise(40.0), library.SR, subtype="PCM_16")
    window.impctl.import_files([str(src)])
    assert process_events(qapp, lambda: getattr(window, "_library_full", None) is not None,
                          timeout=30)
    dlg = window._library_full
    meta = dlg.metas[0]
    copy = Path(meta.file)
    assert process_events(qapp, lambda: meta.id in window.audio, timeout=30)
    old = window.audio[meta.id]
    assert stream.is_stream(old) and Path(old.path) == copy
    assert np.abs(old.read(0, library.SR)).max() > 0   # its file is open now
    del old
    dlg.buttons[libraryfull.LINK].click()
    assert Path(meta.file) == src.absolute() and not copy.exists()
    assert src.is_file()
    assert process_events(qapp, lambda: meta.id in window.audio, timeout=30)
    new = window.audio[meta.id]
    assert stream.is_stream(new) and Path(new.path) == src.absolute()
    assert np.abs(new.read(0, library.SR)).max() > 0   # it plays, from the PC's file


def test_a_download_is_never_offered_linking(window, monkeypatch):  # noqa: F811
    _full(monkeypatch, window)
    dest = files.new_file("Video", ".wav", "YouTube")
    sf.write(dest, _noise(2.0), library.SR, subtype="PCM_16")
    meta = library.SoundMeta(id="dl00000001", name="Video", file=str(dest), duration=2.0)
    window.soundctl.on_downloaded(meta, library.store_cached(meta.id, _noise(2.0)))
    dlg = window._library_full
    assert libraryfull.LINK not in dlg.buttons and libraryfull.SMALL in dlg.buttons
    dlg.reject()


def test_a_second_add_while_its_open_joins_it(window, monkeypatch):  # noqa: F811
    _full(monkeypatch, window)
    _add_clip(window)
    dlg = window._library_full
    _add_clip(window)
    assert window._library_full is dlg and len(dlg.metas) == 2
    assert "These 2 new sounds" in dlg.text.text()
    dlg.reject()


@pytest.mark.skipif(not decoding._CAN_MP3, reason="libsndfile without MP3")
def test_save_it_as_a_small_mp3(window, monkeypatch, tmp_path, qapp):  # noqa: F811
    monkeypatch.setattr(files, "USE_RECYCLE_BIN", False)
    quality.change(**quality.quality_fields("original"))   # recordings saved as WAV/FLAC
    _full(monkeypatch, window)
    meta = _add_clip(window, secs=4.0)
    before = Path(meta.file)
    big = before.stat().st_size
    dlg = window._library_full
    assert libraryfull.SMALL in dlg.buttons
    dlg.buttons[libraryfull.SMALL].click()
    assert process_events(qapp, lambda: window._library_full is not dlg
                          or not dlg.isVisible(), timeout=30)
    assert meta in window.cfg.sounds
    after = Path(meta.file)
    assert after.suffix == ".mp3" and after.is_file() and not before.exists()
    assert after.stat().st_size < big / 4
    assert quality.current.sound_quality == "original"   # only this sound went small
    # still "over" (used() is faked): back with what's left, and no small MP3 again
    again = window._library_full
    if again is not None:
        assert libraryfull.SMALL not in again.buttons
        again.reject()


def _still_full(window, monkeypatch):  # noqa: F811
    """The small MP3 didn't make enough room: the second pop-up, due to open."""
    _full(monkeypatch, window)
    _add_clip(window)
    first = window._library_full
    first._small_done(SimpleNamespace(cancelled=False, shrunk=0, saved=0))
    again = window._library_full
    assert again is not None and again is not first and not again.isVisible()
    return again


def test_still_over_after_the_small_mp3_asks_again(window, monkeypatch, qapp):  # noqa: F811
    again = _still_full(window, monkeypatch)
    assert process_events(qapp, again.isVisible, 5)
    assert libraryfull.SMALL not in again.buttons
    again.reject()


def test_the_second_pop_up_isnt_opened_once_its_window_is_gone(
        window, monkeypatch, qapp, _fail_on_swallowed_exceptions):  # noqa: F811
    """The app closed just then: "LibraryFullDialog already deleted"."""
    again = _still_full(window, monkeypatch)
    window._library_full = None
    shiboken6.delete(again)   # (as its window does)
    process_events(qapp, lambda: bool(_fail_on_swallowed_exceptions), 0.3)
    assert _fail_on_swallowed_exceptions == []


def test_the_bar_shows_in_every_theme():
    from soundboard.style import palettes
    from soundboard.ui.kit.appearance import theme
    from soundboard.ui.kit.librarysize import bar_colours
    for name in theme.THEMES:
        t = theme.tokens(name)
        track, fill = bar_colours(t)
        assert palettes._contrast(t[track], t["panel"]) >= 1.2, name
        assert palettes._contrast(t[fill], t[track]) >= 2.95, name
