"""Pocket TTS: computer voices made from a short clip (soundboard.addons.pockettts,
soundboard.speech.voices.pocketttsvoices, features/voice/speech/pocketttssection.py,
addons/pocket-tts).

No network and no model: a local zip stands in for GitHub, and a tiny fake engine for
the add-on's engine.py. The real engine's line protocol is checked with a fake model."""
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtWidgets import QWidget

from conftest import process_events
from soundboard.addons import modules, pockettts
from soundboard.core.upkeep import updates
from soundboard.speech.voices import customvoices, pocketttsvoices as clips

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / "addons" / "pocket-tts" / "module.json").read_text("utf-8"))


def _zip(tmp_path, manifest=MANIFEST):
    path = tmp_path / "PocketTts-module.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("pocket-tts/module.json", json.dumps(manifest))
        z.writestr("pocket-tts/engine.py", "")
    return path


def _clip(path: Path, seconds: float, sr: int = 44100, channels: int = 2, quiet_s=0.5):
    t = np.arange(int(seconds * sr)) / sr
    tone = 0.3 * np.sin(2 * np.pi * 220 * t)
    pad = np.zeros(int(quiet_s * sr))
    mono = np.concatenate([pad, tone, pad]).astype(np.float32)
    sf.write(str(path), np.stack([mono] * channels, axis=1), sr)
    return path


def _fake_encode(clip: Path, out: Path):
    data, sr = sf.read(str(clip), dtype="float32")
    assert sr == clips.RATE and data.ndim == 1      # 24 kHz mono, as the engine needs
    np.save(out, np.zeros((1, 4, 1024), np.float32))


# ------------------------------------------------------------------ the download
def test_the_add_on_is_never_built_into_the_app():
    build = (ROOT / "tools" / "build.ps1").read_text(encoding="utf-8")
    assert '-notin "ai-voices", "pocket-tts"' in build
    assert MANIFEST["id"] == pockettts.MODULE_ID and MANIFEST["kind"] == pockettts.KIND


def test_a_local_zip_installs(app_dir, monkeypatch):
    monkeypatch.setenv(pockettts.LOCAL_ENV, str(_zip(app_dir)))
    offer = pockettts.latest()
    assert offer is not None and offer.version == MANIFEST["version"] and offer.local
    info = pockettts.install(pockettts.fetch(offer))
    assert info.id == "pocket-tts"
    assert pockettts.installed() is not None
    pockettts.remove()
    assert pockettts.installed() is None


def test_the_source_trees_copy_is_not_an_install(app_dir):
    assert (ROOT / "addons" / "pocket-tts" / "engine.py").is_file()
    assert pockettts.installed() is None        # only %APPDATA%'s modules folder counts
    assert clips.engine_command() is None


def test_only_from_the_projects_own_release(monkeypatch):
    monkeypatch.delenv(pockettts.LOCAL_ENV, raising=False)
    asked = []
    data = {"name": "Pocket TTS 0.1.0", "html_url": pockettts.RELEASES, "body": "",
            "assets": [{"name": pockettts.ASSET, "size": 5, "digest": "sha256:" + "a" * 64,
                        "browser_download_url": pockettts.DOWNLOADS + "pocket-tts/"
                        + pockettts.ASSET}]}
    monkeypatch.setattr(updates, "_get", lambda url, *a, **k: (asked.append(url), data)[1])
    offer = pockettts.latest()
    assert asked == [pockettts.API]
    assert offer is not None and offer.version == "0.1.0"
    assert offer.url.startswith(pockettts.DOWNLOADS) and offer.sha256 == "a" * 64
    elsewhere = dict(data, assets=[dict(data["assets"][0],
                                        browser_download_url="https://example.com/x.zip")])
    monkeypatch.setattr(updates, "_get", lambda *a, **k: elsewhere)
    assert pockettts.latest() is None


def test_errors_read_as_sentences():
    assert "GitHub" in pockettts.friendly(OSError("timed out"))
    assert "isn't available" in pockettts.friendly(updates.UpdateError("HTTP 404"))


# ------------------------------------------------------------------ clips and voices
def test_a_clip_becomes_24_khz_mono_without_its_quiet_ends(tmp_path):
    mono = clips.read_clip(_clip(tmp_path / "c.wav", 5))
    assert mono.dtype == np.float32 and mono.ndim == 1
    assert abs(len(mono) / clips.RATE - 5.0) < 0.05        # the 0.5 s silences are gone
    assert 0.85 < np.abs(mono).max() <= 0.91


