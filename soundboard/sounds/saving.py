"""Writing config.json: atomically, with rotated backups and the privacy.json side
copy, on a background thread (`Saver`) so a slow disk never freezes the window."""
from __future__ import annotations

import collections
import contextlib
import errno
import json
import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from soundboard.sounds import paths
from soundboard.sounds.storage import edithistory
from soundboard.win import filelock

if TYPE_CHECKING:
    from soundboard.sounds.config import Config

log = logging.getLogger("soundboard.sounds.library")


CONFIG_BACKUPS = 3   # config.json.1 … .3, rotated on a save that changes something...
ROTATE_EVERY_S = 3600   # ...at most once an hour (the first change of a session always)


_write_lock = threading.Lock()   # one writer at a time: Saver's thread or a direct save()
_written_seq = 0    # the newest snapshot written (config.Config.snapshot numbers them)
last_error: OSError | None = None   # why the last write of config.json failed (None: it didn't)

TMP_TRIES = 20   # names tried for a temp file, each one taken


def _write_privacy(text: str):
    path = _privacy_path()
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    try:
        atomic_write_text(path, text)
    except OSError:
        log.warning("couldn't save %s", path, exc_info=True)


def _unlink_quiet(path: Path):
    """Remove a leftover temp file without masking an earlier error if a scanner holds it."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _new_tmp(path: Path) -> tuple[int, Path]:
    """A new, empty file next to `path`, open for writing: (fd, its path). Not
    tempfile.mkstemp: on Windows it takes "access denied" for a name that's taken and
    tries up to 2 billion names, so in a folder that refuses new files (a read-only
    drive, a blocked folder) the save never ended, and nor did quitting."""
    for _n in range(TMP_TRIES):
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        with contextlib.suppress(FileExistsError):
            return os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                           0o600), tmp
    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))


def _durable_tmp(path: Path, text: str, wait_s: float = 0.0) -> Path:
    """`text` in a new temp file next to `path`, flushed to the disk (fsync) before it
    returns: renamed over `path` without that, a power cut could leave `path` empty or
    full of NULs. The temp file is removed if writing it fails. Retries up to `wait_s`
    seconds on transient PermissionError (antivirus / indexer lock)."""
    waited, i, t0 = 0.0, 0, time.monotonic()
    while True:
        try:
            fd, tmp = _new_tmp(path)
            try:
                f = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                _unlink_quiet(tmp)
                raise
            try:
                with f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
            except BaseException:
                _unlink_quiet(tmp)
                raise
            return tmp
        except PermissionError:
            waited = max(waited, time.monotonic() - t0)   # (the tries take time too)
            if waited >= wait_s:
                raise
            i += 1
            step = min(0.025 * (2 ** (i - 1)), 0.5, wait_s - waited)
            time.sleep(step)
            waited += step


def atomic_write_text(path: Path, text: str):
    """Replace `path` with `text` so a crash or power cut leaves the old file or the new
    one, never a broken one. Raises OSError."""
    tmp = _durable_tmp(Path(path), text)
    try:
        _replace(tmp, Path(path))
    except BaseException:
        _unlink_quiet(tmp)
        raise


CONFIG_LOCK_WAIT_S = 4.0   # config.json is saved on Saver's thread, so it can wait longer


def retry_locked[T](action: Callable[[], T], wait_s: float = 0.75) -> T:
    """action(), tried again for up to `wait_s` seconds while it raises PermissionError:
    on Windows that's a file something (an antivirus scan, the search indexer, a backup
    tool, audio still mapping it) has open for a moment. Sharing and lock violations
    are PermissionErrors too. Other errors, and the last PermissionError, are raised."""
    waited, i, t0 = 0.0, 0, time.monotonic()
    while True:
        try:
            return action()
        except PermissionError:
            waited = max(waited, time.monotonic() - t0)   # (the tries take time too)
            if waited >= wait_s:
                raise
            i += 1
            step = min(0.05 * i, 0.5, wait_s - waited)
            time.sleep(step)
            waited += step


def _replace(tmp: Path, path: Path, wait_s: float = 0.75):
    """tmp.replace(path), tried again while `path` is locked (retry_locked): one such
    lock made a whole save fail and showed "Couldn't save your settings" though the
    next save was fine."""
    retry_locked(lambda: tmp.replace(path), wait_s)


def disk_full(e: BaseException | None) -> bool:
    return isinstance(e, OSError) and (e.errno == errno.ENOSPC
                                       or getattr(e, "winerror", None) == 112)


def _give_way(need: int, raw: dict) -> Iterator[str]:
    """The disk is full: let go of files of ours the settings matter more than, and yield
    (what went) each time there may be room to try again. First unpacked audio, the least
    lately used first (it's made again from the sounds' own files: one whose file isn't
    there keeps it; one in use can't go), then the two oldest settings backups. `raw`: the
    settings being saved."""
    sources = {s.get("id"): s.get("file") for s in raw.get("sounds", []) if isinstance(s, dict)}
    files: list[tuple[float, int, Path]] = []
    with contextlib.suppress(OSError):
        for p in paths.CACHE_DIR.glob("*.npy"):
            if not p.name.endswith(".tmp.npy"):   # (one being written)
                with contextlib.suppress(OSError):
                    st = p.stat()
                    files.append((st.st_mtime, st.st_size, p))
    freed = 0
    for _t, size, p in sorted(files):
        with contextlib.suppress(OSError):
            source = sources.get(p.name.split(".")[0])
            if source and not (paths.SOUNDS_DIR / source).exists():
                continue
            p.unlink()
            freed += size
        if freed >= need:
            yield "unpacked audio"
            freed = 0
    if freed:
        yield "unpacked audio"
    for i in range(CONFIG_BACKUPS, 1, -1):
        old = paths.CONFIG_PATH.with_name(f"config.json.{i}")
        with contextlib.suppress(OSError):
            old.unlink()
            yield old.name


def _config_tmp(text: str, wait_s: float, raw: dict) -> Path:
    """_durable_tmp for config.json, making room for it when the disk is full."""
    try:
        return _durable_tmp(paths.CONFIG_PATH, text, wait_s)
    except OSError as e:
        if not disk_full(e):
            raise
        full = e
    for gone in _give_way(2 * len(text.encode("utf-8")) + 65536, raw):
        try:
            tmp = _durable_tmp(paths.CONFIG_PATH, text, wait_s)
        except OSError as e:
            if not disk_full(e):
                raise
            full = e
        else:
            log.info("the disk is full: deleted %s to save the settings", gone)
            return tmp
    raise full


def _write(snap: tuple[int, dict, str], wait_s: float | None = None,
           skipped: list[list[dict]] | None = None) -> bool:
    """Write a Config.snapshot() to config.json (+ privacy.json), unless a newer one
    is already there. `wait_s`: how long to try while it's locked (CONFIG_LOCK_WAIT_S).
    `skipped`: what changed in between and was never written (edithistory.note)."""
    if wait_s is None:
        wait_s = CONFIG_LOCK_WAIT_S
    global _written_seq, last_error
    seq, raw, privacy = snap
    with _write_lock:
        if seq < _written_seq:
            return True   # a newer snapshot got there first
        try:
            paths.APP_DIR.mkdir(parents=True, exist_ok=True)
            text = json.dumps(raw, indent=2)
            _write_privacy(privacy)
            damaged, was = False, None
            try:
                old = paths.CONFIG_PATH.read_text(encoding="utf-8-sig")
                if old == text:
                    _written_seq, last_error = seq, None
                    if skipped:   # (changed and changed back)
                        edithistory.note(raw, raw, skipped)
                    return True   # nothing changed: don't churn the backups
                # a damaged file that couldn't be set aside isn't a backup: rotating it
                # in would push out a good one
                was = json.loads(old)
                damaged = not isinstance(was, dict)
            except ValueError:   # includes UnicodeDecodeError
                damaged = True
            except OSError:
                pass
            tmp = _config_tmp(text, wait_s, raw)
            try:
                if paths.CONFIG_PATH.exists() and not damaged and _rotate_due():
                    try:
                        _rotate_backups()
                        _rotated[paths.CONFIG_PATH] = time.monotonic()
                    except OSError:   # a backup locked for a moment mustn't block the save
                        log.warning("couldn't rotate the config backups", exc_info=True)
                _replace(tmp, paths.CONFIG_PATH, wait_s)
            except BaseException as e:
                if isinstance(e, PermissionError):   # (asked now, while it's still open)
                    log.warning("config.json is in use by: %s",
                                ", ".join(filelock.holders(paths.CONFIG_PATH)) or "unknown")
                _unlink_quiet(tmp)
                raise
            _written_seq, last_error = seq, None
            if isinstance(was, dict):   # (each sound's own log of changes: Edit sound's History)
                edithistory.note(was, raw, skipped or ())
            return True
        except OSError as e:
            last_error = e
            log.exception("couldn't save settings to %s", paths.CONFIG_PATH)
            return False


KEEP_SKIPPED = 100   # Saver: changes kept for the sounds' History while the disk is busy


class Saver:
    """Saves a Config on a background thread, so a slow disk (an antivirus scan of
    the new file took 2-7 s) doesn't freeze the window. save() copies the settings
    right away; the newest copy is the one written, and `done(ok)` is called on the
    saver's thread after each write. save(then) keeps `then` until a write covers that
    copy; finished() hands it back with how that write went. save(first=) is called on the
    saver's thread before that copy (or a newer one) is written. What a copy that's never
    written had changed in the sounds is still logged in their History."""

    def __init__(self, cfg: Config, done=None):
        self.cfg = cfg
        self._done = done
        self._cond = threading.Condition()
        self._pending: tuple | None = None
        self._pending_n = 0                  # the save() that copy is from
        self._failed: tuple | None = None    # the last copy, if it couldn't be written
        self._skipped: list[list[dict]] = []   # (edithistory.replaced) of copies never written
        self._count = 0                      # save() calls so far
        self._then: list[tuple[int, Callable[[bool], None]]] = []
        self._first: list[Callable[[], None]] = []
        self._written: collections.deque[tuple[int, bool]] = collections.deque(maxlen=64)
        self._busy = False
        self._thread: threading.Thread | None = None
        self._ending = False

    def save(self, then: Callable[[bool], None] | None = None,
             first: Callable[[], None] | None = None):
        with self._cond:
            self._count += 1
            n = self._count
            if first is not None and not self.cfg.read_only:
                self._first.append(first)
            if then is not None:
                self._then.append((n, then))
        if self.cfg.read_only:   # logs it; nothing to write
            ok = self.cfg.save()
            with self._cond:
                self._written.append((n, ok))
            if self._done:
                self._done(ok)
            return
        snap = self.cfg.snapshot()
        with self._cond:
            if (never := self._pending or self._failed) is not None:
                self._skip(never, snap)
            self._pending, self._pending_n, self._failed = snap, n, None
            self._ending = False
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="config-save",
                                                daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def _skip(self, never: tuple, newer: tuple, first: bool = False):
        """(holding _cond) The copy `never` isn't written: `newer` is, in its place."""
        if sounds := edithistory.replaced(never[1], newer[1]):
            self._skipped.insert(0 if first else len(self._skipped), sounds)
            del self._skipped[:-KEEP_SKIPPED]

    def _run(self):
        while True:
            with self._cond:
                while self._pending is None:
                    # idle for good, never ended: starting a thread waits for it to
                    # run, and a new one per save (after 30 s idle) held the window on
                    # a PC short of memory (freeze reports at save()'s start())
                    if self._ending:
                        self._thread = None   # (a later save() starts a new one)
                        return
                    self._cond.wait()
                snap, n, self._pending, self._busy = self._pending, self._pending_n, None, True
                first, self._first = self._first, []
                skipped, self._skipped = self._skipped, []
            for fn in first:
                try:
                    fn()
                except Exception:  # noqa: BLE001 - the settings are saved all the same
                    log.exception("before saving settings")
            try:
                ok = _write(snap, skipped=skipped)
            except Exception:  # noqa: BLE001 - a save must never kill the saver
                log.exception("saving settings failed")
                ok = False
            with self._cond:
                self._busy = False
                if not ok:   # (the next one written has these changes too)
                    if self._pending is None:
                        self._failed = snap
                    else:
                        self._skip(snap, self._pending, first=True)
                    self._skipped = (skipped + self._skipped)[-KEEP_SKIPPED:]
                self._written.append((n, ok))   # every save() up to n is in this one
                self._cond.notify_all()
            if self._done:
                try:
                    self._done(ok)
                except Exception:  # noqa: BLE001
                    log.exception("after saving settings")

    def stop(self):
        """The thread ends once everything handed to save() is written (without waiting
        for it). The app never needs it, its one saver lasts as long as it does: the
        tests make hundreds."""
        with self._cond:
            self._ending = True
            self._cond.notify_all()

    def finished(self) -> list[tuple[Callable[[bool], None], bool]]:
        """The save(then)s whose copy (or a newer one) has been written since, each with
        how that write went (ok). Call it from the thread `then` belongs to."""
        with self._cond:
            out, keep = [], []
            for n, then in self._then:
                ok = next((w_ok for w_n, w_ok in self._written if w_n >= n), None)
                if ok is None:
                    keep.append((n, then))
                else:
                    out.append((then, ok))
            self._then = keep
            return out

    def busy(self) -> bool:
        """Is something handed to save() still being written?"""
        with self._cond:
            return self._pending is not None or self._busy

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything handed to save() is written. True when it is."""
        end = time.monotonic() + timeout
        with self._cond:
            while self._pending is not None or self._busy:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True


def _privacy_path() -> Path:
    return paths.CONFIG_PATH.with_name("privacy.json")


_rotated: dict[Path, float] = {}   # config path -> when its backups last rotated


def _rotate_due() -> bool:
    """Rotate the backups now? A volume slider dragged about saves many times a
    minute: rotating on each one copied the file every time and soon pushed out
    every copy older than a few seconds. Once an hour keeps .1 the settings as
    they were when this session (or hour) began."""
    last = _rotated.get(paths.CONFIG_PATH)
    return last is None or time.monotonic() - last >= ROTATE_EVERY_S


def _rotate_backups():
    """config.json -> .1, .1 -> .2, … (the oldest falls off). The new .1 is copied whole
    before any other moves: with no room for it, each save moved them up and left no .1,
    until one old backup was all there was."""
    names = [paths.CONFIG_PATH.with_name(f"config.json.{i}") for i in range(CONFIG_BACKUPS + 1)]
    fd, tmp = _new_tmp(names[1])
    os.close(fd)
    try:
        shutil.copy2(paths.CONFIG_PATH, tmp)   # config.json stays, for the atomic replace
        for i in range(CONFIG_BACKUPS, 1, -1):
            if names[i - 1].exists():
                names[i - 1].replace(names[i])
        tmp.replace(names[1])
    except BaseException:
        _unlink_quiet(tmp)
        raise
