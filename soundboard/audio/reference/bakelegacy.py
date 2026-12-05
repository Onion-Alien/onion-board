"""soundfx's sound baking as it was in numpy, kept as the reference the C++ steps are
tested against (tests/test_bake.py): the keep-pitch stretch (phase vocoder), the
splices' ramps and volume lines, the effects' tail trim, the gain and the clip. The app
never imports this (tests/test_reference_mix.py checks).

Copied unchanged from soundboard/audio/soundfx.py, but for two things: the settings
helpers (clean, in_place, part_line, _chain, ...) come from soundfx, and the voice
effects run through soundfx._run_block, as the app runs them (the effects aren't what
this compares)."""
# ruff: noqa
from __future__ import annotations

import itertools
import logging

import numpy as np
import soxr

from soundboard.audio import dsp, eq, livefx, volumeline
from soundboard import voicefx
from soundboard.audio.engine import SR
from soundboard.audio.soundfx import (AI_COST, BLOCK, CHUNK, FX_COST, F32, JOIN_S, MIN_TRIM_S,
                                      PART_FX, TAIL_S, _Broken, _chain, _make_effect,
                                      _run_block, clean, is_neutral)

log = logging.getLogger(__name__)


def _say(x: np.ndarray, voice: dict, cancel=None, progress=None) -> np.ndarray:
    """(n, 2) audio in the voice's AI voice (as float32, both channels the same: a
    voice is mono). Unchanged if the AI voice can't be used here (logged), or when
    `cancel()` stopped it (the caller sees cancel() too and gives up)."""
    ai = voice.get("ai")
    if not ai or not len(x):
        return x
    from soundboard.speech import soundvoice
    f = x.astype(F32) * F32(1 / 32767.0) if x.dtype == np.int16 else x.astype(F32)
    try:
        y = soundvoice.render(f.mean(axis=1), SR, ai["id"], ai.get("pitch", 0.0),
                              cancel=cancel or (lambda: False), progress=progress)
    except soundvoice.Unavailable as e:
        if cancel is None or not cancel():
            log.warning("AI voice %r left out of a sound: %s", ai.get("id"), e)
        return x
    return np.repeat(y[:, None], 2, axis=1)



def trim(x: np.ndarray, fx: dict | None) -> np.ndarray:
    """The part of (n, 2) audio at SR that the trim keeps (all of it if untrimmed), or
    its joined splices back to back. Splices with settings of their own that aren't
    joined play where they are, in the trim, the rest of it as it is (in_place)."""
    f = clean(fx)
    if f["joined"]:
        return join(x, f["splices"], f["parts"])
    if any(f["parts"]):
        spans, parts = in_place(f, len(x) / SR)
        return join(x, spans, parts)
    a = min(int(round(f["start"] * SR)), len(x))
    b = int(round(f["end"] * SR)) if f["end"] else len(x)
    b = min(max(b, a), len(x))
    if b - a < int(MIN_TRIM_S * SR):   # a trim past the end of this sound: ignore it
        return x
    return x[a:b]


def own(y: np.ndarray, part: dict, scale: float) -> np.ndarray:
    """A splice's float32 audio (`scale` = full volume) with its own settings: its
    effects (no longer than its speed makes it: a tail would move what comes after),
    volume and fades."""
    f = clean({k: part[k] for k in PART_FX if k in part})
    if not is_neutral(f):
        n = max(1, int(round(len(y) / f["speed"])))
        y = render(y / F32(scale), f)[:n] * F32(scale)
    vol = float(part.get("volume", 1.0))
    if abs(vol - 1.0) >= 1e-3:
        y = y * F32(vol)
    # its volume line (or the one its fades and their levels make)
    line = part_line(part)
    if line:
        env = volumeline.gain(line, np.arange(len(y)) / SR, len(y) / SR)
        y = y * env[:, None]
    return y


