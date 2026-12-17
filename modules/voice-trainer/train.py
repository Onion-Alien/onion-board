"""Voice trainer add-on: train an AI voice of your own from your clips, on an NVIDIA card.

Started by Onion Board (Voice tab > AI voices > My trained voices) in this add-on's own
Python environment, which has PyTorch with CUDA; nothing of it runs inside the app. Each
command prints one JSON object a line on stdout, which the app reads:

    train.py --download      get beatrice-trainer (its code and pretrained weights, the
                             zip named in trainer.json, checked against its SHA-256)
    train.py --check         {"type": "gpu", "cuda", "name", "vram_gb", "capability"}
    train.py --train DATA OUT [--resume] [--steps N] [--batch N]
                             train on DATA/<voice>/*.wav into OUT: {"type": "progress",
                             "step", "total"} as it goes, then {"type": "done"}. Stopping
                             it is ending the process; --resume carries on from OUT's
                             last checkpoint (saved every SAVE_EVERY steps)
    train.py --export OUT MODEL [--clips DATA]
                             OUT's last checkpoint as a model the AI voices add-on runs
                             live on the CPU (its tools/import_model.py, as Import a
                             model makes one), in MODEL: {"type": "exported", "pitch_hz"}

Every failure ends with {"type": "error", "kind", "text"} and exit code 1. The app starts
this at below-normal priority, so a game keeps the CPU it needs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRAINER = HERE / "beatrice-trainer"
TRAINER_MAIN = TRAINER / "beatrice_trainer" / "__main__.py"
STAMP = "onionboard-sha256.txt"   # in TRAINER: the SHA-256 of the zip it came from
# the trainer build every copy had before the stamp (never changes with trainer.json)
LEGACY_SHA = "1c7f394d3a75f162a57e1c710ed6c834c2b31636a7eb6bc78f2017212e0e6599"
PRETRAINED = ("104_3_checkpoint_00300000.pt", "122_checkpoint_03000000.pt",
              "151_checkpoint_libritts_r_200_02750000.pt.gz")
STEPS = 10000             # the trainer's own default: a good voice from ~10 minutes of clips
SAVE_EVERY = 500          # steps between checkpoints: what Stop can lose
WORKERS = 4               # data loader processes (the trainer's default, 16, takes the PC)
# Cards whose half-precision sums come out as NaN in this trainer: it stops on its first
# step. They train in full precision (slower, the same voice)
NO_HALF = ("GTX 16",)
NOT_FINITE = "onionboard: not finite"   # trainerrun.py adds it to the trainer's NaN checks
LATEST = "checkpoint_latest.pt.gz"
MODEL_FILES = ("stream.onnx", "stream4.onnx", "speaker.onnx", "voices.npz")
_TQDM = re.compile(r"^(?P<desc>[^:|]{1,60}):\s*\d+%\|[^|]*\|\s*(?P<n>\d+)/(?P<total>\d+)")


def say(**obj) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def fail(kind: str, text: str) -> int:
    say(type="error", kind=kind, text=text)
    return 1


# ---------------------------------------------------------------- download

def _wanted_sha() -> str:
    try:
        spec = json.loads((HERE / "trainer.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(spec.get("sha256", "")).lower() if isinstance(spec, dict) else ""


def trainer_ready() -> bool:
    """beatrice-trainer is here, and it's the one trainer.json names: an update keeps the
    old copy's (module.json "keep"), which only counts while trainer.json still names it.
    A copy from before STAMP was written is the first trainer build (LEGACY_SHA)."""
    if not (TRAINER_MAIN.is_file() and all(
            (TRAINER / "assets" / "pretrained" / f).is_file() for f in PRETRAINED)):
        return False
    try:
        have = (TRAINER / STAMP).read_text(encoding="utf-8").strip().lower()
    except OSError:
        have = LEGACY_SHA
    return have == _wanted_sha()


def _inside(base: Path, name: str) -> Path | None:
    dest = (base / name).resolve()
    return dest if dest.is_relative_to(base.resolve()) else None


def download() -> int:
    """beatrice-trainer from this add-on's release (trainer.json: {"url", "sha256",
    "bytes"}), unpacked into ./beatrice-trainer only if every file stays inside it."""
    if trainer_ready():
        say(type="status", text="The trainer is already here.")
        return 0
    spec = json.loads((HERE / "trainer.json").read_text(encoding="utf-8"))
    url, want, size = spec.get("url", ""), spec.get("sha256", "").lower(), int(spec.get("bytes", 0))
    if not url.startswith("https://") or len(want) != 64:
        return fail("spec", "This copy of the add-on doesn't say where to get the trainer.")
    import urllib.request
    h = hashlib.sha256()
    got = 0
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        part = Path(tmp) / "trainer.zip"
        try:
            # https_proxy (the app's relay) is honoured by urllib
            with urllib.request.urlopen(url, timeout=30) as r, open(part, "wb") as f:
                last = 0.0
                while chunk := r.read(1 << 16):
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    if size and time.monotonic() - last > 1.0:
                        last = time.monotonic()
                        print(f"trainer download: {got * 100 // size} %", flush=True)
        except OSError as e:
            return fail("download", f"Couldn't download the trainer ({e}).")
        if h.hexdigest() != want:
            return fail("download", "The download was damaged (its checksum is wrong); try again.")
        new = Path(tmp) / "beatrice-trainer"
        with zipfile.ZipFile(part) as z:
            for info in z.infolist():
                dest = _inside(new, info.filename)
                if dest is None:
                    return fail("download", "The download has a file outside its folder.")
            z.extractall(new)
        (new / STAMP).write_text(want, encoding="utf-8")
        old = TRAINER.with_name(TRAINER.name + ".bak")
        if old.exists() and not TRAINER.exists():
            old.rename(TRAINER)
        if TRAINER.exists():
            if old.exists():
                shutil.rmtree(old)
            TRAINER.rename(old)
        try:
            new.rename(TRAINER)
        except OSError:
            if old.exists() and not TRAINER.exists():
                old.rename(TRAINER)
            raise
    if not trainer_ready():
        return fail("download", "The download isn't the trainer.")
    say(type="status", text="Trainer ready.")
    return 0


# ---------------------------------------------------------------- the card

def check() -> int:
    """What this PC's graphics card can do, from PyTorch itself."""
    import torch
    if not torch.cuda.is_available():
        say(type="gpu", cuda=False, name="", vram_gb=0.0, capability=0.0)
        return 0
    p = torch.cuda.get_device_properties(0)
    say(type="gpu", cuda=True, name=p.name, vram_gb=round(p.total_memory / 2**30, 1),
        capability=float(f"{p.major}.{p.minor}"))
    return 0


