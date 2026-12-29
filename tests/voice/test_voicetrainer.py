"""My trained voices: the voice-trainer add-on's driver, cleaning clips, a training job,
the voice it makes (one of Import a model's voices), and the card's section and
wizard. Nothing here trains (that needs PyTorch and an NVIDIA card)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

from soundboard.addons import modules as mods
from soundboard.speech.ai import voicetrainer as vt
from tests.conftest import process_events

ROOT = Path(__file__).resolve().parents[2]
TRAINER = ROOT / "addons" / "voice-trainer"


@pytest.fixture
def train_py():
    spec = importlib.util.spec_from_file_location("vt_train", TRAINER / "train.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def speechy(seconds: float, seed: int = 0) -> np.ndarray:
    """Bursts of a buzzy tone with gaps, like words: loud enough to be speech."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * vt.RATE)) / vt.RATE
    x = 0.3 * np.sign(np.sin(2 * np.pi * 130 * t)) * (np.sin(2 * np.pi * 1.5 * t) > -0.3)
    return (x + rng.normal(0, 0.002, len(t))).astype(np.float32)


# ---------------------------------------------------------------- the add-on's files

def test_addon_manifest_is_a_service_with_pinned_requirements():
    info = json.loads((TRAINER / "module.json").read_text(encoding="utf-8"))
    assert info["id"] == vt.MODULE_ID and info["kind"] == "service"
    assert ["{python}", "{dir}/train.py", "--download"] in info["install"]
    lines = [ln.strip() for ln in (TRAINER / "requirements.txt").read_text().splitlines()
             if ln.strip() and not ln.startswith("#")]
    pins = [ln for ln in lines if not ln.startswith("--")]
    assert pins and all("==" in ln for ln in pins)
    # PyTorch's CUDA build comes from PyTorch's own index, nothing else from elsewhere
    assert [ln for ln in lines if ln.startswith("--")] == [
        "--extra-index-url https://download.pytorch.org/whl/cu130"]
    assert "torch==2.13.0+cu130" in pins
    assert "torchaudio==2.11.0+cu130" in pins
    spec = json.loads((TRAINER / "trainer.json").read_text(encoding="utf-8"))
    assert len(spec["commit"]) == 40
    assert spec["url"] == "" or spec["url"].startswith(
        "https://github.com/Onion-Alien/onion-board/releases/download/voice-trainer/")
    licence = (TRAINER / "LICENSE-beatrice.txt").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Project Beatrice" in licence
    assert licence.strip() in (ROOT / "docs" / "licenses" / "beatrice-trainer-MIT.txt").read_text(
        encoding="utf-8")



def test_an_update_keeps_the_trainer_only_while_trainer_json_names_it(train_py, tmp_path,
                                                                       monkeypatch):
    info = json.loads((TRAINER / "module.json").read_text(encoding="utf-8"))
    assert info["keep"] == ["beatrice-trainer"] == [train_py.TRAINER.name]
    here, trainer = tmp_path, tmp_path / "beatrice-trainer"
    monkeypatch.setattr(train_py, "HERE", here)
    monkeypatch.setattr(train_py, "TRAINER", trainer)
    monkeypatch.setattr(train_py, "TRAINER_MAIN", trainer / "beatrice_trainer" / "__main__.py")
    for f in [train_py.TRAINER_MAIN] + [trainer / "assets" / "pretrained" / n
                                        for n in train_py.PRETRAINED]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")

    def names(sha):
        (here / "trainer.json").write_text(json.dumps({"sha256": sha}), encoding="utf-8")
    names(train_py.LEGACY_SHA)
    assert train_py.trainer_ready()             # kept from a copy older than the stamp
    names("ab" * 32)
    assert not train_py.trainer_ready()         # a newer trainer: --download gets it
    (trainer / train_py.STAMP).write_text("AB" * 32, encoding="utf-8")
    assert train_py.trainer_ready()
    (here / "trainer.json").unlink()
    assert not train_py.trainer_ready()

