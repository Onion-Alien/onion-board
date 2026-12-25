"""Windows' own error boxes over the app's start."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' error mode")
def test_a_damaged_dll_never_stops_the_start_with_a_windows_box():
    """A cut-off obdsp.dll: Windows' "Bad Image" box came up over the loading screen and the
    app waited behind it, so the card with Repair never showed. main.py has to turn that off
    before anything loads a DLL (its helpers get it from their first lines too)."""
    code = ("import ctypes, runpy; ctypes.windll.kernel32.SetErrorMode(0); "
            "runpy.run_path('main.py', run_name='not_main'); "
            "print('mode', ctypes.windll.kernel32.GetErrorMode() & 1)")
    first = (ROOT / "main.py").read_text(encoding="utf-8")
    assert first.index("no_error_boxes()") < first.index("--render-worker")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         timeout=120, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    assert "mode 1" in out.stdout, out.stderr[-2000:]
