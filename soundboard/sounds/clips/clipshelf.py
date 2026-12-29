"""The Apps tab's saved clips: what the clip editor's Save keeps, as a list under
the cards (soundboard.features.apps.clipshelf) to play, rename, send, or add to your Sounds.

Each clip is a FLAC in CLIPS_DIR with a row in its index.json (id, name, file,
where it came from, its length, creation and last-use times). Deleting one takes
it out of the index (Undo puts it back); automatic cleanup frees its file after
Undo expires, and other unreferenced files go the next time the list is read.
Audio is (n, 2) float32 at engine.SR, as everywhere."""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
import weakref
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import ClassVar

import numpy as np
import soundfile as sf

from soundboard.sounds import library, saving
from soundboard.sounds.decode import stream
from engine.playback import mapped
from engine.playback.engine import SR

log = logging.getLogger(__name__)

KEEP_DAYS = 7
DAY = 24 * 60 * 60


PEAKS = 48   # bars in a clip's waveform picture
PEAKS_AT_ONCE = 10 * SR   # frames of a clip looked at (or written) at a time

# A clip can still be being written when its tab is switched off and on again, and the new
# tab reads the same folder. So a folder's lists share a lock, a finished clip goes in the
# newest one, and a new list leaves the files being written alone.
_locks: dict[Path, threading.RLock] = {}   # a folder's index.json -> its lists' lock
_newest: weakref.WeakValueDictionary[Path, Shelf] = weakref.WeakValueDictionary()
_writing: set[str] = set()   # names of the files being written now
_copied: set[str] = set()    # ...and of the copied clip, pasted from its file (hold_copied)


def hold_copied(clip: Clip | None):
    """This clip is the copied one now (None: something else is): its file stays till the
    next start, even if the clip is deleted, so it can still be pasted."""
    _copied.clear()
    if clip is not None:
        _copied.add(clip.file)


def clips_dir(folder: str = "clips") -> Path:
    return library.APP_DIR / folder


def newest(kind: type[Clip]) -> Shelf:
    """The folder's list in use now, or one read from disk while no tab has it."""
    return _newest.get(clips_dir(kind.folder) / "index.json") or Shelf(kind)


def peaks_of(data: np.ndarray, n: int = PEAKS) -> list[float]:
    """A clip's waveform picture: n loudness bars from 0 to 1 (the loudest is 1),
    small enough to keep in the index."""
    if not len(data):
        return []
    # A piece at a time (`data` can be a stream of a file), split as np.array_split does.
    # abs() of it all was a copy as big as the clip: 5 s and 1.4 GB for an hour
    size, more = divmod(len(data), n)
    ends = [i * size + min(i, more) for i in range(n + 1)]
    tops = [[max(x.max(), -x.min()) for i in range(a, b, PEAKS_AT_ONCE)
             if len(x := np.asarray(data[i:min(i + PEAKS_AT_ONCE, b)], np.float32))]
            for a, b in zip(ends, ends[1:])]
    bars = np.array([max(t, default=0.0) for t in tops])
    top = float(bars.max())
    if top <= 1e-6:
        return [0.0] * n
    return [round(float(v), 2) for v in (bars / top) ** 0.7]   # quiet parts stay visible


@dataclass
class Clip:
    id: str
    name: str
    file: str            # the FLAC's name inside its folder
    src: str = ""        # the program it was cut from
    seconds: float = 0.0
    made: float = 0.0    # time.time()
    last_used: float = 0.0
    peaks: list[float] = field(default_factory=list)   # its waveform picture (peaks_of)
    folder: ClassVar[str] = "clips"   # where its kind lives (not saved in the index)

    @property
    def path(self) -> Path:
        return clips_dir(self.folder) / self.file

    def source(self) -> np.ndarray:
        """The clip to play or save from: a long one is read from its file as it's used
        (library.open_long), a short one is read in (audio)."""
        got = library.open_long(self.path)
        return self.audio() if got is None else got

    def audio(self) -> np.ndarray:
        """All of it in memory: 23 MB a minute."""
        data, sr = sf.read(str(self.path), dtype="float32", always_2d=True)
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        if sr != SR:   # only if someone dropped their own file in: resample roughly
            n = int(len(data) * SR / sr)
            x = np.linspace(0, len(data) - 1, n)
            data = np.stack([np.interp(x, np.arange(len(data)), data[:, c]) for c in (0, 1)],
                            1).astype(np.float32)
        return np.ascontiguousarray(data[:, :2])


class VoiceClip(Clip):
    """The Voice tab's recordings: the same list, a folder of their own."""
    folder: ClassVar[str] = "voice-clips"


