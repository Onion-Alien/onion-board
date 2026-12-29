"""Voice from a clip: your clips (a voice each) and saying a sound in one of them through
the clip-voices add-on (addons/clip-voices, soundboard/addons/clipaddon.py).

    clip:    %APPDATA%\\OnionBoard\\clip-voices\\<id>.wav   (mono, 16-bit, up to 30 s)
    list:    %APPDATA%\\OnionBoard\\clip-voices\\clips.json  (name, when, "owned")
    a sound: soundvoice.render -> render() -> helper.py --convert IN --voice CLIP --out OUT

A clip is only kept with its "I own this voice or have permission" tick (owned), and
never leaves the PC: the add-on runs here, offline. A clip voice's id is "clip:<id>",
so a sound's Effects → Voice says which kind it is (soundvoice.render sends those here).

The helper is started for each sound and stopped after: it loads the model (~10 s), says
the sound on the graphics card (DirectML) or the CPU, and writes it back. Nothing here
touches Qt.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

from soundboard.sounds import latesave, library

log = logging.getLogger(__name__)

MODULE_ID = "clip-voices"
PREFIX = "clip:"
MIN_S = 3.0              # shorter than this isn't enough voice to copy
BEST_S = 10.0            # what the add-on uses (its prompt); more is cut
MAX_KEEP_S = 30.0
CLIP_RATE = 24000
MAX_S = 120.0            # longer sounds aren't said in a clip voice (minutes on a CPU)
NAME_MAX = 60
LOADED = 0.1             # progress once the helper has loaded the model
MODEL_FILES = ("dit_step.onnx", "vocoder.onnx", "whisper_encoder.onnx", "config.json")
_ID = re.compile(r"[a-f0-9]{12}")
_lock = threading.Lock()   # changing the list: a clip is added on a thread of its own


class Unavailable(Exception):
    """The clip voice can't be used here (no add-on, no clip, it failed)."""


def folder() -> Path:
    return library.APP_DIR / "clip-voices"


def module(dirs: list[Path] | None = None):
    """The installed add-on with its model downloaded, or None."""
    from soundboard.addons import modules
    m = modules.find(MODULE_ID, dirs)
    if (m is None or m.error or not m.installed
            or not all((m.path / "model" / f).is_file() for f in MODEL_FILES)):
        return None
    return m


