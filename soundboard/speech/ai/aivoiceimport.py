"""Import a model: a voice you trained yourself with beatrice-trainer, as an AI voice.

    your file ─ inspect() ─ run_import() ─ voice-import add-on (torch, its own Python)
                                              └─ ai-voices' tools/import_model.py
              <APP_DIR>/ai-voice-models/<imp-…>/ (stream.onnx, stream4.onnx, speaker.onnx,
                                                  voices.npz, voice.json)
              <APP_DIR>/ai-voice-imports.json   {"voices": [{"id", "name", "model",
                                                  "speaker", "pitch_hz", "file", "rtf"}]}

The AI voices helper (0.6.0 on) reads that file and those folders (helper_vars), so an
imported voice is picked, talked with and put on sounds like the add-on's own. Each
model is the checkpoint's own network, so each takes about 75 MB.

Only Beatrice 2 checkpoints for now (`checkpoint_<name>.pt.gz`, or the
`paraphernalia_<name>` folder the trainer writes beside it). The converter reads them
with torch's weights-only loader: a file that holds code is refused, never run.
Nothing here touches Qt; run_import() is slow (call it off the UI thread).
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import tomllib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from soundboard.i18n import _
from soundboard.sounds import library
from soundboard.sounds.saving import retry_locked

log = logging.getLogger(__name__)

ADDON_ID = "voice-import"           # the converter add-on (addons/voice-import)
AI_VOICES_ID = "ai-voices"
MIN_AI_VOICES = (0, 6, 0)           # the first AI voices add-on that runs imported voices
FILE_NAME = "ai-voice-imports.json"
MODELS = "ai-voice-models"
PREFIX = "imp-"
MAX_IMPORTS = 20                    # ~75 MB each
MAX_NAME = 40
MIN_BYTES, MAX_BYTES = 1 << 20, 2 << 30
CONVERT_S = 20 * 60                 # a slow PC takes a few minutes; past this it's stuck
TEST_S = 180.0
STEPS = ("install", "load", "stream", "light", "voices", "test")
DELETED = ".deleted"                # a deleted model's folder, until Undo or the next start
_ID = re.compile(r"imp-[a-z0-9]{1,32}")


def path() -> Path:
    return library.APP_DIR / FILE_NAME


def models_dir() -> Path:
    return library.APP_DIR / MODELS


def helper_vars() -> dict[str, str]:
    """What the AI voices helper needs in its environment to find your imported voices."""
    return {"ONIONBOARD_IMPORTED_AI_VOICES": str(path()),
            "ONIONBOARD_AI_MODELS": str(models_dir())}


def is_imported(voice: dict) -> bool:
    return str(voice.get("id", "")).startswith(PREFIX)


def version_ok(module) -> bool:
    """This AI voices add-on runs imported voices (an older one would use another
    voice in their place without a word)."""
    from soundboard.core.upkeep import updates
    v = updates.parse_version(str(getattr(module, "version", "") or ""))
    return v is not None and v >= MIN_AI_VOICES


# ------------------------------------------------------------ what was dropped
class Refused(Exception):
    """Not something this can import. `why`: "index" (an RVC model's .index: its .pth
    is the voice), "vst" (a Beatrice VST voice folder's .bin without its checkpoint),
    "missing" (the voice's folder, its checkpoint not beside it), "size" (far too small
    or big) or "unknown"."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


@dataclass
class Found:
    checkpoint: Path
    info: Path | None      # the paraphernalia .toml: names and each voice's own pitch
    name: str              # the name to offer (the .toml's first voice, else the file's)
    kind: str = "beatrice"   # or "rvc": an RVC .pth/.onnx (speech/ai/rvcvoices.py)


def _model_name(p: Path) -> str:
    """"checkpoint_robin_00010000.pt.gz" -> "robin" (the run's folder name, no step count)."""
    m = re.fullmatch(r"checkpoint_(.+?)(?:_\d+)?\.pt(?:\.gz)?", p.name)
    base = clean_name((m.group(1) if m else p.name.split(".")[0]).replace("_", " "))
    return base[:1].upper() + base[1:] if base else _("My voice")


def _toml_name(info: Path | None) -> str:
    if info is None:
        return ""
    try:
        v = tomllib.loads(info.read_text(encoding="utf-8")).get("voice", {}).get("0", {})
    except (OSError, ValueError, AttributeError):
        return ""
    return clean_name(v.get("name", "")) if isinstance(v, dict) else ""


def _from_paraphernalia(folder: Path) -> Found:
    tomls = sorted(folder.glob("beatrice_paraphernalia_*.toml"))
    if not tomls:
        raise Refused("unknown")
    name = tomls[0].name[len("beatrice_paraphernalia_"):-len(".toml")]
    ck = folder.parent / f"checkpoint_{name}.pt.gz"
    if not ck.is_file():
        raise Refused("missing")
    return Found(ck, tomls[0], _toml_name(tomls[0]) or _model_name(ck))


def _rvc_name(p: Path) -> str:
    """"My_Voice_e200_s4000.pth" -> "My Voice" (no epoch and step counts)."""
    stem = re.sub(r"(?:_e\d+)?(?:_s\d+)?$", "", p.stem.split(".")[0])
    base = clean_name(stem.replace("_", " "))
    return base[:1].upper() + base[1:] if base else _("My voice")


def _rvc(p: Path) -> Found:
    """An RVC model: a .pth (torch's zip, or its older pickle) or an exported .onnx."""
    try:
        size = p.stat().st_size
        with open(p, "rb") as f:
            head = f.read(2)
    except OSError:
        raise Refused("unknown") from None
    if not MIN_BYTES <= size <= MAX_BYTES:
        raise Refused("size")
    if p.suffix.lower() == ".pth" and head not in (b"PK", b"\x80\x02"):
        raise Refused("unknown")
    return Found(p, None, _rvc_name(p), "rvc")


def inspect(p: Path) -> Found:
    """What to import from a dropped or picked file or folder. Raises Refused."""
    p = Path(p)
    if p.is_dir():
        if any(p.glob("beatrice_paraphernalia_*.toml")):
            return _from_paraphernalia(p)
        cks = [c for c in p.glob("checkpoint_*.pt.gz") if c.is_file()]
        if not cks:
            # an RVC model's folder: its .pth (the newest, when there are a few)
            rvcs = [c for c in (*p.glob("*.pth"), *p.glob("*.onnx")) if c.is_file()]
            if rvcs:
                return _rvc(max(rvcs, key=lambda c: c.stat().st_mtime))
            raise Refused("index" if any(p.glob("*.index")) else "unknown")
        # the newest step (checkpoint_latest.pt.gz is a copy of it)
        named = [c for c in cks if c.name != "checkpoint_latest.pt.gz"] or cks
        p = max(named, key=lambda c: c.stat().st_mtime)
    elif p.suffix.lower() == ".toml" and p.name.startswith("beatrice_paraphernalia_"):
        return _from_paraphernalia(p.parent)
    elif p.suffix.lower() == ".bin":
        if any(p.parent.glob("beatrice_paraphernalia_*.toml")):
            return _from_paraphernalia(p.parent)
        raise Refused("vst")
    lower = p.name.lower()
    if lower.endswith((".pth", ".onnx")):
        return _rvc(p)
    if lower.endswith(".index"):
        raise Refused("index")
    if not lower.endswith((".pt.gz", ".pt")):
        raise Refused("unknown")
    try:
        size = p.stat().st_size
        with open(p, "rb") as f:
            head = f.read(4)
    except OSError:
        raise Refused("unknown") from None
    if not MIN_BYTES <= size <= MAX_BYTES:
        raise Refused("size")
    if head[:2] != (b"\x1f\x8b" if lower.endswith(".gz") else b"PK"):
        raise Refused("unknown")
    info = None
    m = re.fullmatch(r"checkpoint_(.+)\.pt\.gz", p.name)
    if m:
        for d in sorted(p.parent.glob(f"paraphernalia_{glob_escape(m.group(1))}*")):
            t = d / f"beatrice_paraphernalia_{m.group(1)}.toml"
            if t.is_file():
                info = t
                break
    return Found(p, info, _toml_name(info) or _model_name(p))


def glob_escape(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


def clean_name(name) -> str:
    return " ".join(str(name or "").split())[:MAX_NAME].strip()


# ------------------------------------------------------------ the imported voices
class Store:
    """Your imported voices (`voices`), read from and saved to file() (path(); the RVC
    voices' list, speech/ai/rvcvoices.py, is one of these with its own file and fields)."""

    def __init__(self):
        self.voices: list[dict] = []
        self.reload()

    def file(self) -> Path:
        return path()

    def clean(self, raw) -> dict | None:
        return clean(raw)

    def reload(self):
        f = self.file()
        try:
            raw = json.loads(f.read_text(encoding="utf-8")).get("voices", [])
        except FileNotFoundError:
            raw = []
        except (OSError, ValueError, AttributeError):
            log.warning("couldn't read %s", f, exc_info=True)
            raw = []
        self.voices = [v for v in (self.clean(r) for r in raw if isinstance(raw, list)) if v]

    def save(self) -> bool:
        f = self.file()
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            library.atomic_write_text(f, json.dumps({"voices": self.voices}, indent=1,
                                                    ensure_ascii=False))
            return True
        except OSError:
            log.exception("couldn't save %s", f)
            return False

    def full(self) -> bool:
        return len({v["model"] for v in self.voices}) >= MAX_IMPORTS

    def get(self, vid: str) -> dict | None:
        return next((v for v in self.voices if v["id"] == vid), None)

    def add(self, voices: list[dict]) -> None:
        self.voices += voices
        self.save()

    def remove(self, vid: str) -> list[dict]:
        """Delete a voice; its model goes when no other voice uses it (kept aside until
        the next start, for Undo). Returns what Undo needs."""
        gone = [v for v in self.voices if v["id"] == vid]
        if not gone:
            return []
        self.voices = [v for v in self.voices if v["id"] != vid]
        model = gone[0]["model"]
        if not any(v["model"] == model for v in self.voices):
            src = models_dir() / model
            try:
                src.rename(src.with_name(model + DELETED))
            except OSError:
                log.warning("couldn't set %s aside", src, exc_info=True)
        self.save()
        return gone

    def restore(self, gone: list[dict]) -> bool:
        if not gone:
            return False
        model = gone[0]["model"]
        aside = models_dir() / (model + DELETED)
        if aside.is_dir():
            try:
                aside.rename(models_dir() / model)
            except OSError:
                log.warning("couldn't bring %s back", aside, exc_info=True)
                return False
        if not (models_dir() / model).is_dir():
            return False
        have = {v["id"] for v in self.voices}
        self.add([v for v in gone if v["id"] not in have])
        return True

    def panel_voices(self) -> list[dict]:
        """As the AI voices card lists voices (read_voices)."""
        return [{"id": v["id"], "name": v["name"], "imported": True, "emoji": "🎙️",
                 "pitch_hz": v["pitch_hz"], "tags": [], "mix": [[v["speaker"], 1.0]],
                 "rtf": v.get("rtf", 0.0)} for v in self.voices
                if (models_dir() / v["model"]).is_dir()]


def clean(raw) -> dict | None:
    """One saved imported voice, every field the right type, or None."""
    if not isinstance(raw, dict):
        return None
    vid, model = str(raw.get("id", "")), str(raw.get("model", ""))
    if not _ID.fullmatch(vid) or not _ID.fullmatch(model):
        return None
    try:
        speaker = int(raw.get("speaker", 0))
        hz = float(raw.get("pitch_hz") or 0.0)
        rtf = float(raw.get("rtf") or 0.0)
    except (TypeError, ValueError):
        return None
    return {"id": vid, "name": clean_name(raw.get("name")) or vid, "model": model,
            "speaker": max(0, speaker), "pitch_hz": hz if 0 < hz < 2000 else 0.0,
            "file": clean_name(raw.get("file"))[:MAX_NAME], "rtf": max(0.0, rtf)}


def prune() -> None:
    """Models deleted last time (Undo is gone with the app) and half-made ones."""
    d = models_dir()
    if not d.is_dir():
        return
    for f in d.iterdir():
        if f.is_dir() and (f.name.endswith(DELETED) or f.name.endswith(".part")):
            shutil.rmtree(f, ignore_errors=True)


# ------------------------------------------------------------ converting
# the errors the helpers name (their lines start "TypeName: "): Python's own and ONNX Runtime's
ERROR_KINDS = frozenset((
    "RuntimeError", "ValueError", "TypeError", "KeyError", "IndexError", "AttributeError",
    "ImportError", "ModuleNotFoundError", "OSError", "FileNotFoundError", "PermissionError",
    "MemoryError", "UnicodeDecodeError", "UnpicklingError", "NotRvc", "Fail", "InvalidArgument",
    "NoSuchFile", "NoModel", "EngineError", "RuntimeException", "InvalidProtobuf", "ModelLoaded",
    "NotImplemented", "InvalidGraph", "EPFail"))


class Failed(Exception):
    """The import didn't work. `why`: what the converter said ("unsafe", "not-beatrice",
    "version", "memory", "bad-file", "setup"), or "wont-run" (it converted but the AI
    voices add-on can't run it), "stopped", "timeout", "disk", "full". `code`: the
    helper's exit code, when that's how it ended."""

    def __init__(self, why: str, text: str = "", code: int = 0):
        super().__init__(text or why)
        self.why = why
        self.text = text
        self.code = code

    def words(self) -> list[str]:
        """For usage.failed(): why, then the kind of error the helper's own line starts with
        (one of ERROR_KINDS), else the exit code of one that crashed. Never its text."""
        kind = self.text.partition(":")[0]
        more = ("no-sound" if "made no sound" in self.text else
                "dll" if "DLL load failed" in self.text else
                kind if kind in ERROR_KINDS else
                f"err-{self.code & 0xFFFFFFFF}" if self.code not in (0, 1) else "")
        return [w for w in (self.why, more) if w]


def new_id() -> str:
    return PREFIX + uuid.uuid4().hex[:12]


def _flags() -> int:
    # hidden, and below normal: converting is a minute of full CPU, and a game in front
    # mustn't stutter for it
    return (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))


def _run(argv: list[str], cwd: Path, env: dict[str, str], seconds: float,
         on_line: Callable[[str], None], cancelled: Callable[[], bool]) -> int:
    """Run `argv` hidden, each line of its output to `on_line`; its exit code. Raises
    Failed("stopped") / Failed("timeout") after killing it."""
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True,
                         encoding="utf-8", errors="replace", creationflags=_flags())
    lines: queue.Queue[str | None] = queue.Queue()

    def read():
        assert p.stdout is not None
        for line in p.stdout:
            lines.put(line)
        lines.put(None)
    threading.Thread(target=read, daemon=True, name="voice-import-out").start()
    end = time.monotonic() + seconds
    try:
        while True:
            if cancelled():
                raise Failed("stopped")
            if time.monotonic() > end:
                raise Failed("timeout")
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                return p.wait(timeout=30)
            on_line(line.rstrip("\n"))
    finally:
        if p.poll() is None:
            p.kill()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                log.warning("the voice import didn't stop")