def part_line(part: dict) -> list[list[float]]:
    """A splice's volume line ([]: flat at full): its own, or its fades' (older
    settings: fade_in / fade_out and the four levels)."""
    if part.get("line"):
        return volumeline.clean(part["line"])
    return volumeline.clean(volumeline.from_fades(
        float(part.get("fade_in", 0.0)), float(part.get("fade_out", 0.0)),
        (float(part.get("fade_in_from", 0.0)), float(part.get("fade_in_to", 1.0)),
         float(part.get("fade_out_from", 1.0)), float(part.get("fade_out_to", 0.0)))))


def in_place(f: dict, length: float) -> tuple[list[list[float]], list[dict]]:
    """Cleaned settings `f` of a `length`-second sound whose splices aren't joined, as the
    parts that play, in file order, with each one's own settings: what the trim keeps,
    cut where the splices are, so a splice's effects are heard when the sound plays
    through it and nowhere else. Splices that overlap: the earlier one keeps the overlap."""
    end = f["end"] if 0 < f["end"] <= length else length
    at = min(max(f["start"], 0.0), end)
    spans: list[list[float]] = []
    parts: list[dict] = []
    own_fx = f["parts"]
    for a, b, i in sorted((a, b, i) for i, (a, b) in enumerate(f["splices"])):
        a, b = max(a, at), min(b, end)
        if b - a < MIN_TRIM_S:
            continue
        if a - at >= MIN_TRIM_S:
            spans.append([at, a])
            parts.append({})
        else:   # (too little before it to play on its own: it goes with this one)
            a = at
        spans.append([a, b])
        parts.append(own_fx[i] if i < len(own_fx) else {})
        at = b
    if end - at >= MIN_TRIM_S or not spans:
        spans.append([at, end])
        parts.append({})
    else:
        spans[-1][1] = end
    return spans, parts


def join(x: np.ndarray, splices: list[list[float]],
         own_fx: list[dict] | None = None) -> np.ndarray:
    """The parts of (n, 2) audio at SR, back to back in the order given, each with its
    own settings (`own_fx`: soundfx's "parts", see own) and ramped in and out over
    JOIN_S where it meets another (a cut mid-wave clicks). The ends of the whole stay
    as cut, like a trim's. All of it if no part falls in the sound."""
    parts = []
    scale = 32767.0 if x.dtype == np.int16 else 1.0
    for i, (a, b) in enumerate(splices):
        a, b = min(int(round(a * SR)), len(x)), min(int(round(b * SR)), len(x))
        if b - a >= int(MIN_TRIM_S * SR):
            part = own_fx[i] if own_fx and i < len(own_fx) else {}
            parts.append(own(x[a:b].astype(F32), part, scale) if part else x[a:b])
    if not parts:
        return x
    if len(parts) == 1:
        y = parts[0]
        if x.dtype == np.int16 and y.dtype != np.int16:
            return np.round(np.clip(y, -32768, 32767)).astype(np.int16)
        return y
    ramp = np.linspace(0.0, 1.0, int(JOIN_S * SR), endpoint=False, dtype=F32)[:, None]
    n = len(ramp)
    out = []
    for i, part in enumerate(parts):
        y = part.astype(F32) if part.dtype != F32 else part.copy()
        if i:
            y[:n] *= ramp[:len(y)]
        if i < len(parts) - 1:
            y[-n:] *= ramp[::-1][-len(y[-n:]):]
        out.append(y)
    y = np.concatenate(out)
    if x.dtype == np.int16:   # (a splice's own boost can go past full scale)
        return np.round(np.clip(y, -32768, 32767)).astype(np.int16)
    return y



def _pieces(x: np.ndarray):
    """(n, 2) int16 or float audio as float32 pieces (int16 scaled to [-1, 1])."""
    chunk = CHUNK
    for i in range(0, len(x), chunk):
        y = x[i:i + chunk]
        yield y.astype(F32) * F32(1 / 32767.0) if y.dtype == np.int16 else y.astype(F32)


