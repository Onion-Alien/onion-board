"""Shrink sounds I already have: re-save the library's own files at the picked Sound
quality, when that makes them clearly smaller (decoding.shrinks).

Only files the library keeps itself (files.owns) are touched, never a file linked from
the PC. Each file is written anew beside the old one first, read back to check it plays
the whole sound, and only then swapped in; the old file goes to the Windows Recycle
Bin. A sound keeps its id, name, tags, volume, trim and effects: they are kept in the
settings by id, and the decoded cache is keyed by id too. A file whose name changes
(Song.wav becomes Song.mp3) is pointed at through `repoint`, before the old one goes.

`find()` lists what would shrink and about how much room that frees; `Shrinker` does it
on a background thread, with progress and Cancel. Cancel stops between two pieces of a
file: that file stays as it was and its half-written copy is deleted.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from engine.playback.engine import SR
from soundboard.sounds.decode import decoding
from soundboard.sounds.soundfiles import files, origintag, sourceinfo
from soundboard.sounds import paths
from soundboard.sounds.config import SoundMeta
from soundboard.sounds.saving import _replace
from soundboard.sounds.decode.sfread import SoundReader
from soundboard.win import recyclebin

log = logging.getLogger("soundboard.sounds.storage.shrink")

TMP_TAG = ".shrinking"   # "Song.shrinking.mp3": the new file while it's written
# the new file must be this close to the old one's length, or it isn't swapped in
# (an MP3 may gain or lose a few milliseconds of padding at its ends)
LENGTH_SLACK_S = 0.1


@dataclass
class Candidate:
    """One library file that would come out clearly smaller, and the sounds using it."""
    file: Path
    ids: list[str]
    size: int          # bytes now
    seconds: float
    estimate: int      # about this many bytes after

    @property
    def saves(self) -> int:
        return max(0, self.size - self.estimate)


@dataclass
class Outcome:
    shrunk: int = 0                 # files re-saved
    saved: int = 0                  # bytes freed (sizes before minus after)
    failed: list[tuple[str, str]] = field(default_factory=list)   # (file, why: for the log)
    cancelled: bool = False


def _setting(quality: str | None) -> tuple[float, str, int]:
    """The MP3 setting to save at: `quality` (an online.quality.MP3_QUALITIES key), or
    the picked Sound quality's for None."""
    from soundboard.online.network import quality as q
    return q.MP3_QUALITIES[quality] if quality in q.MP3_QUALITIES else decoding._mp3_setting()


def _estimate(seconds: float, quality: str | None = None) -> int:
    return int(seconds * _setting(quality)[2] * 1000 / 8)


def _shrinks(p: Path, quality: str | None) -> bool:
    """`p` comes out clearly smaller at `quality` (None: decoding.shrinks, the picked
    Sound quality's rule)."""
    if quality is None:
        return decoding.shrinks(p)
    if not decoding._CAN_MP3:
        return False
    try:
        secs = sf.info(str(p)).duration
        size = p.stat().st_size
    except Exception:  # noqa: BLE001  (not one libsndfile reads: kept as it is)
        return False
    return secs > 0 and size * 8 / secs / 1000 > _setting(quality)[2] * decoding.SHRINK_OVER


def find(sounds: Iterable[SoundMeta], quality: str | None = None) -> list[Candidate]:
    """The library's own files that the picked Sound quality (or `quality`, an
    MP3_QUALITIES key: the "Your library is full" pop-up's small MP3) would save clearly
    smaller, biggest saving first. A file two sounds share is listed once. Reads file
    headers only (call off the UI thread for a big library)."""
    by_file: dict[str, Candidate] = {}
    for m in sounds:
        p = Path(m.file) if m.file else None
        if p is None or not files.owns(p):
            continue
        key = os.path.normcase(str(p))
        if key in by_file:
            by_file[key].ids.append(m.id)
            continue
        if TMP_TAG in p.stem or not paths.readable_file(p) or not _shrinks(p, quality):
            continue
        try:
            secs = sf.info(str(p)).duration
            size = p.stat().st_size
        except Exception:  # noqa: BLE001 - shrinks() just read it: gone since
            continue
        by_file[key] = Candidate(p, [m.id], size, secs, _estimate(secs, quality))
    return sorted(by_file.values(), key=lambda c: c.saves, reverse=True)


