"""My trained voices: train an AI voice of your own from your clips (the voice-trainer
add-on, addons/voice-trainer), then run it live like the other AI voices.

What lives here, apart from the UI (features/voice/trainvoice*.py):

- `nvidia()`: the PC's NVIDIA card, asked of `nvidia-smi` (it comes with NVIDIA's
  driver), so the card can say plainly that training won't work here before anything
  is downloaded. Training needs CUDA; an AMD or Intel card, or none, can't.
- `clean()`: a clip cut down to the speech in it (silence and noise between the words
  go), mono at RATE, the level evened out. Done in the app with numpy, so it works
  before the 3 GB add-on is in.
- `Job`: one voice being trained, a folder in %APPDATA%\\OnionBoard\\voice-training\\:
  job.json (its name and how far it got), recordings/ (clips you recorded), data/ (the
  cleaned clips the trainer reads) and out/ (the trainer's checkpoints).
- `Run`: the add-on's train.py running one command (--train, --export, --check) in
  its own process at below-normal priority, its JSON lines handed to `on_event`. Stop
  ends it with everything it started (a Windows job object); Resume trains on from the
  last checkpoint. The app closing stops it the same way.

A finished voice is made into a model the way Import a model does it (the AI voices
add-on's tools/import_model.py, run by this add-on) into a folder of its own under
aivoiceimport.models_dir(), and added to your imported voices (`add_voice`): the AI voices
helper runs it on the CPU like those.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from soundboard.core.diagnostics import errors
from soundboard.sounds import library
from soundboard.addons import modules as mods
from soundboard.speech.ai import aivoiceimport as imp
from soundboard.i18n import _

log = logging.getLogger(__name__)

MODULE_ID = "voice-trainer"
COLAB = "https://github.com/w-okada/beatrice-trainer-colab"   # free training on Google's GPUs
FOLDER = "voice-training"
_JOB = re.compile(r"t-[0-9a-f]{10}")   # a training's folder
RATE = 24000              # the cleaned clips (the trainer's output rate)
GOAL_S = 10 * 60          # speech to aim for: the trainer's own advice
MIN_S = 60                # less than this isn't worth a training run
MAX_CLIPS = 500
STEPS = 10000             # training steps: the trainer's own default
PIECE_S = 15.0            # cleaned speech is written in pieces up to this long
MIN_VRAM_GB = 6.0         # below this the trainer runs out of graphics memory
MIN_CAPABILITY = 7.5      # CUDA 13.0 builds start at Turing
MIN_DRIVER = 580          # CUDA 13's oldest driver: with an older one PyTorch sees no card
FRAME_S = 0.02
PAD_S = 0.2               # kept either side of speech, so words aren't clipped
MIN_RUN_S = 0.4           # a burst shorter than this is a click or a bump, not speech
CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL = 0x00004000


# ---------------------------------------------------------------- the graphics card

@dataclass
class Gpu:
    name: str
    vram_gb: float
    capability: float = 0.0   # CUDA compute capability; 0: the driver didn't say
    driver: int = 0           # the driver's main version (580 of 580.88); 0: unknown


def nvidia(run=subprocess.run) -> Gpu | None:
    """The PC's first NVIDIA card, or None: no NVIDIA driver (an AMD or Intel card, or
    none), or it didn't answer. Blocking (well under a second): call off the UI thread."""
    exe = shutil.which("nvidia-smi") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    for fields in ("name,memory.total,driver_version,compute_cap",
                   "name,memory.total,driver_version"):
        try:
            r = run([exe, f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0 or not r.stdout.strip():
            continue                         # an older driver without compute_cap: again
        parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
        try:
            return Gpu(parts[0], round(float(parts[1]) / 1024, 1),
                       float(parts[3]) if len(parts) > 3 else 0.0,
                       int(parts[2].split(".")[0]))
        except (IndexError, ValueError):
            return None
    return None


def gpu_problem(gpu: Gpu | None) -> str:
    """Why this PC can't train, in a sentence for the card; "" when it can."""
    if gpu is None:
        return _("Training a voice needs an NVIDIA graphics card, and this PC doesn't "
                 "have one. You can train it for free on Google Colab instead.")
    if gpu.capability and gpu.capability < MIN_CAPABILITY:
        return _("Your {card} is too old to train a voice: it needs an NVIDIA RTX 20 "
                 "series card or newer. You can train it for free on Google Colab "
                 "instead.", card=gpu.name)
    if gpu.vram_gb < MIN_VRAM_GB:
        return _("Your {card} has {gb} GB of graphics memory; training needs 6 GB or "
                 "more. You can train it for free on Google Colab instead.",
                 card=gpu.name, gb=f"{gpu.vram_gb:g}")
    if gpu.driver and gpu.driver < MIN_DRIVER:
        return _("Your NVIDIA driver is too old to train a voice. Update it in the NVIDIA "
                 "app or on nvidia.com, then restart Onion Board. You can also train it for "
                 "free on Google Colab instead.")
    return ""


def batch_for(gpu: Gpu | None) -> int:
    """Clips a training step: the trainer's 8 needs about 9 GB of graphics memory."""
    return 8 if gpu is not None and gpu.vram_gb >= 10 else 4


# ---------------------------------------------------------------- cleaning clips

def to_mono(audio: np.ndarray, rate: int) -> np.ndarray:
    x = np.asarray(audio, np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if rate != RATE and len(x):
        import soxr
        x = soxr.resample(x, rate, RATE).astype(np.float32)
    return x


def speech_runs(x: np.ndarray) -> list[tuple[int, int]]:
    """Where `x` (mono at RATE) has speech: (start, end) samples. A 20 ms frame is
    speech when it's 12 dB above the clip's noise floor (its quietest tenth) and not
    near silence; each run keeps PAD_S either side, and a run shorter than MIN_RUN_S
    (a click, a bump) goes."""
    hop = int(RATE * FRAME_S)
    n = len(x) // hop
    if n == 0:
        return []
    frames = x[:n * hop].reshape(n, hop)
    db = 10 * np.log10(np.mean(frames * frames, axis=1) + 1e-10)
    floor = float(np.percentile(db, 10))
    voiced = db > max(floor + 12.0, -55.0)
    pad = int(PAD_S / FRAME_S)
    if pad:
        k = np.ones(2 * pad + 1)
        voiced = np.convolve(voiced.astype(float), k, mode="same") > 0
    runs, start = [], None
    for i, v in enumerate(np.append(voiced, False)):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if (i - start) * FRAME_S >= MIN_RUN_S:
                runs.append((start * hop, min(i * hop, len(x))))
            start = None
    return runs


@dataclass
class Cleaned:
    pieces: list[np.ndarray]   # the speech, mono float32 at RATE, each up to PIECE_S
    speech_s: float            # how much speech was kept
    total_s: float             # how long the clip was
    noisy: bool                # its speech is barely above its noise


def clean(audio: np.ndarray, rate: int) -> Cleaned:
    """A clip's speech, ready to train on: the silence and noise between the words
    cut out, the rest in pieces of up to PIECE_S, the level evened out (speech at
    about -20 dB, never clipping)."""
    x = to_mono(audio, rate)
    total = len(x) / RATE
    runs = speech_runs(x)
    if not runs:
        return Cleaned([], 0.0, total, False)
    gap = np.zeros(int(RATE * 0.05), np.float32)
    pieces, cur, cur_n = [], [], 0
    for a, b in runs:
        seg = x[a:b]
        while len(seg):
            room = int(PIECE_S * RATE) - cur_n
            take, seg = seg[:room], seg[room:]
            cur.append(take)
            cur_n += len(take)
            if cur_n >= int(PIECE_S * RATE) - len(gap):
                pieces.append(np.concatenate(cur))
                cur, cur_n = [], 0
        if cur:
            cur.append(gap)
            cur_n += len(gap)
    if cur and cur_n > len(gap):
        pieces.append(np.concatenate(cur))
    speech = np.concatenate(pieces)
    rms = float(np.sqrt(np.mean(speech * speech))) or 1e-9
    gain = min(0.1 / rms, 0.98 / max(float(np.max(np.abs(speech))), 1e-9))
    pieces = [(p * gain).astype(np.float32) for p in pieces if len(p) >= int(MIN_RUN_S * RATE)]
    hop = int(RATE * FRAME_S)
    n = len(x) // hop
    db = 10 * np.log10(np.mean(x[:n * hop].reshape(n, hop) ** 2, axis=1) + 1e-10)
    noisy = float(np.percentile(db, 90) - np.percentile(db, 10)) < 20.0
    kept = sum(len(p) for p in pieces) / RATE
    return Cleaned(pieces, kept, total, noisy)


def write_wav(path: Path, x: np.ndarray) -> None:
    """Mono 16-bit at RATE: what the trainer reads (soundfile)."""
    pcm = _pcm(x)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def write_take(path: Path, data: np.ndarray) -> None:
    """write_wav of a mic take ((n, 2) at library.SR). A long one, read from its file, goes
    over a bit at a time."""
    from engine.playback import mapped
    from engine.playback.engine import SR
    if not mapped.is_stream(data):
        write_wav(path, to_mono(data, SR))
        return
    import soxr
    rs = soxr.ResampleStream(SR, RATE, 1, dtype="float32")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        for a in range(0, len(data), 10 * SR):
            x = np.asarray(data[a:a + 10 * SR]).mean(axis=1)
            y = rs.resample_chunk(x, last=a + 10 * SR >= len(data))
            w.writeframes(_pcm(y).tobytes())


def _pcm(x: np.ndarray) -> np.ndarray:
    return (np.clip(x, -1.0, 1.0) * 32767).astype("<i2")


# ---------------------------------------------------------------- a voice being trained

def root() -> Path:
    return library.APP_DIR / FOLDER


class Job:
    """One voice being trained (see the module's doc). `state`: "clips" (picking
    clips), "ready" (cleaned, not trained yet), "training", "stopped", "failed",
    "trained" (checkpoint done, not exported yet), "exporting" (being made into a voice)
    or "done" (in your voices)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.id = folder.name
        self.name = ""
        self.clips: list[str] = []     # your files and recordings, as you added them
        self.state = "clips"
        self.step = 0
        self.total = 0
        self.speech_s = 0.0
        self.error = ""
        self.voice_id = ""             # the voice it became
        self.model = ""                # its model's folder under imp.models_dir()
        self.started = 0.0             # when this run of training started (time.time())
        self.started_step = 0
        self.load()

    @classmethod
    def new(cls, name: str = "") -> Job:
        job = cls(root() / f"t-{uuid.uuid4().hex[:10]}")
        job.name = name
        return job

    @staticmethod
    def all() -> list[Job]:
        """Every voice being trained or trained, newest first."""
        try:
            folders = [d for d in root().iterdir()
                       if d.is_dir() and _JOB.fullmatch(d.name)]
        except OSError:
            return []
        jobs = [Job(d) for d in folders if (d / "job.json").is_file()]
        return sorted(jobs, key=lambda j: j.mtime(), reverse=True)

    def mtime(self) -> float:
        try:
            return (self.folder / "job.json").stat().st_mtime
        except OSError:
            return 0.0

    @property
    def data(self) -> Path:
        return self.folder / "data"

    @property
    def out(self) -> Path:
        return self.folder / "out"

    @property
    def recordings(self) -> Path:
        return self.folder / "recordings"

    def load(self):
        try:
            d = json.loads((self.folder / "job.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        self.name = imp.clean_name(d.get("name"))
        self.clips = [str(c) for c in d.get("clips", []) if isinstance(c, str)][:MAX_CLIPS]
        self.state = str(d.get("state") or "clips")
        if self.state == "training":     # the app closed while it trained: it stopped
            self.state = "stopped"
        elif self.state == "exporting":
            self.state = "trained"
        for key in ("step", "total"):
            try:
                setattr(self, key, max(0, int(d.get(key, 0))))
            except (TypeError, ValueError):
                pass
        try:
            self.speech_s = max(0.0, float(d.get("speech_s", 0.0)))
        except (TypeError, ValueError):
            self.speech_s = 0.0
        self.error = str(d.get("error") or "")[:300]
        self.voice_id = str(d.get("voice") or "")
        self.model = str(d.get("model") or "")

    def save(self):
        data = {"name": self.name, "clips": self.clips, "state": self.state, "step": self.step,
                "total": self.total, "speech_s": round(self.speech_s, 1), "error": self.error,
                "voice": self.voice_id, "model": self.model}
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            library.atomic_write_text(self.folder / "job.json", json.dumps(data, indent=1))
        except OSError:
            log.warning("couldn't save %s", self.folder, exc_info=True)

    def can_resume(self) -> bool:
        return (self.out / "checkpoint_latest.pt.gz").is_file()

    def percent(self) -> int:
        return int(self.step * 100 / self.total) if self.total else 0

    def seconds_left(self) -> float | None:
        """At this run's pace so far, None until it has one."""
        done = self.step - self.started_step
        if not self.started or done < 20 or not self.total:
            return None
        return (time.time() - self.started) / done * (self.total - self.step)

    def tidy(self):
        """It's one of your voices now: its cleaned clips and checkpoint (hundreds of MB)
        go; its name, your recordings and its clip list stay, in case you train again."""
        for d in (self.data, self.out):
            shutil.rmtree(d, ignore_errors=True)

    def remove(self):
        """The training folder (clips, checkpoints) goes; a voice it made stays."""
        shutil.rmtree(self.folder, ignore_errors=True)

    def prepare(self, decode: Callable[[str], tuple[np.ndarray, int]],
                progress: Callable[[int, int], object] | None = None) -> list[str]:
        """Clean every clip into data/<id>/ (what the trainer reads). Returns the clips
        that couldn't be read or held no speech; sets speech_s. Blocking: call off the
        UI thread."""
        spk = self.data / self.id
        shutil.rmtree(self.data, ignore_errors=True)
        bad, total, k = [], 0.0, 0
        for i, clip in enumerate(self.clips):
            if progress:
                progress(i, len(self.clips))
            try:
                audio, rate = decode(clip)
            except Exception as e:  # noqa: BLE001 - one bad file mustn't stop the rest
                log.info("couldn't read %s: %s", clip, e)
                bad.append(clip)
                continue
            c = clean(audio, rate)
            if not c.pieces:
                bad.append(clip)
                continue
            for p in c.pieces:
                k += 1
                write_wav(spk / f"{k:04d}.wav", p)
            total += c.speech_s
        self.speech_s = total
        self.state = "ready" if total else "clips"
        self.save()
        return bad


# ---------------------------------------------------------------- running train.py

class Run:
    """train.py running one command (`args`) in the add-on's environment. `on_event`
    gets its JSON lines as dicts (from a background thread), then {"type": "ended",
    "code": exit code, "stopped": bool}."""

    def __init__(self, module: mods.ModuleInfo, args: list[str],
                 on_event: Callable[[dict], object]):
        self.module = module
        self.args = args
        self.on_event = on_event
        self.proc: subprocess.Popen | None = None
        self._job = None
        self.stopped = False
        self._preparing = False
        self._life = threading.Lock()   # stop() against a start on the prepare thread

    def start(self) -> None:
        """Raises OSError when it can't start. An add-on that isn't quite ready yet
        (modules.runtime_step, slow) is got ready on a thread first: then that comes as an
        "error" event of kind "start"."""
        step = mods.runtime_step(self.module.path / ".venv")
        if step is None:
            self._launch()
            return
        self._preparing = True
        threading.Thread(target=self._prepare_and_launch, args=(step,),
                         name="voice-trainer-prepare", daemon=True).start()

    def _prepare_and_launch(self, step: Callable[[], object]) -> None:
        step()
        with self._life:
            try:
                if not self.stopped:
                    self._launch()
                    return
            except OSError as e:
                log.warning("voice trainer: couldn't start: %s", e)
                self.on_event({"type": "error", "kind": "start", "text": errors.plain(e)})
            finally:
                self._preparing = False
        self.on_event({"type": "ended", "code": 1, "stopped": self.stopped})

    def _launch(self) -> None:
        argv = self.module.command_line(self.args)
        flags = (CREATE_NO_WINDOW | BELOW_NORMAL) if os.name == "nt" else 0
        from soundboard.online.network import net
        # (training itself goes nowhere: only Repair's download)
        env = net.child_env("addons", public_roots="--download" in self.args)
        self.proc = subprocess.Popen(argv, cwd=self.module.path, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     env={**env, "PYTHONIOENCODING": "utf-8"},
                                     creationflags=flags)
        self._job = mods._job_for(self.proc)
        threading.Thread(target=self._read, name="voice-trainer", daemon=True).start()

    def _read(self) -> None:
        p = self.proc
        assert p is not None and p.stdout is not None
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("{"):
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    self.on_event(ev)
            elif line:
                log.debug("voice trainer: %s", line)
        code = p.wait()
        if self._job is not None:
            self._job.close()
            self._job = None
        self.on_event({"type": "ended", "code": code, "stopped": self.stopped})

    @property
    def running(self) -> bool:
        return self._preparing or (self.proc is not None and self.proc.poll() is None)

    def stop(self) -> None:
        """End it and everything it started; "ended" follows."""
        if self._preparing:
            self.stopped = True       # (seen before it's started...
            with self._life:          # ...or it's just being started: wait, then end it)
                pass
        if self.proc is None or self.proc.poll() is not None:
            return
        self.stopped = True
        mods._kill_tree(self.proc, self._job)
        self._job = None


def new_model() -> tuple[str, Path]:
    """A new imported model's name and the folder the export writes it to."""
    name = imp.new_id()
    return name, imp.models_dir() / name


def add_voice(job: Job, model: str, pitch_hz: int) -> dict | None:
    """The exported model (in imp.models_dir()/`model`) as one of your imported voices.
    None if those are full or can't be written: then the model goes again."""
    store = imp.Store()
    voice = imp.clean({"id": imp.new_id(), "model": model, "speaker": 0,
                       "name": job.name or _("My trained voice"), "pitch_hz": pitch_hz,
                       "file": ""})
    if voice is None or store.full():
        shutil.rmtree(imp.models_dir() / model, ignore_errors=True)
        return None
    store.add([voice])
    if store.get(voice["id"]) is None:
        return None
    return voice
