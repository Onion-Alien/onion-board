"""Recently deleted: removed sounds and forgotten programs, kept for a while so they
can be brought back.

A removed sound's audio and picture move into %APPDATA%\\OnionBoard\\deleted\\, and
its pad (name, volume, hotkey, effects, categories…) is written to deleted.json
beside them. A forgotten program keeps its volume and "Hear it myself". Entries
older than KEEP_DAYS go for good, however many there are (Delete all sounds promises
every sound its days): a sound's audio then goes to the Windows Recycle Bin, as a
removal used to straight away.

The folder is looked up on every call (library.APP_DIR), so tests that point the
library somewhere else get their own bin.
"""
from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from soundboard.sounds import library
from soundboard.sounds.soundfiles import sourceinfo
from soundboard.sounds.decode import stream
from soundboard.i18n import _, ngettext
from soundboard.sounds.library import SoundMeta
from soundboard.sounds.saving import retry_locked

log = logging.getLogger(__name__)

KEEP_DAYS = 30
MAX_ITEMS = 200   # the saved voices' own bins (their lists live in one settings file)
SOUND, APP = "sound", "app"
_lock = threading.RLock()   # startup prunes on the loader thread


def folder() -> Path:
    return library.APP_DIR / "deleted"


def _index() -> Path:
    return folder() / "deleted.json"


@dataclass
class Item:
    id: str
    kind: str                 # SOUND | APP
    name: str                 # what the list shows
    when: float               # time.time() it was deleted
    data: dict = field(default_factory=dict)   # SOUND: the SoundMeta; APP: exe, spec
    index: int = 0            # SOUND: where it was on the board


def load() -> list[Item]:
    """What's in the bin, oldest first. A damaged file reads as an empty bin."""
    return _read()[0]