def test_a_long_clip_is_cut_and_bad_ones_say_why(tmp_path):
    assert len(clips.read_clip(_clip(tmp_path / "l.wav", 40, channels=1))) \
        == clips.MAX_CLIP_S * clips.RATE
    with pytest.raises(clips.ClipError, match="3 seconds"):
        clips.read_clip(_clip(tmp_path / "s.wav", 2))
    (tmp_path / "x.wav").write_bytes(b"not audio")
    with pytest.raises(clips.ClipError, match="WAV, MP3"):
        clips.read_clip(tmp_path / "x.wav")


def test_no_voice_without_the_permission_tick(tmp_path):
    clip = _clip(tmp_path / "c.wav", 5)
    with pytest.raises(clips.ClipError, match="permission"):
        clips.make("Me", clip, False, tmp_path / "v", encode=_fake_encode)
    assert clips.voices(tmp_path / "v") == []


def test_make_list_remove_and_undo(tmp_path):
    d = tmp_path / "v"
    clip = _clip(tmp_path / "c.wav", 5)
    a = clips.make("My  voice", clip, True, d, encode=_fake_encode)
    b = clips.make("My voice", clip, True, d, encode=_fake_encode)
    assert (a.name, a.slug, b.slug) == ("My voice", "my-voice", "my-voice-2")
    meta = json.loads((d / "my-voice.json").read_text("utf-8"))
    assert meta["owned"] is True and meta["name"] == "My voice"
    assert sorted(p.name for p in d.iterdir()) == ["my-voice-2.json", "my-voice-2.npy",
                                                   "my-voice.json", "my-voice.npy"]
    assert not list(tmp_path.glob("sb-clip-*"))      # the 24 kHz copy is gone
    assert [v.id for v in clips.voices(d)] == ["pockettts:my-voice", "pockettts:my-voice-2"]
    kept = clips.remove(a)
    assert [v.slug for v in clips.voices(d)] == ["my-voice-2"]
    clips.restore(kept)
    assert len(clips.voices(d)) == 2


def test_a_voice_without_the_tick_on_file_is_left_out(tmp_path):
    d = tmp_path / "v"
    d.mkdir()
    np.save(d / "x.npy", np.zeros((1, 2, 1024), np.float32))
    (d / "x.json").write_text(json.dumps({"name": "X", "owned": False}), "utf-8")
    (d / "y.json").write_text("{broken", "utf-8")
    assert clips.voices(d) == []


# ------------------------------------------------------------------ the engine pipe
FAKE_ENGINE = r'''
import json, sys, wave
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if "encode" in req:
        open(req["out"], "wb").write(b"npy")
    else:
        if req["text"] == "boom":
            print(json.dumps({"error": "it broke"}), flush=True)
            continue
        with wave.open(req["out"], "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
            w.writeframes(b"\x00\x10" * 2400)
    print(json.dumps({"ok": True}), flush=True)
'''


def test_the_reader_talks_to_the_engine(tmp_path):
    eng = tmp_path / "fake_engine.py"
    eng.write_text(FAKE_ENGINE, "utf-8")
    r = clips.ClipReader(command=lambda: ([sys.executable, str(eng)], tmp_path))
    try:
        r.encode(tmp_path / "c.wav", tmp_path / "v.npy")
        assert (tmp_path / "v.npy").read_bytes() == b"npy"
        audio, sr = r.synth("hello there", tmp_path / "v.npy")
        assert sr == 24000 and len(audio) == 2400
        with pytest.raises(RuntimeError, match="it broke"):
            r.synth("boom", tmp_path / "v.npy")
    finally:
        r.close()


def test_no_add_on_says_how_to_get_it():
    r = clips.ClipReader(command=lambda: None)
    with pytest.raises(RuntimeError, match="Pocket TTS"):
        r.synth("hi", Path("x.npy"))


