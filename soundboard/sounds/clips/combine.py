"""Several sounds made into one new sound that plays them one after another (a pad's
Combine with another sound). Each goes in as its pad plays it: its effects and trim, its
volume and its fades. Read and written in pieces, so long songs don't fill the memory.
Call it off the UI thread."""
from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from typing import Any, NamedTuple

import numpy as np

from engine.dsp import volumeline
from engine.playback.engine import SR
from engine.playback.engineparts import START_FADE_S
from soundboard.i18n import _
from soundboard.sounds.decode import decoding
from soundboard.sounds.soundfiles import files
from soundboard.sounds.storage.cachelimit import LONG_S
from soundboard.sounds.config import SoundMeta, lined
from soundboard.sounds.decode.levels import to_float32

PIECE = SR * 10      # frames read at a time
END_FADE_S = 0.01    # a sound cut off mid-waveform falls this fast, or the join would click


class Part(NamedTuple):
    """One sound of it: a copy of its settings, and how loud its pad plays."""
    meta: SoundMeta
    gain: float


def _pieces(data: Any, part: Part, gain: float) -> Iterator[np.ndarray]:
    """`data` (a sound as load_sound gives it) as float32, at its volume and fades."""
    m, n = part.meta, len(data)
    line = m.volume_line if lined(m) else volumeline.from_fades(
        m.fade_in, max(m.fade_out, END_FADE_S))
    pts = volumeline.points(line, n / SR)
    rise = int(START_FADE_S * SR)
    for a in range(0, n, PIECE):
        x = to_float32(np.asarray(data[a:a + PIECE]))
        at = np.arange(a, a + len(x))
        level = volumeline.gain_of(pts, at / SR) * np.float32(gain)
        if a == 0:
            level[:rise] *= np.arange(min(rise, len(x)), dtype=np.float32) / rise
        yield x * level[:, None]


def combine(parts: list[Part], name: str, color: str) -> tuple[SoundMeta, np.ndarray]:
    """The new sound in the library's My sounds folder: its metadata and its audio."""
    loaded = [decoding.load_sound(p.meta) for p in parts]
    frames = sum(len(d) for d in loaded)
    if frames > decoding.MAX_SECONDS * SR:
        raise ValueError(_("Together they're over 2 hours long. Pick fewer or shorter sounds."))
    if not frames:
        raise ValueError(_("this file has no audio in it"))
    # as loud next to each other as their pads are; none turned up past its own file (the
    # new sound's own level_gain makes up for that), which could only distort
    top = max(1.0, *(p.gain for p in parts))

    def audio():
        for data, part in zip(loaded, parts):
            yield from _pieces(data, part, part.gain / top)
    sid = uuid.uuid4().hex[:10]
    dest = files.new_file(name, decoding.stored_ext(), files.home(files.MY_SOUNDS))
    try:
        # like an import: a long one plays from its file, with no cache of its own
        got = decoding._stream(audio(), SR, sid, dest, False, cache=frames < LONG_S * SR)
        meta = SoundMeta(id=sid, name=name[:40], file=str(dest), color=color, added=time.time(),
                         level_gain=got.gain, duration=got.frames / SR,
                         fingerprint=files.fingerprint(str(dest)), origin=files.MY_SOUNDS)
        return meta, decoding.load_original(meta) if got.audio is None else got.audio
    except BaseException:
        files.discard(dest)
        raise
