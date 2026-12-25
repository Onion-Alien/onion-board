"""Moving the library's files: Settings > Storage > "Move my sounds to match" (the
sounds go where the Sounds folder choices put them now) and "Move to another folder…"
(the whole library goes to a folder the user picks), shown in the Moves window.

A move is a Job: a list of files, each from one place to another. The list is written
to move-jobs.json in the app folder before anything moves and as it goes, so a move
the app was closed in the middle of carries on at the next start (resume), and a
finished one can be undone (undo: the files go back). Jobs run one at a time on a
thread (Mover); what the board needs to know (a sound's file has a new path, the
sounds folder switches) is handed to the UI thread through the callbacks.

On the same drive a file is renamed, at once; to another drive it is copied, and a
folder move only takes the old files out after the switch (relocate.commit), so a
copy that stops half-way leaves the library as it was."""
from __future__ import annotations

import errno
import json
import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from soundboard.i18n import _
from soundboard.sounds.soundfiles import files, sourceinfo
from soundboard.sounds import paths, saving
from soundboard.sounds.config import SoundMeta

log = logging.getLogger(__name__)

JOURNAL = "move-jobs.json"
KEEP = 10            # finished jobs kept for the table (and their Undo)
SAVE_EVERY_S = 1.0   # the journal is written at most this often while a job runs
REPORT_EVERY_S = 0.2

# a job's state: what the table says and which buttons it gets
WAITING, RUNNING, SWITCHING, CLEANING = "waiting", "running", "switching", "cleaning"
DONE, STOPPED, FAILED, UNDONE = "done", "stopped", "failed", "undone"
ACTIVE = (WAITING, RUNNING, SWITCHING, CLEANING)

SORT, FOLDER, UNDO = "sort", "folder", "undo"


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


@dataclass
class Item:
    old: str
    new: str
    size: int = 0
    done: bool = False
    skipped: bool = False   # couldn't move (open in another program, gone): left as it was


@dataclass
class Job:
    kind: str                 # SORT, FOLDER or UNDO
    items: list[Item] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    state: str = WAITING
    created: float = field(default_factory=time.time)
    old_root: str = ""        # FOLDER: the sounds folder it moves from, and to
    new_root: str = ""
    rename: bool = False      # FOLDER: same drive, files renamed (not copied)
    undo_of: str = ""         # UNDO (or a FOLDER going back): the job it undoes
    error: str = ""

    @property
    def total(self) -> int:
        return sum(i.size for i in self.items) or len(self.items)

    @property
    def progress(self) -> float:
        if not self.items:
            return 1.0
        sized = sum(i.size for i in self.items)
        if sized:
            return sum(i.size for i in self.items if i.done or i.skipped) / sized
        return sum(i.done or i.skipped for i in self.items) / len(self.items)

    @property
    def moved(self) -> int:
        return sum(i.done for i in self.items)

    @property
    def skipped(self) -> int:
        return sum(i.skipped for i in self.items)

    def can_cancel(self) -> bool:
        return self.state in (WAITING, RUNNING)

    def can_undo(self) -> bool:
        # (a stopped folder move changed nothing: there's nothing to undo)
        return self.state in (DONE, STOPPED) and self.moved > 0 and not (
            self.kind == FOLDER and self.state == STOPPED)

    def what(self) -> str:
        """The table's words for it."""
        if self.kind == FOLDER:
            return _("To {folder}", folder=self.new_root)
        if self.kind == UNDO:
            return _("Putting sounds back")
        return _("Sorting by your Sounds folder choices")

    def to_raw(self) -> dict:
        d = asdict(self)
        d["items"] = [[i.old, i.new, i.size, int(i.done) | (2 * i.skipped)] for i in self.items]
        return d

    @classmethod
    def from_raw(cls, d: dict) -> Job:
        items = [Item(str(o), str(n), int(s), bool(f & 1), bool(f & 2))
                 for o, n, s, f in d.get("items", [])]
        known = {k: d[k] for k in ("kind", "id", "state", "created", "old_root", "new_root",
                                   "rename", "undo_of", "error") if k in d}
        return cls(items=items, **known)


# ---- where a sound belongs

def origin_of(m: SoundMeta) -> str:
    """The library folder `m` came from ("YouTube", "Recordings"...): kept on the sound
    since this was added, else its folder, its link, or My sounds."""
    if m.origin in files.source_folders():   # (never a path: only a folder of ours)
        return m.origin
    p = Path(m.file)
    sub = files._folder_of(p)
    if sub in files.source_folders():
        return sub
    src = sourceinfo.clean(m.source)
    if src.get("link"):
        return files.site_folder(str(src["link"]))
    return files.MY_SOUNDS


