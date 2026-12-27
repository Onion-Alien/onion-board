"""Starting an AI voice while its add-on still has to be given Microsoft's C++ runtime
(modules.cpp_runtime looks through its whole environment): that's never done on the
window's thread. A click on a voice froze the window for 15 s, the first time after an
update that had changed which files an add-on gets."""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from engine.dsp.voicefx import VoiceChain
from soundboard.addons import modules
from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
from soundboard.speech.ai import voicetrainer as vt
from soundboard.speech.ai.aivoice import AiVoiceController
from soundboard.speech.realtime.service import ServiceHost
from tests.conftest import process_events

ADDON = Path(__file__).resolve().parent.parent.parent / "addons" / "ai-voices"
# a stand-in helper: calls back, is ready, then says each message it gets as a status
HELPER = f"""
import sys
sys.path.insert(0, {str(ADDON)!r})
import protocol, socket
a = sys.argv
s = socket.create_connection(("127.0.0.1", int(a[a.index("--port") + 1])))
protocol.send_json(s, {{"type": "hello", "token": a[a.index("--token") + 1]}})
protocol.send_json(s, {{"type": "ready", "voice": a[a.index("--voice") + 1]}})
while (m := protocol.recv(s)) is not None:
    if m[0] == protocol.JSON:
        d = protocol.decode_json(m[1])
        if d.get("type") == "quit":
            break
        protocol.send_json(s, {{"type": "status", "text": str(d.get("voice"))}})
"""


class SlowWalk:
    """Looking through an add-on's environment takes until `go` is set (or 3 s: a window's
    thread stuck in it still ends)."""

    def __init__(self, monkeypatch):
        self.go = threading.Event()
        self.threads: list[threading.Thread] = []
        real = Path.rglob

        def rglob(path, pattern, **k):
            if path.name == "site-packages":
                self.threads.append(threading.current_thread())
                self.go.wait(3)
            return real(path, pattern, **k)
        monkeypatch.setattr(Path, "rglob", rglob)

    def on_ui(self) -> bool:
        return threading.main_thread() in self.threads


@pytest.fixture
def walk(monkeypatch):
    w = SlowWalk(monkeypatch)
    yield w
    w.go.set()


def older_install(folder: Path) -> Path:
    """An add-on's environment from before CPP_RUNTIME_DONE got its name of today."""
    venv = folder / ".venv"
    pkg = venv / "Lib" / "site-packages" / "onnxruntime"
    pkg.mkdir(parents=True)
    (pkg / "onnxruntime.pyd").write_bytes(b"x")
    (venv / "cpp-runtime.done").write_text("1 folders\n", encoding="utf-8")
    (venv / "Scripts").mkdir()
    (venv / "Scripts" / "python.exe").write_bytes(b"")
    return venv


