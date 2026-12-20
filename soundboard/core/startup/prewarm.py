"""Pre-read the frozen app's startup binaries outside the Windows loader lock.

Read startup files in parallel so the OS can cache their pages before import.
The benefit depends on the disk, scanner and current cache contents.

Two entry points, stdlib-only (no Qt, no numpy, no sound library):
- `cli()` for `OnionBoard.exe --warm-install` (called by
  tools/packaging/installer/OnionBoard.iss right before the Finish page opens Onion Board
  for the first time)
- `start_background()` for a cold normal start (called from main.py right after the
  early loading screen is up, warming the heavy DLLs MainWindow is about to load)
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
import sys
import threading
import time

CHUNK = 256 * 1024          # 256 KiB per read: fast sequential I/O, low memory
DEFAULT_TIMEOUT_S = 15.0    # hard cap so a busy disk can never stall an install
DEFAULT_WORKERS = 4

# Relative globs under `_internal` for binaries loaded during every normal start.
# `PHASE_EARLY` are already needed for main.py / earlystart (QtWidgets); `PHASE_APP`
# are loaded next by app.py / MainWindow (numpy, audio, OpenSSL, QtNetwork, sqlite3).
PHASE_EARLY = (
    "python3*.dll",
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Widgets.dll",
    "PySide6/QtCore.pyd",
    "PySide6/QtGui.pyd",
    "PySide6/QtWidgets.pyd",
    "PySide6/plugins/platforms/qwindows.dll",
    "shiboken6/*.dll",
    "shiboken6/*.pyd",
)

PHASE_APP = (
    "numpy.libs/*.dll",
    "numpy/_core/*.pyd",
    "_sounddevice_data/**/*.dll",
    "_soundfile_data/*.dll",
    "libcrypto-*.dll",
    "libssl-*.dll",
    "sqlite3.dll",
    "dsp/obdsp.dll",
    "PySide6/Qt6Network.dll",
    "PySide6/QtNetwork.pyd",
)


def startup_files(app_dir: Path, *, include_early: bool = True) -> list[Path]:
    """Existing startup binaries under `app_dir` (the folder beside OnionBoard.exe)."""
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        if p.is_file() and p not in seen:
            seen.add(p)
            found.append(p)

    if include_early:
        _add(app_dir / "OnionBoard.exe")
    internal = app_dir / "_internal"
    if not internal.is_dir():
        return found
    patterns = (PHASE_EARLY + PHASE_APP) if include_early else PHASE_APP
    for pat in patterns:
        for match in sorted(internal.glob(pat)):
            _add(match)
    return found


def _read_file(path: Path, deadline: float) -> bool:
    """Read `path` through in chunks until EOF or `deadline`. True if read to EOF."""
    if time.monotonic() >= deadline:
        return False
    try:
        with open(path, "rb") as fh:
            while fh.read(CHUNK):
                if time.monotonic() >= deadline:
                    return False
        return True
    except OSError:
        return False


def warm_files(files: list[Path], *, timeout_s: float = DEFAULT_TIMEOUT_S,
               workers: int = DEFAULT_WORKERS) -> int:
    """Read `files` in parallel up to `timeout_s`. Returns how many finished to EOF."""
    if not files or timeout_s <= 0:
        return 0
    deadline = time.monotonic() + timeout_s
    n_workers = max(1, min(workers, len(files)))
    done = 0
    pending = deque(files)
    lock = threading.Lock()

    def read():
        nonlocal done
        while time.monotonic() < deadline:
            with lock:
                if not pending:
                    return
                path = pending.popleft()
            if _read_file(path, deadline):
                with lock:
                    done += 1

    # A file read can stay in the kernel past the deadline. Daemon workers are
    # never joined by interpreter shutdown (including the installer's helper).
    threads = [threading.Thread(target=read, name="prewarm-read", daemon=True)
               for _ in range(n_workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0., deadline - time.monotonic()))
    with lock:
        return done


def _start(base: Path, include_early: bool, timeout_s: float) -> threading.Thread:
    deadline = time.monotonic() + timeout_s

    def warm():
        try:
            files = startup_files(base, include_early=include_early)
            warm_files(files, timeout_s=deadline - time.monotonic())
        except OSError:
            pass  # files can disappear during an update

    thread = threading.Thread(target=warm, name="prewarm", daemon=True)
    thread.start()
    return thread


def cli(argv: list[str] | None = None) -> int:
    """Best-effort installer helper. Include directory discovery in the deadline."""
    args = list(argv or ())
    if args and not args[0].startswith("-"):
        base = Path(args[0])
    elif getattr(sys, "frozen", False):
        base = Path(sys.executable).parent
    else:
        return 0
    _start(base, True, DEFAULT_TIMEOUT_S).join(DEFAULT_TIMEOUT_S)
    return 0


_bg_started = False


def start_background(timeout_s: float = DEFAULT_TIMEOUT_S) -> threading.Thread | None:
    """Warm the remaining app DLLs without delaying startup or shutdown."""
    global _bg_started
    if _bg_started or not getattr(sys, "frozen", False):
        return None
    _bg_started = True
    return _start(Path(sys.executable).parent, False, timeout_s)
