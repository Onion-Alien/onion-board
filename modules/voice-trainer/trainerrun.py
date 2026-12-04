"""Runs beatrice-trainer (MIT licence, Project Beatrice) in this process: train.py starts
it as `python trainerrun.py -d DATA -o OUT -c CONFIG [-r]` in the trainer's folder.

The trainer is one script meant to be run as `python beatrice_trainer`. Here its source
is run in this module's own namespace, with these changes for this add-on:

- audio files are read with soundfile (torchaudio 2.9 reads through torchcodec, which
  this add-on doesn't install), so its "soundfile backend" check is dropped;
- no TensorBoard: its log writer does nothing (one less ~100 MB dependency);
- nothing goes online: its quality score (UTMOS, which it fetches with torch.hub from
  GitHub, code and weights, every time it starts) is left out. It only went to the
  TensorBoard log;
- its folder is the one in ONIONBOARD_BEATRICE_TRAINER (it looks for a .git folder
  otherwise, which the downloaded copy hasn't got);
- its checks that the sums are still numbers (`assert x.isfinite().all()`) say so when
  they fail, so train.py can tell them from its other checks (a bare AssertionError).

On Windows each of its data loader's workers starts this file again as `__mp_main__`:
the trainer's classes are defined here as it's imported, so a worker can unpickle them,
and its training only runs in the real `__main__`.
"""
from __future__ import annotations

import os
import re
import sys
import types
from pathlib import Path

import soundfile
import torch
import torchaudio

TRAINER = Path(os.environ.get("ONIONBOARD_BEATRICE_TRAINER", "beatrice-trainer")).resolve()
NOT_FINITE = "onionboard: not finite"   # (train.py reads it)
_FINITE_CHECK = re.compile(r"^(\s*assert \w+\.isfinite\(\)\.all\(\))$", re.M)


def _load(uri, *_a, **_k):
    """torchaudio.load as the trainer uses it: (channels, samples) float32, rate."""
    data, rate = soundfile.read(str(uri), dtype="float32", always_2d=True)
    return torch.from_numpy(data.T.copy()), rate


class _NoWriter:
    """TensorBoard's SummaryWriter, writing nothing."""

    def __init__(self, *_a, **_k):
        pass

    def __getattr__(self, _name):
        return lambda *_a, **_k: None


def _patched(src: str) -> str:
    changes = (('assert "soundfile" in torchaudio.list_audio_backends()', "pass"),
               ("def repo_root() -> Path:\n", "def repo_root() -> Path:\n    return TRAINER\n"),
               ('        self.utmos = torch.hub.load(\n'
                '            "tarepan/SpeechMOS:v1.0.0", "utmos22_strong", trust_repo=True\n'
                '        ).eval()\n', ""),
               ('res = {"utmos": self.utmos(wav, sr=16000).tolist()}', "res = {}"))
    for old, new in changes:
        if src.count(old) != 1:
            raise SystemExit(f"this beatrice-trainer isn't the one the add-on knows ({old!r})")
        src = src.replace(old, new)
    src, n = _FINITE_CHECK.subn(rf'\1, "{NOT_FINITE}"', src)   # (the same lines: tracebacks match)
    if not n:
        raise SystemExit("this beatrice-trainer isn't the one the add-on knows (no NaN checks)")
    return src


def _offline(*_a, **_k):
    raise RuntimeError("the voice trainer doesn't download anything while it trains")


torchaudio.load = _load
torch.hub.load = _offline
_tb = types.ModuleType("torch.utils.tensorboard")
_tb.SummaryWriter = _NoWriter
sys.modules["torch.utils.tensorboard"] = _tb
_FILE = TRAINER / "beatrice_trainer" / "__main__.py"
exec(compile(_patched(_FILE.read_text(encoding="utf-8")), str(_FILE), "exec"), globals())