def _exactly(pieces, n: int):
    """The pieces cut (or padded with silence) to n frames in all."""
    left = n
    for p in pieces:
        if left <= 0:
            return
        if len(p) > left:
            p = p[:left]
        left -= len(p)
        yield p
    if left > 0:
        yield np.zeros((left, 2), F32)


def _rechunk(pieces, size: int):
    """The same audio in pieces of exactly `size` frames (the last one shorter)."""
    held: list[np.ndarray] = []
    have = 0
    for p in pieces:
        held.append(p)
        have += len(p)
        if have < size:
            continue
        x = np.concatenate(held) if len(held) > 1 else held[0]
        cut = have - have % size
        for i in range(0, cut, size):
            yield x[i:i + size]
        held = [x[cut:]] if cut < have else []
        have -= cut
    if have:
        yield np.concatenate(held) if len(held) > 1 else held[0]


class _Window:
    """A stream of pieces read as [pad zeros, x, pad zeros] (n frames of x), one range
    at a time, never going back: what's before a range's start is dropped."""

    def __init__(self, pieces, n: int, pad: int):
        self._it = self._padded(pieces, n, np.zeros((pad, 2), F32))
        self._buf = np.zeros((0, 2), F32)
        self._at = 0           # padded position of _buf[0]

    @staticmethod
    def _padded(pieces, n, z):
        yield z
        yield from _exactly(pieces, n)
        yield z

    def get(self, a: int, b: int) -> np.ndarray:
        if a > self._at:
            self._buf = self._buf[a - self._at:]
            self._at = a
        held, end = [self._buf], self._at + len(self._buf)
        while end < b:
            p = next(self._it)
            held.append(p)
            end += len(p)
        if len(held) > 1:
            self._buf = np.concatenate(held)
        return self._buf[:b - self._at]


