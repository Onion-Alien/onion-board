"""Settings > Storage > Change: the sounds folder moves to a folder the user picks
("D:\\Sound Effects"), or back to the default one in the app folder.

Nothing is lost if it stops half-way: the library's files are first *copied* to the new
folder (on a thread: copy_over), then the window switches over in one step (commit:
library-folder.txt names the new folder, the sounds name their new files and the
settings are saved), and only then do the old files go (drop_old). A copy that fails,
or settings that can't be saved, leave everything as it was and delete the copies.

Only the library's own files move: the sounds' audio and the text file next to a
download's (sourceinfo). Anything else in the old folder stays there. With "Organize
sounds by source" off, they land straight in the new folder, no YouTube / My sounds
folders."""
from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from soundboard.i18n import _
from soundboard.sounds import files, paths, saving
from soundboard.sounds.config import Config, SoundMeta

log = logging.getLogger(__name__)


class Refused(Exception):
    """The folder can't be used: the message says why, in words for the user."""


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(p)))


def _inside(a: Path, b: Path) -> bool:
    """`a` is `b` or in it."""
    a_n, b_n = _norm(a), _norm(b)
    return a_n == b_n or a_n.startswith(os.path.join(b_n, ""))


def check(target: str | Path) -> Path:
    """`target` as the new sounds folder (made if it isn't there), or Refused."""
    p = Path(target)
    if not p.is_absolute():
        raise Refused(_("Pick a folder on this PC."))
    p = Path(os.path.normpath(p))
    here = paths.SOUNDS_DIR
    if _norm(p) == _norm(here):
        raise Refused(_("Your sounds are already in that folder."))
    if p.parent == p:
        raise Refused(_("Pick a folder, not a whole drive."))
    if _norm(p) != _norm(paths.default_sounds_dir()) and (
            _inside(p, paths.APP_DIR) or _inside(paths.APP_DIR, p)):
        raise Refused(_("Onion Board keeps its own files there. Pick another folder."))
    if _inside(p, here) or _inside(here, p):
        raise Refused(_("Pick a folder that isn't inside the one your sounds are in now, "
                        "or around it."))
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".onionboard-write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise Refused(_("Onion Board can't save files in that folder ({error}).",
                        error=e.strerror or e)) from e
    return p


def library_files(metas: Iterable[SoundMeta]) -> list[Path]:
    """The library's own audio files the sounds use, each once, that are there."""
    seen: dict[str, Path] = {}
    for m in metas:
        p = Path(m.file)
        if files.owns(p) and _norm(p) not in seen and paths.readable_file(p):
            seen[_norm(p)] = p
    return list(seen.values())


def _free_path(want: Path, taken: set[str]) -> Path:
    """`want`, or "Name (2).ext"... when there's a file there or another sound took it."""
    for n in range(1, 10000):
        p = want if n == 1 else want.with_name(f"{want.stem} ({n}){want.suffix}")
        if _norm(p) not in taken and not p.exists():
            taken.add(_norm(p))
            return p
    raise OSError(f"no free file name for {want.name} in {want.parent}")


def copy_over(found: list[Path], new: Path, progress: Callable[[float], None] | None = None,
              stop: threading.Event | None = None) -> dict[str, str] | None:
    """Copy `found` (library_files) into `new`, each in its library folder (or straight
    in, not organized by source): {old file: new file}. None if `stop` was set (the
    copies are deleted again); OSError (the copies deleted too) when one fails, or
    there isn't room."""
    old = paths.SOUNDS_DIR
    need = sum(p.stat().st_size for p in found)
    free = shutil.disk_usage(new).free
    if need > free - 64 * 2**20:   # some room left over for the settings and the rest
        raise OSError(_("there isn't enough room on that drive"))
    moved: dict[str, str] = {}
    made: list[Path] = []
    taken: set[str] = set()
    try:
        for i, p in enumerate(found):
            if stop is not None and stop.is_set():
                _remove(made)
                return None
            sub = p.parent.relative_to(old).as_posix() if p.parent != old else ""
            where = new / files.home(sub) if sub else new
            where.mkdir(parents=True, exist_ok=True)
            to = _free_path(where / p.name, taken)
            shutil.copy2(p, to)
            made.append(to)
            info = p.with_suffix(".txt")   # a download's "where it came from"
            if info.is_file():
                shutil.copy2(info, to.with_suffix(".txt"))
                made.append(to.with_suffix(".txt"))
            moved[str(p)] = str(to)
            if progress is not None:
                progress((i + 1) / len(found))
    except BaseException:
        _remove(made)
        raise
    return moved


def _remove(made: list[Path]) -> None:
    for p in made:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            log.warning("couldn't remove the copy %s", p, exc_info=True)
    for d in sorted({p.parent for p in made}, key=lambda d: -len(d.parts)):
        try:
            d.rmdir()   # only goes when empty
        except OSError:
            pass


def _point_at(new: Path) -> None:
    """library-folder.txt says `new`, or goes when `new` is the default folder."""
    pointer = paths.APP_DIR / paths.LIBRARY_POINTER
    if _norm(new) == _norm(paths.default_sounds_dir()):
        pointer.unlink(missing_ok=True)
    else:
        saving.atomic_write_text(pointer, str(new))


def commit(cfg: Config, more: Iterable[SoundMeta], moved: dict[str, str], new: Path) -> bool:
    """On the UI thread, after copy_over: the library is in `new` from now on (the
    sounds in `cfg`, and `more`: ones on the Undo bar, name their copies). False, with
    everything as it was, if the settings can't be saved."""
    from soundboard.sounds import library
    old = paths.SOUNDS_DIR
    metas = [*cfg.sounds, *more]
    was = {id(m): m.file for m in metas}
    try:
        _point_at(new)
    except OSError:
        log.warning("couldn't write %s", paths.LIBRARY_POINTER, exc_info=True)
        return False
    library.SOUNDS_DIR = new   # (every part of the library reads it from here on)
    by_name = {_norm(k): v for k, v in moved.items()}
    for m in metas:
        m.file = by_name.get(_norm(m.file), m.file)
    if cfg.save():
        log.info("the sounds folder moved: %d file(s), to a %s folder", len(moved),
                 "default" if _norm(new) == _norm(paths.default_sounds_dir()) else "picked")
        return True
    log.warning("couldn't save the settings: the sounds folder stays where it was")
    for m in metas:
        m.file = was[id(m)]
    library.SOUNDS_DIR = old
    try:
        _point_at(old)
    except OSError:
        log.warning("couldn't put %s back", paths.LIBRARY_POINTER, exc_info=True)
    return False


def drop_old(moved: dict[str, str], old: Path) -> int:
    """After commit, off the UI thread: the old files go, and the library folders in
    `old` that are empty now. Returns how many couldn't (open in another program:
    they're left where they were, not used any more)."""
    stuck = 0
    for was in moved:
        p = Path(was)
        for f in (p, p.with_suffix(".txt")):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                log.warning("couldn't remove %s after the move", f, exc_info=True)
                stuck += f == p
    for d in sorted({Path(w).parent for w in moved}, key=lambda d: -len(d.parts)):
        if d != old and _inside(d, old):
            try:
                d.rmdir()
            except OSError:
                pass
    return stuck
