"""Deleting the app's own download folders in %TEMP%, never on the window's thread.

On a slow drive, or with a virus scanner reading the file that just came, deleting one
took seconds and the window stood still for as long. `drop` only notes the folder and
returns; one worker deletes them, one after the other. A folder that can't go yet (its
file is still open somewhere) is tried again with the next one; what's left when the app
closes goes at the next launch (app.clean_temp_leftovers). A new download can't meet one
being deleted: each gets a new folder of its own (ytsites.temp_folder).
"""
from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path

from soundboard.online.youtube import ytfetch, ytsites
from soundboard.ui.kit import worker

log = logging.getLogger(__name__)

PACK_PREFIX = "sb-packcame-"   # a free pack's sounds as they come (packdownloads)
PREFIXES = (ytsites.TEMP_PREFIX, PACK_PREFIX)

_lock = threading.RLock()
_waiting: list[Path] = []      # still to delete
_stuck: list[Path] = []        # something had them open: with the next drop
_job: worker.Job | None = None   # the worker going through _waiting


def drop(folder: Path) -> None:
    """Delete this folder of ours soon, on a worker. Returns at once."""
    global _job
    with _lock:
        _waiting.extend(p for p in (*_stuck, folder) if p not in _waiting)
        _stuck.clear()
        if _job is None or not _job.is_alive():
            _job = worker.run(_work, name="temp-drop")


def _work() -> None:
    global _job
    while True:
        with _lock:
            if not _waiting:
                _job = None   # (under the lock: a drop from here on starts a new one)
                return
            folder = _waiting.pop(0)
        try:
            gone = _delete(folder)
        except OSError:
            log.debug("couldn't delete %s", folder.name, exc_info=True)
            gone = False
        if not gone:
            with _lock:
                _stuck.append(folder)


def _delete(folder: Path) -> bool:
    """Delete it, but only if it is a folder the app made for a download, straight in
    the temp folder. False: it's still there."""
    folder = folder.resolve()
    if (not folder.name.startswith(PREFIXES)
            or folder.parent != Path(tempfile.gettempdir()).resolve()):
        return True   # not ours: never touched, nor tried again
    ytfetch._remove(folder)
    return not folder.exists()