def batch_for(vram_gb: float) -> int:
    """Clips a training step: the trainer's 8 needs about 9 GB of graphics memory."""
    return 8 if vram_gb >= 10 else 4 if vram_gb >= 6 else 2


# ---------------------------------------------------------------- training

def half_ok(card: str) -> bool:
    """Whether the card trains in half precision (the trainer's default, faster)."""
    return not any(name in card for name in NO_HALF)


def write_config(out: Path, steps: int, batch: int, half: bool = True) -> Path:
    cfg = json.loads((TRAINER / "assets" / "default_config.json").read_text(encoding="utf-8"))
    cfg.update(n_steps=steps, batch_size=batch, num_workers=WORKERS,
               save_interval=min(SAVE_EVERY, steps), evaluation_interval=steps,
               use_amp=bool(half and cfg.get("use_amp", True)))
    out.mkdir(parents=True, exist_ok=True)
    path = out / "onionboard-config.json"
    path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return path


def prune(out: Path, final: bool = False) -> None:
    """Keep only the newest checkpoint (checkpoint_latest) and no VST folders: each
    save is a few hundred MB, and only the last one is needed to go on or export.
    While it trains (not `final`) the newest of each is left alone: the trainer may
    still be writing it, or about to copy it to checkpoint_latest."""
    def old(paths):
        paths = sorted(paths, key=lambda p: p.stat().st_mtime)
        return paths if final else paths[:-1]
    for f in old([f for f in out.glob("checkpoint_*.pt.gz*") if f.name != LATEST]):
        f.unlink(missing_ok=True)
    for d in old(out.glob("paraphernalia_*")):
        shutil.rmtree(d, ignore_errors=True)


def why(lines: list[str]) -> tuple[str, str]:
    """(kind, words) for a training run that failed, from its last lines."""
    text = "\n".join(lines)
    if "out of memory" in text.lower():
        return "memory", "The graphics card ran out of memory."
    if "No audio data found" in text or "is not found" in text:
        return "data", "The training clips are missing."
    if NOT_FINITE in text:
        return "numbers", "The training's sums came out as NaN."
    last = next((ln for ln in reversed(lines) if ln.strip() and "Traceback" not in ln), "")
    # a bare "AssertionError" (one of the trainer's own checks) says nothing to anyone
    return "other", "" if last.strip() == "AssertionError" else last.strip()[-300:]


def train(data: Path, out: Path, resume: bool, steps: int, batch: int, allow_cpu: bool) -> int:
    if not trainer_ready():
        return fail("trainer", "The trainer isn't downloaded: press Repair.")
    import torch
    if not torch.cuda.is_available() and not allow_cpu:
        return fail("gpu", "Training needs an NVIDIA graphics card.")
    if resume and not (out / LATEST).is_file():
        resume = False                 # stopped before its first save: start again
        for f in out.glob("*"):
            if f.is_file():
                f.unlink(missing_ok=True)
    if not resume and (out / LATEST).is_file():
        return fail("exists", "This voice has been trained already.")
    half = half_ok(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "")
    say(type="status", text="preparing")
    while True:
        code, tail = run_trainer(data, out, write_config(out, steps, batch, half), resume, steps)
        if code == 0:
            say(type="done", checkpoint=str(out / LATEST))
            return 0
        kind, text = why(tail)
        if kind != "numbers" or not half:
            return fail(kind, text)
        # half precision went wrong on this card: once more in full precision, from
        # the last save if there is one
        half, resume = False, (out / LATEST).is_file()
        say(type="status", text="retrying in full precision")