class Shelf:
    """The saved clips, newest first. `kind`: Clip (the Apps tab's) or VoiceClip."""

    def __init__(self, kind: type[Clip] = Clip):
        self.kind = kind
        self.clips: list[Clip] = []
        self._lock = _locks.setdefault(self._index(), threading.RLock())
        self._dirty = False
        self.pruned = False   # prune_missing dropped some since the UI last looked
        self.on_added: Callable[[Clip], object] | None = None   # told of each new clip
        with self._lock:
            self.load()
            _newest[self._index()] = self

    def _index(self) -> Path:
        return clips_dir(self.kind.folder) / "index.json"

    def load(self):
        self.clips = []
        try:
            rows = json.loads(self._index().read_text("utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            # a damaged list: kept aside, and the clips found again from their files
            # (taken as empty, the next save named only new clips and the next start
            # deleted every earlier recording)
            log.warning("saved clips list unreadable: %s", e)
            self._set_aside()
            self._rebuild()
            return
        known = {f.name for f in Clip.__dataclass_fields__.values()}
        damaged = not isinstance(rows, list)
        for r in rows if isinstance(rows, list) else []:
            if not (isinstance(r, dict) and r.get("id") and isinstance(r.get("file"), str)
                    and Path(r["file"]).name == r["file"]):
                damaged = True
                continue
            try:
                c = self.kind(**{k: v for k, v in r.items() if k in known})
                c.name = str(c.name)
                c.seconds = float(c.seconds)
            except (TypeError, ValueError):
                damaged = True
                continue
            if not (isinstance(c.peaks, list)
                    and all(isinstance(v, (int, float)) for v in c.peaks)):
                c.peaks = []   # a damaged picture: drawn again from the audio
            if c.path.is_file():
                # Earlier versions did not track activity. Give their clips a
                # full retention period rather than guessing when they were used.
                now = time.time()
                for attr in ("made", "last_used"):
                    value = getattr(c, attr)
                    if (not isinstance(value, (int, float))
                            or not math.isfinite(value) or value <= 0):
                        setattr(c, attr, now)
                        self._dirty = True
                self.clips.append(c)
        if damaged:   # a row couldn't be read: its file may still be someone's clip
            self._rebuild(keep=self.clips)
        else:
            self._tidy()

    def _set_aside(self):
        try:
            self._index().replace(self._index().with_name(
                f"index.json.broken-{time.strftime('%Y%m%d-%H%M%S')}"))
        except OSError:
            pass

    def _rebuild(self, keep: list[Clip] | None = None):
        """Clips for the FLACs no row names, newest first after `keep`: nothing on disk is
        dropped because the list was damaged."""
        self.clips = list(keep or [])
        named = {c.file for c in self.clips}
        now = time.time()
        found = []
        try:
            files = [f for f in clips_dir(self.kind.folder).glob("*.flac")
                     if f.name not in named and f.is_file()]
        except OSError:
            files = []
        for f in files:
            try:
                seconds = float(sf.info(str(f)).duration)
                made = f.stat().st_mtime
            except Exception:  # noqa: BLE001 - an unreadable file stays on disk, unlisted
                continue
            found.append(self.kind(id=uuid.uuid4().hex[:10], name="Clip", file=f.name,
                                   seconds=seconds, made=made, last_used=now))
        found.sort(key=lambda c: c.made, reverse=True)
        self.clips += found
        self._dirty = True

    def _tidy(self):
        """Files no clip points at (deleted ones, from an earlier run) go, and ones a
        crash left half written."""
        keep = {c.file for c in self.clips} | _writing | _copied
        folder = clips_dir(self.kind.folder)
        try:
            for f in (*folder.glob("*.flac"), *folder.glob("*.part")):
                if f.name not in keep:
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    def save(self):
        with self._lock:
            d = clips_dir(self.kind.folder)
            d.mkdir(parents=True, exist_ok=True)
            # durable: a list cut short by a power cut lost clips (see load)
            library.atomic_write_text(self._index(),
                                      json.dumps([asdict(c) for c in self.clips], indent=1))
            self._dirty = False

    def add(self, data: np.ndarray, name: str, src: str = "", made: float = 0.0) -> Clip:
        """Write a clip and put it in the list (the folder's newest one). Takes about 16 s
        for an hour of sound on a fast PC, so the app only does it on a worker
        (features.apps.clipsaving). Raises if it can't; nothing is left behind then."""
        d = clips_dir(self.kind.folder)
        d.mkdir(parents=True, exist_ok=True)
        cid = uuid.uuid4().hex[:10]
        now = time.time()
        c = self.kind(id=cid, name=name.strip()[:60] or "Clip", file=f"{cid}.flac", src=src,
                 seconds=len(data) / SR, made=made or now, last_used=now, peaks=peaks_of(data))
        part = c.path.with_suffix(".part")
        _writing.add(part.name)
        try:
            with open(part, "wb") as f:
                if mapped.is_stream(data):   # a long recording, still in its own file
                    with sf.SoundFile(f, "w", SR, 2, format="FLAC", subtype="PCM_16") as out:
                        for i in range(0, len(data), PEAKS_AT_ONCE):
                            out.write(np.asarray(data[i:i + PEAKS_AT_ONCE]))
                else:
                    sf.write(f, np.asarray(data, np.float32), SR, format="FLAC",
                             subtype="PCM_16")
                f.flush()
                os.fsync(f.fileno())   # (here, not while the list is locked below)
            with self._lock:
                saving.retry_locked(lambda: part.replace(c.path))
                shelf = _newest.get(self._index(), self)
                shelf.clips.insert(0, c)
                try:
                    shelf.save()
                except BaseException:
                    shelf.clips.remove(c)
                    raise
        except BaseException:
            for f in (part, c.path):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    log.warning("could not remove a clip that wasn't saved")
            raise
        finally:
            _writing.discard(part.name)
        if shelf.on_added is not None:
            shelf.on_added(c)
        return c

    def fill_peaks(self, limit: int = 50) -> int:
        """Waveform pictures for clips saved before there were any (newest first, at
        most `limit` a call). Runs on a worker: reads their audio. Kept in memory; the
        next save writes them. Returns how many it drew."""
        done = 0
        for c in self.snapshot():
            if done >= limit:
                break
            if c.peaks:
                continue
            try:
                peaks = peaks_of(c.source())
            except Exception as e:  # noqa: BLE001 - a missing or damaged file: no picture
                log.debug("no waveform for clip %s: %s", c.file, e)
                peaks = [0.0] * PEAKS
            with self._lock:
                c.peaks = peaks
                self._dirty = True
            done += 1
        return done

    def get(self, cid: str) -> Clip | None:
        with self._lock:
            return next((c for c in self.clips if c.id == cid), None)

    def snapshot(self) -> list[Clip]:
        with self._lock:
            return list(self.clips)

    def touch(self, cid: str):
        """Activity stays in memory; periodic maintenance writes it off the UI thread."""
        with self._lock:
            c = self.get(cid)
            if c is not None:
                c.last_used = time.time()
                self._dirty = True

    def maintain(self, keep_forever: bool = False, active: str | None = None,
                 now: float | None = None) -> list[tuple[int, Clip]]:
        """Expire inactive clips and flush activity. Called on a worker by the UI.

        Files remain until cleanup Undo expires, so they can be brought back.
        A currently playing clip is never interrupted.
        """
        now = time.time() if now is None else now
        with self._lock:
            self.prune_missing()
            gone = [(i, c) for i, c in enumerate(self.clips)
                    if not keep_forever and c.id != active and now - c.last_used >= KEEP_DAYS * DAY]
            if gone:
                ids = {c.id for _i, c in gone}
                before = self.clips
                self.clips = [c for c in self.clips if c.id not in ids]
                try:
                    self.save()
                except OSError:
                    self.clips = before
                    raise
            elif self._dirty:
                self.save()
            return gone

    def prune_missing(self) -> bool:
        """Clips whose file was deleted outside the app leave the list (no Undo:
        there's nothing to bring back). True if any did."""
        with self._lock:
            kept = [c for c in self.clips if c.path.is_file()]
            if len(kept) == len(self.clips):
                return False
            self.clips = kept
            self._dirty = True
            self.pruned = True
            return True

    def rename(self, cid: str, name: str) -> bool:
        with self._lock:
            c, name = self.get(cid), name.strip()[:60]
            if c is None or not name or name == c.name:
                return False
            c.name = name
            self.touch(cid)
            self.save()
            return True

    def remove(self, cid: str) -> tuple[int, Clip] | None:
        """Off the list (its file stays until the next start, for Undo)."""
        gone = self.remove_many({cid})
        return gone[0] if gone else None

    def remove_many(self, ids: set[str]) -> list[tuple[int, Clip]]:
        with self._lock:
            gone = [(i, c) for i, c in enumerate(self.clips) if c.id in ids]
            if not gone:
                return []
            self.clips = [c for c in self.clips if c.id not in ids]
            self.save()
            return gone

    def restore(self, at: int, c: Clip):
        self.restore_many([(at, c)])

    def restore_many(self, gone: list[tuple[int, Clip]]):
        with self._lock:
            ids = {c.id for c in self.clips}
            for at, c in sorted(gone, key=lambda pair: pair[0]):
                if c.id not in ids and c.path.is_file():
                    self.clips.insert(min(at, len(self.clips)), c)
                    c.last_used = time.time()
                    ids.add(c.id)
            self.save()

    def discard_files(self, gone: list[tuple[int, Clip]]):
        """After the cleanup Undo expires, free files that are still unreferenced."""
        with self._lock:
            keep = {c.file for c in self.clips} | _copied
            for _at, c in gone:
                if c.file not in keep:
                    stream.shut_file(str(c.path))   # (played a moment ago: still open)
                    try:
                        c.path.unlink(missing_ok=True)
                    except OSError:
                        log.warning("could not remove expired clip file")
