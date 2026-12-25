"""First-launch binary pre-warming (soundboard.core.startup.prewarm) and lean app.py imports."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from soundboard.core.startup import prewarm


def _fake_install(root: Path) -> Path:
    (root / "OnionBoard.exe").write_bytes(b"exe" * 1024)
    internal = root / "_internal"
    for rel in (
        "python313.dll",
        "PySide6/Qt6Core.dll",
        "PySide6/QtWidgets.pyd",
        "shiboken6/Shiboken.pyd",
        "numpy.libs/libscipy_openblas64.dll",
        "numpy/_core/_multiarray_umath.pyd",
        "_sounddevice_data/portaudio-binaries/libportaudio64bit.dll",
        "_soundfile_data/libsndfile_x64.dll",
        "libcrypto-3.dll",
        "dsp/obdsp.dll",
        "engine/obengine.dll",
        "rnnoise/rnnoise.dll",
        "unused/other.txt",
    ):
        p = internal / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 4096)
    return root


def test_startup_files_come_in_the_order_a_start_needs_them(tmp_path):
    names = [p.name for p in prewarm.startup_files(_fake_install(tmp_path))]
    # every Python module is in the exe: read first, then Qt, then the audio and the rest
    assert names[0] == "OnionBoard.exe"
    assert (names.index("Qt6Core.dll") < names.index("libscipy_openblas64.dll")
            < names.index("libportaudio64bit.dll"))
    assert {"libsndfile_x64.dll", "obengine.dll", "rnnoise.dll"} <= set(names)
    assert "other.txt" not in names


def test_a_start_reads_the_exe_and_qt_too_one_file_at_a_time(tmp_path, monkeypatch):
    """The exe and Qt's files were left out, so a hard disk fetched them in ~1,500 jumps;
    and four files read at once made it jump between them."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(_fake_install(tmp_path) / "OnionBoard.exe"))
    monkeypatch.setattr(prewarm, "_bg_started", False)
    monkeypatch.setattr(prewarm, "_began", 0.0)
    monkeypatch.setattr(prewarm, "_ended", 0.0)
    read, busy, at_once = [], [], []
    real = prewarm._read_file

    def spy(path, deadline):
        busy.append(path)
        at_once.append(len(busy))
        read.append(path.name)
        try:
            return real(path, deadline)
        finally:
            busy.remove(path)
    monkeypatch.setattr(prewarm, "_read_file", spy)
    monkeypatch.setattr(prewarm, "FAST_BPS", 1e15)   # a disk that isn't fast
    assert prewarm.read_s() == 0.0
    thread = prewarm.start_background()
    assert thread is not None
    thread.join(5)
    assert read[0] == "OnionBoard.exe" and "Qt6Core.dll" in read and "libcrypto-3.dll" in read
    assert max(at_once) == 1
    took = prewarm.read_s()
    assert 0.0 <= took < 5.0 and prewarm.read_s() == took   # stops with the reading


def test_a_start_stops_reading_when_the_files_are_cached(tmp_path, monkeypatch):
    """Read in no time: Windows has the files in memory (or the disk is quick), and
    reading 95 MB again would only slow a start on a weak PC. The exe says nothing: the
    virus scanner reads it as it starts, so it's always cached."""
    files = prewarm.startup_files(_fake_install(tmp_path))
    read = []
    monkeypatch.setattr(prewarm, "_read_file", lambda p, _end: read.append(p.name) or True)
    monkeypatch.setattr(prewarm, "FAST_BPS", 1)
    prewarm._read_in_order(files, prewarm.time.monotonic() + 5)
    assert read == ["OnionBoard.exe", "Qt6Core.dll"]


def test_main_reads_the_files_before_the_first_qt_import():
    """Behind the loading screen it came too late: showing that loads most of Qt."""
    text = (Path(__file__).parents[2] / "main.py").read_text(encoding="utf-8")
    assert text.index("prewarm.start_background()") < text.index("import bootmark")
    assert text.index("import bootmark") < text.index("earlystart.show(")


def test_warm_files_reads_all_and_cli_exits_zero(tmp_path):
    app_dir = _fake_install(tmp_path)
    files = list(prewarm.startup_files(app_dir))
    assert prewarm.warm_files(files, timeout_s=5.0, workers=2) == len(files)
    assert prewarm.cli([str(app_dir)]) == 0
    assert prewarm.cli([]) == 0


def test_app_import_stays_lean():
    """Importing soundboard.core.app must not drag in numpy, audio, or QtWidgets."""
    code = (
        "import sys; import soundboard.core.app; "
        "heavy = [m for m in ('numpy', 'sounddevice', 'soundfile', "
        "'PySide6.QtWidgets', 'soundboard.sounds.library') if m in sys.modules]; "
        "assert not heavy, f'eagerly imported: {heavy}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("stage", ["discovery", "read"])
@pytest.mark.parametrize("mode", ["installer", "background"])
def test_stuck_io_does_not_hold_process_open(tmp_path, mode, stage):
    # Run in a child so this also exercises Python's interpreter shutdown hooks.
    code = """
import runpy, sys, threading
from soundboard.core.startup import prewarm
entered = threading.Event()
def stuck(*args, **kwargs):
    entered.set()
    threading.Event().wait()
base, mode, stage = sys.argv[1:]
if stage == "discovery":
    prewarm.startup_files = stuck
else:
    prewarm._read_file = stuck
if mode == 'installer':
    prewarm.DEFAULT_TIMEOUT_S = 0.25
    sys.argv = ['main.py', '--warm-install', base]
    try:
        runpy.run_path('main.py', run_name='__main__')
    except SystemExit as result:
        assert result.code == 0
else:
    sys.frozen = True
    sys.executable = base + '/OnionBoard.exe'
    prewarm.start_background(timeout_s=60)
assert entered.wait(2)
"""
    result = subprocess.run([sys.executable, "-c", code, str(_fake_install(tmp_path)),
                             mode, stage],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
