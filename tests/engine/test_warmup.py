"""The audio warm-up (engine/dsp/warmup.py) runs every first-use path once soon after
the window is up, so the first live toggle doesn't stutter."""
import threading
from pathlib import Path

import pytest

from engine.dsp import warmup
from conftest import process_events


def test_warm_runs_every_path_without_error():
    # drives the live effects, the pitch shifter and a resampler; raises if any path
    # is wired up wrong (a wrong knob key, a shape mismatch)
    warmup._warm()


def test_the_warm_up_loads_no_dlls_of_its_own_for_noise():
    """numpy.random is nine DLLs, loaded for two short noises right after each start. On a
    busy disk they took 11 s, and Windows runs no new thread while a DLL loads."""
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-c", "import sys\nfrom engine.dsp import warmup\nwarmup._warm()\n"
                               "print('numpy.random' in sys.modules)"],
        cwd=root, capture_output=True, text=True, timeout=60)
    assert done.stdout.split()[-1:] == ["False"], done.stdout + done.stderr


def test_warm_up_runs_on_a_daemon_thread_once():
    warmup._started = False
    warmup.warm_up()
    warmup.warm_up()   # second call is a no-op: it never starts a second thread
    threads = [t for t in threading.enumerate() if t.name == "audio-warmup"]
    assert len(threads) <= 1
    for t in threads:
        assert t.daemon
        t.join(timeout=5)
        assert not t.is_alive()


def test_warm_voices_runs_every_maths_voice_on_its_own_chain(monkeypatch):
    # every built-in voice's maths effects go through a throwaway chain: never the
    # engine's, and never one that loads sound files (those start threads)
    from engine.dsp import voicefx

    seen: list[set[str]] = []
    real = voicefx.VoiceChain.configure

    def spy(self, spec):
        seen.append(set(spec["effects"]))
        return real(self, spec)

    monkeypatch.setattr(voicefx.VoiceChain, "configure", spy)
    before = {t.name for t in threading.enumerate()}
    warmup._warm_voices()
    on = set().union(*seen)
    assert {"pitch", "robot", "chorus", "growl", "ringmod", "tone", "helmet", "radio",
            "wobble", "polish"} <= on
    assert not on & {"cat", "dog", "chatter", "drums"}
    started = {t.name for t in threading.enumerate()} - before
    assert not [n for n in started if n.startswith("voice-calls")]


def test_it_waits_until_the_window_is_up(monkeypatch, qapp):
    """Behind the loading screen it took 0.3 s of processor time on a fast PC and seconds
    on a slow one, which the window then waited for."""
    from PySide6.QtCore import QObject

    from soundboard.core import app
    text = Path(app.__file__).read_text(encoding="utf-8")
    assert text.count("warmup.warm_up") == 1   # (in warm_audio_soon)
    assert text.index("splash.close(goodbye") < text.index("        warm_audio_soon(w)")
    ran = []
    monkeypatch.setattr(warmup, "warm_up", lambda: ran.append(1))
    monkeypatch.setattr(app, "WARM_MS", 1)
    w = QObject()
    app.warm_audio_soon(w)
    assert ran == []
    process_events(qapp, lambda: bool(ran))
    assert ran == [1]


def test_it_rests_between_the_voices(monkeypatch):
    """At most a quarter of the time is the warm-up's: the window it runs behind is in use."""
    rests = []
    warmup._warm_voices(lambda: rests.append(1))
    assert len(rests) > 20
    clock, slept = [10.0], []
    monkeypatch.setattr(warmup.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(warmup.time, "sleep", slept.append)
    rest = warmup._rester()
    clock[0] += 0.02
    rest()
    clock[0] += 5
    rest()   # (a step stuck behind something else: never a long wait for it)
    assert slept == [pytest.approx(0.06), 0.5]