def _read(tries: int = 1) -> tuple[list[Item], bool]:
    """The bin, and False when its index exists but couldn't be read (locked by an
    antivirus or OneDrive): then it mustn't be saved over, or everything in it is lost.
    A locked file is tried `tries` times. A damaged one is set aside
    (deleted.json.broken-<time>, its files stay in the folder) before the bin starts
    over; if it can't be, it's treated as locked."""
    for n in range(tries):
        try:
            raw = json.loads(_index().read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError(f"the bin's list is a {type(raw).__name__}")
            break
        except FileNotFoundError:
            return [], True
        except ValueError:   # damaged for good: starting over is all that's left
            log.warning("couldn't read %s", _index(), exc_info=True)
            return [], _set_aside()
        except OSError:
            if n == tries - 1:
                log.warning("couldn't read %s", _index(), exc_info=True)
                return [], False
            time.sleep(0.1)
    return _items(raw), True


def _items(raw) -> list[Item]:
    items = []
    for d in raw.get("items", []) if isinstance(raw, dict) else []:
        try:
            it = Item(id=str(d["id"]), kind=str(d["kind"]), name=str(d.get("name", "")),
                      when=float(d.get("when", 0)), data=dict(d.get("data") or {}),
                      index=int(d.get("index", 0)))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if it.kind in (SOUND, APP):
            items.append(it)
    return items


def _set_aside() -> bool:
    """Move a damaged index out of the way, so saving the bin doesn't overwrite it."""
    broken = _index().with_name(f"deleted.json.broken-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        _index().replace(broken)
    except FileNotFoundError:
        return True
    except OSError:
        log.warning("couldn't set the damaged %s aside", _index(), exc_info=True)
        return False
    log.warning("set the damaged bin list aside as %s", broken.name)
    return True


def _save(items: list[Item]) -> None:
    try:
        folder().mkdir(parents=True, exist_ok=True)
        library.atomic_write_text(
            _index(), json.dumps({"items": [asdict(i) for i in items]}, indent=1))
    except OSError:
        log.exception("couldn't save %s", _index())


def sound_ids() -> tuple[set[str], bool]:
    """The ids of the sounds in the bin, and False when its list couldn't be read."""
    got, ok = _read()
    return {str(i.data.get("id")) for i in got if i.kind == SOUND}, ok


def items(kind: str | None = None) -> list[Item]:
    """The bin, newest first (only `kind` if given)."""
    return [i for i in reversed(load()) if kind is None or i.kind == kind]


def _move(src: Path, dest_dir: Path, wait_s: float = 0.5) -> Path:
    """Move a file into dest_dir under its own name, or a free one next to it. A long
    sound plays from its file, which stays open for stream.IDLE_S after it stops, and its
    waveform is read from it too: all of those let go of it first."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    def move():   # (each try: something may have opened it again meanwhile)
        stream.shut_file(str(src))
        src.replace(dest)
    try:
        retry_locked(move, wait_s)   # a scanner can hold it a moment
        return dest
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    try:   # another drive: copy, then remove src
        shutil.move(str(src), dest)
    except BaseException:
        # shutil.move removes a file only once it's copied whole: src still there
        # means the copy in the bin is partial or surplus, never the only one
        with contextlib.suppress(OSError):
            if src.is_file() and dest.is_file():
                dest.unlink()
        raise
    return dest


def put_sound(meta: SoundMeta, index: int) -> None:
    """A sound came off the board: keep its files and its pad in the bin."""
    put_sounds([(meta, index)])


def put_sounds(removed: list[tuple[SoundMeta, int]], prune: bool = True) -> int | None:
    """Sounds came off the board (meta, where it was): keep their files and pads in
    the bin. All the files move first, then the bin's list is read and written once,
    so a whole pack is one save, not one per sound. Their decoded caches are just
    deleted (made again from the audio). Disk work: never on the UI thread. Returns
    how many sounds the bin now holds, or None if its list was locked. `prune`: also let
    go of what's been in it too long (prune())."""
    new = [_bin_files(m, i) for m, i in removed]
    if not new:
        return None
    saved = _add(*new, prune=prune)
    if saved is None:   # unlisted, they could never come back: removed instead, the
        for it in new:  # audio to the Recycle Bin, as a removal used to
            _destroy(it)
        return None
    return sum(i.kind == SOUND for i in saved)


def _bin_files(meta: SoundMeta, index: int) -> Item:
    """Move one sound's audio and picture into the bin: its entry, not listed yet.
    Audio that can't be moved now (a program has it open) stays where it is, and the
    entry names it there, so it can be brought back all the same: settle() moves it in
    later."""
    d = library._with_raw(asdict(meta), meta)   # a newer version's fields too
    try:
        p = Path(meta.file)
        if library.owns(p) and p.exists():
            _move_in(p, d)
    except OSError:
        log.warning("couldn't move %s to the bin yet", meta.file, exc_info=True)
    try:
        if meta.image and Path(meta.image).parent == library.THUMBS_DIR \
                and Path(meta.image).exists():
            d["image"] = _move(Path(meta.image), folder()).name
    except OSError:   # the audio is in the bin already: the picture stays where it is
        log.warning("couldn't move %s to the bin", meta.image, exc_info=True)
    library.unlink_cache(meta.id)
    return Item(uuid.uuid4().hex[:12], SOUND, meta.name, time.time(), d, index)


def _move_in(p: Path, data: dict, wait_s: float = 0.5) -> None:
    """Move a library file into the bin, kept there in its library folder
    ("YouTube/Song.flac"), and have the entry's `data` name it there."""
    sub = p.parent.relative_to(library.SOUNDS_DIR)
    to = _move(p, folder() / sub, wait_s)
    data["file"] = to.relative_to(folder()).as_posix()
    sourceinfo.move_sidecar(p, to, data.get("source") or {})   # (an older version's)


def _waits(item: Item) -> Path | None:
    """The file of a listed sound that's still in the library (_bin_files couldn't move
    it), else None."""
    f = item.data.get("file", "") if item.kind == SOUND else ""
    return Path(f) if f and library.owns(f) else None


def still_in_library() -> set[str]:
    """Files (normcased) of removed sounds that are still in the sounds folder: on their
    way to the bin, or waiting for it. They aren't new sounds."""
    with _lock:
        files = [e["data"].get("file") for e in _read_held() if _held_id(e)]
        files += [str(f) for i in load() if (f := _waits(i)) is not None]
    return {os.path.normcase(f) for f in files if f}


def settle(on_board: set[str]) -> None:
    """Move the audio that couldn't go into the bin when its sound was removed there now.
    `on_board`: the files (normcased) of the board's sounds. One that's back on the board
    (older settings were restored) leaves the list: its file is in use. Disk work: never on
    the UI thread."""
    with _lock:
        all_, ok = _read()
        waiting = [(i, f) for i in all_ if (f := _waits(i)) is not None]
        if not ok or not waiting:
            return
        changed = False
        for it, f in waiting:
            if os.path.normcase(f) in on_board:
                all_.remove(it)
                changed = True
            elif f.exists():
                try:
                    _move_in(f, it.data, 0)   # (the UI thread can want the lock)
                    changed = True
                except OSError:   # still open: the next start tries again
                    log.info("%s still can't be moved to the bin", f, exc_info=True)
        if changed:
            _save(all_)


def _held() -> Path:
    return folder() / "removing.json"


def _read_held() -> list[dict]:
    try:
        raw = json.loads(_held().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        log.warning("couldn't read %s", _held(), exc_info=True)
        return []
    held = raw.get("sounds") if isinstance(raw, dict) else None
    return [e for e in held if isinstance(e, dict)] if isinstance(held, list) else []


_let_go: set[str] = set()   # released already: a hold() still to be written leaves these out


def _write_held(held: list[dict]) -> None:
    try:
        if not held:
            _held().unlink(missing_ok=True)
            return
        folder().mkdir(parents=True, exist_ok=True)
        library.atomic_write_text(_held(), json.dumps({"sounds": held}, indent=1))
    except OSError:
        log.warning("couldn't write %s", _held(), exc_info=True)


def hold(entries: list[tuple[SoundMeta, int]]) -> Callable[[], None]:
    """Sounds on the Undo bar: off the board but not in the bin yet. Written down
    before the settings are saved without them, so a crash or power cut before they
    reach the bin doesn't lose their pads (finish_held() bins them on the next start).
    Added to any still on their way to the bin from an earlier removal. Returns the disk
    work, never for the UI thread (one write there held a window for 13 s)."""
    new = [{"index": i, "data": library._with_raw(asdict(m), m)} for m, i in entries]
    ids = {m.id for m, _i in entries}
    _let_go.difference_update(ids)

    def write():
        with _lock:
            _write_held([e for e in _read_held() if _held_id(e) not in ids]
                        + [e for e in new if _held_id(e) not in _let_go])
    return write


def release(ids: list[str]) -> None:
    """These held sounds were put back (Undo) or are in the bin now."""
    gone = set(ids)
    with _lock:
        _let_go.update(gone)
        held = _read_held()
        kept = [e for e in held if _held_id(e) not in gone]
        if len(kept) != len(held):
            _write_held(kept)


def _held_id(e: dict):
    d = e.get("data")
    return d.get("id") if isinstance(d, dict) else None


def finish_held(on_board: set[str]) -> int:
    """At startup: sounds that were on their way to the bin when the app last stopped
    without closing go in now, with their pads (one save). Ones still on the board (it
    stopped before the settings were saved) or already in the bin are skipped. How
    many went in."""
    with _lock:
        held = _read_held()
        if not held:
            return 0
        binned = {i.data.get("id") for i in load() if i.kind == SOUND}
        todo = []
        for e in held:
            try:
                m = meta_of(Item("", SOUND, "", 0, dict(e["data"])))
                index = int(e.get("index", 0))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if m is not None and m.id not in on_board and m.id not in binned:
                todo.append((m, index))
        if todo:
            put_sounds(todo)
            log.info("put %d sound(s) left on the Undo bar into Recently deleted",
                     len(todo))
        _write_held([])
        return len(todo)


def put_app(exe: str, spec: dict, name: str, hidden: bool = False, path: str = "") -> Item:
    """A program was forgotten: keep what was remembered about it (`spec`, maybe
    empty), and whether it was also taken off the Apps tab's list (`hidden`). `path`:
    it was another program of that name, remembered by its folder (cfg.apps_paths)."""
    data = {"exe": exe, "spec": dict(spec), "hidden": hidden}
    if path:
        data["path"] = path
    item = Item(uuid.uuid4().hex[:12], APP, name or exe, time.time(), data)
    # asked on the UI thread: letting go of old sounds sends their audio to the
    # Recycle Bin, which can take Windows many seconds. The next sound put in the
    # bin (on a worker) or the next start does it instead
    _add(item, prune=False)
    return item


def _add(*new: Item, prune: bool = True) -> list[Item] | None:
    """List `new` in the bin (one read, one save): the bin as saved, or None if its
    list is locked: the rest of the bin is kept, unchanged. `prune`: also let go of
    what's been in it too long (disk work)."""
    with _lock:
        all_, ok = _read(tries=10)
        if not ok:
            log.warning("the bin's list is locked: %s isn't listed in it",
                        ", ".join(i.name for i in new))
            return None
        all_.extend(new)
        kept, gone = _split(all_) if prune else (all_, [])
        _save(kept)
    for i in gone:   # (the Recycle Bin can take many seconds: not holding up the bin)
        _destroy(i)
    return kept


def _in_bin(name: str) -> Path | None:
    """A file name stored for a binned sound, as a path inside the bin (or an outside
    file the sound pointed at, left where it was)."""
    if not name:
        return None
    p = Path(name)
    if ".." in p.parts:   # never a file outside the bin by way of its list
        return None
    return p if p.is_absolute() else folder() / p


def _ours(p: Path) -> bool:
    """A file the bin keeps itself (in it, or in a library folder's copy in it)."""
    return p != folder() and p.is_relative_to(folder())


def take(item_id: str) -> Item | None:
    """Take an entry out of the bin to bring it back. For a sound, its files move back
    into the library and `data` is ready for SoundMeta(**data). None if it's gone."""
    taken, _failed = take_many([item_id])
    return taken[0] if taken else None


def take_many(ids: list[str]) -> tuple[list[Item], list[Item]]:
    """take() for several: all the files move first, then the bin's list is saved once,
    so a whole board is one save, not one per sound. Disk work: never on the UI thread.
    Returns what came out and what couldn't (it stays in the bin), each oldest first."""
    wanted = set(ids)
    with _lock:
        left, taken, failed = [], [], []
        for item in load():
            if item.id not in wanted:
                left.append(item)
            elif _take_files(item):
                taken.append(item)
            else:
                failed.append(item)
                left.append(item)
        if taken or failed:
            _save(left)
        return taken, failed


def _take_files(item: Item) -> bool:
    """Move one entry's files back into the library. False if they couldn't be."""
    if item.kind != SOUND:
        return True
    d = dict(item.data)
    f = _in_bin(d.get("file", ""))
    moved = None
    try:
        if f is not None and _ours(f):
            if not f.exists():
                log.warning("the bin lost %s", f)
                return False   # back into its library folder
            moved = _move(f, library.SOUNDS_DIR / f.parent.relative_to(folder()))
            d["file"] = str(moved)
        img = _in_bin(d.get("image", ""))
        if img is not None and img.parent == folder():
            d["image"] = str(_move(img, library.THUMBS_DIR)) if img.exists() else ""
    except OSError:
        log.warning("couldn't bring %s back", item.name, exc_info=True)
        if moved is not None and f is not None:   # the audio came back, the picture didn't
            try:
                shutil.move(str(moved), f)
            except OSError:   # then the entry follows the audio where it is now
                item.data["file"] = str(moved)
        return False
    if f is not None and moved is not None:
        sourceinfo.move_sidecar(f, moved, d.get("source") or {})
    item.data = d
    return True


def adopt(src: Path) -> bool:
    """Put a bin that was set aside (a restore point's copy of this folder) back into
    the bin, next to what's been deleted since. True once all of it is in (`src` can
    go); False if some of it is still only in `src` (its list couldn't be read, the
    bin's is locked, a file couldn't be moved): then `src` must be kept. Adopting the
    same folder again only adds what isn't in the bin yet."""
    whole = True
    try:
        raw = json.loads((src / "deleted.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError):
        log.warning("couldn't read %s", src / "deleted.json", exc_info=True)
        raw, whole = {}, False
    with _lock:
        all_, ok = _read(tries=10)
        if not ok:
            log.warning("the bin's list is locked: %s stays where it is", src)
            return False
        have = {i.id for i in all_}
        for it in _items(raw):
            if it.id in have:
                continue
            try:
                for k in ("file", "image"):
                    name = it.data.get(k, "")
                    if name and not Path(name).is_absolute() and (src / name).exists():
                        to = folder() / Path(name).parent
                        now = _move(src / name, to)
                        it.data[k] = now.relative_to(folder()).as_posix()
                        if k == "file":
                            sourceinfo.move_sidecar(src / name, now, it.data.get("source") or {})
            except OSError:
                log.warning("couldn't bring %s back into the bin", it.name, exc_info=True)
                whole = False
                if k == "image":   # the audio is in: the entry follows it, minus its picture
                    it.data["image"] = ""
                else:
                    continue
            all_.append(it)
        all_.sort(key=lambda i: i.when)
        _save(_prune(all_))
    try:   # anything still in src (a file no entry names) mustn't be deleted with it
        left = [p for p in src.rglob("*") if p.is_file() and p.name != "deleted.json"]
    except OSError:
        return False
    return whole and not left


def meta_of(item: Item) -> SoundMeta | None:
    """A taken sound entry as a pad again (fields a newer version wrote are kept
    aside, and written back when the settings are saved: see library._with_raw)."""
    fields_ = SoundMeta.__dataclass_fields__
    known = {k: v for k, v in item.data.items() if k in fields_}
    try:
        m = SoundMeta(**known)
    except TypeError:
        return None
    m.tags = library.clean_tags(m.tags)
    m.source = sourceinfo.clean(m.source)
    extra = {k: v for k, v in item.data.items() if k not in fields_}
    if extra:   # not dataclass fields on purpose (library._raw_extra)
        m._raw_extra = extra   # pyright: ignore[reportAttributeAccessIssue]
    if m.mode not in library.MODES:   # a newer version's mode: played as restart
        m._raw_kept = {"mode": ("restart", m.mode)}   # pyright: ignore[reportAttributeAccessIssue]
        m.mode = "restart"
    return m


def forget(item_id: str) -> None:
    """Delete an entry for good."""
    forget_many([item_id])


def forget_many(ids: list[str]) -> None:
    """Delete entries for good: one save of the bin's list, then their files (the
    Recycle Bin can take many seconds: never on the UI thread for many)."""
    wanted = set(ids)
    with _lock:
        all_ = load()
        gone = [i for i in all_ if i.id in wanted]
        if gone:
            _save([i for i in all_ if i.id not in wanted])
    for i in gone:
        _destroy(i)


def empty(kind: str | None = None) -> None:
    with _lock:
        all_, ok = _read(tries=10)
        if not ok:   # saving [] would drop the entries that couldn't be read
            log.warning("the bin's list is locked: not emptying it")
            return
        keep = [i for i in all_ if kind is not None and i.kind != kind]
        for i in all_:
            if i not in keep:
                _destroy(i)
        _save(keep)


def prune() -> int:
    """Let go of what's been in the bin too long (run at startup, and after sounds went
    in). How many sounds that were."""
    with _lock:
        all_ = load()
        kept, gone = _split(all_)
        if gone:
            _save(kept)
    for i in gone:   # (the Recycle Bin can take many seconds: not holding up the bin)
        _destroy(i)
    return sum(i.kind == SOUND for i in gone)


def _split(all_: list[Item]) -> tuple[list[Item], list[Item]]:
    """(still within its days, too old)"""
    cutoff = time.time() - KEEP_DAYS * 86400
    return [i for i in all_ if i.when >= cutoff], [i for i in all_ if i.when < cutoff]


def _prune(all_: list[Item]) -> list[Item]:
    kept, gone = _split(all_)
    for i in gone:
        _destroy(i)
    return kept


def _destroy(item: Item) -> None:
    if item.kind != SOUND:
        return
    waits = _waits(item)
    f = waits or _in_bin(item.data.get("file", ""))
    img = _in_bin(item.data.get("image", ""))
    try:
        if f is not None and (waits or _ours(f)) and f.exists():
            stream.shut_file(str(f))
            if not (library.USE_RECYCLE_BIN and library.recycle(f)):
                f.unlink(missing_ok=True)
        if f is not None and (waits or _ours(f)):
            sourceinfo.remove(f, item.data.get("source") or {})
        if img is not None and img.parent == folder():
            img.unlink(missing_ok=True)
    except OSError:
        log.warning("couldn't delete %s", f, exc_info=True)


def ago(when: float, now: float | None = None) -> str:
    """"just now", "5 min ago", "3 hours ago", "2 days ago"."""
    s = max(0, (now or time.time()) - when)
    if s < 60:
        return _("just now")
    if s < 3600:
        return _("{n} min ago", n=int(s // 60))
    if s < 86400:
        return ngettext("{n} hour ago", "{n} hours ago", int(s // 3600))
    return ngettext("{n} day ago", "{n} days ago", int(s // 86400))
