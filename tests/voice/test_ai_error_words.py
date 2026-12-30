"""Why a voice's sample didn't play or a language didn't download is said in the user's
language, whole; the log keeps the same English words in every language."""
import logging
import subprocess
from collections import OrderedDict
from types import SimpleNamespace

import numpy as np
import pytest

from soundboard import i18n
from soundboard.addons import modules
from soundboard.core.diagnostics import errors
from soundboard.features.voice.ai import aivoicebrowser
from soundboard.speech.ai import aipreview
from soundboard.speech.realtime import translation
from soundboard.speech.voices import tts
from soundboard.ui.kit import busy
from tests.conftest import process_events
from tests.library.test_speech import _CutShort, model_package, translation_info
from tests.voice.test_voicepanel import panel  # noqa: F401 - a fixture

# English that must not be left in a translated reason
ENGLISH = ("voice", "didn't", "couldn't", "the add-on", "the download", "sample", "isn't",
           "took", "made no", "File", "dropped", "Boom")


@pytest.fixture(params=["de", "fr"])
def lang(request):
    i18n.set_language(request.param)
    yield request.param
    i18n.set_language("en")


def in_english(text: str) -> list[str]:
    return [w for w in ENGLISH if w in text]


@pytest.fixture
def addon(tmp_path, monkeypatch):
    """An AI voices add-on whose converter does what `addon.run` says."""
    py = tmp_path / ".venv" / "Scripts" / "python.exe"
    py.parent.mkdir(parents=True)
    py.write_bytes(b"")
    monkeypatch.setattr(modules, "cpp_runtime", lambda venv: None)
    monkeypatch.setattr(aipreview, "_cache", OrderedDict())
    monkeypatch.setattr(aipreview, "_sample", np.zeros(160, np.float32))
    a = SimpleNamespace(path=tmp_path, py=py, run=None)
    monkeypatch.setattr(aipreview.subprocess, "run", lambda *x, **k: a.run())
    return a


def raises(e):
    def run():
        raise e
    return run


def heard(qapp, module) -> str:
    """What Hear it says when `module` can't make the sample."""
    said, done = [], []
    btn = SimpleNamespace(setText=lambda t: None)
    p = aivoicebrowser.Previewer(None, lambda: module, lambda data: None)
    sig = SimpleNamespace(emit=lambda *a: done.append(a))
    p.hear(btn, {"mix": []}, sig, said.append)
    assert process_events(qapp, lambda: done)
    p.done(*done[0], said.append)
    return said[0]


@pytest.mark.parametrize("run, log", [
    (raises(subprocess.TimeoutExpired("x", 60)), "making the sample took too long"),
    (raises(FileNotFoundError(2, "no")),
     "the add-on couldn't start (The file isn't there any more)"),
    (lambda: SimpleNamespace(returncode=1, stderr=b"x\nBoom: no", stdout=b""),
     "the add-on couldn't make the sample (Boom: no)"),
    (lambda: SimpleNamespace(returncode=0, stderr=b"", stdout=b""), "the add-on made no sound"),
    (None, "AI voices aren't installed yet")])
def test_an_ai_voice_that_cant_be_heard(qapp, addon, lang, run, log):
    addon.run = run
    if run is None:
        addon.py.unlink()
    with pytest.raises(aipreview.PreviewError) as e:
        aipreview.make(addon, {"mix": []})
    assert str(e.value) == log
    said = heard(qapp, addon)
    assert errors.plain(e.value) in said and not in_english(said)


@pytest.mark.parametrize("synth, log", [
    (lambda *a: (np.zeros(0, np.float32), 22050), "Windows' speech voice made no sound"),
    (lambda *a: raises(FileNotFoundError(2, "no"))(),
     "Windows' speech voice couldn't make the sample line (The file isn't there any more)")])
def test_a_voice_changer_voice_that_cant_be_heard(panel, qapp, lang, monkeypatch,  # noqa: F811
                                                  synth, log):
    p, _eng = panel
    monkeypatch.setattr(aipreview, "_cache", OrderedDict())
    monkeypatch.setattr(aipreview, "_sample", None)
    monkeypatch.setattr(tts.SapiTTS, "synth", synth)
    with pytest.raises(aipreview.PreviewError) as e:
        aipreview.sample()
    assert str(e.value) == log
    said = []
    monkeypatch.setattr(busy, "toast", lambda w, text, *a, **k: said.append(text))
    p.fx.hear("Robot")
    assert process_events(qapp, lambda: said)
    assert not in_english(said[0])


@pytest.mark.parametrize("fault, log", [
    ("checksum", "the download didn't match its checksum, so it wasn't used"),
    ("no zip", "the download isn't a translation model"),
    ("other zip", "the download isn't a translation model"),
    ("too big", "the download is far bigger than it should be"),
    ("cut off", "the download failed (The connection was refused or dropped)")])
def test_a_language_that_doesnt_download(panel, qapp, lang, tmp_path, monkeypatch,  # noqa: F811
                                         caplog, fault, log):
    import hashlib
    import zipfile
    pkg = tmp_path / "pkg.argosmodel"
    sha, size = model_package(pkg)
    if fault == "no zip":
        pkg.write_bytes(b"not a zip")
    elif fault == "other zip":
        with zipfile.ZipFile(pkg, "w") as z:
            z.writestr("top/readme.txt", b"x")
    if fault.endswith("zip"):
        sha, size = hashlib.sha256(pkg.read_bytes()).hexdigest(), pkg.stat().st_size
    info = translation_info(tmp_path, "0" * 64 if fault == "checksum" else sha,
                            1 if fault == "too big" else size)
    if fault == "cut off":
        reply = _CutShort(pkg.read_bytes())
        monkeypatch.setattr(translation.net, "urlopen", lambda *a, **k: reply)
    said = []
    monkeypatch.setattr(busy, "toast", lambda w, text, *a, **k: said.append(text))
    installs = panel[0].speech.installs
    with caplog.at_level(logging.WARNING, logger="soundboard.features.voice.speech"):
        installs._download(info)
        assert process_events(qapp, lambda: said)
    assert not in_english(said[0])
    lines = [r.getMessage() for r in caplog.records if "download failed" in r.getMessage()]
    assert lines == [f"translation: xx download failed: {log}"]
