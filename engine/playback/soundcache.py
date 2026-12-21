"""The engine's sound cache: each sound's copy at a device's rate (resampled once,
off the audio thread) and its destination low-cut shares, kept while the sound lives.

A mixin Engine inherits: the fields live on the engine, as they did, and `prepare`
reads its open outputs and rates. Nothing here runs on an audio callback; play()
takes a ready copy (`_cached`) or asks for one on a thread (`_resample_soon`).
"""
from __future__ import annotations

import collections
import functools
import logging
import threading
import weakref
from typing import TYPE_CHECKING
from collections import OrderedDict

import numpy as np
import soxr

from soundboard.core.runtime import pollthread
from engine.mic import destination
from engine.playback import sharestore
from engine.playback import mapped
from engine.playback.engineparts import I16_SCALE, SR

# the engine's logger, as before the move (log lines and filters keep their name)
log = logging.getLogger("engine.playback.engine")

SHARES_WAIT_S = 0.2   # a press on a sound not read in yet waits this long for its cut shares
CACHE_BUDGET = 192 << 20               # bytes of resampled copies kept for non-48 kHz devices


def resample(data: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or not len(data):
        return data
    return np.ascontiguousarray(soxr.resample(data, src, dst, quality="VHQ"), dtype=np.float32)


STREAM_SPOTS = 32   # a stream's cut shares: this many ~170 ms spots (each one a seek)


def _stream_shares(data, rate: int) -> dict:
    """destination.cut_shares of a stream from STREAM_SPOTS spread-out spots, read in
    order, rather than its 128 (within ~2e-5 of them on songs, a quarter of the reads)."""
    n = 8192 if rate >= 32000 else 4096
    k = len(data) // n
    if k < 1:
        return destination.cut_shares(data.read(), rate)
    starts = np.linspace(0, k - 1, min(k, STREAM_SPOTS)).astype(np.int64) * n
    try:
        spots = np.concatenate([data.read(int(a), int(a) + n) for a in starts])
    finally:
        data.end_read()   # (a big board's load does this for every long song in turn)
    return destination.cut_shares(spots, rate)


# One thread kept for every engine's copies made on a press (_resample_soon), not a new
# one each time: the press is on the UI or hotkey thread, and Thread.start waits there
# until the new thread runs (core.pollthread: 10 s to 2 min on a PC short of memory)
_resampler = pollthread.PollThread("resample")


def _resample_next(ref: weakref.ref) -> None:
    """The oldest copy asked of the engine `ref`. Holds the engine only weakly and no
    audio once it's done: a preview's audio must be freed when its voice ends."""
    eng = ref()
    if eng is None:   # gone, and its jobs with it
        return
    sid, data, rate, src_rate = eng._resample_jobs.popleft()
    key = (sid.split(":")[0], rate)
    try:
        eng.data_for(sid, data, rate, src_rate)
    except Exception:  # noqa: BLE001 - the next press reads the source again
        log.debug("resampling %s failed", sid, exc_info=True)
    finally:
        data = None
        with eng._cache_lock:
            eng._resampling.discard(key)


def _shares_next(ref: weakref.ref, sid: str, held: list, src_rate: int, key) -> None:
    """A sound's cut shares, asked by _shares_soon. Holds the engine only weakly, and
    the sound (in `held`) only until they're in: a song's mapped file left open by the
    job can't be replaced on Windows (its effects baked again)."""
    data = held.pop()
    eng = ref()
    if eng is None:
        return
    try:
        eng.cut_shares(sid, data, src_rate, wait=True)
    except Exception:  # noqa: BLE001 - the next press tries again
        log.debug("cut shares of %s failed", sid, exc_info=True)
    finally:
        data = None
        with eng._cache_lock:
            done = eng._share_jobs.pop(key, None)
        if done is not None:
            done.set()


class SoundCache:
    """Resampled copies and cut shares of the sounds (see the module)."""

    if TYPE_CHECKING:   # the engine's own (Engine.__init__, the audio path), used here
        rates: dict[str, int]

        def active_outputs(self) -> set: ...

    def _init_cache(self):
        """The cache's fields (Engine.__init__ calls this)."""
        # (sid, rate) -> (weak ref to the source array, resampled copy); LRU, bounded by
        # CACHE_BUDGET. The source is held weakly, here and in _shares: the library keeps
        # its sounds alive, while a preview's or a link's audio is only held by its voice
        # and must be freed when that ends (an effects preview of a song is ~70 MB)
        self._cache: OrderedDict[tuple[str, int], tuple[weakref.ref, np.ndarray]] = OrderedDict()
        self._cache_bytes = 0
        self._cache_lock = threading.Lock()
        self._resampling: set[tuple[str, int]] = set()   # cache keys being made on a thread
        self._resample_jobs: collections.deque = collections.deque()   # ...not started yet
        # sid -> (source array, src rate, destination.cut_shares): worked out once per
        # sound (at load, by prepare), not on every press
        self._shares: dict[str, tuple[weakref.ref, int, dict]] = {}
        # sid -> set once its shares are in: being worked out on a thread (_shares_soon)
        self._share_jobs: dict[str, threading.Event] = {}
        # a source array died: its entries get dropped on the next _sweep. The weakref
        # callback only appends here: it can fire on any thread, even one holding
        # _cache_lock, so it mustn't take a lock itself
        self._dead: list[None] = []
        # sid -> times forget() was called: a prepare still running when its sound is
        # removed mustn't put the audio back afterwards (it'd hold a mapped cache file
        # open, so the file couldn't be deleted until the app closed)
        self._forgets: dict[str, int] = {}

    # ----------------------------------------------------------------- sample cache
    def data_for(self, sid: str, data: np.ndarray, rate: int, src_rate: int = SR) -> np.ndarray:
        """Audio for `sid` at `rate`, resampled once and cached. A long sound read from
        its file isn't copied (it'd be all of it in RAM): it's read at the rate instead."""
        if rate == src_rate or mapped.is_stream(data):
            return data
        key = (sid.split(":")[0], rate)   # "abc:preview" shares abc's cache
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
        # the cache holds a reference to the source array and compares identity with
        # `is`: comparing id() alone could match a *new* array that happens to be
        # allocated at a freed one's address (e.g. successive test recordings)
        if hit and hit[0]() is data:
            return hit[1]
        self._sweep()
        gen = self._forgets.get(key[0], 0)
        if data.dtype == np.int16:   # library audio: resample in float, keep the copy compact
            f = data.astype(np.float32)   # in place from here: a song's float copy is
            f *= I16_SCALE                # ~70 MB, and each temporary would be another
            out = resample(f, src_rate, rate)
            del f
            if not out.flags.writeable:
                out = out.copy()
            if len(out) and float(np.max(np.abs(out))) > 1.0:   # resampling overshot
                from soundboard.sounds.library import _under_full_scale  # (it imports us)
                out = _under_full_scale(out)
            out *= 32767.0
            np.rint(out, out=out)
            np.clip(out, -32768, 32767, out=out)
            out = out.astype(np.int16)
        else:
            out = resample(data, src_rate, rate)
        with self._cache_lock:
            if self._forgets.get(key[0], 0) != gen:
                return out   # forgotten meanwhile: use it, don't keep it
            old = self._cache.pop(key, None)
            if old is not None:
                self._cache_bytes -= old[1].nbytes
            self._cache[key] = (self._ref(data), out)
            self._cache_bytes += out.nbytes
            while self._cache_bytes > CACHE_BUDGET and len(self._cache) > 1:
                _, (_, dropped) = self._cache.popitem(last=False)
                self._cache_bytes -= dropped.nbytes
        return out

    def _cached(self, sid: str, data: np.ndarray, rate: int, src_rate: int) -> np.ndarray | None:
        """data_for's answer if it's ready without any work, else None."""
        if rate == src_rate:
            return data
        with self._cache_lock:
            hit = self._cache.get((sid.split(":")[0], rate))
        return hit[1] if hit and hit[0]() is data else None

    def _resample_soon(self, sid: str, data: np.ndarray, rate: int, src_rate: int):
        """Make data_for's copy on a thread (once per sound and rate at a time)."""
        key = (sid.split(":")[0], rate)
        with self._cache_lock:
            if key in self._resampling:
                return
            self._resampling.add(key)

        self._resample_jobs.append((sid, data, rate, src_rate))
        _resampler.run(functools.partial(_resample_next, weakref.ref(self)))

    def cut_shares(self, sid: str, data: np.ndarray, src_rate: int = SR,
                   wait: bool = False) -> dict:
        """destination.cut_shares of a sound, worked out once (~12 ms for a song). A long
        sound read from its file or mapped: kept on disk (sharestore); worked out on a thread
        if they aren't, unless `wait` (a load's worker): {} meanwhile (no make-up). Any sound
        whose shares a thread is working out now gets {} too, not a second go here: that
        would read all of it on the pressing thread."""
        key = sid.split(":")[0]
        hit = self._shares.get(key)
        if hit is not None and hit[0]() is data and hit[1] == src_rate:
            return hit[2]
        if not wait and key in self._share_jobs:
            return {}
        self._sweep()
        gen = self._forgets.get(key, 0)
        if mapped.is_stream(data):
            shares = sharestore.lookup_stream(key, data, src_rate)
            if shares is None:
                if not wait:
                    self._shares_soon(sid, data, src_rate)
                    return {}
                shares = _stream_shares(data, src_rate)
                sharestore.remember_stream(key, data, src_rate, shares)
        else:
            shares = sharestore.lookup(data, src_rate)   # a long song's, from the last start
            if shares is None and not wait and mapped.is_mapped(data):
                # a song on disk: working them out reads it, and on the pressing thread
                # (the window's) a disk waking up or a PC short of memory froze it for
                # 10-30 s. The worker reads it; a press waits SHARES_WAIT_S at most, as
                # prepare() does, then plays without the make-up once.
                self._shares_soon(sid, data, src_rate).wait(SHARES_WAIT_S)
                hit = self._shares.get(key)
                return hit[2] if hit is not None and hit[0]() is data else {}
        if shares is None:
            shares = destination.cut_shares(data, src_rate)
            if self._forgets.get(key, 0) == gen:   # (else its file may be another's now)
                sharestore.remember(data, src_rate, shares)   # (nothing unless mapped)
        with self._cache_lock:
            if self._forgets.get(key, 0) == gen:   # not forgotten meanwhile
                self._shares[key] = (self._ref(data), src_rate, shares)
        return shares

    def _shares_soon(self, sid: str, data, src_rate: int) -> threading.Event:
        """cut_shares(wait=True) on the kept resample thread, once per sound at a time.
        The event is set once they're in."""
        key = sid.split(":")[0]
        with self._cache_lock:
            done = self._share_jobs.get(key)
            if done is not None:
                return done
            done = self._share_jobs[key] = threading.Event()
        _resampler.run(functools.partial(_shares_next, weakref.ref(self), sid, [data],
                                         src_rate, key))
        return done

    def _ref(self, data: np.ndarray) -> weakref.ref:
        dead = self._dead   # not self: the ref mustn't keep the engine alive
        return weakref.ref(data, lambda _r: dead.append(None))

    def _sweep(self):
        """Drop the cache and shares entries whose source array is gone."""
        if not self._dead:
            return
        with self._cache_lock:
            self._dead.clear()
            for k in [k for k, v in self._shares.items() if v[0]() is None]:
                del self._shares[k]
            for k in [k for k, v in self._cache.items() if v[0]() is None]:
                self._cache_bytes -= self._cache.pop(k)[1].nbytes

    def prepare(self, sid: str, data: np.ndarray, pressed: bool = False):
        """Pre-resample for the currently open outputs (call off the UI thread), as
        long as the copies fit in CACHE_BUDGET. Past it, each new copy would only push
        out an earlier one: a big board on a 44.1 kHz headset resampled every song at
        every start and threw most of them away. Those are made when pressed instead
        (play reads the source at the device's rate meanwhile).
        Long sounds on disk (mapped) aren't copied here at all: a copy reads the whole
        file and keeps it in RAM, which undoes mapping it (8 songs cost 242 MB and
        1.8 s at every start on a 44.1 kHz headset). Their copy is made on first press.
        pressed: someone is waiting to hear it. A sound on disk then waits SHARES_WAIT_S
        at most for its cut shares: they read the whole file, and on a busy drive a
        17-second sound took 5 s to start. Past that it plays without the make-up once."""
        if pressed and mapped.is_mapped(data):
            self._shares_soon(sid, data, SR).wait(SHARES_WAIT_S)
            return
        # (a stream's are worked out on a thread: each spot is a seek in its file, ~0.7 s
        # a song on a slow PC, and a board's load would wait for every one of them)
        self.cut_shares(sid, data, wait=not mapped.is_stream(data))
        if mapped.on_disk(data):
            return
        for o in self.active_outputs():
            rate = self.rates[o]
            if not self.copy_plays(rate):
                continue
            if self._cached(sid, data, rate, SR) is None:
                need = data.nbytes * rate / SR
                if self._cache_bytes + need > CACHE_BUDGET:
                    continue
            self.data_for(sid, data, rate)

    def copy_plays(self, rate: int) -> bool:
        """A copy at an output's `rate` is ever played. The native engine plays every sound
        at its own 48 kHz (its device does the rest), so a copy at another rate would only
        sit in RAM: up to CACHE_BUDGET of them with a 44.1 kHz headset."""
        from engine.playback import nativeengine
        return rate == nativeengine.RATE

    def release_cached_audio(self):
        """Free copies for retired output rates and sources that are gone.

        Keep copies at the open devices' rates so the next play still uses the
        same resampler output. Existing voices hold their own arrays.
        """
        self._sweep()
        rates = {self.rates.get(output) for output in self.active_outputs()}
        with self._cache_lock:
            for key in [key for key in self._cache if key[1] not in rates]:
                self._cache_bytes -= self._cache.pop(key)[1].nbytes

    def forget(self, sid: str):
        with self._cache_lock:
            for s in (sid, sid + "~fx"):   # and its effects preview
                self._forgets[s] = self._forgets.get(s, 0) + 1
                self._shares.pop(s, None)
                for k in [k for k in self._cache if k[0] == s]:
                    self._cache_bytes -= self._cache.pop(k)[1].nbytes
