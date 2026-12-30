"""Hear an AI voice before you use it: a short line said by a Windows voice, run
through the add-on's converter offline, played to your headphones only.

The converting happens in the add-on's own Python (CHILD, run with `-c`, so it works
with any copy of the add-on that has converter.py) and takes a couple of seconds;
the result is kept for the rest of the run, keyed by the voice's sound. Nothing goes
online. Call everything here off the UI thread.
"""
from __future__ import annotations

import json
import logging
import subprocess
from collections import OrderedDict

import numpy as np

from soundboard.core.diagnostics import errors
from soundboard.online.network import net
from soundboard.addons.modules import ModuleInfo
from soundboard.i18n import _
from soundboard.speech.voices.tts import told

log = logging.getLogger(__name__)

LINE = "Hey, can you hear me okay? This is what I sound like now."
IN_RATE, OUT_RATE = 16000, 24000
TIMEOUT_S = 60
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# argv: add-on folder, voice JSON; stdin: float32 mono 16 kHz; stdout: float32 24 kHz
CHILD = r"""
import json, sys
from pathlib import Path
import numpy as np
d = Path(sys.argv[1]); sys.path.insert(0, str(d))
import converter as C
x = np.frombuffer(sys.stdin.buffer.read(), np.float32)
c = C.Converter(d / "model", json.loads(sys.argv[2]), seed=0)
step = C.HOP_IN * C.T
x = np.concatenate([x, np.zeros(step * 10, np.float32)])
x = x[:len(x) - len(x) % step]
out = [c.process(x[i:i + step]) for i in range(0, len(x), step)]
sys.stdout.buffer.write(np.concatenate(out).astype(np.float32).tobytes())
"""

_sample: np.ndarray | None = None
# the samples made, newest last: ~1.5 MB each, and the voice changer's Hear it makes
# one for every mix of settings tried, so only the last KEEP stay
_cache: OrderedDict[str, np.ndarray] = OrderedDict()
KEEP = 16


def _keep(k: str, y: np.ndarray) -> np.ndarray:
    _cache[k] = y
    _cache.move_to_end(k)
    while len(_cache) > KEEP:
        _cache.popitem(last=False)
    return y


class PreviewError(RuntimeError):
    """Why there's no sample (made by `told`): errors.plain says it in the user's language,
    str() in English, for the log."""


def key(voice: dict) -> str:
    """What a voice sounds like (its name and words don't change that)."""
    return json.dumps([voice.get("mix"), voice.get("formant"), voice.get("pitch_hz")])


def cached(voice: dict) -> np.ndarray | None:
    return _cache.get(key(voice))


def clear() -> None:
    """Drop cached preview audio arrays (re-rendered on demand)."""
    _cache.clear()


def sample() -> np.ndarray:
    """The line to convert: float32 mono at 16 kHz (made once per run)."""
    global _sample
    if _sample is None:
        from engine.playback.engine import resample
        from soundboard.speech.voices.tts import SapiTTS
        tts = SapiTTS()
        try:
            mono, sr = tts.synth(LINE)
        except (OSError, RuntimeError) as e:
            raise told(PreviewError, lambda e=e: _(
                "Windows' speech voice couldn't make the sample line ({error})",
                error=errors.inside(errors.plain(e)))) from e
        finally:
            tts.close()
        if not len(mono):
            raise told(PreviewError, lambda: _("Windows' speech voice made no sound"))
        _sample = resample(np.asarray(mono, np.float32), int(sr), IN_RATE)
    return _sample


def render(module: ModuleInfo, voice: dict, mono16: np.ndarray) -> np.ndarray:
    """`mono16` in `voice`: float32 mono at 24 kHz. Raises PreviewError."""
    py = module.path / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        raise told(PreviewError, lambda: _("AI voices aren't installed yet"))
    from soundboard.addons.modules import cpp_runtime
    cpp_runtime(module.path / ".venv")
    spec ={k: voice[k] for k in ("mix", "formant", "pitch_hz") if k in voice}
    try:
        p = subprocess.run([str(py), "-c", CHILD, str(module.path), json.dumps(spec)],
                           input=np.asarray(mono16, np.float32).tobytes(),
                           capture_output=True, timeout=TIMEOUT_S, creationflags=_NO_WINDOW,
                           env=net.child_env("voices"))
    except subprocess.TimeoutExpired as e:
        raise told(PreviewError, lambda: _("making the sample took too long")) from e
    except OSError as e:
        raise told(PreviewError, lambda e=e: _("the add-on couldn't start ({error})",
                                               error=errors.inside(errors.plain(e)))) from e
    if p.returncode != 0:
        tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["?"]
        log.warning("AI voice preview failed: %s", p.stderr.decode("utf-8", "replace")[-2000:])
        raise told(PreviewError, lambda: _("the add-on couldn't make the sample"),
                   english=f"the add-on couldn't make the sample ({tail[0][:160]})")
    out = np.frombuffer(p.stdout, np.float32)
    if not len(out):
        raise told(PreviewError, lambda: _("the add-on made no sound"))
    return out


def fx_sample(effects: dict) -> np.ndarray:
    """The same line in a voice changer voice (`effects`: {type: {"on", setting: value}}),
    made by the app's own effects: float32 stereo at 48 kHz, peak 0.8 at most, kept
    for the rest of the run. Raises PreviewError (no Windows speech voice)."""
    k = "fx:" + json.dumps(effects, sort_keys=True, default=str)
    if k not in _cache:
        from engine.dsp import voicefx
        from engine.playback.engine import SR, resample
        chain = voicefx.VoiceChain()
        chain.configure({"enabled": True, "effects": effects})
        y = chain.render(resample(sample(), IN_RATE, SR), SR)
        peak = float(np.max(np.abs(y))) if len(y) else 0.0
        if peak > 0.8:
            y = y * (0.8 / peak)
        return _keep(k, np.ascontiguousarray(np.stack([y, y], axis=1), np.float32))
    return _keep(k, _cache[k])


def with_effects(data: np.ndarray, effects: dict) -> np.ndarray:
    """Apply a private edit to an AI sample, leaving the cached voice untouched."""
    from engine.dsp import voicefx
    from engine.playback.engine import SR
    chain = voicefx.VoiceChain()
    chain.configure({"enabled": True, "effects": effects})
    y = chain.render(data[:, 0].copy(), SR)
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak > 0.8:
        y = y * (0.8 / peak)
    return np.ascontiguousarray(np.stack([y, y], axis=1), np.float32)


def make(module: ModuleInfo, voice: dict) -> np.ndarray:
    """The sample in `voice`, ready for engine.play: float32 stereo at 48 kHz, peak
    0.8 at most. Raises PreviewError."""
    k = key(voice)
    if k not in _cache:
        from engine.playback.engine import SR, resample
        y = resample(render(module, voice, sample()), OUT_RATE, SR)
        peak = float(np.max(np.abs(y))) if len(y) else 0.0
        if peak > 0.8:
            y = y * (0.8 / peak)
        return _keep(k, np.ascontiguousarray(np.stack([y, y], axis=1), np.float32))
    return _keep(k, _cache[k])
