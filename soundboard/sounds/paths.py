"""Where the library keeps its files: the app folder in %APPDATA% and the sounds,
cache, pad pictures and config.json in it.

Code reads these as `paths.X` when it runs, not `from paths import X`: tests (and the
library's own moves) point them at another folder.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from soundboard.core import profile
from soundboard.win import winpath

log = logging.getLogger(__name__)


# usable_dir: spelled out through any folder link Windows won't follow (soundboard.win.winpath)
# %APPDATA%\OnionBoard, or OnionBoard-dev for a source copy in the temp folder (core/profile.py)
APP_DIR = winpath.usable_dir(profile.base())
# from when this app was called Soundboard; see config.migrate_from_soundboard()
OLD_APP_DIR = winpath.usable_dir(Path(os.environ.get("APPDATA", Path.home())) / "Soundboard")
# the sounds folder: APP_DIR\sounds, or the one picked in Settings > Storage (the
# path in library-folder.txt, written by soundboard.sounds.storage.relocate). Read before the
# settings, which keep each sound's file relative to it.
LIBRARY_POINTER = "library-folder.txt"


def default_sounds_dir() -> Path:
    return APP_DIR / "sounds"


def _picked_sounds_dir() -> Path | None:
    try:
        text = (APP_DIR / LIBRARY_POINTER).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        log.warning("couldn't read %s: the sounds stay in the default folder",
                    LIBRARY_POINTER, exc_info=True)
        return None
    p = Path(text)
    return p if text and p.is_absolute() else None


SOUNDS_DIR = winpath.usable_dir(_picked_sounds_dir() or default_sounds_dir())
CACHE_DIR = winpath.usable_dir(APP_DIR / "cache")
THUMBS_DIR = winpath.usable_dir(APP_DIR / "thumbs")   # pad pictures (sounds.boards.thumbs)
CONFIG_PATH = APP_DIR / "config.json"
# where install-vbcable.ps1 lives: tools/packaging/installer/ in a source checkout, or the frozen
# app's _internal folder (PyInstaller's _MEIPASS; build.ps1 bundles it at its root)
RESOURCE_DIR = (Path(sys._MEIPASS) if hasattr(sys, "_MEIPASS")   # pyright: ignore[reportAttributeAccessIssue]
                else Path(__file__).resolve().parents[2] / "tools" / "packaging" / "installer")


def readable_file(p: Path) -> bool:
    """Path.is_file for walking a folder: False, and logged, for an entry Windows can't
    look at (a link it can't follow raises WinError 1920), so only that entry is skipped."""
    try:
        return p.is_file()
    except OSError as e:
        log.warning("skipping %s: %r", p, e)
        return False