def test_progress_line_and_why_it_failed(train_py):
    m = train_py._TQDM.match("Training:  12%|#2        | 1234/10000 [01:02<07:30, 19.4it/s]")
    assert m and m["desc"] == "Training" and m["n"] == "1234" and m["total"] == "10000"
    assert train_py._TQDM.match("Building codebooks: 100%|##| 1/1 [00:00<00:00]")["desc"] \
        == "Building codebooks"
    assert train_py.why(["torch.OutOfMemoryError: CUDA out of memory. Tried"])[0] == "memory"
    assert train_py.why(["Traceback", "ValueError: boom"]) == ("other", "ValueError: boom")
    assert [train_py.batch_for(g) for g in (12, 8, 4)] == [8, 4, 2]
    # one of the trainer's NaN checks (trainerrun.py tags them) is its own kind; any
    # other bare check says nothing, so the card falls back to "Something went wrong."
    assert train_py.why(["Traceback", f"AssertionError: {train_py.NOT_FINITE}"])[0] == "numbers"
    assert train_py.why(["Traceback", "AssertionError"]) == ("other", "")


def test_gtx_16_cards_train_in_full_precision(train_py, tmp_path, monkeypatch):
    assert not train_py.half_ok("NVIDIA GeForce GTX 1630")
    assert not train_py.half_ok("NVIDIA GeForce GTX 1660 SUPER")
    assert train_py.half_ok("NVIDIA GeForce RTX 3060") and train_py.half_ok("")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "default_config.json").write_text('{"use_amp": true}')
    monkeypatch.setattr(train_py, "TRAINER", tmp_path)
    def amp(half):
        cfg = train_py.write_config(tmp_path / "out", 100, 2, half)
        return json.loads(cfg.read_text(encoding="utf-8"))["use_amp"]
    assert amp(True) is True and amp(False) is False


@pytest.mark.parametrize("card, halves", [("NVIDIA GeForce RTX 4070", [True, False]),
                                          ("NVIDIA GeForce GTX 1660 Ti", [False])])
def test_nan_in_half_precision_trains_again_in_full(train_py, tmp_path, monkeypatch, capsys,
                                                    card, halves):
    import sys
    import types
    fake = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: True,
                                                            get_device_name=lambda _i: card))
    monkeypatch.setitem(sys.modules, "torch", fake)
    monkeypatch.setattr(train_py, "trainer_ready", lambda: True)
    monkeypatch.setattr(train_py, "write_config", lambda _o, _s, _b, half: half)
    runs = []

    def run(_data, _out, half, resume, _steps):
        runs.append(half)
        return (1, ["Traceback", f"AssertionError: {train_py.NOT_FINITE}"]) if half else (0, [])
    monkeypatch.setattr(train_py, "run_trainer", run)
    assert train_py.train(tmp_path / "d", tmp_path / "o", False, 100, 2, False) == 0
    assert runs == halves
    assert '"type": "done"' in capsys.readouterr().out


def test_nan_in_full_precision_says_so(train_py, tmp_path, monkeypatch, capsys):
    import sys
    import types
    fake = types.SimpleNamespace(cuda=types.SimpleNamespace(
        is_available=lambda: True, get_device_name=lambda _i: "NVIDIA GeForce GTX 1630"))
    monkeypatch.setitem(sys.modules, "torch", fake)
    monkeypatch.setattr(train_py, "trainer_ready", lambda: True)
    monkeypatch.setattr(train_py, "write_config", lambda *_a: None)
    monkeypatch.setattr(train_py, "run_trainer", lambda *_a: (
        1, [f"AssertionError: {train_py.NOT_FINITE}"]))
    assert train_py.train(tmp_path / "d", tmp_path / "o", False, 100, 2, False) == 1
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert last["type"] == "error" and last["kind"] == "numbers"


