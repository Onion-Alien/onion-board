"""Settings > Storage > Move to another folder…: the folder the library may move to
(check), and the switch-over itself (commit: library-folder.txt names the new folder,
the sounds name their new files and the settings are saved, in one step). The files
are moved by soundboard.sounds.storage.movejobs, which calls commit once they're all there."""
from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from pathlib import Path

from soundboard.i18n import _
from soundboard.sounds.soundfiles import files
from soundboard.sounds import paths, saving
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


def _point_at(new: Path) -> None:
    """library-folder.txt says `new`, or goes when `new` is the default folder."""
    pointer = paths.APP_DIR / paths.LIBRARY_POINTER
    if _norm(new) == _norm(paths.default_sounds_dir()):
        pointer.unlink(missing_ok=True)
    else:
        saving.atomic_write_text(pointer, str(new))


def commit(cfg: Config, more: Iterable[SoundMeta], moved: dict[str, str], new: Path) -> bool:
    """On the UI thread, once the files are there (movejobs): the library is in `new`
    from now on (the sounds in `cfg`, and `more`: ones on the Undo bar, name their
    copies). False, with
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