def run_import(converter, ai_voices, found: Found, name: str,
               on_step: Callable[[str], None] = lambda _s: None,
               cancelled: Callable[[], bool] = lambda: False,
               store: Store | None = None) -> list[dict]:
    """Convert `found` with the voice-import add-on (`converter`, installed), check the
    AI voices add-on (`ai_voices`) runs it, and save it. Returns the new voices (one per
    speaker in the model, usually one). Raises Failed."""
    store = store or Store()
    if store.full():
        raise Failed("full")
    if not version_ok(ai_voices):
        raise Failed("setup", "the AI voices add-on is too old")
    name = clean_name(name) or found.name
    model = new_id()
    root = models_dir()
    part, out = root / (model + ".part"), root / model
    try:
        root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(root).free < 400 << 20:
            raise Failed("disk")
    except OSError as e:
        raise Failed("disk", str(e)) from None
    args = ["--ai-voices", str(ai_voices.path), "--checkpoint", str(found.checkpoint),
            "--out", str(part), "--name", name]
    if found.info is not None:
        args += ["--info", str(found.info)]
    result: dict = {}

    def line(text: str):
        try:
            msg = json.loads(text)
        except ValueError:
            return            # torch's warnings and the like
        if not isinstance(msg, dict):
            return
        if msg.get("step") in STEPS:
            on_step(str(msg["step"]))
        elif "error" in msg or "done" in msg:
            result.update(msg)
    try:
        code = _run(converter.resolved_command(args), converter.path, dict(os.environ),
                    CONVERT_S, line, cancelled)
        if "error" in result:
            raise Failed(str(result["error"]), str(result.get("text", "")))
        meta = result.get("done")
        if code != 0 or not isinstance(meta, dict) or not meta.get("speakers"):
            raise Failed("bad-file", f"the converter stopped (exit code {code})", code)
        retry_locked(lambda: part.rename(out), 10)   # (a scanner in the new files)
    except OSError as e:
        shutil.rmtree(part, ignore_errors=True)
        raise Failed("disk", str(e)) from None
    except Failed:
        shutil.rmtree(part, ignore_errors=True)
        raise
    speakers = [s for s in meta["speakers"] if isinstance(s, dict)]
    many = len(speakers) > 1
    voices = [v for v in (clean({
        "id": new_id(), "model": model, "speaker": s.get("index", 0),
        "name": (clean_name(s.get("name")) or f"{name} {i + 1}") if many else name,
        "pitch_hz": s.get("pitch_hz", 0.0), "file": found.checkpoint.name})
        for i, s in enumerate(speakers)) if v]
    try:
        on_step("test")
        voices[0]["rtf"] = self_test(ai_voices, voices[0], cancelled)
        for v in voices[1:]:
            v["rtf"] = voices[0]["rtf"]
    except Failed:
        shutil.rmtree(out, ignore_errors=True)
        raise
    store.add(voices)
    return voices


def self_test(ai_voices, voice: dict, cancelled: Callable[[], bool] = lambda: False) -> float:
    """This PC's real-time factor for `voice` with the AI voices add-on: proves the model
    it was converted into loads and runs. Raises Failed("wont-run")."""
    from soundboard.online.network import net
    tmp = models_dir() / f"{voice['model']}.test.json"
    tmp.write_text(json.dumps({"voices": [voice]}), encoding="utf-8")
    env = {**net.child_env("voices"), **helper_vars(), "ONIONBOARD_IMPORTED_AI_VOICES": str(tmp)}
    said: list[str] = []
    try:
        code = _run(ai_voices.resolved_command(["--self-test", "--voice", voice["id"]]),
                    ai_voices.path, env, TEST_S, said.append, cancelled)
    finally:
        tmp.unlink(missing_ok=True)
    m = next((re.search(r"real-time factor ([\d.]+)", s) for s in said
              if "real-time factor" in s), None)
    if code != 0 or m is None:
        raise Failed("wont-run", (said[-1] if said else f"exit code {code}")[:300], code)
    return round(float(m.group(1)), 3)