def test_trainerrun_tags_the_trainers_nan_checks():
    import re
    src = (TRAINER / "trainerrun.py").read_text(encoding="utf-8")
    ns = {"re": re}
    exec(src[src.index("NOT_FINITE ="):src.index("def _load")], ns)
    exec(src[src.index("def _patched"):src.index("def _offline")], ns)
    trainer = "\n".join([
        'assert "soundfile" in torchaudio.list_audio_backends()',
        "def repo_root() -> Path:", "    return Path('.')",
        "        self.utmos = torch.hub.load(",
        '            "tarepan/SpeechMOS:v1.0.0", "utmos22_strong", trust_repo=True',
        "        ).eval()",
        'res = {"utmos": self.utmos(wav, sr=16000).tolist()}',
        "        assert y_hat.isfinite().all()", "        assert x.ndim == 2", ""])
    out = ns["_patched"](trainer)
    assert f'        assert y_hat.isfinite().all(), "{ns["NOT_FINITE"]}"' in out
    assert "        assert x.ndim == 2\n" in out


def test_prune_keeps_the_newest_checkpoint_while_training(train_py, tmp_path):
    import os
    names = ["checkpoint_a_00000500.pt.gz", "checkpoint_a_00001000.pt.gz",
             train_py.LATEST]
    for i, n in enumerate(names):
        (tmp_path / n).write_bytes(b"x")
        os.utime(tmp_path / n, (1000 + i, 1000 + i))
    (tmp_path / "paraphernalia_a_00000500").mkdir()
    train_py.prune(tmp_path)          # the newest may still be being copied: kept
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        names[1:] + ["paraphernalia_a_00000500"])
    train_py.prune(tmp_path, final=True)
    assert [p.name for p in tmp_path.iterdir()] == [train_py.LATEST]


def test_the_trainer_download_stays_inside_its_folder(train_py, tmp_path):
    assert train_py._inside(tmp_path, "beatrice_trainer/__main__.py") is not None
    assert train_py._inside(tmp_path, "../evil.py") is None