@pytest.fixture
def started(monkeypatch):
    """The process id of every helper started."""
    pids: list[int] = []
    real = modules.subprocess.Popen

    class Popen(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            pids.append(self.pid)
    monkeypatch.setattr("soundboard.speech.realtime.service.subprocess.Popen", Popen)
    return pids


@pytest.fixture
def panel(qapp, tmp_path):
    folder = tmp_path / "ai-voices"
    (folder / "model").mkdir(parents=True)
    for f in ("module.json", "voices.json"):
        (folder / f).write_bytes((ADDON / f).read_bytes())
    for f in ("stream.onnx", "speaker.onnx"):
        (folder / "model" / f).write_bytes(b"x")
    older_install(folder)
    (info,) = modules.discover([tmp_path])
    info.command = [sys.executable, "-c", HELPER]
    events: list[dict] = []
    ctl = AiVoiceController(VoiceChain(), lambda ev: None)
    p = AiVoicePanel(ctl, {"voice": "duke"}, [info])
    to_panel = ctl.on_event
    ctl.on_event = lambda ev: (events.append(ev), to_panel(ev))
    p.events = events
    yield p
    p.shutdown()
    p.deleteLater()


def of(p, kind: str) -> list[dict]:
    return [e for e in p.events if e.get("type") == kind]


def test_a_click_on_a_voice_never_waits_for_the_walk(qapp, panel, walk, started):
    t0 = time.monotonic()
    panel._tile_clicked("nova")
    assert time.monotonic() - t0 < 1.5 and not walk.on_ui()
    # switched on, and the backup covers your mic; the helper waits for its files
    assert panel.is_on() and panel.status() == "starting" and not started
    assert panel.ctl.chain.source is not None
    assert process_events(qapp, lambda: bool(walk.threads))
    # its 20 s to load haven't started, so running out isn't a helper that's stuck
    panel._on_event({"type": "timeout"})
    assert not panel._retried and panel._load_timer.isActive()
    walk.go.set()
    assert process_events(qapp, lambda: panel.status() == "on", 20)
    assert of(panel, "ready")[0]["voice"] == "nova" and len(started) == 1
    assert (panel.module.path / ".venv" / modules.CPP_RUNTIME_DONE).is_file()
    assert modules.runtime_step(panel.module.path / ".venv") is None   # not again


def test_voices_picked_during_the_walk_end_on_the_last_one(qapp, panel, walk, started):
    for vid in ("nova", "bear", "sage"):
        panel._tile_clicked(vid)
    assert not walk.on_ui() and panel.voice_title() == "Sage"
    walk.go.set()
    assert process_events(qapp, lambda: len(of(panel, "status")) == 2, 20)
    assert [e["text"] for e in of(panel, "status")] == ["bear", "sage"]
    assert len(started) == 1 and panel.is_on()


def test_switched_off_during_the_walk_no_helper_starts(qapp, panel, walk, started):
    panel._tile_clicked("nova")
    assert process_events(qapp, lambda: bool(walk.threads))
    panel._tile_clicked("nova")          # the one that's on: off
    assert not panel.is_on() and panel.ctl.chain.source is None
    walk.go.set()
    done = panel.module.path / ".venv" / modules.CPP_RUNTIME_DONE
    assert process_events(qapp, done.is_file)
    process_events(qapp, lambda: False, 0.5)
    assert not started and not panel.is_on() and panel.status() == "off"


def test_off_and_on_again_during_the_walk_starts_one_helper(qapp, panel, walk, started):
    for vid in ("nova", "nova", "bear"):
        panel._tile_clicked(vid)
    assert panel.is_on() and not walk.on_ui()
    walk.go.set()
    assert process_events(qapp, lambda: panel.status() == "on", 20)
    process_events(qapp, lambda: False, 0.5)
    assert len(started) == 1 and [e["voice"] for e in of(panel, "ready")] == ["bear"]


def test_stopped_just_as_the_helper_is_started(monkeypatch):
    """stop() while Windows is still starting the process, on the other thread: it ends."""
    from soundboard.speech.realtime import service
    begun, go, made, events = threading.Event(), threading.Event(), [], []
    real = service.subprocess.Popen

    def popen(*a, **k):
        begun.set()
        go.wait(10)
        made.append(real(*a, **k))
        return made[0]
    monkeypatch.setattr(service.subprocess, "Popen", popen)
    h = ServiceHost([sys.executable, "-c", "import time; time.sleep(60)"], events.append,
                    prepare=lambda: None)
    h.start()
    assert begun.wait(10)
    h.stop()
    go.set()
    end = time.monotonic() + 10
    while not (made and made[0].poll() is not None and len(events) == 2) \
            and time.monotonic() < end:
        time.sleep(0.02)
    assert made[0].poll() is not None and h._proc is None
    assert events == [{"type": "prepared"}, {"type": "stopped", "text": ""}]


def test_a_helper_that_cant_start_after_the_walk_says_so(tmp_path):
    events = []
    h = ServiceHost([str(tmp_path / "gone.exe")], events.append, name="ai-voices",
                    prepare=lambda: None)
    h.start()
    end = time.monotonic() + 10
    while len(events) < 2 and time.monotonic() < end:
        time.sleep(0.02)
    assert events[1]["type"] == "stopped" and "couldn't start ai-voices" in events[1]["text"]


def test_live_voice_starts_without_waiting_for_the_walk(tmp_path, walk, monkeypatch):
    from types import SimpleNamespace

    from soundboard.speech.realtime import live
    older_install(tmp_path)
    ctl = live.SpeechController.__new__(live.SpeechController)
    ctl.host, ctl.chain = None, SimpleNamespace(tap=None, replace=False)
    ctl.mute_real_voice, ctl._ready, ctl.on_event = True, False, lambda ev: None
    monkeypatch.setattr(ctl, "stop_speaking", lambda: None)
    info = modules.ModuleInfo(id="live-voice", name="x", version="1", description="",
                              kind="service", path=tmp_path, command=[sys.executable, "-c", ""])
    t0 = time.monotonic()
    ctl.start_live(info)
    assert time.monotonic() - t0 < 1.5 and not walk.on_ui() and ctl.live
    ctl.stop_live()
    assert not ctl.live and ctl.chain.tap is None


@pytest.mark.parametrize("stop", [False, True])
def test_the_trainer_starts_without_waiting_for_the_walk(tmp_path, walk, stop):
    older_install(tmp_path)
    info = modules.ModuleInfo(
        id=vt.MODULE_ID, name="x", version="1", description="", kind="service", path=tmp_path,
        command=[sys.executable, "-c", f"print({json.dumps(json.dumps({'type': 'hi'}))})"])
    events: list[dict] = []
    ended = threading.Event()
    run = vt.Run(info, [], lambda ev: (events.append(ev),
                                       ended.set() if ev["type"] == "ended" else None))
    t0 = time.monotonic()
    run.start()
    assert time.monotonic() - t0 < 1.5 and not walk.on_ui() and run.running
    if stop:
        run.stop()
    walk.go.set()
    assert ended.wait(20) and not run.running
    if stop:
        assert events == [{"type": "ended", "code": 1, "stopped": True}] and run.proc is None
    else:
        assert events == [{"type": "hi"}, {"type": "ended", "code": 0, "stopped": False}]


def test_a_copy_cut_off_half_way_is_never_taken_for_the_file(tmp_path, monkeypatch):
    """The app can quit during the copying now that it's on a thread."""
    venv = older_install(tmp_path)

    def half(src, dst):
        Path(dst).write_bytes(b"half")
        raise OSError("the app went away")
    with monkeypatch.context() as m:
        m.setattr(modules.shutil, "copy2", half)
        modules.cpp_runtime(venv)
    pkg = venv / "Lib" / "site-packages" / "onnxruntime"
    assert not any((pkg / n).exists() for n in modules.CPP_RUNTIME)
    assert modules.runtime_step(venv) is not None    # still to do: done the next time
    modules.cpp_runtime(venv)
    assert all((pkg / n).read_bytes() != b"half" for n in modules.CPP_RUNTIME)
    assert not list(pkg.glob("*.part")) and modules.runtime_step(venv) is None
