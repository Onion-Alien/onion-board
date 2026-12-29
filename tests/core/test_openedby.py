"""Who opened the app, in fixed words (soundboard/core/diagnostics/openedby.py)."""
import subprocess
import sys
from pathlib import Path

import pytest

from soundboard.core.diagnostics import openedby

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name, word", [
    ("explorer.exe", "explorer"), ("Explorer.EXE", "explorer"), ("svchost.exe", "task"),
    ("cmd.exe", "script"), ("OnionBoardSetup-update.tmp", "setup"), ("OnionBoard.exe", "itself"),
    ("Some Private Launcher.exe", "other"), ("", "gone")])
def test_a_program_becomes_a_fixed_word(name, word):
    assert openedby.word(name) == word and word in openedby.BY


def test_how_it_was_started():
    assert openedby.how(["OnionBoard.exe", "--tray"]) == "tray"
    assert openedby.how(["OnionBoard.exe", "--restarted"]) == "restarted"
    assert openedby.how(["OnionBoard.exe"]) == "window"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' process list")
def test_a_real_program_opened_by_a_script():
    code = "from soundboard.core.diagnostics import openedby; print(openedby.by())"
    out = subprocess.run(["cmd.exe", "/c", sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    # (a venv's python.exe starts the real one, so there the script is one step further up)
    assert out.stdout.strip() in ("script", "itself"), out.stderr
