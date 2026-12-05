"""Designs the built-in effects share (their sound is made in C++: voicefx.native): the
one-pole lowpass and the oversampler's taps."""
from __future__ import annotations

import numpy as np
from soundboard.audio.dsp import butter


F32 = np.float32


def _one_pole_lowpass(hz: float, rate: int) -> np.ndarray:
    return butter(1, min(hz, rate * 0.45), btype="low", fs=rate).astype(F32)


class _Oversampled:
    """The taps of the 4x oversampling lowpass the waveshapers bend their curve through
    (the C++ effects run it: a curve bent at the mic's own rate folds its harmonics back
    down as a fizz). One windowed-sinc lowpass, used both ways. Delay: (TAPS - 1) /
    factor samples (about 0.25 ms)."""

    TAPS = 48

    def __init__(self, rate: int, factor: int = 4):
        self.factor = factor
        n = np.arange(self.TAPS) - (self.TAPS - 1) / 2
        cut = 0.45 / factor            # of the oversampled rate: the voice's own band
        h = 2 * cut * np.sinc(2 * cut * n) * np.kaiser(self.TAPS, 8.0)
        self.h = (h / h.sum()).astype(F32)