def speed(mod) -> dict:
    """The add-on's self-test (helper.py --self-test, run at install): {"gpu", "sound_rtf",
    "live_rtf", "live"}; {} when it hasn't run or can't be read."""
    if mod is None:
        return {}
    try:
        d = json.loads((mod.path / "selftest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


# ---------------------------------------------------------------- your clips
def _list_path() -> Path:
    return folder() / "clips.json"


def _read_list(changing: bool = False) -> list[dict]:
    """`changing`: it's saved again after, so a list that's there but can't be read raises
    OSError (as an empty one, the save would drop every clip)."""
    try:
        text = latesave.waiting(_list_path())   # (newer than the file, when Windows refused it)
        data = json.loads(_list_path().read_text(encoding="utf-8") if text is None else text)
    except (FileNotFoundError, ValueError):
        return []
    except OSError:
        if changing:
            raise
        return []
    out = []
    for v in data.get("clips", []) if isinstance(data, dict) else []:
        if (isinstance(v, dict) and _ID.fullmatch(str(v.get("id", ""))) and v.get("owned") is True
                and isinstance(v.get("name"), str) and (folder() / f"{v['id']}.wav").is_file()):
            out.append(v)
    return out


def _write_list(clips: list[dict]) -> None:
    latesave.save(_list_path(), json.dumps({"clips": clips}, indent=1, ensure_ascii=False))


def clips() -> list[dict]:
    """Your clip voices, oldest first (an undone remove is back in its place):
    {"id", "name", "seconds", "added"}."""
    def when(c: dict) -> int:
        t = c.get("added")
        return t if isinstance(t, int) else 0
    return sorted(_read_list(), key=when)


def voices() -> list[dict]:
    """Your clips as voices for a sound's Effects → Voice (id "clip:<id>")."""
    return [{"id": PREFIX + c["id"], "name": c["name"], "emoji": "🎙️",
             "description": _clip_words()} for c in clips()]


def _clip_words() -> str:
    from soundboard.i18n import _
    return _("From your clip. Said on your PC; the clip never leaves it.")


def clip_path(vid: str) -> Path | None:
    cid = vid.removeprefix(PREFIX)
    if not _ID.fullmatch(cid):
        return None
    p = folder() / f"{cid}.wav"
    return p if p.is_file() else None


def _write_wav(path: Path, x: np.ndarray, rate: int) -> None:
    y = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(y.tobytes())


def _trim_quiet(x: np.ndarray, rate: int) -> np.ndarray:
    """The clip without the quiet at its start and end (below 2% of its loudest 20 ms)."""
    step = max(1, rate // 50)
    k = len(x) // step
    if k < 2:
        return x
    env = np.sqrt((x[:k * step].reshape(k, step) ** 2).mean(1))
    on = np.nonzero(env > 0.02 * env.max())[0]
    if not len(on):
        return x[:0]
    return x[on[0] * step:(on[-1] + 1) * step]


def _name(name: str) -> str:
    """One line, at most NAME_MAX characters, cut at a word (with "…") rather than mid-word."""
    name = " ".join(str(name).split())
    if len(name) > NAME_MAX:
        cut = name[:NAME_MAX - 1]
        name = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,.;:-") + "…"
    return name


def add(path: str, name: str, owned: bool) -> dict:
    """Keep the clip at `path` (any audio file) as a voice called `name`. Only with
    `owned` (the "I own this voice or have permission" tick). Raises ValueError with a
    sentence for the user, OSError when it can't be read or kept."""
    from soundboard.i18n import _
    from soundboard.sounds.decode import decoding
    from soundboard.speech.ai import resample
    if owned is not True:
        raise ValueError(_("Tick that you own this voice or have permission to use it."))
    name = _name(name) or _("My clip voice")
    st = decoding.decode(path)                       # (n, 2) float32 at 48 kHz
    mono = st.mean(axis=1).astype(np.float32)
    mono = _trim_quiet(mono, decoding.SR)
    secs = len(mono) / decoding.SR
    if secs < MIN_S:
        log.info("clip voice not added: %.1f s of talk is too short", secs)
        raise ValueError(_("That clip is too short: use about 10 seconds of someone talking."))
    mono = mono[: int(MAX_KEEP_S * decoding.SR)]
    peak = float(np.abs(mono).max())
    if peak > 0:
        mono = mono * (0.9 / peak)
    y = resample.make(decoding.SR, CLIP_RATE).resample_chunk(mono)
    cid = uuid.uuid4().hex[:12]
    folder().mkdir(parents=True, exist_ok=True)
    _write_wav(folder() / f"{cid}.wav", y, CLIP_RATE)
    entry = {"id": cid, "name": name, "seconds": round(min(secs, MAX_KEEP_S), 1),
             "added": int(time.time()), "owned": True}
    with _lock:
        _write_list(_read_list(changing=True) + [entry])
    log.info("clip voice %s added (%.1f s kept)", cid, entry["seconds"])
    return entry


def rename(cid: str, name: str) -> None:
    name = _name(name)
    if not name:
        return
    with _lock:
        _write_list([dict(c, name=name) if c["id"] == cid else c
                     for c in _read_list(changing=True)])


def remove(cid: str) -> None:
    """The clip and its file go (a sound already said in it keeps how it sounds)."""
    with _lock:
        _write_list([c for c in _read_list(changing=True) if c["id"] != cid])
    log.info("clip voice %s removed", cid)
    if _ID.fullmatch(cid):
        (folder() / f"{cid}.wav").unlink(missing_ok=True)


def clip_bytes(cid: str) -> bytes:
    """The clip's file as it is (kept by the card for Undo after a remove); b"" if gone."""
    p = clip_path(PREFIX + cid)
    try:
        return p.read_bytes() if p is not None else b""
    except OSError:
        return b""


def restore(clip: dict, data: bytes) -> None:
    """Undo of remove(): the clip and its file back as they were."""
    if not _ID.fullmatch(str(clip.get("id", ""))) or not data:
        return
    log.info("clip voice %s put back (undo)", clip["id"])
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / f"{clip['id']}.wav").write_bytes(data)
    with _lock:
        _write_list([c for c in _read_list(changing=True) if c["id"] != clip["id"]] + [clip])


# ---------------------------------------------------------------- saying a sound
def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
        return x, w.getframerate()


def render(mono: np.ndarray, rate: int, voice_id: str, mod=None, cancel=lambda: False,
           progress=None) -> np.ndarray:
    """`mono` (float32 at `rate`) said in the clip voice `voice_id`, the same length and
    rate. Raises Unavailable if it can't be done. Slow (seconds on a graphics card, about
    7x the sound's length on a CPU): call it off the UI thread."""
    from soundboard.online.network import net
    from soundboard.speech.ai import resample
    if len(mono) / rate > MAX_S:
        raise Unavailable(f"longer than {MAX_S:.0f} s")
    clip = clip_path(voice_id)
    if clip is None:
        raise Unavailable("that clip voice is gone")
    mod = mod or module()
    if mod is None:
        raise Unavailable("the Voice from a clip add-on isn't installed")
    with tempfile.TemporaryDirectory(prefix="clipvoice-") as tmp:
        src, out = Path(tmp) / "in.wav", Path(tmp) / "out.wav"
        _write_wav(src, np.asarray(mono, np.float32), rate)
        argv = mod.resolved_command(["--convert", str(src), "--voice", str(clip),
                                     "--out", str(out)])
        last = _run(argv, mod.path, net.child_env("voices"), cancel, progress)
        if cancel():
            raise Unavailable("stopped")
        if not out.is_file():
            raise Unavailable(last or "the clip voice didn't say it")
        y, yr = _read_wav(out)
    if yr != rate:
        y = resample.make(yr, rate).resample_chunk(y)
    res = np.zeros(len(mono), np.float32)
    n = min(len(res), len(y))
    res[:n] = y[:n]
    return res


def _run(argv: list[str], cwd: Path, env: dict, cancel, progress) -> str:
    """Run the helper, passing on its progress; stopped when cancel() turns true. Its
    last "error …" line (or last line), for the log."""
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
             | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", creationflags=flags)
    last = [""]

    def read():
        assert p.stdout is not None
        for line in p.stdout:
            line = line.strip()
            if line.startswith("status ") and progress is not None:
                # the model loading is about a tenth of a short sound's wait
                progress(0.02 if line.startswith("status loading") else LOADED)
            elif line.startswith("progress ") and progress is not None:
                try:
                    progress(LOADED + (1 - LOADED) * min(1.0, float(line.split()[1])))
                except ValueError:
                    pass
            elif line:
                last[0] = line.removeprefix("error ")
        log.debug("clip voice helper said: %s", last[0])

    t = threading.Thread(target=read, name="clip-voice-out", daemon=True)
    t.start()
    try:
        while p.poll() is None:
            if cancel():
                p.kill()
                break
            time.sleep(0.05)
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        t.join(2.0)
    if p.returncode:
        log.warning("clip voice helper exited %s: %s", p.returncode, last[0])
    return last[0]
