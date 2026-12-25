"""Pre-read the files every start needs, whole and in order, before the start needs them.

Left to itself, a start with nothing in Windows' file cache reads them in some 2,000
little pieces, all over the disk: a page of a Qt DLL here, one of 800 Python modules out
of OnionBoard.exe there. On a hard disk (or an SSD other programs keep busy) each piece
is a wait of its own, and the start took 20 s and more. Read from end to end, the same
files take a second or two, and the start then finds them in the cache.

Two entry points, stdlib-only (no Qt, no numpy, no sound library):
- `cli()` for `OnionBoard.exe --warm-install` (called by
  tools/packaging/installer/OnionBoard.iss right before the Finish page opens Onion Board
  for the first time)
- `start_background()` for every normal start (the first thing main.py does, ahead of
  the first Qt import)
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from pathlib import Path
import sys
import threading
import time

CHUNK = 1024 * 1024         # 1 MiB per read: few jumps on a hard disk, low memory
DEFAULT_TIMEOUT_S = 15.0    # hard cap so a busy disk can never stall an install
DEFAULT_WORKERS = 4         # the installer's: the virus scanner checks 4 files at once
FAST_BPS = 1_000_000_000    # a DLL read quicker than this at a start: the files are in the
                            # cache already (or the disk is that fast), so the rest is left

# Relative globs under `_internal` for binaries loaded during every normal start, in the
# order it needs them: `PHASE_EARLY` for the loading screen (main.py / earlystart),
# `PHASE_APP` for app.py / MainWindow (numpy, audio, OpenSSL, QtNetwork, sqlite3).
PHASE_EARLY = (
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Widgets.dll",
    "PySide6/QtCore.pyd",
    "PySide6/QtGui.pyd",
    "PySide6/QtWidgets.pyd",
    "PySide6/plugins/platforms/qwindows.dll",
    "shiboken6/*.dll",
    "shiboken6/*.pyd",
    "python3*.dll",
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
    "PySide6/plugins/tls/qschannelbackend.dll",
    "engine/*.dll",
    "rnnoise/rnnoise.dll",
)


def startup_files(app_dir: Path) -> Iterator[Path]:
    """Existing startup binaries under `app_dir` (the folder beside OnionBoard.exe), the
    exe first: every Python module of the app is in it. Looked up as they're asked for, so
    the exe is read before any folder is listed."""
    exe = app_dir / "OnionBoard.exe"
    if exe.is_file():
        yield exe
    internal = app_dir / "_internal"
    for pat in PHASE_EARLY + PHASE_APP:   # (no file fits two of them)
        for match in sorted(internal.glob(pat)):
            if match.is_file():
                yield match


def _read_file(path: Path, deadline: float) -> bool:
    """Read `path` through in chunks until EOF or `deadline`. True if read to EOF."""
    if time.monotonic() >= deadline:
        return False
    try:
        buf = bytearray(CHUNK)
        with open(path, "rb", buffering=0) as fh:
            while fh.readinto(buf):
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


_began = _ended = 0.0   # start_background's reading (time.monotonic()), for read_s()


def read_s() -> float:
    """How long this start's reading took, or has taken so far; 0 without one (run from
    source). Long: the disk is what's slow, not the PC."""
    return (_ended or time.monotonic()) - _began if _began else 0.0


def _read_in_order(files: Iterable[Path], deadline: float) -> None:
    """A start's reading: one file at a time (several at once make a hard disk jump
    between them), and no further than Qt's first DLL when that shows there's nothing to
    gain. Not the exe: the virus scanner has just read it whole to let it start, so it's
    in the cache on the coldest start too."""
    for i, path in enumerate(files):
        at = time.perf_counter()
        if not _read_file(path, deadline):
            continue
        took = time.perf_counter() - at
        if i == 1 and path.stat().st_size > FAST_BPS * took:
            return


def _start(base: Path, timeout_s: float, one_by_one: bool = False) -> threading.Thread:
    deadline = time.monotonic() + timeout_s

    def warm():
        global _ended
        try:
            if one_by_one:
                _read_in_order(startup_files(base), deadline)
            else:
                warm_files(list(startup_files(base)), timeout_s=deadline - time.monotonic())
        except OSError:
            pass  # files can disappear during an update
        _ended = time.monotonic()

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
    _start(base, DEFAULT_TIMEOUT_S).join(DEFAULT_TIMEOUT_S)
    return 0


_bg_started = False


def start_background(timeout_s: float = DEFAULT_TIMEOUT_S) -> threading.Thread | None:
    """Read the startup files on a thread, without delaying startup or shutdown."""
    global _bg_started, _began
    if _bg_started or not getattr(sys, "frozen", False):
        return None
    _bg_started, _began = True, time.monotonic()
    return _start(Path(sys.executable).parent, timeout_s, one_by_one=True)
