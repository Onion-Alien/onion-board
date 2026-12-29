"""Audio as numbers: int16 <-> float32, loudness levelling, waveform peaks and
trimming the dead air off a recording."""
from __future__ import annotations

import numpy as np

from engine.playback.engine import SR


TARGET_RMS_DB = -17.0  # loudness everything is levelled to when "Level volumes" is on
I16 = 32767.0
LEVEL_WIN = 2400   # level_gain's blocks (50 ms); a second (SR) is a whole number of them
PEAKS_AT_ONCE = 10 * SR   # frames of a long sound looked at in one go


def _peak(data: np.ndarray) -> float:
    """The loudest |sample|, a second at a time: abs() of a whole two-hour clip was
    another 2.6 GB."""
    top = 0.0
    for i in range(0, len(data), SR):
        top = max(top, float(np.max(np.abs(np.asarray(data[i:i + SR])))))
    return top


def _i16(x: np.ndarray) -> np.ndarray:
    """to_int16's rounding of float audio already under full scale (or limited)."""
    y = x * I16
    np.rint(y, out=y)
    np.clip(y, -I16 - 1, I16, out=y)
    return y.astype("<i2")


def to_int16(data: np.ndarray) -> np.ndarray:
    """float32 [-1, 1] -> int16 (the in-memory / cached format). int16 passes through.
    Peaks over full scale (loud MP3 / AAC masters decode up to ~+1.5 dB, and resampling
    adds a little) are turned down by a limiter first: clipped here, the flat tops
    would be in the cache for good, crackling on every kick and snare."""
    if data.dtype == np.int16:
        return data
    if _peak(data) > 1.0:
        data = _under_full_scale(data)
    # a second at a time: a 15-minute song is ~350 MB of float32, and a rounded copy of
    # it all would be another
    out = np.empty(data.shape, np.int16)
    for i in range(0, len(data), SR):
        out[i:i + SR] = _i16(data[i:i + SR])
    return out


class Quieter:
    """Stands in for the limiter where Windows blocks the audio maths' DLL (Smart App
    Control does on some PCs): everything `peak` times quieter, with no delay. A sound
    then still imports, a little quiet, instead of not at all."""

    la = 0
    ceiling = 0.0   # (every sample is turned down, from the first: decoding._stream)

    def __init__(self, peak: float):
        self.gain = np.float32(0.99 / peak)

    def process(self, x: np.ndarray) -> np.ndarray:
        return x * self.gain


def import_limiter(peak: float = 2.0):
    """What turns an imported sound down that goes over full scale (up to `peak`, for the
    stand-in: a loud master decodes to about 1.2)."""
    from engine.dsp import nativedsp
    from engine.dsp.sendfx import Limiter
    return Quieter(peak) if nativedsp.LIB is None else Limiter(SR, ceiling_db=-0.05)


def _under_full_scale(data: np.ndarray, chunk: int = SR) -> np.ndarray:
    """(n, 2) audio through a lookahead limiter just under 0 dBFS (sendfx.Limiter: no
    distortion, the level elsewhere untouched), a second at a time."""
    if data.ndim != 2 or data.shape[1] != 2:
        return data              # (only stereo is stored; anything else just clips)
    lim = import_limiter(_peak(data))
    n = len(data)
    out = np.empty((n, 2), np.float32)
    at, skip = 0, lim.la         # the limiter's first `la` samples are its delay line

    def put(y):
        nonlocal at, skip
        d = min(skip, len(y))
        y, skip = y[d:], skip - d
        k = min(len(y), n - at)
        out[at:at + k] = y[:k]
        at += k

    for i in range(0, n, chunk):
        put(lim.process(np.asarray(data[i:i + chunk], np.float32)))
    put(lim.process(np.zeros((lim.la, 2), np.float32)))   # push the delay out
    return out


def to_float32(data: np.ndarray) -> np.ndarray:
    if data.dtype == np.float32:
        return data
    return data.astype(np.float32) * np.float32(1 / I16)