def _same_drive(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _free_path(want: Path, taken: set[str]) -> Path:
    """`want`, or "Name (2).ext"... when there's a file there or another sound took it."""
    for n in range(1, 10000):
        p = want if n == 1 else want.with_name(f"{want.stem} ({n}){want.suffix}")
        if _norm(p) not in taken and not p.exists():
            taken.add(_norm(p))
            return p
    raise OSError(f"no free file name for {want.name} in {want.parent}")


def plan_sort(metas: Iterable[SoundMeta]) -> Job:
    """The files that aren't where the Sounds folder choices put them now (files.home),
    each to its place. Files in a folder the user made themselves stay where they are."""
    root = paths.SOUNDS_DIR
    known = {"", *files.source_folders()}
    job = Job(SORT)
    seen: set[str] = set()
    taken: set[str] = set()
    for m in metas:
        p = Path(m.file)
        if not files.owns(p) or _norm(p) in seen or not paths.readable_file(p):
            continue
        seen.add(_norm(p))
        sub = files._folder_of(p)
        want = files.home(origin_of(m))
        if sub not in known or sub == want:
            continue
        to = _free_path((root / want if want else root) / p.name, taken)
        job.items.append(Item(str(p), str(to), _size(p)))
    return job


def plan_folder(metas: Iterable[SoundMeta], new: Path) -> Job:
    """The whole library (its own files) to the folder `new`, each in its library folder
    as the choices say (relocate.check said `new` will do)."""
    from soundboard.sounds.storage import relocate
    old = paths.SOUNDS_DIR
    job = Job(FOLDER, old_root=str(old), new_root=str(new), rename=_same_drive(old, new))
    taken: set[str] = set()
    for p in relocate.library_files(metas):
        sub = files._folder_of(p)
        where = new / files.home(sub) if sub else new
        job.items.append(Item(str(p), str(_free_path(where / p.name, taken)), _size(p)))
    return job


# ---- the files themselves

def _move_file(old: Path, new: Path) -> None:
    """Rename, or copy and delete across drives."""
    new.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(old, new)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        shutil.copy2(old, new)
        try:
            old.unlink()
        except OSError:
            new.unlink(missing_ok=True)
            raise


def _info(p: Path) -> Path:
    # a download's "where it came from", as older versions kept it (sourceinfo)
    return sourceinfo.sidecar(p)


def _remove_empty(dirs: Iterable[Path], inside: Path) -> None:
    for d in sorted({*dirs}, key=lambda d: -len(d.parts)):
        if d != inside and _norm(d).startswith(os.path.join(_norm(inside), "")):
            try:
                d.rmdir()   # only goes when empty
            except OSError:
                pass


# ---- the jobs

class Mover:
    """The jobs, one running at a time on its own thread. Callbacks come from that
    thread; the UI hands them to its own (MoveControl):
    `moved(job, [(old, new)...])`: these files have a new path now (not a FOLDER copy);
    `switch(job)`: a FOLDER job's copies are ready: switch the library over, then call
    switched(ok); `changed(job)`: progress or a new state;
    `hold(path)`: the sounds of the file `path` mustn't play while it's moved: their ids
    (None: not now, something else is changing it), given to `free(ids)` after."""

    def __init__(self, folder: Path, moved: Callable, switch: Callable, changed: Callable,
                 hold: Callable[[str], list[str] | None] | None = None,
                 free: Callable[[list[str]], None] | None = None):
        self.path = folder / JOURNAL
        self.jobs: list[Job] = []
        self._moved, self._switch, self._changed = moved, switch, changed
        self._hold = hold or (lambda path: [])
        self._free = free or (lambda ids: None)
        self._held: list[str] = []   # sounds locked now
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pause = threading.Event()   # the app closes: stop where it is, go on next time
        self._switch_done = threading.Event()
        self._switch_ok = False
        self._thread: threading.Thread | None = None
        self._saved_at = 0.0

    # journal
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.jobs = [Job.from_raw(d) for d in raw.get("jobs", [])]
        except FileNotFoundError:
            self.jobs = []
        except (OSError, ValueError, TypeError, KeyError):
            log.warning("couldn't read %s: the move list starts empty", JOURNAL, exc_info=True)
            self.jobs = []

    def save(self) -> None:
        with self._lock:
            ended = [j for j in self.jobs if j.state not in ACTIVE]
            drop = {j.id for j in ended[:-KEEP]} if len(ended) > KEEP else set()
            self.jobs = [j for j in self.jobs if j.id not in drop]
            text = json.dumps({"jobs": [j.to_raw() for j in self.jobs]})
            self._saved_at = time.monotonic()
        try:
            saving.atomic_write_text(self.path, text)
        except OSError:
            log.warning("couldn't save %s", JOURNAL, exc_info=True)

    def unfinished(self) -> list[Job]:
        return [j for j in self.jobs if j.state in ACTIVE]

    def busy(self) -> bool:
        return bool(self.unfinished())

    def get(self, job_id: str) -> Job | None:
        return next((j for j in self.jobs if j.id == job_id), None)

    # control (UI thread)
    def add(self, job: Job) -> Job:
        with self._lock:
            self.jobs.append(job)
        self.save()
        self._changed(job)
        self.run()
        return job

    def resume(self) -> list[Job]:
        """At the start: the jobs the app was closed in the middle of carry on. Their
        moved files are handed to `moved` first (the settings may not have heard)."""
        back = self.unfinished()
        for j in back:
            for it in j.items:   # the journal may be a moment behind the files
                if not it.done and not it.skipped and not os.path.exists(it.old) \
                        and os.path.exists(it.new):
                    it.done = True
            if j.kind != FOLDER or j.rename:
                done = [(i.old, i.new) for i in j.items if i.done]
                if done:
                    self._moved(j, done)
            if j.state == SWITCHING and _norm(paths.SOUNDS_DIR) == _norm(j.new_root):
                j.state = CLEANING   # it switched, then the app closed
            elif j.state in (RUNNING, SWITCHING):
                j.state = WAITING
        if back:
            log.info("carrying on with %d move(s) from last time", len(back))
            self.save()
            self.run()
        return back

    def cancel(self, job_id: str) -> None:
        j = self.get(job_id)
        if j is None or not j.can_cancel():
            return
        if j.state == WAITING:
            j.state = STOPPED
            self.save()
            self._changed(j)
        else:
            self._stop.set()

    def undo(self, job_id: str) -> Job | None:
        """A new job that puts the files of `job_id` back."""
        j = self.get(job_id)
        if j is None or not j.can_undo() or any(x.undo_of == j.id for x in self.unfinished()):
            return None
        if j.kind == FOLDER:
            back = Path(j.old_root)
            back.mkdir(parents=True, exist_ok=True)
            job = Job(FOLDER, old_root=j.new_root, new_root=j.old_root,
                      rename=_same_drive(Path(j.new_root), back), undo_of=j.id)
            for it in j.items:
                if it.done and os.path.exists(it.new):
                    job.items.append(Item(it.new, it.old, it.size))
        else:
            job = Job(UNDO, undo_of=j.id)
            for it in reversed(j.items):
                if it.done:
                    job.items.append(Item(it.new, it.old, it.size))
        return self.add(job)

    def pause(self, timeout: float = 3.0) -> None:
        """The app closes: the running job stops where it is (still unfinished in the
        journal: resume carries on with it)."""
        self._pause.set()
        self._switch_ok = False
        self._switch_done.set()
        self.wait(timeout)
        if self.jobs or self.path.exists():   # (never a move: nothing to write at each quit)
            self.save()

    def switched(self, ok: bool) -> None:
        self._switch_ok = ok
        self._switch_done.set()

    def run(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._work, name="sound-moves", daemon=True)
            self._thread.start()

    def wait(self, timeout: float | None = None) -> bool:
        t = self._thread
        if t is not None:
            t.join(timeout)
        return t is None or not t.is_alive()

    # the thread
    def _next(self) -> Job | None:
        with self._lock:
            for j in self.jobs:
                if j.state in (WAITING, CLEANING):
                    return j
        return None

    def _work(self) -> None:
        while not self._pause.is_set() and (job := self._next()) is not None:
            self._stop.clear()
            try:
                self._do(job)
            except Exception as e:   # never leave it "running": say what went wrong
                log.warning("a sound move failed", exc_info=True)
                job.state, job.error = FAILED, str(e)
            finally:
                self._let_go()
            self.save()
            if self._pause.is_set():
                return
            self._changed(job)
            if job.state == DONE and job.undo_of:
                was = self.get(job.undo_of)
                if was is not None:
                    was.state = UNDONE
                    self.save()
                    self._changed(was)

    def _take(self, path: str) -> bool:
        """Its sound doesn't play from now until _let_go, once it's pointed at the new
        file. Waits while something else changes that file (an edit being saved into it).
        False: cancelled, or the app closes, before that was over."""
        while (ids := self._hold(path)) is None:
            if self._pause.is_set() or self._stop.wait(0.2):
                return False
        self._held += ids
        return True

    def _let_go(self) -> None:
        held, self._held = self._held, []
        if held:
            self._free(held)

    def _do(self, job: Job) -> None:
        if job.state == CLEANING:
            self._clean(job)
            return
        copy = job.kind == FOLDER and not job.rename
        if copy:
            need = sum(i.size for i in job.items if not i.done)
            if need > shutil.disk_usage(job.new_root).free - 64 * 2**20:
                job.state, job.error = FAILED, _("there isn't enough room on that drive")
                return
        job.state = RUNNING
        self.save()
        self._changed(job)
        batch: list[tuple[str, str]] = []
        told = time.monotonic()
        taken: set[str] = set()
        for it in job.items:
            if self._stop.is_set() or self._pause.is_set():
                break
            if it.done or it.skipped:
                continue
            old, new = Path(it.old), Path(it.new)
            try:
                if not old.exists():
                    if new.exists():   # moved already (the journal was behind)
                        it.done = True
                        batch.append((it.old, it.new))
                    else:
                        it.skipped = True
                    continue
                if new.exists() and job.kind == UNDO:   # its old place was taken since
                    new = _free_path(new, taken)
                    it.new = str(new)
                if copy:
                    new.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(old, new)
                    if _info(old).is_file():
                        shutil.copy2(_info(old), _info(new))
                else:
                    if not self._take(it.old):
                        break
                    _move_file(old, new)
                    if _info(old).is_file() and not _info(new).exists():
                        try:
                            _move_file(_info(old), _info(new))
                        except OSError:
                            log.warning("couldn't move %s", _info(old), exc_info=True)
                    batch.append((it.old, it.new))
                it.done = True
            except OSError:
                log.warning("couldn't move %s", it.old, exc_info=True)
                it.skipped = True
            now = time.monotonic()
            if now - told >= REPORT_EVERY_S:
                told = now
                if batch:
                    self._moved(job, batch)
                    batch = []
                self._let_go()
                if now - self._saved_at >= SAVE_EVERY_S:
                    self.save()
                self._changed(job)
        if batch and not self._pause.is_set():
            self._moved(job, batch)
        self._let_go()
        if self._pause.is_set():
            return   # (RUNNING still: resume)
        if self._stop.is_set():
            self._stopped(job, copy)
            return
        if job.kind == FOLDER:
            job.state = SWITCHING
            self.save()
            self._changed(job)
            self._switch_done.clear()
            if self._pause.is_set():
                return
            self._switch(job)
            self._switch_done.wait()
            if self._pause.is_set():
                return   # (SWITCHING still: resume looks whether it did)
            if not self._switch_ok:
                job.error = _("Couldn't save your settings, so your sounds stay where "
                              "they were.")
                self._stopped(job, copy)
                job.state = FAILED
                return
            job.state = CLEANING
            self.save()
            self._changed(job)
            self._clean(job)
            return
        _remove_empty({Path(i.old).parent for i in job.items if i.done}, paths.SOUNDS_DIR)
        job.state = DONE

    def _clean(self, job: Job) -> None:
        """A FOLDER job after the switch: the old copies go."""
        old = Path(job.old_root)
        if not job.rename:
            for it in job.items:
                if it.done:
                    self._take(it.new)
                    for f in (Path(it.old), _info(Path(it.old))):
                        try:
                            f.unlink(missing_ok=True)
                        except OSError:
                            log.warning("couldn't remove %s after the move", f, exc_info=True)
            self._let_go()
        _remove_empty({Path(i.old).parent for i in job.items if i.done}, old)
        job.state = DONE

    def _stopped(self, job: Job, copy: bool) -> None:
        """Cancel: a FOLDER job puts everything back as it was (deletes the copies, or
        renames back); a sort keeps what moved (its Undo puts that back)."""
        if job.kind == FOLDER:
            back: list[tuple[str, str]] = []
            for it in job.items:
                if not it.done:
                    continue
                new, old = Path(it.new), Path(it.old)
                try:
                    if copy:
                        new.unlink(missing_ok=True)
                        _info(new).unlink(missing_ok=True)
                    else:
                        self._take(it.new)
                        _move_file(new, old)
                        if _info(new).is_file():
                            _move_file(_info(new), _info(old))
                        back.append((it.new, it.old))
                    it.done = False
                except OSError:
                    log.warning("couldn't put %s back", it.new, exc_info=True)
            if back:
                self._moved(job, back)
            _remove_empty({Path(i.new).parent for i in job.items}, Path(job.new_root))
        job.state = STOPPED


def apply(metas: Iterable[SoundMeta], pairs: Iterable[tuple[str, str]]) -> int:
    """The sounds whose file moved name the new one. Returns how many did."""
    by = {_norm(o): n for o, n in pairs}
    n = 0
    for m in metas:
        new = by.get(_norm(m.file))
        if new is not None:
            m.file = new
            n += 1
    return n