def _stretch(pieces, n: int, factor: float, n_fft: int = 2048, hop: int = 512,
             chunk: int = 64):
    """stretch() of the n frames the pieces hold, given out in pieces as they're done."""
    out_len = int(round(n * factor))
    ha = hop / factor                        # analysis hop (fractional)
    win = np.hanning(n_fft + 1)[:-1].astype(F32)
    src = _Window(pieces, n, n_fft)
    n_frames = int(np.ceil((n + n_fft) / ha)) + 1
    starts = np.minimum(np.round(np.arange(n_frames) * ha).astype(np.int64), n + n_fft)
    lead = int(round(n_fft * factor))         # the zero padding, stretched
    sent = 0
    # overlap-add accumulators for one chunk of frames plus the overlap it leaves;
    # acc[0] is output-timeline position `base` (output frame 0 is `lead`)
    acc = np.zeros((chunk * hop + n_fft, 2), np.float64)
    wacc = np.zeros(chunk * hop + n_fft, np.float64)
    bins = np.arange(n_fft // 2 + 1)
    omega = 2 * np.pi * bins / n_fft         # expected phase advance per sample
    idx = np.arange(n_fft)
    win2 = win.astype(np.float64) ** 2
    prev_ang = None
    prev_phase = None
    prev_start = 0
    for c0 in range(0, n_frames, chunk):
        st = starts[c0:c0 + chunk]
        k = len(st)
        span = src.get(int(st[0]), int(st[-1]) + n_fft)
        frames = span[(st - st[0])[:, None] + idx]         # (k, n_fft, 2)
        spec = np.fft.rfft(frames * win[None, :, None], axis=1)
        mid = spec[..., 0] + spec[..., 1]
        ang = np.angle(mid)
        mag = np.abs(spec)
        # true hop between consecutive frames (the rounding makes it vary by a sample)
        d = np.diff(np.concatenate([[prev_start], st])).astype(np.float64)
        pa = np.vstack([ang[:1] if prev_ang is None else prev_ang[None], ang[:-1]])
        dphi = ang - pa - omega[None] * d[:, None]
        dphi = (dphi + np.pi) % (2 * np.pi) - np.pi
        inst = omega[None] + dphi / np.maximum(d, 1)[:, None]
        adv = inst * hop
        if prev_phase is None:
            adv[0] = ang[0]                                # first frame keeps its phase
            base = 0.0
        else:
            base = prev_phase
        phase = base + np.cumsum(adv, axis=0)
        # identity phase locking: bins follow their nearest peak's rotation
        mm = np.abs(mid)
        peak = np.zeros_like(mm, dtype=bool)
        peak[:, 1:-1] = (mm[:, 1:-1] >= mm[:, :-2]) & (mm[:, 1:-1] > mm[:, 2:])
        peak[:, 0] = peak[:, -1] = True
        ar = np.broadcast_to(bins, mm.shape)
        left = np.maximum.accumulate(np.where(peak, ar, 0), axis=1)
        right = np.where(peak, ar, bins[-1] + n_fft)[:, ::-1]
        right = np.minimum.accumulate(right, axis=1)[:, ::-1]
        right = np.minimum(right, bins[-1])
        near = np.where((ar - left) <= (right - ar), left, right)
        rows = np.arange(k)[:, None]
        locked = phase[rows, near] + ang - ang[rows, near]
        rot = np.exp(1j * locked)[..., None]
        out = np.fft.irfft(mag * rot, n=n_fft, axis=1) * win[None, :, None]
        for j in range(k):
            o = j * hop
            acc[o:o + n_fft] += out[j]
            wacc[o:o + n_fft] += win2
        prev_ang, prev_phase, prev_start = ang[-1], phase[-1], st[-1]
        # everything before the next frame's start is final: normalise and give it out
        base = c0 * hop
        done = k * hop if c0 + k < n_frames else k * hop + n_fft
        w = wacc[:done]
        w[w < 1e-3] = 1.0
        a, b = max(base, lead), min(base + done, lead + out_len)
        if a < b:
            yield (acc[a - base:b - base] / w[a - base:b - base, None]).astype(F32)
            sent += b - a
        keep = len(acc) - done
        acc[:keep] = acc[done:].copy()
        acc[keep:] = 0.0
        wacc[:keep] = wacc[done:].copy()
        wacc[keep:] = 0.0
    if sent < out_len:
        yield np.zeros((out_len - sent, 2), F32)


def stretch(x: np.ndarray, factor: float, n_fft: int = 2048, hop: int = 512,
            chunk: int = 64) -> np.ndarray:
    """Make (n, 2) float32 audio `factor` times longer without changing its pitch.

    Phase vocoder with identity phase locking (each bin keeps its phase relation
    to the nearest spectral peak), which keeps it from sounding washed out. The
    phase is taken from the mid (L+R) signal and shared by both channels, so the
    stereo image doesn't smear. Frames are processed `chunk` at a time, and each
    stretch of the overlap-add is given out as soon as no later frame can reach it
    (_stretch), so memory beyond the output itself stays bounded on long sounds."""
    n = len(x)
    if n == 0 or abs(factor - 1.0) < 1e-3:
        return np.ascontiguousarray(x, dtype=F32)
    return np.concatenate(list(_stretch(_pieces(x), n, factor, n_fft, hop, chunk)))



def _resampled(pieces, dst: int):
    """engine.resample(x, SR, dst) of the pieces' audio, in pieces (the same samples:
    soxr's stream gives exactly what its one-call resample does)."""
    rs = soxr.ResampleStream(SR, dst, 2, dtype="float32", quality="VHQ")
    for p in pieces:
        y = rs.resample_chunk(np.ascontiguousarray(p), last=False)
        if len(y):
            yield y
    y = rs.resample_chunk(np.zeros((0, 2), F32), last=True)
    if len(y):
        yield y


def resampled_len(n: int, dst: int) -> int:
    """How many frames soxr makes of n at SR resampled to dst (its own rounding)."""
    return int(n * dst / SR + 0.5)


def _speed_pitch(pieces, n: int, speed: float, semitones: float, tape: bool):
    """(pieces, frames) of change_speed_pitch."""
    ratio = 2.0 ** (semitones / 12.0) * (speed if tape else 1.0)   # pitch ratio
    if abs(ratio - 1) >= 1e-4:
        dst = int(round(SR / ratio))
        if dst != SR and n:
            pieces, n = _resampled(pieces, dst), resampled_len(n, dst)
    # after the resample the sound is len/ratio long; it must end up len/speed long
    factor = ratio / speed
    if abs(factor - 1) >= 1e-3 and n:
        pieces, n = _stretch(pieces, n, factor), int(round(n * factor))
    return pieces, n


def change_speed_pitch(x: np.ndarray, speed: float, semitones: float,
                       tape: bool = False) -> np.ndarray:
    """Speed and pitch at SR. With `tape`, speed also shifts the pitch (and
    `semitones` adds to that)."""
    pieces, _n = _speed_pitch(_pieces(x), len(x), speed, semitones, tape)
    parts = list(pieces)
    return np.concatenate(parts) if parts else np.zeros((0, 2), F32)



def _effects(pieces, fx: dict, skip: set):
    """The active voice effects over the pieces, then TAIL_S more for their tails,
    trimmed back to where it falls silent. Raises _Broken when one fails (the caller
    starts over with it in `skip`): what was already given out can't be taken back."""
    spec = _chain(fx)
    if not spec and not fx["live"]:
        yield from pieces
        return
    stages = [(livefx.LiveFx(SR, st), st) for st in fx["live"]]
    chain = []
    for kind, t, cfg in spec:
        cls = voicefx.REGISTRY[t]
        inst = []
        for c in range(2):          # voice effects are mono: one instance per channel
            e = None
            if (kind, c) not in skip:
                try:
                    e = _make_effect(cls, cfg)
                except Exception:  # noqa: BLE001 - a module effect that can't even start
                    log.exception("sound effect %r failed to start; skipped", kind)
            inst.append(e)
        chain.append((kind, inst))
    length = [0, None]               # frames of the sound so far, its length once known

    def counted():
        for p in pieces:
            length[0] += len(p)
            yield p
        length[1] = length[0]

    tail_n = int(TAIL_S * SR)
    at = 0
    tail = []
    for x in _rechunk(itertools.chain(counted(), [np.zeros((tail_n, 2), F32)]), CHUNK):
        for t, inst in chain:
            chans = []
            for c, e in enumerate(inst):
                col = np.ascontiguousarray(x[:, c])
                if e is None:
                    chans.append(col)
                    continue
                parts = []
                for i in range(0, len(col), BLOCK):
                    blk = col[i:i + BLOCK]
                    try:
                        yb = np.asarray(_run_block(e, blk), dtype=F32)
                        if yb.shape != blk.shape or not np.all(np.isfinite(yb)):
                            raise ValueError(f"returned {yb.shape} / non-finite audio")
                    except Exception:  # noqa: BLE001 - a broken module effect is skipped
                        log.exception("sound effect %r failed; skipped", t)
                        raise _Broken(t, c) from None
                    parts.append(yb)
                chans.append(np.concatenate(parts))
            x = np.stack(chans, 1)
        for lf, st in stages:   # Live controls' effects, in blocks as on the sounds bus
            x = np.concatenate([lf.process(np.ascontiguousarray(x[i:i + BLOCK]), st)
                                for i in range(0, len(x), BLOCK)]) if len(x) else x
        # the sound itself goes on; what's past its end is the tail, held to be trimmed
        end = length[1]
        main = len(x) if end is None else max(0, min(len(x), end - at))
        if main:
            yield x[:main]
        if main < len(x):
            tail.append(x[main:])
        at += len(x)
    x = np.concatenate(tail) if tail else np.zeros((0, 2), F32)
    # trim the tail back to where it falls silent: below 1e-3, or to the level the
    # effects settle at once the sound is over (the Radio's static never stops, and
    # would otherwise keep the whole TAIL_S pad). Decaying tails end well below
    # 1e-3 inside the pad, so for them the threshold stays at 1e-3.
    lvl = np.max(np.abs(x), axis=1)
    floor = float(lvl[-int(0.25 * SR):].max()) if len(lvl) else 0.0
    thr = max(1e-3, 2.0 * floor)
    loud = np.flatnonzero(lvl > thr)
    end = int(loud[-1]) + 1 if len(loud) else 0
    if thr > 1e-3 and end < len(x):   # cut into a noise bed: fade it out, no click
        k = min(int(0.02 * SR), len(x) - end)
        x[end:end + k] *= np.linspace(1, 0, k, dtype=F32)[:, None]
        end += k
    if end:
        yield x[:end]



def _render_pieces(data: np.ndarray, f: dict, skip: set, cancel=None, progress=None):
    """The rendered sound in float32 pieces, clipped, not reversed (f: cleaned).
    progress(frac) now and then, 0..1 over the whole render."""
    ai = AI_COST if (f["voice"] or {}).get("ai") else 0.0
    share = ai / (ai + FX_COST)
    said = None   # the AI voice's part of the bar
    if progress is not None and ai:
        said = lambda k, progress=progress: progress(share * k)  # noqa: E731
    x = _say(trim(data, f), f["voice"], cancel, said)
    pieces, n = _speed_pitch(_pieces(x), len(x), f["speed"], f["pitch"], f["tape"])
    sos = eq.design(f["eq"], SR)
    if sos is not None:
        e = dsp.SosRun(sos)
        pieces = (e.run(p) for p in pieces)
    pieces = _effects(pieces, f, skip)
    g = F32(10 ** (f["gain_db"] / 20)) if abs(f["gain_db"]) >= 1e-3 else None
    done = 0
    for p in pieces:
        if progress is not None:
            done += len(p)
            progress(share + (1 - share) * min(1.0, done / max(1, n)))
        yield np.clip(p * g if g is not None else p, -1.0, 1.0)


def render_into(data: np.ndarray, fx: dict | None, start, put, cancel=None,
                progress=None) -> None:
    """Render a sound piece by piece: start() before the first piece (and again, to
    begin from scratch, if a voice effect fails partway and is left out), then
    put(piece) for each (m, 2) float32 piece, clipped to [-1, 1]. Reverse is left to
    the caller: it needs the end first. cancel(): asked by the AI voice, which is one
    long step (put() is where the caller gives up); progress(frac): see _render_pieces."""
    f = clean(fx)
    skip: set = set()
    while True:
        start()
        try:
            for p in _render_pieces(data, f, skip, cancel, progress):
                put(p)
            return
        except _Broken as b:
            skip.add((b.kind, b.chan))


def render(data: np.ndarray, fx: dict | None) -> np.ndarray:
    """The sound with its effects applied: (n, 2) int16 or float32 at SR in,
    (m, 2) float32 at SR out, clipped to [-1, 1]. Slow for long sounds (the
    stretch): call it off the UI thread. All of it is in memory: a long sound's
    render goes straight into its cache file instead (library.render_cached)."""
    f = clean(fx)
    if is_neutral(f):
        x = trim(data, f)
        return x.astype(F32) * F32(1 / 32767.0) if x.dtype == np.int16 else x.astype(F32)
    parts: list[np.ndarray] = []
    render_into(data, f, parts.clear, parts.append)
    x = np.concatenate(parts) if parts else np.zeros((0, 2), F32)
    if f["reverse"]:
        x = x[::-1]
    return np.ascontiguousarray(x, dtype=F32)