def _engine_module():
    spec = importlib.util.spec_from_file_location(
        "pocket_tts_engine", ROOT / "addons" / "pocket-tts" / "engine.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_engines_line_protocol():
    eng = _engine_module()
    done = []

    class Fake:
        def encode(self, clip, out):
            done.append(("encode", clip, out))

        def say(self, text, voice, out, speed=1.0):
            if text == "bad":
                raise ValueError("no")
            done.append(("say", text, voice))

    lines = io.StringIO('{"encode": "c.wav", "out": "v.npy"}\n'
                        '{"text": "hi", "model": "v.npy", "out": "o.wav"}\n'
                        '{"text": "bad", "model": "v.npy", "out": "o.wav"}\n'
                        'not json\n')
    out = io.StringIO()
    assert eng.serve(lines, out, make=Fake) == 0
    answers = [json.loads(x) for x in out.getvalue().splitlines()]
    assert answers == [{"ready": True}, {"ok": True}, {"ok": True}, {"error": "no"},
                       answers[4]]
    assert "error" in answers[4]
    assert done == [("encode", "c.wav", "v.npy"), ("say", "hi", "v.npy")]

    def broken():
        raise FileNotFoundError("model/bundle.json")
    out = io.StringIO()
    assert eng.serve(io.StringIO(""), out, make=broken) == 1
    assert "couldn't load" in json.loads(out.getvalue())["error"]


def test_the_engines_text_prep():
    eng = _engine_module()
    assert eng.Engine._prepare("  hello   there ") == ("Hello there.", 3)
    assert eng.Engine._prepare("Is it five words long?")[1] == 1
    with pytest.raises(ValueError):
        eng.Engine._prepare("   ")
    assert eng.Engine._cut([1, 9, 2, 3, 9, 9, 4], {9}) == [(0, 2), (2, 6), (6, 7)]


class _WindowsSentencePiece:
    """sentencepiece.SentencePieceProcessor as it acts on Windows: a path it opens itself
    with a letter outside ASCII in it is NOT_FOUND (a user name like "José")."""

    def __init__(self, model_file=None, model_proto=None):
        self.proto = model_proto
        if model_file is not None:
            self.Load(model_file)

    def Load(self, path):  # noqa: N802 - the real name
        if not str(path).isascii():
            raise RuntimeError(f'NOT_FOUND: "{path}": No such file or directory')
        self.proto = Path(path).read_bytes()

    def Encode(self, text):  # noqa: N802 - the real name
        return [1, 2, 3]


def test_the_engine_loads_from_a_folder_with_a_non_ascii_name(tmp_path, monkeypatch):
    # %APPDATA% holds the Windows user name: the self-test at the end of the install
    # failed with RuntimeError for every "José" or "Андрей"
    model = tmp_path / "Jösé Андрей 王" / "model"
    model.mkdir(parents=True)
    (model / "tokenizer.model").write_bytes(b"spm model")
    (model / "bundle.json").write_text(json.dumps({
        "latent_dim": 32, "conditioning_dim": 1024, "frame_rate": 12.5,
        "flow_lm_state_manifest": [], "mimi_state_manifest": [],
        "tokenizer_file": "tokenizer.model"}), "utf-8")
    ort = SimpleNamespace(SessionOptions=SimpleNamespace,
                          InferenceSession=lambda path, **kw: Path(path))
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "sentencepiece",
                        SimpleNamespace(SentencePieceProcessor=_WindowsSentencePiece))
    eng = _engine_module().Engine(model)
    assert eng.tok.proto == b"spm model"
    assert eng.main == model / "flow_lm_main_int8.onnx"


# ------------------------------------------------------------------ the voice list
def test_clip_voices_join_the_voice_list(app_dir, monkeypatch):
    d = clips.folder()
    clips.make("Robo", _clip(app_dir / "c.wav", 4), True, encode=_fake_encode)
    vs = customvoices.VoiceSet()
    monkeypatch.setattr(customvoices.SapiTTS, "refresh", lambda self: [])
    said = []

    class FakeReader:
        def synth(self, text, model, rate=0):
            said.append((text, model))
            return np.zeros(10, np.float32), 24000

        def close(self):
            pass
    monkeypatch.setattr(clips, "reader", lambda: FakeReader())
    voices = vs.refresh()
    assert "pockettts:robo" in voices
    assert vs.voice_langs["pockettts:robo"] == "en"
    assert customvoices.label("pockettts:robo") == "Robo (clip voice)"
    audio, sr = vs.synth("hello", "pockettts:robo")
    assert sr == 24000 and said == [("hello", d / "robo.npy")]
    with pytest.raises(RuntimeError, match="removed"):
        vs.synth("hello", "pockettts:gone")


