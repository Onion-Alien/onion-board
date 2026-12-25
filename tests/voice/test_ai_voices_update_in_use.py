"""Updating AI voices while its reader of the computer voices runs (piper.let_go): the
reader's process sits in the add-on's folder, which Windows then won't let go of."""
import os
import subprocess
import sys

import pytest

from soundboard.speech.voices import piper

READER = "import sys\nprint('{\"ready\": true}', flush=True)\nsys.stdin.read()\n"


def test_the_reader_lets_go_of_the_add_on_while_it_is_replaced(tmp_path):
    folder = tmp_path / "ai-voices"
    folder.mkdir()
    (folder / "reader.py").write_text(READER, encoding="utf-8")
    r = piper.PiperReader(lambda: ([sys.executable, str(folder / "reader.py")], folder))
    try:
        r._start()
        proc = r._proc
        assert isinstance(proc, subprocess.Popen) and proc.poll() is None
        if sys.platform == "win32":
            with pytest.raises(OSError):   # what the update ran into
                os.rename(folder, tmp_path / "old")
        with piper.let_go():
            assert proc.poll() is not None
            os.rename(folder, tmp_path / "old")
            os.rename(tmp_path / "old", folder)
            with pytest.raises(RuntimeError, match="being updated"):   # not into the middle
                r._start()
        r._start()   # and it reads again afterwards
        assert r._proc is not None and r._proc.poll() is None
    finally:
        r.close()


def test_the_reader_comes_back_when_the_update_fails():
    r = piper.PiperReader(lambda: None)
    with pytest.raises(OSError):
        with piper.let_go():
            raise OSError("disk full")
    with pytest.raises(RuntimeError, match="install AI voices"):   # (asked for, not refused)
        r._start()
