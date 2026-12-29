"""A disk or a virus scan that takes its time over a file holds up a thread, never the
window: the window stood still for 15 and 25 s in the two places here."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

from conftest import process_events
from test_mainwindow import window  # noqa: F401 - fixture

LAZY_TABS = True   # the Voice tab not made yet, as when the add-ons' check answers at start
ROOT = Path(__file__).resolve().parent.parent.parent

# The app itself (main.py), started up to where it would wait for clicks: what opening
# Settings from a guide still has to read from disk.
_APP = """
import runpy, sys, os
sys.path.insert(0, {root!r})
from PySide6.QtWidgets import QApplication
from engine.playback import engine
from soundboard.control.hotkeys import winkeys
for name in ("set_main_device", "set_mon_device", "set_mic_device"):
    setattr(engine.Engine, name, lambda self, n: None)
winkeys.Hotkeys.register = lambda self, m: None

def clicked(*_):
    w = next(x for x in QApplication.topLevelWidgets() if type(x).__name__ == "MainWindow")
    before = set(sys.modules)
    from soundboard.features.setup.guides import chatguide
    guide = set(sys.modules)
    chatguide.open_clean_mic(w)
    assert w.setctl.settings_open()
    print("NEW", sorted(m for m in set(sys.modules) - guide if m.startswith("soundboard")),
          flush=True)
    os._exit(0)
QApplication.exec = staticmethod(clicked)
sys.argv = ["main.py"]
runpy.run_path({main!r}, run_name="__main__")
"""


def test_settings_opened_from_a_guide_reads_no_code_from_disk(tmp_path):
    for d in ("profile", "ad", "lad"):
        (tmp_path / d).mkdir()
    (tmp_path / "profile" / "config.json").write_text(
        json.dumps({"setup_done": True, "update_check": False}), encoding="utf-8")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "ONIONBOARD_NO_STATS": "1",
           "ONIONBOARD_PROFILE_DIR": str(tmp_path / "profile"),
           "ONIONBOARD_INSTANCE": f"test-{os.getpid()}",
           "APPDATA": str(tmp_path / "ad"), "LOCALAPPDATA": str(tmp_path / "lad")}
    ran = subprocess.run([sys.executable, "-c",
                          _APP.format(root=str(ROOT), main=str(ROOT / "main.py"))],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    assert "NEW []" in ran.stdout, ran.stdout[-1500:] + ran.stderr[-1500:]


def test_a_language_file_that_wont_open_holds_up_no_window(window, qapp, monkeypatch):  # noqa: F811
    from soundboard.addons import autoupdate, modules, watchaddon
    from soundboard.online.network import net
    from soundboard.speech.realtime import translation
    spanish = SimpleNamespace(id="translate-es", kind="translation", voice={"url": "x"})
    asked_by, opens, got = [], threading.Event(), []

    def is_downloaded(_m):
        asked_by.append(threading.current_thread())
        opens.wait(3)
        return True
    for name in ("_newer_pocket", "_newer_ai", "_newer_trainer"):
        monkeypatch.setattr(autoupdate, name, lambda: None)
    monkeypatch.setattr(net, "allowed", lambda feature: True)
    monkeypatch.setattr(watchaddon, "check_update", lambda: None)
    monkeypatch.setattr(modules, "discover", lambda *a: [spanish])
    monkeypatch.setattr(translation, "is_downloaded", is_downloaded)
    monkeypatch.setattr(translation, "voice_ready", lambda m: False)
    # (what's done with the answer needs the Voice tab: test_addon_updates_and_the_voice_tab)
    monkeypatch.setattr(window.tabctl, "when_made", lambda key, then: False)
    monkeypatch.setattr(window.updctl, "_update_voice_addons",
                        lambda found: got.append(found.voiceless))
    window.cfg.update_check = window.cfg.update_auto = True

    window.updctl.check_addons_at_start(watch=False)
    assert process_events(qapp, lambda: bool(asked_by))
    assert asked_by[0] is not threading.main_thread()
    assert got == []                       # still waiting for the file, and the window isn't
    opens.set()
    assert process_events(qapp, lambda: bool(got))
    assert got == [{"translate-es"}]
    assert threading.main_thread() not in asked_by
