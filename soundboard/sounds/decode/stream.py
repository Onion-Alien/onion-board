"""Long sounds play straight from their own file, decoded a second at a time as they play.

Every sound used to be decoded into the cache folder first (cachefiles): about 44 MB for a
four-minute song, ten times its MP3, and a library of 1,000 songs filled 37 GB. Decoding is
far faster than playing (a minute of MP3 in ~70 ms on a fast PC) and libsndfile seeks to
the exact sample, so a long sound (cachelimit.LONG_S and up) whose file libsndfile can open
is read from that file instead, with the changes that can be made on the way (`plan_fx`):
its trim or joined splices, tape speed, EQ and boost. A sound with other changes (effects,
keep-pitch speed, reverse, an AI voice) is still rendered into the cache, from a stream of
its file rather than from a decoded copy of it.

- `Streamed` is what the board holds for such a sound (MainWindow.audio, Engine.play): it
  looks like the (n, 2) float32 array it stands for (len, shape, dtype, slices).
- The audio thread reads it with `frames(a, b)`: only seconds already decoded, never a
  wait. A second that isn't in yet is silence there and is counted (`underruns`). The
  native engine reads the seconds themselves, and a voice waits for one that isn't in
  (obengine.cpp's paged_wait): so every second wanted has to come, silent if it can't.
- One thread (`_Decoder`) keeps a few seconds decoded ahead of every place a stream plays
  (`want`, posted by the engine), a second at a time with a short rest between, and lets
  go of what's far behind. A press decodes the first second where it starts on the
  pressing worker (`warm`, through mapped.warm_soon), so a press starts at once.
- Everything else (an effects render, Edit sound's preview, the cut shares) reads it like
  an array: slices are lazy windows, and turning one into an array decodes it there and
  then on that thread (`read`), never through the audio thread's seconds.

Each decoded second is the same audio whichever way it's reached: a seek restarts the
resampler a little earlier on a point where its input and output line up, and the EQ
half a second earlier, so the samples match a decode from the start (tests check it).
"""
from __future__ import annotations

import contextlib
import errno
import logging
import math
import os
import threading
import time
import weakref
from collections.abc import Generator

import numpy as np
import soundfile as sf
import soxr

from soundboard.sounds.decode.sfread import SoundReader

log = logging.getLogger(__name__)

SR = 48000
F32 = np.float32
PIECE = SR                 # frames per decoded piece: one second
AHEAD_PIECES = 8           # kept decoded ahead of where a stream plays...
BACK_PIECES = 10           # ...and behind it (a short jump back, the dancing mascot)
PRE_S = 0.05               # a resampler restarted mid-way runs this long before it's used
EQ_PRE_S = 0.5             # the EQ's filters, likewise (their memory is longer)
INDEX_STEP_S = 10         # an MP3's seek index is built this much of the song at a time
REST_S = 0.002             # the decoder's rest after each piece: never a burst of work
IDLE_S = 10.0              # nothing read or wanted this long: its pieces and file let go
WARM_KEEP_S = 2.0          # a press's or seek's spot is kept decoded this long, played or not
MAX_SECONDS = 120 * 60     # decoding.MAX_SECONDS: only the first two hours of a file
WHOLE_WARN = 30 * 60 * SR  # reading more than this into memory at once is logged

underruns = 0              # audio-thread reads that found a second not decoded yet (all streams)
_said: set[str] = set()    # array methods a stream was read whole for (Streamed.__getattr__)
# what an array has that a stream doesn't fake by reading it whole: memory layout (asked
# by code that checks whether an array is mapped or contiguous, never meaning to read it)
_NOT_READ = frozenset({"flags", "ctypes", "strides", "data", "itemsize", "offset", "filename"})


# --------------------------------------------------------------------------- files

_info_lock = threading.Lock()
_info: dict[tuple[str, int, int], tuple[int, int] | None] = {}