def run_trainer(data: Path, out: Path, cfg: Path, resume: bool,
                steps: int) -> tuple[int, list[str]]:
    """One run of the trainer: (its exit code, its last lines), its progress said as it goes."""
    argv = [sys.executable, str(HERE / "trainerrun.py"), "-d", str(data), "-o", str(out),
            "-c", str(cfg)] + (["-r"] if resume else [])
    env = {**os.environ, "ONIONBOARD_BEATRICE_TRAINER": str(TRAINER), "PYTHONUNBUFFERED": "1",
           "PYTHONIOENCODING": "utf-8"}
    p = subprocess.Popen(argv, cwd=TRAINER, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert p.stdout is not None
    tail: list[str] = []
    buf = b""
    last_step, last_prune = -1, time.monotonic()
    while chunk := p.stdout.read1(4096):
        buf += chunk
        *done, buf = re.split(rb"[\r\n]", buf)
        for raw in done:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            m = _TQDM.match(line)
            if m and m["desc"].strip() == "Training":
                # its bar counts from where it started: after a resume, the steps it
                # had done before aren't in it
                step = int(m["n"]) + max(0, steps - int(m["total"]))
                if step != last_step:
                    last_step = step
                    say(type="progress", step=step, total=steps)
                continue
            if not m:
                tail = (tail + [line])[-40:]
        if time.monotonic() - last_prune > 30:
            last_prune = time.monotonic()
            prune(out)
    code = p.wait()
    prune(out, final=True)
    return code, tail


# ---------------------------------------------------------------- export

def tools_dir() -> Path:
    """The AI voices add-on's export tools: packed into this add-on's zip (tools/), or
    beside it in the source tree."""
    own = HERE / "tools"
    return own if (own / "import_model.py").is_file() else HERE.parent / "ai-voices" / "tools"


def median_pitch(data: Path) -> int:
    """The trained voice's own pitch (Hz) from its clips, for Match the voice."""
    import numpy as np
    import pyworld
    import soundfile
    f0s = []
    for f in sorted(data.rglob("*.wav"))[:40]:
        wav, rate = soundfile.read(str(f), dtype="float64", always_2d=True)
        f0, _t = pyworld.dio(wav[:, 0].copy(), rate, f0_floor=55, f0_ceil=1000)
        f0s.append(f0[f0 > 0])
    voiced = np.concatenate(f0s) if f0s else np.zeros(0)
    return int(round(float(np.median(voiced)))) if len(voiced) else 150


def export(out: Path, model: Path, data: Path | None) -> int:
    ck = out / LATEST
    if not ck.is_file():
        return fail("checkpoint", "There's no trained checkpoint to make a voice from.")
    if not trainer_ready():
        return fail("trainer", "The trainer isn't downloaded: press Repair.")
    tools = tools_dir()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    tmp = model.with_name(model.name + ".part")     # (the app clears a .part left behind)
    shutil.rmtree(tmp, ignore_errors=True)
    say(type="status", text="exporting")
    r = subprocess.run([sys.executable, str(tools / "import_model.py"), "--checkpoint", str(ck),
                        "--out", str(tmp), "--trainer", str(TRAINER)],
                       cwd=tools, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result: dict = {}
    for line in r.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and ("error" in msg or "done" in msg):
            result = msg
    if r.returncode != 0 or "done" not in result:
        shutil.rmtree(tmp, ignore_errors=True)
        if result.get("error") == "memory":
            return fail("memory", str(result.get("text", "")))
        lines = (r.stderr or "").strip().splitlines()
        return fail("export", str(result.get("text") or (lines[-1][-300:] if lines
                                                          else f"exit code {r.returncode}")))
    if not all((tmp / f).is_file() for f in MODEL_FILES):
        shutil.rmtree(tmp, ignore_errors=True)
        return fail("export", "The export didn't make every model file.")
    pitch = median_pitch(data) if data is not None and data.is_dir() else 150
    if model.exists():
        shutil.rmtree(model)
    tmp.rename(model)
    say(type="exported", model=str(model), pitch_hz=pitch)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--train", nargs=2, type=Path, metavar=("DATA", "OUT"))
    ap.add_argument("--export", nargs=2, type=Path, metavar=("OUT", "MODEL"))
    ap.add_argument("--clips", type=Path, help="the training clips (--export: the pitch)")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--steps", type=int, default=STEPS)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--allow-cpu", action="store_true", help=argparse.SUPPRESS)  # tests only
    a = ap.parse_args(argv)
    try:
        if a.download:
            return download()
        if a.check:
            return check()
        if a.train:   # (the trainer runs in its own folder: the paths made absolute)
            data, out = (q.resolve() for q in a.train)
            return train(data, out, a.resume, max(1, a.steps), max(1, a.batch), a.allow_cpu)
        if a.export:
            out, model = (q.resolve() for q in a.export)
            return export(out, model, a.clips.resolve() if a.clips else None)
    except Exception as e:  # noqa: BLE001 - the app reads why from the last line
        return fail("other", f"{type(e).__name__}: {e}")
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
