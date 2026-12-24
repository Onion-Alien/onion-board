"""The AI voices card on a slow disk: the voice model's file (voices.npz) is only ever
read on a worker. Read on the UI thread, it stopped the window for seconds while the
Voice tab was made."""
import json
import threading
from pathlib import Path

import numpy as np
import pytest

from engine.dsp.voicefx import VoiceChain
from soundboard.addons import aiaddon, modules
from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel, read_voices
from soundboard.speech.ai import aivoicelist as avl
from soundboard.speech.ai.aivoice import AiVoiceController
from tests.conftest import process_events

ADDON = Path(__file__).resolve().parent.parent.parent / "addons" / "ai-voices"
ALL = [v["id"] for v in avl.BUILT_IN]
SPEAKERS = {s for v in avl.BUILT_IN for s, _w in v["mix"]}
BEARS = 60      # a speaker Bear is made with: a model without it can't do Bear


def addon(tmp_path, speakers: set[int] | bytes | None = SPEAKERS) -> modules.ModuleInfo:
    """An installed add-on whose model has `speakers` (bytes: what its file holds,
    None: no file)."""
    folder = tmp_path / "ai-voices"
    (folder / "model").mkdir(parents=True)
    for f in ("module.json", "voices.json"):
        (folder / f).write_bytes((ADDON / f).read_bytes())
    (folder / ".venv" / "Scripts").mkdir(parents=True)
    (folder / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    for f in ("stream.onnx", "speaker.onnx"):
        (folder / "model" / f).write_bytes(b"x")
    npz = folder / "model" / "voices.npz"
    if isinstance(speakers, bytes):
        npz.write_bytes(speakers)
    elif speakers is not None:
        np.savez(npz, ids=np.array(sorted(speakers)))
    (info,) = modules.discover([tmp_path])
    return info


class SlowDisk:
    """np.load that takes until `go` is set (or 2 s: a UI thread stuck in it still ends)."""

    def __init__(self, monkeypatch):
        self.go = threading.Event()
        self.threads: list[threading.Thread] = []
        self.done = 0
        real = np.load

        def load(*a, **k):
            self.threads.append(threading.current_thread())
            self.go.wait(2)
            try:
                return real(*a, **k)
            finally:
                self.done += 1
        monkeypatch.setattr(np, "load", load)

    def on_ui(self) -> bool:
        return threading.main_thread() in self.threads


@pytest.fixture
def disk(monkeypatch):
    d = SlowDisk(monkeypatch)
    yield d
    d.go.set()


@pytest.fixture
def make(qapp):
    made = []

    def panel(info):
        made.append(AiVoicePanel(AiVoiceController(VoiceChain(), lambda e: None), {}, [info]))
        return made[-1]
    yield panel
    for p in made:
        p.shutdown()
        p.deleteLater()


def cards(p) -> list[str]:
    return [i for i, b in p._tile.items() if not b.isHidden()]


def test_a_slow_model_file_doesnt_hold_up_the_window(qapp, tmp_path, disk, make):
    p = make(addon(tmp_path))
    heard = []
    p.voices_changed.connect(lambda: heard.append(1))
    # made while the file is still being read, with every voice there to pick
    assert not disk.done and not disk.on_ui()
    assert p.ready() and not p.ready_box.isHidden() and p.missing.isHidden()
    assert sorted(cards(p)) == sorted(ALL)
    before = dict(p._tile)
    disk.go.set()
    looks = []
    p._looked.connect(looks.append)
    assert process_events(qapp, lambda: bool(looks))
    # nothing new in it: the same cards, not made again
    assert p._tile == before and not heard and not disk.on_ui()


def test_voices_the_model_cant_make_go_once_its_read(qapp, tmp_path, disk, make):
    p = make(addon(tmp_path, SPEAKERS - {BEARS}))
    assert "bear" in cards(p)
    heard = []
    p.voices_changed.connect(lambda: heard.append(1))
    disk.go.set()
    assert process_events(qapp, lambda: "bear" not in p._tile)
    assert heard and p.ready() and "nova" in cards(p) and not disk.on_ui()
    # known from now on: listing them again doesn't touch the file
    p._resync()
    p.set_modules([p.module])
    assert "bear" not in p._tile and disk.done == 1


def test_new_voices_reach_an_older_addon_once_its_model_is_read(qapp, tmp_path, disk, make,
                                                                monkeypatch):
    monkeypatch.setattr(aiaddon, "removable", lambda *_a, **_k: True)
    info = addon(tmp_path)
    path = info.path / "voices.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["voices"] = [v for v in data["voices"] if v["id"] == "max"]
    path.write_text(json.dumps(data), encoding="utf-8")
    p = make(info)
    assert "max" in cards(p) and "bear" not in cards(p)
    disk.go.set()
    assert process_events(qapp, lambda: "bear" in p._tile)
    assert [v["id"] for v in p.voices] == ALL and not disk.on_ui()
    assert [v["id"] for v in json.loads(path.read_text(encoding="utf-8"))["voices"]] == ALL


@pytest.mark.parametrize("held", [b"not a model", None])
def test_a_broken_or_missing_model_file(qapp, tmp_path, disk, make, held):
    p = make(addon(tmp_path, held))
    disk.go.set()
    looks = []
    p._looked.connect(looks.append)
    if held is not None:
        assert process_events(qapp, lambda: bool(looks))
    assert not disk.on_ui() and [v["id"] for v in p.voices] == ALL
    # no file: the card offers the install, as before
    assert p.ready() is (held is not None)
    assert p.missing.isHidden() is (held is not None)


def test_the_tab_closed_or_the_addon_removed_while_its_read(qapp, tmp_path, disk, make):
    gone = make(addon(tmp_path / "a", SPEAKERS - {BEARS}))
    module = gone.module
    gone.set_modules([])                 # removed meanwhile: its answer is for nobody
    looks = []
    gone._looked.connect(looks.append)
    closed = AiVoicePanel(AiVoiceController(VoiceChain(), lambda e: None), {},
                          [addon(tmp_path / "b", SPEAKERS - {BEARS})])
    closed.shutdown()
    closed.deleteLater()
    qapp.sendPostedEvents(closed, 52)    # DeferredDelete
    disk.go.set()
    assert process_events(qapp, lambda: bool(looks) and disk.done == 2)
    assert looks == [module] and gone.voices == [] and not gone._tile
    process_events(qapp, lambda: False, timeout=0.2)


def test_hotkeys_check_the_voices_without_reading_the_model(tmp_path, disk):
    """At start-up the window asks which AI voices there are, for their hotkeys."""
    assert [v["id"] for v in read_voices(addon(tmp_path))] == ALL
    assert not disk.threads
