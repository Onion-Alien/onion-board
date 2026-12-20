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
        "unused/other.txt",
    ):
        p = internal / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 4096)
    return root


def test_startup_files_separates_early_and_app_phases(tmp_path):
    app_dir = _fake_install(tmp_path)
    all_files = prewarm.startup_files(app_dir, include_early=True)
    app_only = prewarm.startup_files(app_dir, include_early=False)

    all_names = {p.name for p in all_files}
    app_names = {p.name for p in app_only}

    assert "OnionBoard.exe" in all_names
    assert "Qt6Core.dll" in all_names
    assert "libscipy_openblas64.dll" in all_names
    assert "libportaudio64bit.dll" in all_names
    assert "other.txt" not in all_names

    assert "OnionBoard.exe" not in app_names
    assert "Qt6Core.dll" not in app_names
    assert "libscipy_openblas64.dll" in app_names
    assert "libportaudio64bit.dll" in app_names
    assert "libsndfile_x64.dll" in app_names


def test_warm_files_reads_all_and_cli_exits_zero(tmp_path):
    app_dir = _fake_install(tmp_path)
    files = prewarm.startup_files(app_dir, include_early=True)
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
