"""Lists saved while another program has the file open (sounds/latesave.py): which pads came
from a video, and your clip voices. Windows refuses to replace such a file; the window must not
wait for it, and nothing may be lost."""
import json
import logging
import sys
import time

import pytest
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from conftest import held_open, process_events
from soundboard.sounds.boards import videos
from soundboard.speech.ai import clipvoices

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses")


def _comes(what, timeout=8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError:   # being replaced right now
        return {}


def _clip(n: int) -> dict:
    cid = f"{n:012x}"
    clipvoices.folder().mkdir(parents=True, exist_ok=True)
    (clipvoices.folder() / f"{cid}.wav").write_bytes(b"RIFF")
    return {"id": cid, "name": f"Clip {n}", "seconds": 5.0, "added": n, "owned": True}


def _names() -> list[str]:
    return [c["name"] for c in clipvoices.clips()]


def _saved_names(app_dir) -> list[str]:
    data = _json(app_dir / "clip-voices" / "clips.json")
    return [c["name"] for c in data.get("clips", [])]


@pytest.fixture
def latesave():
    from soundboard.sounds import latesave
    yield latesave
    assert latesave.flush(5)
    assert _comes(lambda: not latesave._retrying)


@pytest.fixture
def no_thread(latesave, monkeypatch):
    """Nothing tries again by itself: what flush() does alone."""
    monkeypatch.setattr(latesave, "_retry", lambda: None)
    yield latesave
    latesave._retrying = False


def test_a_copied_pads_video_survives_a_file_in_use(app_dir):
    videos.link("a", app_dir / "a.mp4")
    file = app_dir / "videos.json"
    with held_open(file):
        start = time.monotonic()
        videos.copy_link("a", "b")
        videos.copy_link("a", "c")      # (from the one before, not from the old file)
        took = time.monotonic() - start
        assert set(videos._load()) == {"a", "b", "c"}   # known at once
        assert set(_json(file)) == {"a"}                # though it isn't saved yet
    assert took < 0.5, "the window waited for the file"
    assert _comes(lambda: set(_json(file)) == {"a", "b", "c"})
    assert not list(app_dir.glob("*.tmp"))


def test_clip_voices_change_while_the_list_is_in_use(app_dir):
    one, two, three = _clip(1), _clip(2), _clip(3)
    clipvoices._write_list([one, two])
    data = clipvoices.clip_bytes(two["id"])
    with held_open(app_dir / "clip-voices" / "clips.json"):
        clipvoices.remove(two["id"])
        assert _names() == ["Clip 1"]
        clipvoices.restore(two, data)
        clipvoices.restore(three, b"RIFF")
        clipvoices.rename(one["id"], "First")
        assert _names() == ["First", "Clip 2", "Clip 3"]
        assert _saved_names(app_dir) == ["Clip 1", "Clip 2"]
    assert _comes(lambda: sorted(_saved_names(app_dir)) == ["Clip 2", "Clip 3", "First"])
    assert not [p for p in clipvoices.folder().iterdir() if p.suffix not in (".wav", ".json")]


def test_a_clip_list_that_cant_be_read_is_never_saved_over(app_dir, monkeypatch):
    clipvoices._write_list([_clip(1), _clip(2)])
    list_file = app_dir / "clip-voices" / "clips.json"
    real = type(list_file).read_text

    def read_text(self, *a, **k):
        if self.name == "clips.json":
            raise PermissionError(13, "in use", str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(type(list_file), "read_text", read_text)
    try:
        clipvoices.restore(_clip(3), b"RIFF")
    except OSError:   # (the card says so)
        pass
    monkeypatch.setattr(type(list_file), "read_text", real)
    assert _names()[:2] == ["Clip 1", "Clip 2"]


def test_closing_the_app_saves_what_was_waiting(window, app_dir, monkeypatch):  # noqa: F811
    late = sys.modules.get("soundboard.sounds.latesave")
    if late is not None:   # its thread never comes to it: only closing does
        monkeypatch.setattr(late, "_retry", lambda: None)
        monkeypatch.setattr(late, "_retrying", True)
    videos.link("a", app_dir / "a.mp4")
    with held_open(app_dir / "videos.json"):
        videos.copy_link("a", "b")
    window.shutdown()
    assert set(_json(app_dir / "videos.json")) == {"a", "b"}


def test_a_save_after_the_refused_one_is_what_stays(app_dir, no_thread):
    file = app_dir / "list.json"
    file.write_text("0")
    with held_open(file):
        no_thread.save(file, "1")
        no_thread.save(file, "2")
        assert no_thread.waiting(file) == "2"
    no_thread.save(file, "3")
    assert no_thread.waiting(file) is None and no_thread.flush(0)
    assert file.read_text() == "3"


def test_closing_waits_a_moment_for_the_file(app_dir, no_thread):
    file = app_dir / "list.json"
    file.write_text("old")
    with held_open(file, secs=0.4):
        no_thread.save(file, "new")
        assert no_thread.flush(5)
    assert file.read_text() == "new"


def test_a_file_that_stays_in_use_is_logged_and_kept_for_the_next_save(
        app_dir, latesave, monkeypatch, caplog):
    monkeypatch.setattr(latesave, "RETRY_S", 0.2)
    file, other = app_dir / "list.json", app_dir / "other.json"
    file.write_text("old")
    with held_open(file), caplog.at_level(logging.WARNING, latesave.log.name):
        latesave.save(file, "new")
        assert _comes(lambda: "couldn't save" in caplog.text and "list.json" in caplog.text)
        assert latesave.waiting(file) == "new"
        assert not latesave.flush(0)
        latesave.save(other, "x")       # another file isn't held up by it
        assert other.read_text() == "x"
    assert file.read_text() == "old" and not list(app_dir.glob("*.tmp"))
    assert latesave.flush(1) and file.read_text() == "new"


def test_a_full_disk_still_raises(app_dir, latesave, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    file = app_dir / "list.json"
    monkeypatch.setattr(type(file), "write_text", full)
    with pytest.raises(OSError):
        latesave.save(file, "x")
    monkeypatch.undo()
    assert latesave.waiting(file) is None


def test_a_clip_that_cant_be_removed_says_so(qapp, app_dir, monkeypatch):
    from soundboard.features.voice.ai import clipvoicesection
    clipvoices._write_list([_clip(1)])
    said = []
    monkeypatch.setattr(clipvoicesection.busy, "toast",
                        lambda w, text, kind, **k: said.append(kind))
    s = clipvoicesection.ClipVoiceSection()

    def refused(cid):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(clipvoices, "remove", refused)
    s._remove_clip(clipvoices.clips()[0])
    assert said == ["error"] and _names() == ["Clip 1"]
    process_events(qapp, lambda: True)
    s.deleteLater()
