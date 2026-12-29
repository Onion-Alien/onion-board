"""Imported RVC voices: a .pth (or .onnx) RVC model of a voice you own, said on sounds.

    your file ─ aivoiceimport.inspect() (kind "rvc") ─ run_import() ─ the voice-import
    add-on (its own Python): convert.py --download-rvc the first time (rvc-shared/:
    ContentVec, FCPE, RVC's model code, ~230 MB), then convert.py --rvc ─
              <APP_DIR>/ai-voice-models/<rvc-…>/ (rvc.onnx, voice.json)
              <APP_DIR>/rvc-voices.json   {"voices": [{"id", "name", "model", "file",
                                           "rtf", "sr"}]}
    a sound: soundvoice.render ─ render() ─ rvc.py --say IN --voice <folder> --out OUT

For sounds only (Edit sound → Effects → Voice), never the live mic: RVC on a CPU adds
a few hundred ms, too late to talk through. Their own list, not ai-voice-imports.json:
the AI voices helper reads that one and would offer them live. A voice's id is
"rvc-<12 hex>", the same as its model's folder, so a sound's Voice says which kind it is.
Nothing here touches Qt; setup(), run_import() and render() are slow (off the UI thread).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from soundboard.sounds import library
from soundboard.sounds.saving import retry_locked
from soundboard.speech.ai import aivoiceimport as imp

log = logging.getLogger(__name__)

PREFIX = "rvc-"
FILE_NAME = "rvc-voices.json"
RATE = 16000                  # what rvc.py takes
MAX_S = 600.0                 # longer sounds aren't said (minutes of CPU)
SETUP_S = 40 * 60             # the first time: packages, then ~230 MB
CONVERT_S = 15 * 60
TEST_S = 180.0
SHARED_MB = 230               # what the first RVC import downloads (rvc-shared.zip)
MODEL_MB = 110                # each voice's own model on this PC
_ID = re.compile(r"rvc-[a-f0-9]{12}")
STEPS = ("rvc-install", "rvc-download", "load", "stream", "voices", "test")


class Unavailable(Exception):
    """The RVC voice can't be used here (no converter, no voice, it failed)."""


def path() -> Path:
    return library.APP_DIR / FILE_NAME


def is_rvc(vid: str) -> bool:
    return bool(_ID.fullmatch(str(vid or "")))


