"""Importing the main window leaves out what only a later click needs (Settings, Edit
sound, backups, sound packs, Tor, the clip editor, ...): each is imported by the code
that uses it, the first time it runs, so less Python is loaded before the window shows."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

LATER = (
    "soundboard.features.autoplay.tab",
    "soundboard.features.autoplay.runner",
    "soundboard.features.sounds.editor.dialogs",
    "soundboard.features.effects.speedpitch",
    "soundboard.features.settings.settings",
    "soundboard.core.userdata.backup",
    "soundboard.sounds.boards.packs",
    "soundboard.features.apps.clipeditor",
    "soundboard.online.network.tor",
    "soundboard.features.setup.devices.audiorecovery",
    "soundboard.control.api.streamapi",
    "soundboard.features.sounds.youtube.ytsearch",
    "soundboard.features.sounds.overlays.overlaywindow",
    "soundboard.features.voice.effects.voiceadvanced",
    "soundboard.features.voice.voicepanel",
    "soundboard.features.apps.appspanel",
    "soundboard.features.pocket.pockettab",
    "soundboard.features.radio.radiopanel",
    "soundboard.features.store.storetab",
    "soundboard.ui.window.resources.resourcemonitor",
    "soundboard.ui.bun.brand.splash",
)

# in a fresh Python: this test process has imported everything already
CHECK = r"""
import sys
import soundboard.ui.window.mainwindow
print("\n".join(m for m in sys.argv[1:] if m in sys.modules))
"""


def test_main_window_import_leaves_the_later_modules_out():
    r = subprocess.run([sys.executable, "-c", CHECK, *LATER], cwd=ROOT, capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    loaded = r.stdout.split()
    assert not loaded, f"imported with the main window: {loaded}"