def room_saved(cands: Iterable[Candidate]) -> int:
    """About how many bytes shrinking `cands` frees."""
    return sum(c.saves for c in cands)


def repoint_sounds(sounds: Iterable[SoundMeta], old: str, new: str) -> None:
    """Point every sound that used `old` at `new` (a `repoint` for Shrinker)."""
    key = os.path.normcase(old)
    for m in sounds:
        if m.file and os.path.normcase(m.file) == key:
            m.file = new


def drop_leftovers() -> int:
    """Half-written new files an earlier run left (the app closed mid-shrink): deleted.
    Their old files were never touched. Returns how many."""
    gone = 0
    try:
        left = list(paths.SOUNDS_DIR.rglob(f"*{TMP_TAG}.mp3"))
    except OSError:
        return 0
    for p in left:
        try:
            p.unlink()
            gone += 1
        except OSError:
            log.debug("couldn't delete %s", p, exc_info=True)
    return gone


class Cancelled(Exception):
    pass


def _stereo(x: np.ndarray) -> np.ndarray:
    if x.shape[1] == 1:
        return np.repeat(x, 2, axis=1)
    return x[:, :2] if x.shape[1] > 2 else x


def _encode(src: Path, dest: Path, stop: threading.Event,
            step: Callable[[float], None], quality: str | None = None) -> int:
    """Write `src` to `dest` as an MP3 at `quality` (None: the picked one), a second at
    a time. Returns the frames written (at SR). `step(seconds)` after each piece."""
    level, mode, _kbps = _setting(quality)
    written = 0
    with SoundReader(str(src)) as f:
        rate = f.samplerate
        rs = soxr.ResampleStream(rate, SR, 2, dtype="float32", quality="VHQ") \
            if rate != SR else None
        with sf.SoundFile(str(dest), "w", SR, 2, format="MP3", compression_level=level,
                          bitrate_mode=mode) as out:
            while True:
                if stop.is_set():
                    raise Cancelled
                x = f.read(frames=rate, dtype="float32", always_2d=True)
                last = len(x) < rate
                y = _stereo(x) if len(x) else np.zeros((0, 2), np.float32)
                if rs is not None:
                    y = rs.resample_chunk(np.ascontiguousarray(y), last=last)
                if len(y):
                    out.write(y)
                    written += len(y)
                step(len(x) / rate)
                if last:
                    break
    return written


def _plays(dest: Path, frames: int) -> bool:
    """The new file reads back, all of it, at about the length it should be."""
    try:
        with sf.SoundFile(str(dest)) as f:
            got = 0
            while True:
                x = f.read(frames=f.samplerate * 4, dtype="float32", always_2d=True)
                if not len(x):
                    break
                got += len(x)
            n = got if f.samplerate == SR else int(got * SR / f.samplerate)
    except Exception:  # noqa: BLE001
        log.warning("the shrunk %s doesn't read back", dest, exc_info=True)
        return False
    return abs(n - frames) <= LENGTH_SLACK_S * SR


def _to_bin(p: Path) -> bool:
    """The old file to the Recycle Bin. Tests without one (USE_RECYCLE_BIN off) delete
    it; a real PC where the bin won't take it keeps it (and the sound isn't shrunk)."""
    if not files.USE_RECYCLE_BIN:
        try:
            p.unlink()
            return True
        except OSError:
            return False
    return recyclebin.to_bin(p)


