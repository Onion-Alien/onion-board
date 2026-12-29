"""destination.cut_shares of the long sounds, kept on disk between starts.

Working them out takes ~17 ms per 3-minute song and reads 4 MB spread over its mapped
cache file, for every song at every start (100 songs: ~1.7 s of CPU and ~400 MB of
page-ins). They only change when the cache file does, so they're saved next to the
cache files, keyed by the file's name, size and modified time (an effects re-bake
writes a new file). Only mapped sounds use it: a short sound in RAM costs ~3 ms.

An older app ignores the file; a missing or broken one just means working them out.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

import numpy as np

from engine.playback import mapped
from engine.mic import destination

log = logging.getLogger(__name__)

NAME = "cut-shares.json"
SAVE_AFTER_S = 2.0   # one write for a whole load, not one per song
VERSION = 1          # bump if cut_shares changes how it measures

_lock = threading.Lock()
_writing = threading.Lock()   # one save at a time, each with the newest table
_dirs: dict[str, dict] = {}   # cache folder -> {file name: [size, mtime_ns, rate, shares]}
_changed: set[str] = set()     # the folders to write at the next save
_timer: threading.Timer | None = None


def _file_of(a: np.ndarray) -> str | None:
    """The file a mapped array lives in, or None: numpy's own mapping, or the one
    mapped.load() makes on Windows (a _View)."""
    b: object = a
    while b is not None:
        if isinstance(b, (np.memmap, mapped._View)):
            return b.filename
        b = getattr(b, "base", None)
    return None


def _table(folder: str) -> dict:
    t = _dirs.get(folder)
    if t is None:
        t = {}
        try:
            with open(os.path.join(folder, NAME), encoding="utf-8") as f:
                raw = json.load(f)
            if raw.get("version") == VERSION and raw.get("cuts") == list(destination.LOWCUTS):
                t = raw.get("files") or {}
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001 - worked out again instead
            log.debug("couldn't read %s", NAME, exc_info=True)
        _dirs[folder] = t
    return t


def _key(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def lookup(data: np.ndarray, rate: int) -> dict | None:
    """The saved shares of a mapped sound, if its file hasn't changed since."""
    path = _file_of(data)
    if path is None:
        return None
    key = _key(path)
    if key is None:
        return None
    with _lock:
        hit = _table(os.path.dirname(path)).get(os.path.basename(path))
    if not hit or hit[:3] != [key[0], key[1], rate]:
        return None
    return {int(c): float(s) for c, s in hit[3].items()}


def _stream_name(sid: str, data) -> str:
    return f"stream/{sid}/{data.fxkey or '-'}"


def lookup_stream(sid: str, data, rate: int) -> dict | None:
    """The saved shares of a long sound read from its file (sounds.stream.Streamed), if
    the file hasn't changed since. Before there was one: its decoded cache file's
    (the same audio), while that's still in the table."""
    from soundboard.sounds import paths
    folder = str(paths.CACHE_DIR)
    key = _key(data.path)
    if key is None:
        return None
    with _lock:
        t = _table(folder)
        hit = t.get(_stream_name(sid, data))
        old = t.get(f"{sid}.{data.fxkey}.npy" if data.fxkey else f"{sid}.npy")
    if hit and hit[:3] == [key[0], key[1], rate]:
        return {int(c): float(s) for c, s in hit[3].items()}
    if old and len(old) >= 4 and old[2] == rate:
        shares = {int(c): float(s) for c, s in old[3].items()}
        remember_stream(sid, data, rate, shares)
        return shares
    return None


def remember_stream(sid: str, data, rate: int, shares: dict) -> None:
    """Save a streamed sound's shares, keyed by its own file's size and time."""
    from soundboard.sounds import paths
    key = _key(data.path)
    if not key:
        return
    _put(str(paths.CACHE_DIR), _stream_name(sid, data),
         [key[0], key[1], rate, {str(c): float(s) for c, s in shares.items()}, data.path])


def _put(folder: str, name: str, row: list) -> None:
    global _timer
    with _lock:
        _table(folder)[name] = row
        _changed.add(folder)
        if _timer is None:
            _timer = threading.Timer(SAVE_AFTER_S, save)
            _timer.daemon = True
            _timer.name = "cut-shares"
            _timer.start()


def remember(data: np.ndarray, rate: int, shares: dict) -> None:
    """Save a mapped sound's shares (written a moment later, with the rest of a load)."""
    path = _file_of(data)
    if not path:
        return
    key = _key(path)
    if not key:
        return
    _put(os.path.dirname(path), os.path.basename(path),
         [key[0], key[1], rate, {str(c): float(s) for c, s in shares.items()}])


def retimed(path: Path, before: os.stat_result) -> None:
    """A cache file's time was set (cachelimit.touch), its audio the same: the shares saved
    for it as it was (`before`) still count, instead of being worked out again."""
    folder, name = os.path.split(os.path.abspath(path))
    with _lock:
        row = _table(folder).get(name)
    key = _key(str(path))
    if row and key and row[:2] == [before.st_size, before.st_mtime_ns]:
        _put(folder, name, [*key, *row[2:]])


def save() -> None:
    """Write the changed folders' tables, leaving out files that are gone. With a slow
    disk the next save can be due before this one is through: it waits its turn, or the
    older table could land on the newer one's file."""
    from soundboard.sounds import library  # imports engine, which imports this module
    with _writing:
        _save(library)


def _save(library) -> None:
    global _timer
    with _lock:
        _timer = None
        todo = {d: dict(_dirs[d]) for d in _changed if d in _dirs}
        _changed.clear()
    for folder, table in todo.items():
        table = {n: v for n, v in table.items()
                 if os.path.exists(v[4] if n.startswith("stream/") and len(v) > 4
                                   else os.path.join(folder, n))}
        out = os.path.join(folder, NAME)
        try:
            library.atomic_write_text(
                Path(out), json.dumps({"version": VERSION, "cuts": list(destination.LOWCUTS),
                                       "files": table}, separators=(",", ":")))
        except OSError:
            log.debug("couldn't save %s", NAME, exc_info=True)
            with _lock:   # tried again with the next save
                _changed.add(folder)