# ------------------------------------------------------------------ the section
def _section(qapp, folder=None, installed=False, monkeypatch=None):
    from soundboard.features.voice.speech import pocketttssection as ps
    if installed:
        info = modules.ModuleInfo(id="pocket-tts", name="Pocket TTS", version="0.1.0",
                                  description="", kind="service", path=Path("."),
                                  command=["python"])   # no {python}: counts as set up
        monkeypatch.setattr(pockettts, "installed", lambda dirs=None: info)
    sec = ps.ClipVoicesSection(folder=folder)
    holder = QWidget()
    from PySide6.QtWidgets import QVBoxLayout
    QVBoxLayout(holder).addWidget(sec)
    holder.resize(700, 600)
    holder.show()
    process_events(qapp, lambda: False, timeout=0.2)
    return sec, holder


def test_without_the_add_on_it_offers_get(qapp, app_dir):
    sec, holder = _section(qapp)
    assert sec.missing.isVisible() and not sec.ready.isVisible()
    assert sec.b_get.isVisible() and not sec.b_install.isVisible()
    assert "120 MB" in sec.lbl_missing.text()
    holder.close()


def test_an_offline_install_says_why_without_a_double_full_stop(qapp, app_dir, monkeypatch):
    import socket

    from soundboard.ui.kit import busy
    toasts = []
    monkeypatch.setattr(busy, "toast", lambda *a, **k: toasts.append(a[1]))
    sec, holder = _section(qapp)
    err = pockettts.friendly(socket.gaierror(11001, "getaddrinfo failed"))
    assert err.endswith("connection.")              # a whole sentence of its own
    sec._installing = True
    sec._on_install_done(False, err)
    assert len(toasts) == 1 and "internet connection. Press it again" in toasts[0]
    assert ".." not in toasts[0]
    holder.close()


def test_installed_shows_a_card_per_voice_and_the_switch(qapp, app_dir, monkeypatch):
    d = app_dir / "v"
    clips.make("Alpha", _clip(app_dir / "c.wav", 4), True, d, encode=_fake_encode)
    sec, holder = _section(qapp, d, True, monkeypatch)
    assert sec.ready.isVisible() and not sec.missing.isVisible()
    assert list(sec._tiles) == ["pockettts:alpha"]
    got = []
    sec.switched.connect(lambda i, on: got.append((i, on)))
    sec._tiles["pockettts:alpha"].click()
    assert got == [("pockettts:alpha", True)]
    sec.sync("pockettts:alpha")
    assert sec._tiles["pockettts:alpha"].isChecked()
    changed = []
    sec.voices_changed.connect(lambda: changed.append(1))
    sec.remove_voice(clips.voices(d)[0])
    assert sec._tiles == {} and changed == [1]
    holder.close()


def test_make_voice_needs_a_clip_a_name_and_the_tick(qapp, app_dir, monkeypatch):
    from soundboard.features.voice.speech.pocketttssection import MakeVoiceDialog
    made = []

    def make(name, clip, owned):
        made.append((name, clip.name, owned))
        return clips.ClipVoice("x", name, app_dir / "x.npy")
    dlg = MakeVoiceDialog(None, make)
    assert not dlg.b_make.isEnabled() and not dlg.owned.isChecked()
    dlg.set_clip(app_dir / "my_clip.wav")
    assert dlg.name.text() == "my clip" and not dlg.b_make.isEnabled()
    dlg.owned.setChecked(True)
    assert dlg.b_make.isEnabled()
    dlg.b_make.click()
    process_events(qapp, lambda: dlg.voice is not None)
    assert made == [("my clip", "my_clip.wav", True)] and dlg.voice.name == "my clip"


def test_make_voice_shows_why_it_failed(qapp, app_dir):
    from soundboard.features.voice.speech.pocketttssection import MakeVoiceDialog

    def make(name, clip, owned):
        raise clips.ClipError("That clip has less than 3 seconds of talking.")
    dlg = MakeVoiceDialog(None, make)
    dlg.set_clip(app_dir / "c.wav")
    dlg.owned.setChecked(True)
    dlg.show()
    dlg.b_make.click()
    process_events(qapp, lambda: dlg.err.isVisible())
    assert "3 seconds" in dlg.err.text() and dlg.b_make.isEnabled()
    dlg.close()