class Shrinker:
    """Re-saves `cands` on a background thread.

    `repoint(old, new)` is called (from that thread) when a file gets a new name, once
    the new file is in place and before the old one goes to the bin: it must point the
    sounds at the new file (repoint_sounds) and save the settings before it returns.
    `progress(fraction)` is called from that thread as it goes, `done(outcome)` once at
    the end (cancelled or not). `quality`: as find()'s, the same one it was given.
    `hold(ids)` is asked from that thread before a file is worked on, and `free(ids)` told
    after: its sounds don't play in between. False from hold (something else is changing
    that file): it's left alone."""

    def __init__(self, cands: list[Candidate], repoint: Callable[[str, str], None],
                 progress: Callable[[float], None] | None = None,
                 done: Callable[[Outcome], None] | None = None,
                 quality: str | None = None,
                 hold: Callable[[list[str]], bool] | None = None,
                 free: Callable[[list[str]], None] | None = None):
        self.hold = hold or (lambda ids: True)
        self.free = free or (lambda ids: None)
        self.cands = list(cands)
        self.quality = quality
        self.repoint = repoint
        self.progress = progress or (lambda f: None)
        self.done = done or (lambda o: None)
        self.outcome = Outcome()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, daemon=True, name="shrink-library")
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()

    def wait(self, timeout: float | None = None) -> bool:
        """True once the thread has finished."""
        if self._thread is not None:
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True

    def run(self) -> Outcome:
        total = sum(c.seconds for c in self.cands) or 1.0
        spent = 0.0

        def step(secs: float) -> None:
            nonlocal spent
            spent += secs
            self.progress(min(1.0, spent / total))

        try:
            for c in self.cands:
                if self._stop.is_set():
                    self.outcome.cancelled = True
                    break
                before = spent
                held = False
                try:
                    held = self.hold(c.ids)
                    if not held:
                        raise OSError("its file is being changed already")
                    self._one(c, step)
                except Cancelled:
                    self.outcome.cancelled = True
                    break
                except Exception as e:  # noqa: BLE001 - one file never stops the rest
                    log.warning("couldn't shrink %s", c.file, exc_info=True)
                    self.outcome.failed.append((str(c.file), str(e) or type(e).__name__))
                finally:
                    if held:
                        self.free(c.ids)
                spent = before + c.seconds
                self.progress(min(1.0, spent / total))
        finally:
            self.done(self.outcome)
        return self.outcome

    def _one(self, c: Candidate, step: Callable[[float], None]) -> None:
        old = c.file
        if not old.is_file():
            raise FileNotFoundError(str(old))
        size = old.stat().st_size
        tmp = old.with_name(f"{old.stem}{TMP_TAG}.mp3")
        try:
            frames = _encode(old, tmp, self._stop, step, self.quality)
            if not _plays(tmp, frames):
                raise RuntimeError("the new file doesn't play back whole")
            origintag.carry(old, tmp)
            new_size = tmp.stat().st_size
            if new_size >= size:
                raise RuntimeError("it didn't come out smaller")
            if old.suffix.lower() == ".mp3":
                # same name: the old file to the bin, then the new one in its place (a
                # sound playing it keeps it open: then the bin refuses and nothing changes)
                if not _to_bin(old):
                    raise OSError("the old file couldn't go to the Recycle Bin (in use?)")
                _replace(tmp, old, 10)   # (a scanner reading the new file; the old is gone)
                target = old
            else:
                # Song.wav -> Song.mp3 ("Song (2).mp3" when that's taken): the new file
                # in place and the sounds pointed at it before the old one goes, so no
                # sound is ever without a file
                target = files.new_file(old.stem, ".mp3", files._folder_of(old), note=False)
                try:
                    _replace(tmp, target, 10)
                except BaseException:
                    files.discard(target)
                    raise
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if target != old:
            self.repoint(str(old), str(target))
            side = sourceinfo.sidecar(old)
            if side.is_file():
                try:
                    side.replace(sourceinfo.sidecar(target))
                except OSError:
                    log.info("couldn't move %s", side, exc_info=True)
            if not _to_bin(old):   # its sounds already play the new file: only room lost
                log.warning("shrunk %s, but the old file couldn't go to the Recycle Bin", old)
                self.outcome.failed.append((str(old), "old file kept"))
                self.outcome.shrunk += 1
                return
        self.outcome.shrunk += 1
        self.outcome.saved += size - new_size