def clean(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    vid = str(raw.get("id", ""))
    if not _ID.fullmatch(vid) or raw.get("model", vid) != vid:
        return None
    try:
        rtf = float(raw.get("rtf") or 0.0)
        sr = int(raw.get("sr") or 0)
    except (TypeError, ValueError):
        return None
    return {"id": vid, "name": imp.clean_name(raw.get("name")) or vid, "model": vid,
            "file": imp.clean_name(raw.get("file"))[:imp.MAX_NAME], "rtf": max(0.0, rtf),
            "sr": sr if sr in (32000, 40000, 48000) else 0}


class Store(imp.Store):
    """Your RVC voices: the imported voices' delete, Undo and saving, in their own file."""

    def file(self) -> Path:
        return path()

    def clean(self, raw) -> dict | None:
        return clean(raw)

    def panel_voices(self) -> list[dict]:
        return []        # (not on the AI voices card's live cards: tiles of their own)


def voices() -> list[dict]:
    """Your RVC voices for a sound's Effects → Voice."""
    from soundboard.i18n import _
    words = _("Your RVC model. Said on your PC, for sounds only.")
    return [{"id": v["id"], "name": v["name"], "emoji": "🎙️", "description": words}
            for v in Store().voices if (imp.models_dir() / v["model"]).is_dir()]


def new_id() -> str:
    import uuid
    return PREFIX + uuid.uuid4().hex[:12]


# ------------------------------------------------------------ the converter's parts
def _python(converter) -> str:
    return converter.resolved_command()[0]


def ready(converter) -> bool:
    """The converter has the RVC files (convert.py's rvc_ready, roughly: the files)."""
    d = converter.path / "rvc-shared"
    return converter.installed and all(
        (d / f).is_file() for f in ("contentvec.onnx", "fcpe.onnx", "fcpe.npz", "ready.json"))


def _env(download: bool = False) -> dict[str, str]:
    from soundboard.addons import modules
    from soundboard.online.network import net
    return net.child_env(modules.FEATURE, public_roots=download)


def setup(converter, on_step: Callable[[str], None] = lambda _s: None,
          cancelled: Callable[[], bool] = lambda: False) -> None:
    """The first RVC import: the converter's packages brought up to date (an install
    from before RVC has no onnxruntime), then the RVC files. Raises imp.Failed
    ("install")."""
    from soundboard.addons import modules
    py = _python(converter)
    said: list[str] = []
    log.info("RVC: first import, setting up the converter's packages")
    on_step("rvc-install")
    code = imp._run([py, "-m", "pip", "install", "--disable-pip-version-check",
                     "--timeout", "60", "-r", str(converter.path / "requirements.txt")],
                    converter.path, _env(), SETUP_S, said.append, cancelled)
    if code != 0:
        log.warning("RVC: pip install failed (exit code %s): %s", code, said[-1:] or "-")
        raise imp.Failed("install", (said[-1] if said else f"pip: exit code {code}")[:300])
    # onnxruntime can have come just now, after this add-on got Windows' C++ runtime
    (converter.path / ".venv" / modules.CPP_RUNTIME_DONE).unlink(missing_ok=True)
    modules.cpp_runtime(converter.path / ".venv")
    log.info("RVC: packages ready, downloading the RVC files")
    on_step("rvc-download")
    code = imp._run(converter.resolved_command(["--download-rvc"]), converter.path,
                    _env(download=True), SETUP_S, said.append, cancelled)
    if code != 0 or not ready(converter):
        log.warning("RVC: download of the RVC files failed (exit code %s): %s", code,
                    said[-1:] or "-")
        raise imp.Failed("install", (said[-1] if said else f"exit code {code}")[:300])
    log.info("RVC: set up")


def run_import(converter, found: imp.Found, name: str,
               on_step: Callable[[str], None] = lambda _s: None,
               cancelled: Callable[[], bool] = lambda: False,
               store: Store | None = None) -> list[dict]:
    """Convert the RVC model `found`, check it says something on this PC, and save it.
    Returns the new voice (a list of one). Raises imp.Failed."""
    store = store or Store()
    if store.full():
        raise imp.Failed("full")
    if not ready(converter):
        setup(converter, on_step, cancelled)
    name = imp.clean_name(name) or found.name
    vid = new_id()
    log.info("RVC: importing %s as %s", found.checkpoint.name, vid)
    root = imp.models_dir()
    part, out = root / (vid + ".part"), root / vid
    try:
        root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(root).free < 400 << 20:
            raise imp.Failed("disk")
    except OSError as e:
        raise imp.Failed("disk", str(e)) from None
    result: dict = {}

    def line(text: str):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if msg.get("step") in STEPS:
            on_step(str(msg["step"]))
        elif "error" in msg or "done" in msg:
            result.update(msg)
    try:
        code = imp._run(converter.resolved_command(
            ["--rvc", str(found.checkpoint), "--out", str(part), "--name", name]),
            converter.path, _env(), CONVERT_S, line, cancelled)
        if "error" in result:
            raise imp.Failed(str(result["error"]), str(result.get("text", "")))
        meta = result.get("done")
        if code != 0 or not isinstance(meta, dict) or not meta.get("sr"):
            raise imp.Failed("bad-file", f"the converter stopped (exit code {code})", code)
        retry_locked(lambda: part.rename(out), 10)   # (a scanner in the new files)
    except OSError as e:
        log.warning("RVC: import of %s failed on disk: %s", vid, e)
        shutil.rmtree(part, ignore_errors=True)
        raise imp.Failed("disk", str(e)) from None
    except imp.Failed as e:
        log.warning("RVC: import of %s failed: %s %s", vid, e.why, e.text)
        shutil.rmtree(part, ignore_errors=True)
        raise
    voice = clean({"id": vid, "model": vid, "name": name, "file": found.checkpoint.name,
                   "sr": meta.get("sr")})
    if voice is None:
        shutil.rmtree(out, ignore_errors=True)
        raise imp.Failed("bad-file", "the converter's answer made no voice")
    try:
        on_step("test")
        voice["rtf"] = self_test(converter, out, cancelled)
    except imp.Failed as e:
        log.warning("RVC: %s failed its self-test: %s", vid, e.why)
        shutil.rmtree(out, ignore_errors=True)
        raise
    store.add([voice])
    log.info("RVC: %s imported (%s Hz, speed %.2fx real time)", vid, voice.get("sr"),
             voice["rtf"])
    return [voice]


def self_test(converter, folder: Path, cancelled: Callable[[], bool] = lambda: False) -> float:
    """Seconds of work per second of sound for this voice on this PC: proves the model
    loads and says something. Raises imp.Failed: "memory" or "setup" when rvc.py says so,
    else "wont-run"."""
    said: list[str] = []
    code = imp._run([_python(converter), str(converter.path / "rvc.py"), "--self-test",
                     "--voice", str(folder)], converter.path, _env(), TEST_S, said.append,
                    cancelled)
    m = next((re.search(r"real-time factor ([\d.]+)", s) for s in said
              if "real-time factor" in s), None)
    if code != 0 or m is None:
        why, text = "wont-run", said[-1] if said else f"exit code {code}"
        try:
            msg = json.loads(text)
        except ValueError:
            msg = None
        if isinstance(msg, dict) and "error" in msg:
            text = str(msg.get("text", ""))
            if msg["error"] in ("memory", "setup"):
                why = msg["error"]
        raise imp.Failed(why, text[:300], code)
    return round(float(m.group(1)), 3)


# ------------------------------------------------------------ saying a sound
def converter():
    """The voice-import add-on, installed with its RVC files, or None."""
    from soundboard.addons import modules
    m = modules.find(imp.ADDON_ID)
    return m if m is not None and not m.error and ready(m) else None


def _write_wav(p: Path, x: np.ndarray) -> None:
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())