def file_info(path: str) -> tuple[int, int] | None:
    """(sample rate, frames) of a file libsndfile can open and seek, else None. Kept per
    file (its size and time: a file replaced is asked again)."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    key = (path, st.st_size, st.st_mtime_ns)
    with _info_lock:
        if key in _info:
            return _info[key]
    got = None
    try:
        with sf.SoundFile(path) as f:
            if f.seekable() and f.frames > 0 and f.samplerate > 0:
                got = (int(f.samplerate), int(min(f.frames, MAX_SECONDS * f.samplerate)))
    except Exception:  # noqa: BLE001 - m4a, video, a damaged file: not streamed
        got = None
    with _info_lock:
        if len(_info) > 4096:
            _info.clear()
        _info[key] = got
    return got


def out_len(frames: int, rate: int) -> int:
    """Frames at SR that `frames` at `rate` resample to (soxr's own count)."""
    return frames if rate == SR else int(frames * SR / rate + 0.5)


def _stereo(x: np.ndarray) -> np.ndarray:
    if x.shape[1] == 1:
        return np.repeat(x, 2, axis=1)
    return x[:, :2] if x.shape[1] > 2 else x


def long_enough(meta) -> bool:
    """Is the sound's own file long enough to stream (cachelimit.LONG_S and up) and one
    libsndfile can open and seek?"""
    from soundboard.sounds.storage.cachelimit import LONG_S
    got = file_info(meta.file)
    return got is not None and got[1] / got[0] >= LONG_S


def can_stream(meta) -> bool:
    """Does this sound play straight from its file, with its changes (plan_fx)?"""
    return plan_fx(meta.fx) is not None and long_enough(meta)


# --------------------------------------------------------------------------- the changes

class _Plan:
    """How a stream is made from its file: the file at SR, the parts kept (a trim or
    joined splices, in frames of it), the tape speed's resample, the EQ, the boost."""

    def __init__(self, path: str, rate: int, frames: int, fx: dict | None):
        from engine.dsp import eq, soundfx
        f = soundfx.clean(fx)
        self.path, self.rate, self.frames = path, rate, frames
        self.fxkey = soundfx.key(fx)   # (sharestore keeps its cut shares under it)
        self.src_n = out_len(frames, rate)
        n = self.src_n
        self.parts: list[tuple[int, int, bool, bool]] = []   # (a, b, ramp in, ramp out)
        least = int(soundfx.MIN_TRIM_S * SR)
        if f["joined"]:
            spans = [(min(int(round(a * SR)), n), min(int(round(b * SR)), n))
                     for a, b in f["splices"]]
            spans = [(a, b) for a, b in spans if b - a >= least]
            last = len(spans) - 1
            self.parts = [(a, b, i > 0, i < last) for i, (a, b) in enumerate(spans)]
        else:
            a = min(int(round(f["start"] * SR)), n)
            b = int(round(f["end"] * SR)) if f["end"] else n
            b = min(max(b, a), n)
            if b - a >= least:
                self.parts = [(a, b, False, False)]
        if not self.parts:   # nothing kept: the whole sound, as soundfx.trim gives it
            self.parts = [(0, n, False, False)]
        self.x_n = sum(b - a for a, b, _i, _o in self.parts)
        self.ramp = int(soundfx.JOIN_S * SR)
        ratio = 2.0 ** (f["pitch"] / 12.0) * (f["speed"] if f["tape"] else 1.0)
        self.tape = None
        self.n = self.x_n
        if abs(ratio - 1) >= 1e-4:
            dst = int(round(SR / ratio))
            if dst != SR and self.x_n:
                self.tape = dst
                self.n = soundfx.resampled_len(self.x_n, dst)
        self.sos = eq.design(f["eq"], SR)
        self.gain = (F32(10 ** (f["gain_db"] / 20)) if abs(f["gain_db"]) >= 1e-3 else None)
        self.clip = not soundfx.is_neutral(f)   # a render is clipped to full scale


def plan_fx(fx: dict | None) -> dict | None:
    """The cleaned changes if a stream can make them as it plays, else None (they're
    rendered into the cache instead: effects, keep-pitch speed or pitch, reverse, an AI
    voice, a splice's own settings)."""
    from engine.dsp import soundfx
    f = soundfx.clean(fx)
    if f["voice"] or soundfx._chain(f) or f["live"] or f["reverse"] or any(f["parts"]):
        return None
    ratio = 2.0 ** (f["pitch"] / 12.0) * (f["speed"] if f["tape"] else 1.0)
    if abs(ratio / f["speed"] - 1) >= 1e-3:   # soundfx._speed_pitch would stretch it
        return None
    return f


# --------------------------------------------------------------------------- decoding

def _resample(src: Generator[np.ndarray, None, None], rate: int, dst: int, skip: int, want: int):
    """`src` (pieces at `rate`, read from a point that lines up) resampled to `dst`:
    `skip` frames dropped first, then exactly `want` given (silence if it runs short)."""
    rs = soxr.ResampleStream(rate, dst, 2, dtype="float32", quality="VHQ")
    left = want
    done = False
    while left > 0 and not done:
        x = next(src, None)
        if x is None:
            done = True
            y = rs.resample_chunk(np.zeros((0, 2), F32), last=True)
        else:
            y = rs.resample_chunk(np.ascontiguousarray(x, F32), last=False)
        if skip:
            d = min(skip, len(y))
            y, skip = y[d:], skip - d
        if len(y) > left:
            y = y[:left]
        if len(y):
            left -= len(y)
            yield y
    if left > 0:
        yield np.zeros((left, 2), F32)


def _lined_up(k: int, rate: int, dst: int, pre: int) -> tuple[int, int]:
    """(output frame, input frame) at or before k - pre where a resample from `rate` to
    `dst` lines up exactly: started there it gives what one from the start does."""
    g = math.gcd(rate, dst)
    si, so = rate // g, dst // g
    k0 = max(0, k - pre) // so * so
    return k0, k0 // so * si


class _Reader:
    """A plan's audio from any frame on, read from one open file (its seek index is kept
    while it's open: a seek in an MP3 is ~0.2 ms once the file has been read up to there,
    else libsndfile reads every frame on the way: 0.1-0.25 s to the middle of a 30-minute
    MP3, seconds on a PC short of memory)."""

    def __init__(self, plan: _Plan, playing: bool = False):
        self.plan = plan
        self.playing = playing   # read in big blocks, ahead (sfread.BlockFile)
        self._f: SoundReader | None = None
        self.indexed = False   # (index: its MP3 read through once)
        self._index_at = 0     # ...so far, in the file's frames
        self.shut = False      # (shut_file: the file is being changed, never open it again)

    def close(self):
        self.indexed = False
        self._index_at = 0
        f, self._f = self._f, None
        if f is not None:
            with contextlib.suppress(Exception):
                f.close()

    def _file(self) -> SoundReader:
        if self.shut:
            raise OSError(errno.EBUSY, "its file is being changed", self.plan.path)
        if self._f is None:
            open_ = SoundReader.in_blocks if self.playing else SoundReader
            self._f = open_(self.plan.path)
        return self._f

    def index(self) -> None:
        """The next INDEX_STEP_S of an open MP3 read through (headers only, the GIL let go),
        and back to where it was. Once it's all been read (`indexed`) every seek in it is
        instant: the decoder does this while it's ahead, so a seek far into a long song
        doesn't wait for it then. A step at a time: read in one go, a busy drive took
        longer over the whole file than the seconds decoded ahead lasted, and the song
        went silent."""
        f = self._f
        if f is None or self.indexed:
            return
        if f.format != "MP3" or f.frames < 2:
            self.indexed = True
            return
        at = f.tell()
        # (what's played so far has been read already)
        to = min(max(self._index_at, at) + INDEX_STEP_S * f.samplerate, f.frames - 1)
        try:
            f.seek(to)
        except Exception:
            self.indexed = True   # (only a speed-up: not tried again)
            raise
        finally:
            f.seek(at)
        self._index_at = to
        self.indexed = to >= f.frames - 1

    def _src(self, k: int) -> Generator[np.ndarray, None, None]:
        """The file at SR from frame k to its end (plan.src_n frames in all)."""
        p = self.plan
        f = self._file()
        if p.rate == SR:
            f.seek(min(k, p.frames))
            left = p.src_n - k
            while left > 0:
                x = f.read(frames=min(PIECE, left), dtype="float32", always_2d=True)
                if not len(x):
                    break
                left -= len(x)
                yield _stereo(x)
            if left > 0:   # shorter than its header said
                yield np.zeros((left, 2), F32)
            return
        k0, s = _lined_up(k, p.rate, SR, int(PRE_S * SR))
        f.seek(min(s, p.frames))

        def raw():
            left = p.frames - s
            while left > 0:
                x = f.read(frames=min(p.rate, left), dtype="float32", always_2d=True)
                if not len(x):
                    return
                left -= len(x)
                yield _stereo(x)
        yield from _resample(raw(), p.rate, SR, k - k0, p.src_n - k)

    def _kept(self, j: int) -> Generator[np.ndarray, None, None]:
        """The kept parts back to back (soundfx.trim / join) from frame j of them on."""
        from engine.dsp import bakenative
        p = self.plan
        for a, b, r_in, r_out in p.parts:
            size = b - a
            if j >= size:
                j -= size
                continue
            at, j = j, 0
            left = size - at
            src = self._src(a + at)
            try:
                for x in src:
                    if len(x) > left:
                        x = x[:left]
                    if r_in or r_out:
                        x = np.array(x, F32)   # (a copy: the ramps go on in place)
                        if r_in and at < p.ramp:   # rises from silence over its first JOIN_S
                            k = min(p.ramp - at, len(x))
                            bakenative.ramp(x[:k], p.ramp, at)
                        if r_out and at + len(x) > size - p.ramp:   # falls over its last
                            lo = max(at, size - p.ramp)
                            bakenative.ramp(x[lo - at:], p.ramp, lo - (size - p.ramp),
                                            down=True)
                    at += len(x)
                    left -= len(x)
                    yield x
                    if left <= 0:
                        break
            finally:
                src.close()
            if left > 0:
                yield np.zeros((left, 2), F32)

    def _taped(self, k: int) -> Generator[np.ndarray, None, None]:
        p = self.plan
        if p.tape is None:
            yield from self._kept(k)
            return
        k0, j = _lined_up(k, SR, p.tape, int(PRE_S * p.tape))
        yield from _resample(self._kept(j), SR, p.tape, k - k0, p.n - k)

    def run(self, k: int) -> Generator[np.ndarray, None, None]:
        """The stream from frame k to its end, in pieces of any size."""
        from engine.dsp import bakenative, dsp, nativedsp
        p = self.plan
        k = min(max(int(k), 0), p.n)
        if p.sos is not None and nativedsp.LIB is not None:   # (blocked: without its EQ)
            k0 = max(0, k - int(EQ_PRE_S * SR))
            eq = dsp.SosRun(p.sos)
            skip = k - k0
            src = self._taped(k0)
        else:
            eq, skip, src = None, 0, self._taped(k)
        for x in src:
            if eq is not None:
                x = np.asarray(eq.run(x), dtype=F32)
            if skip:
                d = min(skip, len(x))
                x, skip = x[d:], skip - d
                if not len(x):
                    continue
            if p.gain is not None or p.clip:   # (in C++, on a copy: x may be the file's)
                x = bakenative.scale(np.array(x, F32), mul=p.gain, clip=p.clip)
            yield np.ascontiguousarray(x, dtype=F32)


def _pieces(it: Generator[np.ndarray, None, None], first: int,
            n: int) -> Generator[tuple[int, np.ndarray], None, None]:
    """(index, piece) from piece `first` on, each exactly PIECE frames (the last one up
    to the end, n frames in all)."""
    k = first
    held: list[np.ndarray] = []
    have = 0
    want = min(PIECE, n - k * PIECE)
    for x in it:
        held.append(x)
        have += len(x)
        while want > 0 and have >= want:
            y = np.concatenate(held) if len(held) > 1 else held[0]
            yield k, np.ascontiguousarray(y[:want])
            rest = y[want:]
            held, have = ([rest] if len(rest) else []), len(rest)
            k += 1
            want = min(PIECE, n - k * PIECE)
        if want <= 0:
            return
    if want > 0:
        y = np.concatenate(held + [np.zeros((want - have, 2), F32)])
        yield k, y[:want]


# --------------------------------------------------------------------------- one sound

_cores: weakref.WeakSet[_Core] = weakref.WeakSet()   # every stream there is (shut_file)
_cores_lock = threading.Lock()


def shut_file(path: str) -> None:
    """The file is about to be replaced or moved: every stream of it lets go of it, for
    good. Not only the one the pad plays: Edit's waveform and the sound's levels are read
    through streams of their own, for up to minutes on a slow PC."""
    key = os.path.normcase(os.path.abspath(path))
    with _cores_lock:
        cores = [c for c in _cores if c.file_key == key]
    for c in cores:
        c.shut()


class _Core:
    """One sound's stream: the seconds decoded for playing, where it's played, and the
    file readers (one for playing, one for everything else)."""

    def __init__(self, plan: _Plan, name: str):
        self.plan, self.name, self.n = plan, name, plan.n
        self.file_key = os.path.normcase(os.path.abspath(plan.path))   # (shut_file)
        self.count = max(1, -(-plan.n // PIECE))
        self.pieces: dict[int, np.ndarray] = {}
        # (core, k, piece, old) called as second k comes in (piece) or is let go of (old):
        # the native engine reads the seconds itself (nativeengine.NativeEngine's paged sounds)
        self.listeners: list = []
        self.want: dict[object, tuple[int, bool]] = {}   # who -> (frame, loops)
        self.read_at = -1      # where the audio thread last read (one plain write a block)
        self.used = 0.0        # when it was last read or wanted
        self.warm_spot = (-1, 0.0)   # (frame, when) of the last press or seek
        self.underruns = 0
        self.said_under = 0   # underruns already logged
        self._failed = False
        self._play = _Reader(plan, playing=True)
        self._play_it: Generator[tuple[int, np.ndarray], None, None] | None = None
        self._play_next = -1
        self._play_lock = threading.Lock()
        self._read = _Reader(plan)
        self._read_it: Generator[np.ndarray, None, None] | None = None
        self._read_pos = -1
        self._read_buf = np.zeros((0, 2), F32)
        self._read_lock = threading.Lock()
        self._read_used = 0.0
        with _cores_lock:
            _cores.add(self)

    # ---- the audio thread
    def frames(self, a: int, b: int) -> np.ndarray:
        """Frames a..b (clamped to the sound) from what's decoded; silence where it
        isn't. Never waits."""
        global underruns
        out = np.zeros((max(0, b - a), 2), F32)
        lo, hi = max(a, 0), min(b, self.n)
        self.read_at = hi
        self.used = time.monotonic()
        if lo >= hi:
            return out
        miss = False
        k = lo // PIECE
        while lo < hi:
            end = min(hi, (k + 1) * PIECE)
            p = self.pieces.get(k)
            if p is not None and len(p) >= end - k * PIECE:
                out[lo - a:end - a] = p[lo - k * PIECE:end - k * PIECE]
            else:
                miss = True
            lo, k = end, k + 1
        if miss:
            self.underruns += 1
            underruns += 1
        return out

    # ---- the decoder (and a press's warm)
    def decode(self, k: int) -> None:
        """Decode piece k for playing (if it isn't in), going on from the last one when
        it's the next, else starting again there."""
        if k in self.pieces or not 0 <= k < self.count:
            return
        with self._play_lock:
            if k in self.pieces:
                return
            if self._play.shut:   # its file's let go of: silence, or what plays it waits on
                self._put(k, np.zeros((min(PIECE, self.n - k * PIECE), 2), F32))
                return
            try:
                if self._play_it is None or self._play_next != k:
                    if self._play_it is not None:
                        self._play_it.close()
                    self._play_it = _pieces(self._play.run(k * PIECE), k, self.n)
                got = next(self._play_it, None)
            except Exception:  # noqa: BLE001 - a file gone or damaged: silence, said once
                if not self._failed:
                    self._failed = True
                    log.warning("can't read %s from its file", self.name, exc_info=True)
                self._play_it = None
                self._play.close()
                self._put(k, np.zeros((min(PIECE, self.n - k * PIECE), 2), F32))
                return
            if got is None:
                self._play_it = None
                return
            i, piece = got
            self._put(i, piece)
            self._play_next = i + 1

    def _put(self, k: int, piece: np.ndarray) -> None:
        self.pieces[k] = piece
        self._tell(k, piece, None)

    def _take(self, k: int) -> None:
        old = self.pieces.pop(k, None)
        if old is not None:
            self._tell(k, None, old)

    def _tell(self, k: int, piece, old) -> None:
        for fn in list(self.listeners):
            try:
                fn(self, k, piece, old)
            except Exception:  # noqa: BLE001 - the decoder goes on; that listener's loss
                if "listener" not in _said:
                    _said.add("listener")
                    log.exception("a stream's listener failed")

    def warm(self, frame: int) -> None:
        """A press (or seek) at `frame`: its second decoded now, on this thread, so it
        plays at once; the one after too if it's close."""
        self.used = time.monotonic()
        k = min(max(int(frame), 0), self.n - 1) // PIECE
        self.read_at = k * PIECE
        # kept (and decoded ahead of) until it plays: the audio thread's next read may
        # still be where it was, and what's decoded only for here was let go again
        self.warm_spot = (k * PIECE, self.used)
        self.decode(k)
        if frame - k * PIECE > PIECE // 2:
            self.decode(k + 1)
        _decoder.wake()

    def _spots(self) -> list[tuple[int, bool]]:
        """(frame, loops) of every place it plays or is about to."""
        spots = list(self.want.values())
        loops = any(lp for _f, lp in spots)
        if self.read_at >= 0:
            spots.append((self.read_at, loops))
        frame, at = self.warm_spot
        if frame >= 0 and time.monotonic() - at < WARM_KEEP_S:
            spots.append((frame, loops))
        return spots

    def keep(self) -> set[int]:
        """The pieces wanted now: around every place it plays, wrapping for a loop."""
        out: set[int] = set()
        for frame, loops in self._spots():
            k = min(max(int(frame), 0), self.n) // PIECE
            for i in range(k - BACK_PIECES, k + AHEAD_PIECES + 1):
                if 0 <= i < self.count:
                    out.add(i)
                elif loops and i >= self.count:
                    out.add(i % self.count)
        return out

    def next_job(self) -> tuple[float, int] | None:
        """(how soon it's needed, piece) of the next piece to decode, or None."""
        best = None
        for frame, loops in self._spots():
            k = min(max(int(frame), 0), self.n) // PIECE
            for d in range(AHEAD_PIECES + 1):
                i = k + d
                if i >= self.count:
                    if not loops:
                        break
                    i %= self.count
                if i not in self.pieces:
                    if best is None or d < best[0]:
                        best = (float(d), i)
                    break
        return best

    def tidy(self, now: float) -> None:
        """Let go of pieces nobody's near, and of everything once it's idle."""
        if now - self.used > IDLE_S:
            self.want.clear()
            self.read_at = -1
            for i in list(self.pieces):
                self._take(i)
            with self._play_lock:
                if self._play_it is not None:
                    self._play_it.close()
                self._play_it = None
                self._play.close()
        else:
            keep = self.keep()
            for i in [i for i in self.pieces if i not in keep]:
                self._take(i)
        self.tidy_read(now)

    def tidy_read(self, now: float) -> bool:
        """The plain reads' file let go of once they're idle. True if none is open now."""
        if self._read_lock.acquire(blocking=False):
            try:
                if now - self._read_used > IDLE_S:
                    self._end_read()
                return self._read._f is None
            finally:
                self._read_lock.release()
        return False

    def _end_read(self) -> None:
        """(under _read_lock)"""
        it, self._read_it = self._read_it, None
        if it is not None:
            with contextlib.suppress(Exception):
                it.close()
        self._read.close()
        self._read_buf = np.zeros((0, 2), F32)
        self._read_pos = -1

    def end_read(self) -> None:
        """A caller's done reading it: that file (~1 MB with an MP3's decoder) let go of
        now, not IDLE_S later. What's playing isn't touched."""
        with self._read_lock:
            self._end_read()

    def ahead(self) -> None:
        """Nothing to decode for now: the next of the playing file read in, while the
        seconds decoded ahead still last."""
        with self._play_lock:
            f = self._play._f
            if f is not None:
                f.ahead()

    def index(self) -> None:
        """Nothing to decode for now: a step of the playing file's seek index
        (_Reader.index)."""
        if self._play.indexed or self._play._f is None:
            return
        with self._play_lock:
            try:
                self._play.index()
            except Exception:  # noqa: BLE001 - only a speed-up: seeks still work without it
                log.debug("couldn't index %s", self.name, exc_info=True)

    @property
    def to_index(self) -> bool:
        return self._play._f is not None and not self._play.indexed

    @property
    def busy(self) -> bool:
        return bool(self.pieces) or self._play._f is not None or self._read._f is not None

    def close(self) -> None:
        """Its file let go of now (both readers and what's decoded), so it can be deleted.
        Played or read again after, it opens the file again."""
        self.want.clear()
        self.read_at = -1
        for i in list(self.pieces):
            self._take(i)
        with self._play_lock:
            it, self._play_it = self._play_it, None
            if it is not None:
                with contextlib.suppress(Exception):
                    it.close()
            self._play.close()
        self.end_read()

    def shut(self) -> None:
        """close, for good: whatever still reads it (its waveform or its levels being
        worked out on a thread) stops with an error, rather than open the file again."""
        self._play.shut = self._read.shut = True
        self.close()

    # ---- everything else: a plain read, on the caller's thread
    def read(self, a: int, b: int) -> np.ndarray:
        """Frames a..b as an array, decoded now (from the pieces playing, if they're all
        there). Blocks: never on the audio thread."""
        a, b = max(0, a), min(max(a, b), self.n)
        if b <= a:
            return np.zeros((0, 2), F32)
        if b - a > WHOLE_WARN:
            log.info("reading %.0f min of %s into memory", (b - a) / SR / 60, self.name)
        ks = range(a // PIECE, (b - 1) // PIECE + 1)
        # (shut: those may be the silence that what still plays it gets)
        if not self._read.shut and all(k in self.pieces for k in ks):
            got = [p for p in (self.pieces.get(k) for k in ks) if p is not None]
            if len(got) == len(ks):
                x = np.concatenate(got) if len(got) > 1 else got[0]
                off = ks[0] * PIECE
                return x[a - off:b - off].copy()
        with self._read_lock:
            self._read_used = time.monotonic()
            if self._read._f is None:   # (about to open: closed again once it's idle)
                _decoder.reading(self)
            if self._read_it is None or self._read_pos != a:
                if self._read_it is not None:
                    self._read_it.close()
                self._read_it = self._read.run(a)
                self._read_pos, self._read_buf = a, np.zeros((0, 2), F32)
            parts = [self._read_buf]
            have = len(self._read_buf)
            try:
                while have < b - a:
                    x = next(self._read_it, None)
                    if x is None:
                        break
                    parts.append(x)
                    have += len(x)
            except BaseException:
                self._read_it = None
                self._read.close()
                raise
            x = np.concatenate(parts) if len(parts) > 1 else parts[0]
            out = x[:b - a]
            # A copy: even an empty slice of x would keep the whole read alive.
            self._read_buf = (x[b - a:].copy() if len(x) > b - a
                              else np.zeros((0, 2), F32))
            self._read_pos = b
            if len(out) < b - a:
                out = np.concatenate([out, np.zeros((b - a - len(out), 2), F32)])
            return np.ascontiguousarray(out)


class _Decoder:
    """The one thread that decodes ahead for every stream playing."""

    def __init__(self):
        self.cores: weakref.WeakSet[_Core] = weakref.WeakSet()
        # sounds with a file open for a plain read, maybe never played: theirs is let go
        # of once they're idle too, then they're off the list
        self.readers: weakref.WeakSet[_Core] = weakref.WeakSet()
        self._ev = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def add(self, core: _Core):
        with self._lock:
            self.cores.add(core)

    def reading(self, core: _Core):
        with self._lock:
            self.readers.add(core)
        self.wake()

    def wake(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True,
                                                name="stream-decode")
                self._thread.start()
        self._ev.set()

    def _run(self):
        last_tidy = 0.0
        while True:
            # (no stream left: asleep till the next one wakes it, not 4 times a second)
            with self._lock:
                idle = not self.cores and not self.readers
            self._ev.wait(None if idle else 0.25)
            self._ev.clear()
            while True:
                with self._lock:
                    cores = list(self.cores)
                best = None
                for c in cores:
                    if not c.want and c.read_at < 0:
                        continue
                    job = c.next_job()
                    if job is not None and (best is None or job[0] < best[0]):
                        best = (job[0], c, job[1])
                if best is None:   # every stream is ahead: time to read on in their files,
                    for c in cores:   # and to index them
                        if c.want or c.read_at >= 0:
                            c.ahead()
                    todo = [c for c in cores if (c.want or c.read_at >= 0) and c.to_index]
                    for c in todo[:1]:
                        c.index()
                    more = bool(todo)
                    c = cores = todo = None
                    if not more or time.monotonic() - last_tidy > 0.5:
                        if more:
                            self._ev.set()   # (tidied first, then on with it)
                        break
                    time.sleep(REST_S)
                    continue   # one step, then whatever has to be decoded by now
                try:
                    best[1].decode(best[2])
                except Exception:  # noqa: BLE001 - never let the thread die
                    log.debug("stream decode failed", exc_info=True)
                best = c = cores = None   # (don't keep a sound alive while resting)
                time.sleep(REST_S)
            now = time.monotonic()
            if now - last_tidy > 0.5:
                last_tidy = now
                with self._lock:
                    cores = list(self.cores)
                for c in cores:
                    c.tidy(now)
                    if c.underruns != c.said_under:   # (logged here, never on the audio thread)
                        log.info("stream %s: %d reads found nothing decoded yet (silence)",
                                 c.name, c.underruns - c.said_under)
                        c.said_under = c.underruns
                with self._lock:
                    cores = list(self.readers)
                for c in cores:
                    if c.tidy_read(now):
                        with self._lock:
                            self.readers.discard(c)
                        if c._read._f is not None:   # read again just now: back on it
                            self.reading(c)
                c = cores = None


_decoder = _Decoder()


# --------------------------------------------------------------------------- the array

class Streamed:
    """A long sound read from its file, standing in for its (n, 2) float32 array (see the
    module). A slice is a lazy window onto the same stream; np.asarray() of one decodes
    it on the calling thread. The engine reads it with frames(), which never waits."""

    dtype = np.dtype(F32)
    ndim = 2
    base = None
    is_stream = True

    def __init__(self, core: _Core, a: int = 0, b: int | None = None):
        self._core = core
        self._a = a
        self._b = core.n if b is None else b

    # ---- what it is
    def __len__(self) -> int:
        return self._b - self._a

    @property
    def shape(self) -> tuple[int, int]:
        return (self._b - self._a, 2)

    @property
    def size(self) -> int:
        return (self._b - self._a) * 2

    @property
    def nbytes(self) -> int:
        """What it holds in memory now (its decoded seconds), not what it stands for."""
        return sum(p.nbytes for p in list(self._core.pieces.values()))

    @property
    def path(self) -> str:
        return self._core.plan.path

    @property
    def fxkey(self) -> str:
        return self._core.plan.fxkey

    @property
    def whole(self) -> bool:
        return self._a == 0 and self._b == self._core.n

    def __repr__(self) -> str:
        return f"<Streamed {self._core.name} [{self._a}:{self._b}] of {self._core.n}>"

    # ---- the engine
    def frames(self, a: int, b: int) -> np.ndarray:
        """Frames a..b as float32, from what's decoded; silence outside the sound or where
        it isn't decoded yet. The audio thread's read: never waits, never decodes."""
        n = len(self)
        if 0 <= a and b <= n:
            return self._core.frames(self._a + a, self._a + b)
        out = np.zeros((max(0, b - a), 2), F32)
        lo, hi = max(a, 0), min(b, n)
        if lo < hi:
            out[lo - a:hi - a] = self._core.frames(self._a + lo, self._a + hi)
        return out

    def warm(self, frame: int) -> None:
        """Get it ready to play from `frame` (a press, a seek): that second decoded now,
        on this thread (a worker: mapped.warm_soon)."""
        _decoder.add(self._core)
        self._core.warm(self._a + frame)

    def want(self, who, frame: int, loops: bool = False) -> None:
        """`who` (a voice) plays it at `frame`: keep the seconds ahead of there decoded."""
        core = self._core
        core.used = time.monotonic()
        core.want[who] = (self._a + int(frame), loops and self.whole)
        # a looped part of it goes on at its own start, not the whole stream's
        near = loops and not self.whole and frame + AHEAD_PIECES * PIECE >= len(self)
        if near:
            core.want[(who, "start")] = (self._a, False)
        else:
            core.want.pop((who, "start"), None)
        _decoder.add(core)
        _decoder.wake()

    def done(self, who) -> None:
        self._core.want.pop(who, None)
        self._core.want.pop((who, "start"), None)

    @property
    def underruns(self) -> int:
        return self._core.underruns

    def end_read(self) -> None:
        """Done reading it for now (see _Core.end_read)."""
        self._core.end_read()

    def close(self) -> None:
        """Its file let go of now (every slice of the same stream too): see _Core.close."""
        self._core.close()

    # ---- an array, for everything else
    def read(self, a: int = 0, b: int | None = None) -> np.ndarray:
        """Frames a..b of it as a float32 array, decoded now. Blocks."""
        b = len(self) if b is None else min(b, len(self))
        return self._core.read(self._a + a, self._a + b)

    def __array__(self, dtype=None, copy=None):
        x = self.read()
        return x if dtype is None else x.astype(dtype, copy=False)

    def astype(self, dtype, copy: bool = True) -> np.ndarray:
        return self.read().astype(dtype, copy=False)

    def copy(self) -> np.ndarray:
        return self.read()

    # anything else an array has (x.mean(), x * 2): of the audio read in, so a use
    # that hasn't been taught about streams still gets the right answer (said once)
    def __getattr__(self, name: str):
        if name.startswith("_") or name in _NOT_READ or not hasattr(np.ndarray, name):
            raise AttributeError(name)
        if name not in _said:
            _said.add(name)
            log.info("a stream was read whole for .%s", name)
        return getattr(self.read(), name)

    def _op(name: str):  # noqa: N805  # pyright: ignore[reportGeneralTypeIssues]  # makes the methods below
        def op(self, *a):
            return getattr(self.read(), name)(*a)
        op.__name__ = name
        return op

    __mul__ = _op("__mul__")
    __rmul__ = _op("__rmul__")
    __truediv__ = _op("__truediv__")
    __add__ = _op("__add__")
    __radd__ = _op("__radd__")
    __sub__ = _op("__sub__")
    __rsub__ = _op("__rsub__")
    __neg__ = _op("__neg__")
    del _op

    def _index(self, key):
        n = len(self)
        if isinstance(key, slice):
            a, b, step = key.indices(n)
            if step == 1:
                return Streamed(self._core, self._a + a, self._a + max(a, b))
            return self.read()[key]
        if isinstance(key, (int, np.integer)):
            i = int(key) + (n if key < 0 else 0)
            if not 0 <= i < n:
                raise IndexError(key)
            return self.read(i, i + 1)[0]
        idx = np.asarray(key)
        if idx.dtype == bool:
            return self.read()[idx]
        idx = np.where(idx < 0, idx + n, idx).astype(np.int64)
        if idx.size == 0:
            return np.zeros(idx.shape + (2,), F32)
        if idx.min() < 0 or idx.max() >= n:
            raise IndexError("index out of range")
        lo, hi = int(idx.min()), int(idx.max()) + 1
        return self.read(lo, hi)[idx - lo]

    def __getitem__(self, key):
        if isinstance(key, tuple):
            if not key:
                return self
            x = self._index(key[0])
            if isinstance(x, Streamed):
                x = x.read()
            rest = key[1:]
            if x.ndim == 1:   # one row
                return x[rest]
            lead = (slice(None),) * (x.ndim - 1)   # rows (or a gather's shape), then channels
            return x[lead + rest]
        return self._index(key)


def open_stream(meta, fx: dict | None = None, original: bool = False) -> Streamed | None:
    """A Streamed for a sound (with `fx`, its own by default; `original`: as imported, no
    changes), or None if it can't be streamed (too short, a file libsndfile can't open,
    or changes a stream can't make)."""
    got = file_info(meta.file)
    if got is None:
        return None
    fx = None if original else (meta.fx if fx is None else fx)
    if plan_fx(fx) is None:
        return None
    rate, frames = got
    core = _Core(_Plan(meta.file, rate, frames, fx), getattr(meta, "name", "") or meta.file)
    return Streamed(core)


def open_file(path: str, name: str = "") -> Streamed | None:
    """A Streamed of a file that isn't a sound of the library (a saved clip, a recording
    not saved yet), or None if it's short or libsndfile can't seek in it: then read it in."""
    from soundboard.sounds.storage.cachelimit import LONG_S
    got = file_info(path)
    if got is None or got[1] / got[0] < LONG_S:
        return None
    return Streamed(_Core(_Plan(path, *got, None), name or path))


def is_stream(a) -> bool:
    return isinstance(a, Streamed)
