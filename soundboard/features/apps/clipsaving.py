"""Keeping a recording or an edit as a saved clip (Apps tab) or a recording (Voice tab)
without the window standing still: an hour of sound takes 16 s or more to read back, trim
and encode, longer on a slow drive (ui/kit/slowsave.py does the waiting)."""
from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np
from PySide6.QtWidgets import QWidget

from engine.capture.recorder import Recorded
from soundboard.sounds.clips.clipshelf import Clip, Shelf
from soundboard.ui.kit import slowsave


def keep(window: QWidget, shelf: Shelf, audio: Callable[[], np.ndarray], name: str, src: str,
         done: Callable[[Clip | None, str], None]):
    """Save what `audio()` gives (called on the worker) in `shelf`. `done(clip, error)` is
    called on the window's thread: the clip, or None with why it couldn't be saved ("" if
    there was no sound in it). Whoever asked may be gone by then: `done` has to look. A
    recording (engine.capture.recorder.Recorded) keeps its file until it's saved."""
    made = time.time()

    def work():
        data = audio()
        clip = shelf.add(data, name, src, made) if len(data) else None
        if isinstance(audio, Recorded):
            audio.let_go()
        return clip
    slowsave.start(window, work, done)
