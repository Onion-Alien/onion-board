"""A start that can't load one of the app's own files: wait for the file, else say what to do.

Right after an install or update a virus scanner can hold a new file, hide it or take it
away. The app then ended in Python's "Unhandled exception in script" box, which tells
nobody what to do, though the same copy often opened fine a little later. Now main.py tries
the import again for a few seconds (`try_again`), and only then says in plain words that
the file is missing and where to get it again (`explain`).

Nothing of Qt or the sound library here: they are what may be missing.
"""
from __future__ import annotations

import importlib
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

WAIT_S = 8.0    # how long a file gets to come back before the box
EVERY_S = 0.5
RELEASES = "https://github.com/Onion-Alien/onion-board/releases/latest"

came_back = False   # this start only worked on another try (app.py counts it)


def ours(exc: BaseException) -> bool:
    """A file of the installed app that didn't load (never from source: there the error
    itself is what a developer needs)."""
    return isinstance(exc, ImportError) and bool(getattr(sys, "frozen", False))


def try_again(exc: BaseException, load, installing=lambda: False, sleep=time.sleep,
              clock=time.monotonic):
    """`load()` (main.py's import of the app) until it works, for WAIT_S at most: what it
    returned, or None. `installing`: an installer started replacing the files, so stop."""
    global came_back
    if not ours(exc):
        return None
    end = clock() + WAIT_S
    while clock() < end and not installing():
        sleep(EVERY_S)
        importlib.invalidate_caches()   # Python remembers what was in a folder
        try:
            got = load()
        except ImportError:
            continue
        except Exception:  # noqa: BLE001 - half loaded the first time: the box, not a crash
            log.debug("trying the import again failed", exc_info=True)
            return None
        came_back = True
        return got
    return None


def file_state(exc: BaseException, base: Path | None = None) -> str:
    """What's up with the file `exc` is about, as one fixed word: `gone` (no such file),
    `held` (another program has it open), `refused` (Windows won't let us read it), `there`
    (it can be read, so it's damaged or needs another that's missing), or "" (can't tell)."""
    if not isinstance(exc, ImportError):
        return ""
    path = Path(exc.path) if exc.path else None
    if path is None or path.suffix.lower() not in (".pyd", ".dll"):
        bundle = base or getattr(sys, "_MEIPASS", None)
        if not bundle or not exc.name:
            return ""
        path = Path(bundle, *exc.name.split(".")).with_suffix(".pyd")
    try:
        # not open(): it says "permission denied" for a held file too
        import _winapi
        _winapi.CloseHandle(_winapi.CreateFile(
            str(path), _winapi.GENERIC_READ, 7, 0, _winapi.OPEN_EXISTING, 0, 0))
        return "there"
    except ImportError:   # not Windows
        return "there" if path.exists() else "gone"
    except OSError as e:
        return {2: "gone", 3: "gone", 32: "held"}.get(getattr(e, "winerror", 0) or 0, "refused")


def explain(exc: BaseException, app_dir: Path, box=None, browse=None) -> bool:
    """The box about a missing file, in the user's language; OK opens the download page.
    False: not that kind of error (or no box could be shown), so it's raised as before."""
    if not ours(exc) or os.name != "nt":
        return False
    try:
        from soundboard import i18n
        from soundboard.i18n import _
        i18n.startup(app_dir)
        text = _("Onion Board can't open because one of its files is missing or damaged. "
                 "Press OK to open the download page, then install Onion Board again. Your "
                 "sounds and settings stay.\n\nIf it happens again, your antivirus may be "
                 "removing the file.")
        if (box or _message_box)(text):
            if browse is None:
                import webbrowser
                browse = webbrowser.open
            browse(RELEASES)
        return True
    except Exception:  # noqa: BLE001 - then the error itself is all there is to show
        log.debug("couldn't explain the failed start", exc_info=True)
        return False


def _message_box(text: str) -> bool:
    """Windows' own box, on top (the loading screen may still be up). True on OK."""
    import ctypes
    # OK and Cancel, the warning icon, in front of everything
    flags = 0x1 | 0x30 | 0x10000 | 0x40000
    return ctypes.windll.user32.MessageBoxW(None, text, "Onion Board", flags) == 1
