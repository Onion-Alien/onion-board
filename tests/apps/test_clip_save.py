"""Keeping a recording as a clip without the window standing still: an hour of sound takes
16 s or more to read back and encode, and it was done on the window's thread."""
import gc
import json
import threading
import weakref

import numpy as np
import pytest

from engine.capture import appaudio
from engine.playback.engine import SR
from soundboard.features.apps import clipeditor
from soundboard.sounds.clips import clipshelf
from soundboard.sounds.clips.clipshelf import Clip, Shelf, clips_dir
from soundboard.ui.kit import toast, worker

from conftest import process_events
from test_appspanel import FakeCapture, music, tab  # noqa: F401
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def tone(seconds=0.5, level=0.3):
    return np.full((int(SR * seconds), 2), level, np.float32)


@pytest.fixture
def slow(monkeypatch):
    """Writing a clip's file waits for `go`; `threads` are the ones it ran on."""
    go, threads, real = threading.Event(), [], clipshelf.sf.write

    def write(*a, **k):
        threads.append(threading.current_thread())
        assert go.wait(30)
        return real(*a, **k)
    monkeypatch.setattr(clipshelf.sf, "write", write)
    late = threading.Timer(4, go.set)   # (on the window's thread it still ends)
    late.start()
    yield go, threads
    go.set()
    late.cancel()


def cards(w, words):
    return [t for t in toast.shown(w) if words in t.words()]


def record(t, app=None):
    """A program's recording, running with half a second in it."""
    app = app or music()
    if app.exe not in t.rows:
        t._on_apps([app])
    row = t.rows[app.exe]
    row.btn_rec.setChecked(True)
    row.capture.sink(tone())
    return row


