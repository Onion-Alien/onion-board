"""How much room the sound library takes, and the space limit people can set for it
(Settings > Storage, the setup guide's library step: Config.library_cap_gb).

The library is every file in SOUNDS_DIR: the copies of files added from the PC,
downloads and recordings. A sound linked to a file on the PC takes no room here.
The decoded cache (cachelimit) has its own cap and isn't counted.

The limit is never enforced by dropping a sound: a new sound is saved first, and
when that takes the library over the limit, the "Your library is full" pop-up
(features/sounds/library/libraryfull.py) asks what to do with it.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

from soundboard.sounds import paths

GIB = 2**30   # what Windows' Explorer calls a GB
# the slider's steps, in GB; 0 = No limit (the default: nothing changes for anyone
# until they pick one)
STEPS_GB = (1, 2, 5, 10, 20, 50, 0)


def clean_gb(gb) -> int:
    """A saved limit as one of STEPS_GB (an odd or hand-edited one: No limit)."""
    return gb if type(gb) is int and gb in STEPS_GB else 0


def cap_bytes(cfg) -> int:
    """The limit in bytes, 0 for none."""
    return clean_gb(getattr(cfg, "library_cap_gb", 0)) * GIB


def used(folder: Path | None = None) -> int:
    """Bytes the library's own files take now (SOUNDS_DIR and its folders)."""
    total = 0
    todo = [folder or paths.SOUNDS_DIR]
    while todo:
        d = todo.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            with contextlib.suppress(OSError):
                if e.is_dir(follow_symlinks=False):
                    todo.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    total += e.stat(follow_symlinks=False).st_size
    return total


def over(cfg, now: int | None = None) -> bool:
    """The library takes more than its limit (never with No limit)."""
    cap = cap_bytes(cfg)
    return bool(cap) and (used() if now is None else now) > cap


def step_that_fits(need: int) -> int:
    """The smallest limit (GB) that `need` bytes fit in; 0 (No limit) when none does."""
    return next((gb for gb in STEPS_GB if gb and need <= gb * GIB), 0)


def owned_size(file: str) -> int:
    """Bytes a sound's file takes in the library (0: linked from the PC, or gone)."""
    from soundboard.sounds.soundfiles import files
    if not file or not files.owns(file):
        return 0
    try:
        return Path(file).stat().st_size
    except OSError:
        return 0
