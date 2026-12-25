"""A settings save that fails because another program has config.json open: it's tried again
by itself, says so only when it keeps failing, and the log names the program."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from soundboard.sounds import library, saving
from soundboard.ui.window import windowoptions
from soundboard.win import filelock
from test_mainwindow import window  # noqa: F401 - the fixture

LAZY_TABS = True


@pytest.fixture
def locked(window, monkeypatch):  # noqa: F811
    """config.json held by something: no save gets through while locked[0]."""
    real, held = Path.replace, [True]

    def replace(self, target):
        if held[0] and Path(target) == library.CONFIG_PATH:
            raise PermissionError(32, "being used by another process")
        return real(self, target)
    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(saving, "CONFIG_LOCK_WAIT_S", 0.0)
    window.told = []
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: window.told.append(text))
    return held


def _save(w, qapp):
    w._save_now()
    assert w._saver.flush(10)
    end = time.monotonic() + 5
    before = w._save_fails
    while w._save_fails == before and not w._save_failed_shown and time.monotonic() < end:
        qapp.processEvents()
        if before == 0 and w._save_fails == 0 and not w._save_again.isActive():
            time.sleep(0.01)
    qapp.processEvents()


def test_a_save_blocked_for_a_moment_is_saved_again_and_says_nothing(window, qapp, locked):  # noqa: F811
    window.cfg.sound_vol = 0.31
    _save(window, qapp)
    assert window._save_fails == 1 and window._save_again.isActive() and not window.told
    locked[0] = False   # let go: the retry saves it, with no change made since
    window._save_again.setInterval(1)
    window._save_again.start()
    end = time.monotonic() + 10
    while window._save_fails and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)
    assert json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))["sound_vol"] == 0.31
    assert not window._save_again.isActive() and not window.told


def test_a_save_that_keeps_failing_says_so_once(window, qapp, locked):  # noqa: F811
    window._save_again.setInterval(10 ** 7)
    window.show()   # (in the tray it waits until somebody can see it)
    for n in range(1, windowoptions.SAVE_TRIES + 3):
        window._on_saved(False)
        assert len(window.told) == (n >= windowoptions.SAVE_TRIES)
    assert window._save_again.isActive()   # still trying


@pytest.mark.windows
def test_the_log_names_the_program_holding_the_file(tmp_path):
    f = tmp_path / "config.json"
    f.write_text("{}")
    assert filelock.holders(f) == []
    p = subprocess.Popen([sys.executable, "-c",
                          "import sys; f = open(sys.argv[1]); print('open', flush=True); input()",
                          str(f)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "open"
        got = filelock.holders(f)
        assert got and "ython" in got[0]
        with pytest.raises(PermissionError):   # what the save met
            (tmp_path / "new").write_text("x")
            (tmp_path / "new").replace(f)
    finally:
        p.communicate("\n", timeout=10)