@pytest.fixture
def apps(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(appaudio, "AppCapture", FakeCapture)
    monkeypatch.setattr(appaudio, "list_apps", lambda strict=False, **_: [])
    FakeCapture.made, FakeCapture.fail, FakeCapture.slow = [], False, False
    return window.tabctl.load_tab("apps")


def off_the_window(go, threads, qapp):
    assert not go.is_set(), "the window stood still until the clip was written"
    assert process_events(qapp, lambda: threads, timeout=10)
    assert threads[0] is not threading.main_thread()


def test_the_window_goes_on_while_a_recording_is_saved(tab, slow, qapp):  # noqa: F811
    go, threads = slow
    row = record(tab)
    row.btn_rec.setChecked(False)
    off_the_window(go, threads, qapp)
    assert process_events(qapp, lambda: cards(tab, "Saving the clip"), timeout=5)
    assert not tab.shelf.shelf.clips and not cards(tab, "Kept")
    go.set()
    assert process_events(qapp, lambda: cards(tab, "Kept"), timeout=10)
    assert not cards(tab, "Saving the clip")
    c, = tab.shelf.shelf.clips
    assert len(c.audio()) == SR // 2 and tab.shelf._item(c.id).isSelected()


def test_the_window_goes_on_while_an_edit_is_saved(tab, slow, qapp):  # noqa: F811
    go, threads = slow
    tab._on_apps([music()])
    row = tab.rows["music.exe"]
    row.btn_clip.click()
    row.capture.sink(tone(1.0))
    ed = row.editor
    ed.freeze()
    ed.save()
    off_the_window(go, threads, qapp)
    ed.save()   # pressed again meanwhile: not kept twice
    go.set()
    assert process_events(qapp, lambda: ed.take is None, timeout=10)   # back to live
    assert len(tab.shelf.shelf.clips) == 1


def test_the_window_goes_on_while_your_voice_is_saved(window, slow, qapp):  # noqa: F811
    go, threads = slow
    window.soundctl.record_dialog(quick=True)
    d = window.soundctl._record_dlg
    d.discard()
    d.data = tone()
    d.name.setText("Me")
    d.save()
    off_the_window(go, threads, qapp)
    assert d.isVisible() and "Saving the clip" in d.status.text()
    d.save()   # again meanwhile: not kept twice
    go.set()
    recs = window.voice.recordings
    assert process_events(qapp, lambda: window.soundctl._record_dlg is None, timeout=10)
    assert [c.name for c in recs.shelf.snapshot()] == ["Me"]


def test_your_voice_that_couldnt_be_saved_is_still_in_the_window(
        window, monkeypatch, qapp):  # noqa: F811
    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    real = clipshelf.sf.write
    monkeypatch.setattr(clipshelf.sf, "write", full)
    window.soundctl.record_dialog(quick=True)
    d = window.soundctl._record_dlg
    d.discard()
    d.data = tone()
    d.name.setText("Me")
    d.save()
    assert process_events(qapp, lambda: cards(d, "Couldn't save clip")
                          or cards(window, "Couldn't save clip"), timeout=10)
    assert d.isVisible() and d.data is not None and not d.saving
    monkeypatch.setattr(clipshelf.sf, "write", real)
    d.save()
    assert process_events(qapp, lambda: window.soundctl._record_dlg is None, timeout=10)
    assert len(window.voice.recordings.shelf.snapshot()) == 1


def test_a_second_recording_stopped_during_a_save_is_kept_too(tab, slow, qapp):  # noqa: F811
    go, _threads = slow
    row = record(tab)
    row.btn_rec.setChecked(False)
    record(tab)   # the same program again: its file on disk isn't the first one's
    row.capture.sink(tone(1.0, 0.6))
    row.btn_rec.setChecked(False)
    go.set()
    assert process_events(qapp, lambda: len(tab.shelf.shelf.clips) == 2, timeout=10)
    clips = sorted(tab.shelf.shelf.clips, key=lambda c: c.made)
    assert [round(c.seconds, 1) for c in clips] == [0.5, 1.5]
    assert [round(float(c.audio().max()), 1) for c in clips] == [0.3, 0.6]
    assert process_events(qapp, lambda: not cards(tab, "Saving the clip"), timeout=5)
    # (each file goes once its clip is saved, a moment after it's in the list)
    assert process_events(
        qapp, lambda: not list(clipshelf.library.APP_DIR.glob("app-recording-*")), timeout=5)


def test_a_failed_save_says_why_and_leaves_nothing_behind(
        tab, monkeypatch, app_dir, qapp):  # noqa: F811
    def full(f, *_a, **_k):
        f.write(b"half")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(clipshelf.sf, "write", full)
    row = record(tab)
    row.btn_rec.setChecked(False)
    assert process_events(qapp, lambda: cards(tab, "Couldn't save the clip"), timeout=10)
    assert "{error}" not in cards(tab, "Couldn't save the clip")[0].words()
    assert not tab.shelf.shelf.clips and not cards(tab, "Kept")
    assert not [f for f in clips_dir().glob("*") if f.suffix != ".json"]


def test_a_recording_that_cant_be_read_back_says_so(tab, monkeypatch, qapp):  # noqa: F811
    from engine.capture import recorder

    def broken(*_a, **_k):
        raise RuntimeError("Error opening the file")
    row = record(tab)
    monkeypatch.setattr(recorder.sf, "read", broken)
    row.btn_rec.setChecked(False)
    assert process_events(qapp, lambda: cards(tab, "Couldn't save the clip"), timeout=10)
    assert not cards(tab, "Too short")


def test_an_edit_worked_on_during_its_save_stays_open(tab, slow, qapp):  # noqa: F811
    go, _threads = slow
    tab._on_apps([music()])
    row = tab.rows["music.exe"]
    row.btn_clip.click()
    row.capture.sink(tone(1.0))
    ed = row.editor
    take = ed.freeze()
    ed.save()
    take.select(0, SR // 4)
    go.set()
    assert process_events(qapp, lambda: ed._saving is None, timeout=10)
    assert ed.take is take and len(tab.shelf.shelf.clips) == 1


def test_a_live_save_that_failed_can_be_tried_again(tab, monkeypatch, qapp):  # noqa: F811
    real = clipshelf.sf.write

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(clipshelf.sf, "write", full)
    tab._on_apps([music()])
    row = tab.rows["music.exe"]
    row.btn_clip.click()
    row.capture.sink(tone(1.0))
    row.editor.save()
    assert process_events(qapp, lambda: cards(tab, "Couldn't save it"), timeout=10)
    monkeypatch.setattr(clipshelf.sf, "write", real)
    row.editor.save()   # (it said "Nothing new since the last save")
    assert process_events(qapp, lambda: len(tab.shelf.shelf.clips) == 1, timeout=10)


def test_switching_the_tab_off_during_a_save_loses_nothing(window, apps, slow, qapp):  # noqa: F811
    go, threads = slow
    record(apps).btn_rec.setChecked(False)
    assert process_events(qapp, lambda: threads, timeout=10)
    window.tabctl.set_tab_on("apps", False)
    assert not go.is_set()   # switching it off didn't wait for the save either
    window.tabctl.set_tab_on("apps", True)
    again = window.tabctl.load_tab("apps")
    assert again is not apps and not again.shelf.shelf.clips
    go.set()
    assert process_events(qapp, lambda: again.shelf._items, timeout=10)   # in the new list
    c, = again.shelf.shelf.clips
    assert len(c.audio()) == SR // 2
    assert [r["id"] for r in json.loads(again.shelf.shelf._index().read_text("utf-8"))] == [c.id]


@pytest.mark.parametrize("when", ["saving", "recording", "tab off"])
def test_quitting_keeps_the_recording(window, apps, slow, qapp, when):  # noqa: F811
    go, threads = slow
    row = record(apps)
    if when != "recording":
        row.btn_rec.setChecked(False)
        assert process_events(qapp, lambda: threads, timeout=10)
    if when == "tab off":
        window.tabctl.set_tab_on("apps", False)
    threading.Timer(0.5, go.set).start()
    window.shutdown()
    c, = Shelf(Clip).clips   # what the next start finds
    assert len(c.audio()) == SR // 2


def test_a_new_list_leaves_a_clip_being_written_and_clears_a_crashed_one(app_dir, slow):
    go, threads = slow
    sh = Shelf()
    sh.save()   # (a list that was used before)
    job = threading.Thread(target=lambda: sh.add(tone(), "Being saved"))
    job.start()
    while not threads:
        pass
    left = clips_dir() / "deadbeef00.part"
    left.write_bytes(b"half")
    newest = Shelf()
    assert not left.exists() and len(list(clips_dir().glob("*.part"))) == 1
    go.set()
    job.join(20)
    assert [c.name for c in newest.clips] == ["Being saved"] == [c.name for c in Shelf().clips]


def test_the_waveform_picture_is_the_same_as_before():
    rng = np.random.default_rng(3)
    x = (rng.normal(0, 0.2, (100_003, 2)) * np.linspace(0, 1, 100_003)[:, None]).astype(np.float32)
    whole = np.abs(x).max(axis=1)
    bars = np.array([p.max() for p in np.array_split(whole, clipshelf.PEAKS)])
    assert clipshelf.peaks_of(x) == [round(float(v), 2) for v in (bars / bars.max()) ** 0.7]
    assert clipshelf.peaks_of(x[:0]) == [] and clipshelf.peaks_of(x[:, 0])


# ------------------------------------------------------------------ reading one back

@pytest.fixture
def slow_read(tab, monkeypatch):  # noqa: F811
    """A saved clip in the tab's list whose audio waits for `go` to be read."""
    clip = tab.shelf.shelf.add(tone(), "Long one", "Test")
    tab.shelf.reload(pick=clip.id)
    go, threads, real = threading.Event(), [], Clip.audio

    def audio(self):
        threads.append(threading.current_thread())
        assert go.wait(30)
        return real(self)
    monkeypatch.setattr(Clip, "audio", audio)
    played = []
    monkeypatch.setattr(tab.engine, "play", lambda sid, data, *a, **k: played.append(
        (sid, len(data))) or True)
    monkeypatch.setattr(tab.engine, "state", lambda sid: (0.0, False) if played else None)
    late = threading.Timer(4, go.set)
    late.start()
    yield tab.shelf, go, threads, played
    go.set()
    late.cancel()


@pytest.mark.parametrize("what", ["play", "copy", "add"])
def test_the_window_goes_on_while_a_saved_clip_is_read(tab, slow_read, qapp, what):  # noqa: F811
    shelf, go, threads, played = slow_read
    added = []
    tab.clip_ready.connect(lambda data, name: threading.Thread(
        target=lambda: added.append(data() if callable(data) else data)).start())
    {"play": shelf.toggle_play, "copy": shelf.copy_picked, "add": shelf.add_picked}[what]()
    assert not go.is_set(), "the window stood still until the clip was read"
    assert process_events(qapp, lambda: threads, timeout=10)
    assert threads[0] is not threading.main_thread()
    if what != "add":   # (the window says "Saving the clip…" for that one)
        assert process_events(qapp, lambda: cards(tab, "Loading…"), timeout=3)
    go.set()
    if what == "play":
        assert process_events(qapp, lambda: played, timeout=10)
        assert played == [(shelf._preview_sid, SR // 2)] and shelf._playing
    elif what == "copy":
        assert process_events(qapp, lambda: cards(tab, "Copied"), timeout=10)
        assert len(clipeditor.clipboard) == SR // 2
    else:
        assert process_events(qapp, lambda: added, timeout=10) and len(added[0]) == SR // 2
    assert not cards(tab, "Loading…")


@pytest.mark.parametrize("how", ["again", "escape", "deleted"])
def test_a_clip_stopped_while_its_read_never_plays(tab, slow_read, qapp, how):  # noqa: F811
    shelf, go, threads, played = slow_read
    shelf.toggle_play()
    assert process_events(qapp, lambda: threads, timeout=10)
    {"again": shelf.toggle_play, "escape": shelf.stop, "deleted": shelf.delete_picked}[how]()
    go.set()
    assert process_events(qapp, lambda: not shelf._reading, timeout=10)
    assert not played and shelf._playing is None


def test_a_saved_clip_that_cant_be_read_says_so(tab, slow_read, monkeypatch, qapp):  # noqa: F811
    shelf, _go, _threads, played = slow_read

    def gone(self):
        raise FileNotFoundError(2, "No such file")
    monkeypatch.setattr(Clip, "audio", gone)
    shelf.toggle_play()
    assert process_events(qapp, lambda: cards(tab, "Couldn't open that clip"), timeout=10)
    assert not played and not shelf._reading


def test_a_clip_theres_no_memory_for_isnt_held_on_to(tab, monkeypatch, qapp):  # noqa: F811
    """Each try left the whole clip in memory (2.6 GB for two hours), until there was none
    left for anything. And the press after it did nothing."""
    clip = tab.shelf.shelf.add(tone(), "Long one", "Test")
    tab.shelf.reload(pick=clip.id)
    read, real = [], Clip.audio

    def audio(self):
        data = real(self)
        read.append(weakref.ref(data))
        return data

    def full(_self, _data):
        raise MemoryError
    monkeypatch.setattr(Clip, "audio", audio)
    monkeypatch.setattr(type(tab.shelf), "_gain", full)
    # (pytest keeps what's logged, the error with it)
    monkeypatch.setattr(worker.log, "exception", lambda *_a: None)
    was = gc.isenabled()
    gc.disable()
    try:
        for n in (1, 2):
            tab.shelf.toggle_play()
            assert process_events(qapp, lambda n=n: len(read) == n and not tab.shelf._reading,
                                  timeout=10), "the press did nothing"
        assert process_events(qapp, lambda: not any(r() is not None for r in read), timeout=3)
    finally:
        (gc.enable if was else gc.disable)()
    assert cards(tab, "Ran out of memory")


@pytest.mark.parametrize("where", ["read", "write"])
def test_a_recording_that_couldnt_be_saved_can_be_tried_again(
        tab, monkeypatch, app_dir, qapp, where):  # noqa: F811
    from engine.capture import recorder
    on, name = (recorder.sf, "read") if where == "read" else (clipshelf.sf, "write")
    real = getattr(on, name)

    def full(*_a, **_k):
        raise MemoryError
    monkeypatch.setattr(on, name, full)
    record(tab).btn_rec.setChecked(False)
    assert process_events(qapp, lambda: cards(tab, "Couldn't save the clip"), timeout=10)
    card = cards(tab, "Couldn't save the clip")[0]
    assert "Ran out of memory" in card.words()
    folder = clipshelf.library.APP_DIR
    assert list(folder.glob("app-recording-*")), "the recording was thrown away"
    monkeypatch.setattr(on, name, real)
    card.card.action.click()
    assert process_events(qapp, lambda: len(tab.shelf.shelf.clips) == 1, timeout=10)
    assert process_events(qapp, lambda: not list(folder.glob("app-recording-*")), timeout=5)
    assert abs(tab.shelf.shelf.clips[0].seconds - 0.5) < 0.05