def peaks(data: np.ndarray, n: int) -> np.ndarray:
    """(n,) loudest absolute sample in each of n equal slices of (m, 2) audio,
    0..1: enough to draw a waveform. A long one read from its file: a bit at a time."""
    if not len(data) or n <= 0:
        return np.zeros(max(n, 0), np.float32)
    scale = 1 / I16 if data.dtype == np.int16 else 1.0
    starts = np.linspace(0, len(data), n + 1).astype(np.int64)[:-1]
    at = np.minimum(starts, len(data) - 1)   # more slices than frames: the last ones are empty
    # max and min, not abs: abs of an int16 -32768 is still -32768. Per channel, then
    # both: numpy's max(axis=1) over two columns is many times slower
    hi, lo = np.full(n, -np.inf, np.float32), np.full(n, np.inf, np.float32)
    step = len(data) if type(data) is np.ndarray else PEAKS_AT_ONCE
    for a in range(0, len(data), step):
        x = np.asarray(data[a:a + step])
        # the slices with some of a..a+step in them
        i = int(np.searchsorted(at, a, "right")) - 1 if a else 0
        j = int(np.searchsorted(at, a + len(x), "left"))
        cut = np.maximum(at[i:j] - a, 0)
        for c in (x[:, 0], x[:, -1]):
            hi[i:j] = np.maximum(hi[i:j], np.maximum.reduceat(c, cut))
            lo[i:j] = np.minimum(lo[i:j], np.minimum.reduceat(c, cut))
    out = np.maximum(hi, -lo) * np.float32(scale)
    out[starts >= len(data)] = 0.0
    return np.clip(out, 0.0, 1.0)


def _block_rms(data: np.ndarray) -> np.ndarray:
    """RMS of the mono mix in each whole LEVEL_WIN block (a part-block at the end is left
    out). Block by block, so any run of whole seconds can be done on its own."""
    mono = data.mean(axis=1)
    n = len(mono) // LEVEL_WIN
    return np.sqrt((mono[: n * LEVEL_WIN].reshape(n, LEVEL_WIN) ** 2).mean(axis=1))


def _gain(pk: float, rms: np.ndarray, r: float = 0.0) -> float:
    """level_gain from the loudest sample and the block RMS (`r` when there's no block)."""
    if len(rms):
        # RMS over the loud part only, so silence padding doesn't skew it
        rms = rms[rms > rms.max() * 0.1] if rms.max() > 0 else rms
        r = float(np.sqrt((rms ** 2).mean())) if len(rms) else 0.0
    if r <= 1e-6:
        return 1.0
    g = 10 ** ((TARGET_RMS_DB - 20 * np.log10(r)) / 20)
    if pk > 0:
        g = min(g, 0.95 / pk * 1.4)  # allow a little limiter work, not a lot
    return float(np.clip(g, 0.1, 6.0))


def level_gain(data: np.ndarray) -> float:
    """Gain that brings the sound to TARGET_RMS_DB without letting peaks exceed ~-0.5 dBFS.
    A second at a time (`data` can be a stream of a file, sounds.stream): the same answer,
    and a long clip needs no copies as big as itself."""
    if not len(data):
        return 1.0
    if len(data) >= LEVEL_WIN:
        pk, rms = 0.0, []
        for i in range(0, len(data), SR):
            x = np.asarray(data[i:i + SR])
            pk = max(pk, float(np.max(np.abs(x))))
            rms.append(_block_rms(x))
        return _gain(pk, np.concatenate(rms))
    data = np.asarray(data)
    pk = float(np.max(np.abs(data)))
    return _gain(pk, np.zeros(0), float(np.sqrt((data.mean(axis=1) ** 2).mean())))


def silence_bounds(data: np.ndarray, threshold: float = 0.002,
                   pad_s: float = 0.05) -> tuple[int, int]:
    """(start, end) frames of a recording with the dead air at both ends cut off (a
    tiny pad kept so it doesn't start abruptly); (0, 0) if it's all quiet."""
    n = len(data)

    def loud(lo: int, hi: int) -> np.ndarray:
        """Frames lo..hi above the threshold, as offsets from lo. Looked at a second at
        a time: abs() of the whole recording was a temporary copy as big as it."""
        c = np.asarray(data[lo:hi])
        hit = (c > threshold) | (c < -threshold)
        return np.flatnonzero(hit.any(axis=1) if hit.ndim == 2 else hit)

    first = last = -1
    for lo in range(0, n, SR):
        f = loud(lo, lo + SR)
        if len(f):
            first = lo + int(f[0])
            break
    if first < 0:
        return 0, 0
    for hi in range(n, first, -SR):   # back from the end; stops at `first`, which is loud
        lo = max(first, hi - SR)
        f = loud(lo, hi)
        if len(f):
            last = lo + int(f[-1])
            break
    pad = int(pad_s * SR)
    return max(first - pad, 0), min(last + pad, n)


def trim_silence(data: np.ndarray, threshold: float = 0.002, pad_s: float = 0.05) -> np.ndarray:
    """Cut dead air off both ends of a recording (keeps a tiny pad so it doesn't start abruptly)."""
    a, b = silence_bounds(data, threshold, pad_s)
    return data[a:b]