@pytest.mark.skipif(os.name != "nt", reason="the Windows build script")
def test_the_copy_the_build_ships_can_make_the_voice(tmp_path):
    """The build's add-ons step, run for real: the shipped trainer lacked the export tools,
    so every Make the voice ended in "[WinError 267] The directory name is invalid"."""
    build = (ROOT / "tools" / "build.ps1").read_text(encoding="utf-8")
    step = build[build.index("    foreach ($m in Get-ChildItem addons -Directory"):
                 build.index("    # Licences travel with the binaries")]
    assert "dist\\OnionBoard" in step
    script = tmp_path / "step.ps1"
    script.write_text(step.replace("dist\\OnionBoard", str(tmp_path / "app")),
                      encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    str(script)], cwd=ROOT, check=True, timeout=120,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    shipped = tmp_path / "app" / "modules" / "voice-trainer"
    spec = importlib.util.spec_from_file_location("vt_shipped", shipped / "train.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tools = ROOT / "addons" / "ai-voices" / "tools"
    assert mod.tools_dir() == shipped.resolve() / "tools"
    assert ({f.name for f in mod.tools_dir().iterdir()}
            == {f.name for f in tools.glob("*.py")})


def test_driver_refuses_to_train_without_the_trainer(train_py, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(train_py, "TRAINER", tmp_path / "missing")
    monkeypatch.setattr(train_py, "TRAINER_MAIN", tmp_path / "missing" / "x.py")
    assert train_py.main(["--train", str(tmp_path), str(tmp_path / "out")]) == 1
    ev = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert ev["type"] == "error" and ev["kind"] == "trainer"


# ---------------------------------------------------------------- the graphics card

def fake_smi(*answers):
    calls = []

    class R:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out

    def run(argv, **_k):
        calls.append(argv)
        a = answers[len(calls) - 1]
        if isinstance(a, Exception):
            raise a
        return R(*a)
    return run, calls


def test_nvidia_reads_the_card_and_copes_with_old_drivers():
    run, _c = fake_smi((0, "NVIDIA GeForce RTX 3060, 12288, 580.88, 8.6\n"))
    assert vt.nvidia(run) == vt.Gpu("NVIDIA GeForce RTX 3060", 12.0, 8.6, 580)
    run, calls = fake_smi((2, ""), (0, "NVIDIA GeForce GTX 1070, 8192, 456.71\n"))
    assert vt.nvidia(run) == vt.Gpu("NVIDIA GeForce GTX 1070", 8.0, 0.0, 456)
    assert len(calls) == 2
    run, _c = fake_smi(FileNotFoundError())       # no NVIDIA driver (an AMD card)
    assert vt.nvidia(run) is None


def test_gpu_problem_says_why_in_plain_words():
    assert "NVIDIA" in vt.gpu_problem(None) and "Colab" in vt.gpu_problem(None)
    assert "too old" in vt.gpu_problem(vt.Gpu("GTX 1060", 6.0, 6.1))
    assert "too old" in vt.gpu_problem(vt.Gpu("Tesla V100", 16.0, 7.0))
    assert vt.gpu_problem(vt.Gpu("RTX 2060", 6.0, 7.5)) == ""
    assert "6 GB" in vt.gpu_problem(vt.Gpu("RTX 3050", 4.0, 8.6))
    assert vt.gpu_problem(vt.Gpu("RTX 3060", 12.0, 8.6)) == ""
    assert vt.gpu_problem(vt.Gpu("RTX 3060", 12.0, 0.0)) == ""   # the driver didn't say: let it try
    # PyTorch sees no card with an older driver, after the 3 GB download
    assert "driver is too old" in vt.gpu_problem(vt.Gpu("RTX 3060", 12.0, 8.6, 555))
    assert "6 GB" in vt.gpu_problem(vt.Gpu("GTX 1650", 4.0, 7.5, 555))   # the card comes first
    assert vt.gpu_problem(vt.Gpu("RTX 3060", 12.0, 8.6, 580)) == ""
    assert vt.batch_for(vt.Gpu("x", 8.0)) == 4 and vt.batch_for(vt.Gpu("x", 24.0)) == 8


# ---------------------------------------------------------------- cleaning clips

def test_clean_cuts_silence_and_noise_and_keeps_the_speech():
    rng = np.random.default_rng(3)
    quiet = rng.normal(0, 0.003, 3 * vt.RATE).astype(np.float32)
    talk = speechy(20)
    clip = np.concatenate([quiet, talk, quiet, quiet])
    c = vt.clean(np.stack([clip, clip], axis=1), vt.RATE)
    assert c.total_s == pytest.approx(29, abs=0.1)
    assert 10 < c.speech_s < 21            # the gaps between "words" go too
    assert all(len(p) <= vt.PIECE_S * vt.RATE for p in c.pieces)
    assert max(float(np.abs(p).max()) for p in c.pieces) <= 0.98
    assert not c.noisy


def test_clean_resamples_and_gives_nothing_for_silence():
    c = vt.clean(speechy(4)[::2], vt.RATE // 2)   # 12 kHz in, RATE out
    assert c.pieces and c.speech_s > 1
    empty = vt.clean(np.zeros((vt.RATE * 2, 2), np.float32), vt.RATE)
    assert empty.pieces == [] and empty.speech_s == 0


# ---------------------------------------------------------------- a training job

def test_job_saves_and_comes_back_stopped(app_dir):
    job = vt.Job.new("  Deep   one ")
    job.clips = ["a.wav", "b.mp3"]
    job.state, job.step, job.total = "training", 1200, 10000
    job.save()
    back = vt.Job(job.folder)
    assert (back.name, back.clips, back.step, back.total) == \
        ("Deep one", ["a.wav", "b.mp3"], 1200, 10000)
    assert back.state == "stopped"          # the app closed while it trained
    assert back.percent() == 12 and not back.can_resume()
    assert [j.id for j in vt.Job.all()] == [job.id]
    assert vt._JOB.fullmatch(job.id)


def test_prepare_cleans_every_clip_and_names_the_bad_ones(app_dir):
    job = vt.Job.new("x")
    job.clips = ["good", "broken", "silent"]

    def decode(name):
        if name == "broken":
            raise OSError("can't read it")
        n = vt.RATE * 6
        return (speechy(6) if name == "good" else np.zeros(n, np.float32)), vt.RATE
    seen = []
    assert job.prepare(decode, lambda i, n: seen.append((i, n))) == ["broken", "silent"]
    assert seen == [(0, 3), (1, 3), (2, 3)]
    files = list((job.data / job.id).glob("*.wav"))
    assert files and job.speech_s > 2 and job.state == "ready"
    import wave
    with wave.open(str(files[0])) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, vt.RATE, 2)


# ---------------------------------------------------------------- the voice it makes

def test_a_trained_voice_is_an_imported_voice(app_dir):
    from soundboard.speech.ai import aivoiceimport as imp
    job = vt.Job.new("Mine")
    model, folder = vt.new_model()
    assert folder == imp.models_dir() / model and model.startswith(imp.PREFIX)
    folder.mkdir(parents=True)
    v = vt.add_voice(job, model, 162)
    got = imp.Store().get(v["id"])
    assert got["model"] == model and got["name"] == "Mine" and got["pitch_hz"] == 162
    assert any(x["id"] == v["id"] for x in imp.Store().panel_voices())


def test_a_trained_voice_that_doesnt_fit_takes_its_model_away(app_dir, monkeypatch):
    from soundboard.speech.ai import aivoiceimport as imp
    monkeypatch.setattr(imp.Store, "full", lambda self: True)
    model, folder = vt.new_model()
    folder.mkdir(parents=True)
    assert vt.add_voice(vt.Job.new("Mine"), model, 150) is None
    assert not folder.exists()


# ---------------------------------------------------------------- the card and the wizard

def fake_module(tmp_path, installed=True) -> mods.ModuleInfo:
    folder = tmp_path / "voice-trainer"
    if installed:
        (folder / ".venv" / "Scripts").mkdir(parents=True)
        (folder / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    folder.mkdir(parents=True, exist_ok=True)
    return mods.ModuleInfo(id=vt.MODULE_ID, name="Voice trainer", version="0.1.0",
                           description="", kind="service", path=folder,
                           command=["{python}", "{dir}/train.py"])


@pytest.fixture
def section(qapp, app_dir, monkeypatch):
    from soundboard.features.voice.ai import trainvoicesection as tvs
    monkeypatch.setattr(vt, "nvidia", lambda *_a: None)
    s = tvs.TrainSection()
    # its graphics card check (a thread) has answered
    process_events(qapp, lambda: s.control.gpu is not tvs.CHECKING)
    yield s
    s.deleteLater()


def test_no_nvidia_card_says_so_and_offers_colab(section):
    section.control.gpu = None
    section._refresh()
    assert "NVIDIA" in section.lbl_state.text()
    assert not section.b_colab.isHidden() and section.b_get.isHidden()
    assert section.b_train.isHidden()


def test_a_good_card_offers_the_add_on_then_training(section, tmp_path):
    section.control.gpu = vt.Gpu("NVIDIA GeForce RTX 4070", 12.0, 8.9)
    section._refresh()
    assert "RTX 4070" in section.lbl_state.text() and "3 GB" in section.lbl_state.text()
    assert not section.b_get.isHidden() and section.b_colab.isHidden()
    section.set_modules([fake_module(tmp_path)])
    assert not section.b_train.isHidden() and section.b_get.isHidden()
    assert section.control.can_train()


def _press_remove(section, qapp, monkeypatch) -> list[str]:
    """Pick Remove in the card's menu: what it said once it was done."""
    from soundboard.ui.kit import busy
    toasts: list[str] = []
    monkeypatch.setattr(busy, "toast", lambda _w, text, *_a, **_k: toasts.append(text))
    section.b_remove.trigger()
    assert process_events(qapp, lambda: bool(toasts) and section.more.isEnabled())
    return toasts


@pytest.mark.parametrize("gpu", [None, vt.Gpu("RTX", 12.0, 8.6)])
def test_no_remove_for_a_trainer_that_was_never_installed(section, tmp_path, gpu):
    """Its code comes with the app: Remove had nothing to delete, said it had, and the
    menu stayed as it was."""
    section.control.gpu = gpu
    section.set_modules([fake_module(tmp_path, installed=False)])
    assert not section.b_remove.isVisible() and section.more.isHidden()


@pytest.mark.parametrize("gpu", [None, vt.Gpu("RTX", 12.0, 8.6)])
def test_remove_takes_all_its_install_added_and_then_goes(section, tmp_path, qapp, monkeypatch,
                                                          gpu):
    section.control.gpu = gpu
    m = fake_module(tmp_path)
    (m.path / "train.py").write_text("")
    (m.path / "beatrice-trainer" / "assets").mkdir(parents=True)     # the big download
    section.set_modules([m])
    assert section.b_remove.isVisible() and not section.more.isHidden()
    assert _press_remove(section, qapp, monkeypatch) == ["The voice trainer is removed."]
    assert [f.name for f in m.path.iterdir()] == ["train.py"]
    assert not section.b_remove.isVisible() and section.more.isHidden()


def test_remove_takes_a_downloaded_trainer_whole(section, app_dir, qapp, monkeypatch):
    m = fake_module(app_dir / "modules", installed=False)     # downloaded, not set up yet
    section.set_modules([m])
    assert section.b_remove.isVisible()
    _press_remove(section, qapp, monkeypatch)
    assert not m.path.exists()
    assert not section.b_remove.isVisible() and section.more.isHidden()


def test_a_stopped_training_gets_a_row(section, tmp_path):
    section.control.gpu = vt.Gpu("RTX", 12.0, 8.6)
    job = vt.Job.new("Rowdy")
    job.state, job.step, job.total = "stopped", 2500, 10000
    job.save()
    section.set_modules([fake_module(tmp_path)])
    assert len(section._rows) == 1
    from PySide6.QtWidgets import QLabel
    words = [lb.text() for lb in section._rows[0].findChildren(QLabel)]
    assert "Rowdy" in words and "Stopped at 25%" in words


def test_training_then_making_the_voice(section, tmp_path, monkeypatch):
    c = section.control
    c.gpu = vt.Gpu("RTX", 12.0, 8.6)
    c.module = fake_module(tmp_path)
    started = []

    class FakeRun:
        def __init__(self, module, args, on_event):
            self.args, self.on_event = args, on_event
            self.running = True
            started.append(self)

        def start(self):
            pass

        def stop(self):
            self.on_event({"type": "ended", "code": 1, "stopped": True})
    monkeypatch.setattr(vt, "Run", FakeRun)
    job = vt.Job.new("Bob")
    job.save()
    assert c.train(job)
    assert started[0].args[:1] == ["--train"] and "--batch" in started[0].args
    c._on_event({"type": "progress", "step": 50, "total": 10000})
    assert job.step == 50 and job.state == "training"
    (job.out).mkdir(parents=True)
    (job.out / "checkpoint_latest.pt.gz").write_bytes(b"x")
    c._on_event({"type": "ended", "code": 0})       # trained: straight on to the export
    assert job.state == "exporting" and started[1].args[0] == "--export"
    made = []
    c.voice_made.connect(made.append)
    assert started[1].args[2] == str(vt.imp.models_dir() / job.model)
    (vt.imp.models_dir() / job.model).mkdir(parents=True)    # (what the export wrote)
    c._on_event({"type": "exported", "pitch_hz": 140})
    c._on_event({"type": "ended", "code": 0})
    assert job.state == "done" and made == [job.voice_id]
    v = vt.imp.Store().get(job.voice_id)
    assert v["model"] == job.model and v["name"] == "Bob" and v["pitch_hz"] == 140
    assert not job.out.exists()      # the checkpoint went once it was a voice


def test_stop_then_resume(section, tmp_path, monkeypatch):
    c = section.control
    c.gpu = vt.Gpu("RTX", 12.0, 8.6)
    c.module = fake_module(tmp_path)
    runs = []

    class FakeRun:
        def __init__(self, module, args, on_event):
            self.args, self.on_event, self.running = args, on_event, True
            runs.append(self)

        def start(self):
            pass

        def stop(self):
            self.running = False
            self.on_event({"type": "ended", "code": 1, "stopped": True})
    monkeypatch.setattr(vt, "Run", FakeRun)
    job = vt.Job.new("Bob")
    assert c.train(job)
    assert not c.train(vt.Job.new("Other"))       # one at a time
    assert section.b_train.isHidden()             # (so no Train a voice meanwhile)
    c.stop()
    assert job.state == "stopped"
    job.out.mkdir(parents=True)
    (job.out / "checkpoint_latest.pt.gz").write_bytes(b"x")
    assert c.train(job, resume=True) and "--resume" in runs[-1].args


def test_wizard_needs_a_minute_of_clips_and_the_tick(section, monkeypatch):
    from soundboard.features.voice.ai import trainvoicewizard as tw
    monkeypatch.setattr(tw.TrainVoiceDialog, "_measure", lambda self, p: None)
    d = tw.TrainVoiceDialog(section.control, None, None)
    assert not d.b_next.isEnabled() and d.b_rec.isHidden()   # no engine: files only
    d.add_clips(["a.wav", "notes.txt", "b.mp3"])
    assert d.job.clips == ["a.wav", "b.mp3"]
    d._on_measured("a.wav", 30.0)
    d._on_measured("b.mp3", 40.0)
    assert not d.b_next.isEnabled()
    d.consent.setChecked(True)
    assert d.b_next.isEnabled() and "1 min 10 s" in d.total_words.text()
    d.close()


def test_wizard_keeps_a_recording_theres_no_memory_for(section, monkeypatch):
    from soundboard.features.voice.ai import trainvoicewizard as tw
    monkeypatch.setattr(tw.TrainVoiceDialog, "_measure", lambda self, p: None)
    w = tw.TrainVoiceDialog(section.control, object(), None)

    class Take:
        full, seconds, tries, gone = False, 61.0, 0, False

        def pump(self):
            return 0

        def stop(self):
            self.tries += 1
            if self.tries < 3:
                raise MemoryError
            return np.repeat(speechy(2)[:, None], 2, axis=1)

        def cancel(self):
            self.gone = True

        def let_go(self):
            pass
    warned = []
    monkeypatch.setattr("soundboard.core.diagnostics.errors.warn",
                        lambda *a, **_k: warned.append(a[2]))
    monkeypatch.setattr("engine.capture.recorder.MicTake", lambda *_a, **_k: Take())
    w._rec_clicked()
    take = w.take
    w._rec_clicked()                 # Stop
    assert w.take is take and w.b_rec.isChecked() and len(warned) == 1
    w._rec_clicked()                 # again, still no memory
    assert w.take is take and len(warned) == 2
    w._rec_clicked()
    assert w.take is None and not take.gone
    assert [Path(c).name for c in w.job.clips] == ["recording-1.wav"]
    w._rec_clicked()                 # closing: it asks you to try again, then lets go
    take = w.take
    assert not w.close() and w.take is take
    assert w.close() and take.gone and w.take is None


def test_a_long_take_is_written_for_the_trainer_a_bit_at_a_time(tmp_path):
    import soundfile as sf

    from soundboard.sounds import library
    x = np.random.default_rng(1).normal(0, 0.1, (48000 * 33 + 311, 2)).astype(np.float32)
    sf.write(str(tmp_path / "take.wav"), x, 48000, subtype="FLOAT")
    long = library.open_long(tmp_path / "take.wav")
    vt.write_take(tmp_path / "long.wav", long)
    long.close()
    vt.write_take(tmp_path / "whole.wav", x)
    a, b = (sf.read(str(tmp_path / f), dtype="int16")[0].astype(int)
            for f in ("long.wav", "whole.wav"))
    assert len(a) == len(b) and np.abs(a - b).max() <= 1


def test_wizard_says_what_cleaning_kept(section, monkeypatch):
    from soundboard.features.voice.ai import trainvoicewizard as tw
    section.control.gpu = vt.Gpu("NVIDIA GeForce RTX 3060", 12.0, 8.6)
    d = tw.TrainVoiceDialog(section.control, None, None)
    d.lengths = {"a": 600.0}
    d.job.speech_s = 300.0
    d._on_cleaned(["x.wav"])
    assert "5 min" in d.clean_title.text()
    assert "1 clip" in d.clean_warn.text() and "10 minutes" in d.clean_warn.text()
    assert "RTX 3060" in d.gpu_words.text()
    d.close()


def test_time_words():
    from soundboard.features.voice.ai import trainvoicewizard as tw
    assert tw.clock(75) == "1:15" and tw.clock(3725) == "1:02:05"
    assert tw.minutes(45) == "45 s" and tw.minutes(600) == "10 min"
    assert "1 h 5 min" in tw.time_left(3900) and tw.time_left(None)


def test_a_newer_trainer_installs_itself_quietly_but_not_while_training(
        section, tmp_path, qapp, monkeypatch):
    from types import SimpleNamespace

    from soundboard.addons import aiaddon, traineraddon
    from soundboard.ui.kit import busy
    c = section.control
    c.gpu = vt.Gpu("RTX", 12.0, 8.6)
    section.set_modules([fake_module(tmp_path)])
    new = fake_module(tmp_path / "new")
    new.version = "0.1.1"
    calls, toasts = [], []
    monkeypatch.setattr(traineraddon, "fetch",
                        lambda offer, progress=None: calls.append(("fetch", offer.version))
                        or tmp_path / "VoiceTrainer-module.zip")
    monkeypatch.setattr(traineraddon, "install", lambda path: calls.append("swap") or new)
    monkeypatch.setattr(mods, "install", lambda info, on_line, on_note=None:
                        calls.append(("setup", info.version)) or True)
    monkeypatch.setattr(busy, "toast", lambda *a, **k: toasts.append(a))

    c.run = SimpleNamespace(running=True)              # a voice is training
    assert not section.auto_update(aiaddon.Offer("0.1.1"))
    c.run = None
    assert section.auto_update(aiaddon.Offer("0.1.1"))
    assert process_events(qapp, lambda: not section._installing)
    assert calls == [("fetch", "0.1.1"), "swap", ("setup", "0.1.1")]
    assert toasts == []                                # nothing new for the user to press

    calls.clear()
    section._get()                                     # Repair still sets up what's there
    assert process_events(qapp, lambda: not section._installing)
    assert calls == [("setup", "0.1.0")] and len(toasts) == 1


def test_an_offline_install_says_why_without_a_double_full_stop(section, monkeypatch):
    import socket

    from soundboard.addons import aiaddon
    from soundboard.ui.kit import busy
    toasts = []
    monkeypatch.setattr(busy, "toast", lambda *a, **k: toasts.append(a[1]))
    err = aiaddon.friendly(socket.gaierror(11001, "getaddrinfo failed"))
    assert err.endswith(".")
    section._installing = True
    section._on_install_done(False, err)
    assert len(toasts) == 1 and "Press it again" in toasts[0]
    assert ".." not in toasts[0]
