"""A pretend board for the Autoplay tests and preview: a window like the tests' one, with
categories, and playback that only lasts as long as the sound (nothing is heard)."""
import time

import numpy as np
import pytest
import soundfile as sf

import test_mainwindow as tm
from soundboard.sounds.library import Config, SoundMeta

CATS = {
    "Memes": {"Classic": ["Bruh", "Vine boom", "Sad violin"], "Loud": ["Airhorn", "Siren"],
              "Reactions": ["Wow", "Emotional damage", "Oh no"]},
    "Movies": {"": ["I'll be back", "Here's Johnny", "This is Sparta", "Dun dun dun"]},
    "Games": {"Wins": ["Victory", "Level up"], "Fails": ["Game over", "Wasted", "Oof"]},
    "Animals": {"": ["Cat", "Goat scream", "Quack", "Cricket"]},
    "Music": {"": ["Elevator music", "Drum roll", "Rimshot"]},
    "Spooky": {"": ["Creaky door", "Evil laugh", "Whisper"]},
}
COLORS = ("#7c5cff", "#ff6b6b", "#2fbf71", "#ffb020", "#33a1fd", "#c86bfa")


def make(app_dir):
    t = np.arange(tm.SR * 20) / tm.SR
    wav = np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1) * 0.1
    sounds, subs = [], {}
    for c, (cat, parts) in enumerate(CATS.items()):
        for sub, names in parts.items():
            if sub:
                subs.setdefault(cat, []).append(sub)
            for name in names:
                p = app_dir / f"{len(sounds)}.wav"
                sf.write(p, wav[:tm.SR * (2 + len(sounds) % 5)], tm.SR)
                sounds.append(SoundMeta(
                    id=f"s{len(sounds)}", name=name, file=str(p), color=COLORS[c],
                    duration=2 + len(sounds) % 5,
                    tags=[cat] + ([f"{cat} / {sub}"] if sub else [])))
    Config(sounds=sounds, categories=list(CATS), subcategories=subs, mic_first=True,
           stats_version=tm.__version__).save()


def pretend(w, monkeypatch):
    """Playback without a sound device: a sound "plays" for as long as it is, silently."""
    e, on, real = w.engine, {}, w.engine.play

    def play(sid, *a, **kw):
        if not kw.get("preview"):
            on[sid] = time.monotonic()
            return object()   # a successful play returns a voice, even without a device here
        return real(sid, *a, **kw)

    def playing():
        now = time.monotonic()
        for sid in list(on):
            m = w.meta(sid)
            if m is None or now - on[sid] >= m.duration:
                del on[sid]
        return {s: (min(1.0, (now - t) / w.meta(s).duration), False) for s, t in on.items()}
    monkeypatch.setattr(e, "play", play)
    monkeypatch.setattr(e, "playing", playing)
    say = w.say
    monkeypatch.setattr(w, "say", lambda text, *a, **kw: None if "No audio device" in text
                        else say(text, *a, **kw))
    stop, stop_all = e.stop, e.stop_all
    monkeypatch.setattr(e, "stop", lambda sid: (on.pop(sid, None), stop(sid))[1])
    monkeypatch.setattr(e, "stop_all", lambda: (on.clear(), stop_all())[1])


@pytest.fixture
def board(qapp, app_dir, monkeypatch, request):
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(tm.engine.Engine, name, lambda self, n, _k=name: None)
    monkeypatch.setattr(tm.winkeys.Hotkeys, "register", lambda self, m: None)
    make(app_dir)
    w = tm.main.MainWindow()
    w.soundctl._load_thread.join(30)
    for key in w.tabctl.LAZY:
        w.tabctl.load_tab(key)
    if getattr(request, "param", None) != "native":
        pretend(w, monkeypatch)
    yield w
    if run := getattr(w.autoplay, "run", None):
        run.stop_all()
    w.engine.stop_all()
    w.close()