def _read_wav(p: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(p), "rb") as w:
        rate = w.getframerate()
        y = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
    return y, rate


def render(mono: np.ndarray, rate: int, voice_id: str, pitch: float = 0.0, conv=None,
           cancel=lambda: False, progress=None) -> np.ndarray:
    """`mono` (float32 at `rate`) said in the RVC voice `voice_id`, the same length and
    rate. Raises Unavailable. Slow: call it off the UI thread."""
    from soundboard.speech.ai import resample
    if len(mono) / rate > MAX_S:
        raise Unavailable(f"longer than {MAX_S:.0f} s")
    if not is_rvc(voice_id) or not (imp.models_dir() / voice_id / "rvc.onnx").is_file():
        raise Unavailable("that RVC voice is gone")
    conv = conv or converter()
    if conv is None:
        raise Unavailable("the voice import add-on isn't set up for RVC voices")
    x = np.asarray(mono, np.float32)
    if rate != RATE:
        x = resample.make(rate, RATE).resample_chunk(x)
    result: dict = {}

    def line(text: str):
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if "progress" in msg and progress is not None:
            try:
                progress(min(1.0, max(0.0, float(msg["progress"]))))
            except (TypeError, ValueError):
                pass
        elif "error" in msg or "done" in msg:
            result.update(msg)
    with tempfile.TemporaryDirectory(prefix="rvcvoice-") as tmp:
        src, out = Path(tmp) / "in.wav", Path(tmp) / "out.wav"
        _write_wav(src, x)
        try:
            code = imp._run([_python(conv), str(conv.path / "rvc.py"), "--say", str(src),
                             "--voice", str(imp.models_dir() / voice_id), "--out", str(out),
                             "--pitch", f"{float(pitch):g}"],
                            conv.path, _env(), max(120.0, 6 * len(mono) / rate + 60),
                            line, cancel)
        except imp.Failed as e:
            log.warning("RVC: render in %s failed: %s", voice_id, e.why)
            raise Unavailable(e.why) from None
        if code != 0 or not out.is_file():
            log.warning("RVC: render in %s gave nothing (exit code %s): %s", voice_id, code,
                        result.get("text") or result.get("error"))
            raise Unavailable(str(result.get("text") or result.get("error")
                                  or f"exit code {code}"))
        y, yr = _read_wav(out)
    if yr != rate:
        y = resample.make(yr, rate).resample_chunk(y)
    res = np.zeros(len(mono), np.float32)
    n = min(len(res), len(y))
    res[:n] = y[:n]
    return res
