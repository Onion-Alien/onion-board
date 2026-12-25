"""What the app holds in RAM from its first minute, kept from creeping up. A whole start's
own number moves with the window, the sound devices and Windows, so the parts of it that
come out the same every time are held to a limit here: the Python loaded for the main
window, the libraries that come with it and the theme's pictures.

Over a limit? Look for what the change added first: a module only a later click needs is
imported by the code that uses it, a picture can be smaller. Raise the limit only for
something every start needs, and say so in the commit."""
from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent

BLOCKS = 525_000       # pieces of memory Python holds with the main window imported: 506,500
                       # when this was written, 20,000 more is about 1.2 MB
PICTURES_MB = 7        # a theme's texture tiles and its glow behind a 1440p window

# big, and nothing a start needs: each stays with the click or the check that uses it
HEAVY = ("numpy.random", "PIL", "scipy", "curl_cffi", "yt_dlp", "asyncio", "unittest",
         "multiprocessing.pool", "soundboard.features.sounds.overlays.overlayeditor",
         "PySide6.QtWebEngineCore",
         "PySide6.QtMultimedia", "PySide6.QtQml", "PySide6.QtOpenGL", "onnxruntime")

# in a fresh Python: this test process has imported everything already
CHECK = r"""
import gc, sys
import soundboard.ui.window.mainwindow
from engine.dsp import warmup   # (runs by itself right after each start)
warmup._warm()
gc.collect()
print(sys.getallocatedblocks(), *(m for m in sys.argv[1:] if m in sys.modules))
"""


def test_importing_the_main_window_loads_no_more_than_it_did():
    for _ in range(2):   # (over: again, as compiling the app's code first leaves 5 % more)
        r = subprocess.run([sys.executable, "-c", CHECK, *HEAVY], cwd=ROOT,
                           capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr[-2000:]
        blocks, *heavy = r.stdout.split()
        assert not heavy, f"loaded at every start: {heavy}"
        if int(blocks) <= BLOCKS:
            return
    pytest.fail(f"{blocks} pieces of memory after the imports, {BLOCKS} at most")


@pytest.mark.parametrize("textured", [True, False])
def test_a_themes_pictures_stay_small(qapp, monkeypatch, tmp_path, textured):
    """Christmas kept its 600 px snow tile six times over and every theme a window-sized
    picture of its glow: 23 MB in a 1440p window, from the first paint on."""
    from collections import OrderedDict

    from PySide6.QtGui import QImage

    from soundboard.style import palettes, textures
    from soundboard.ui.kit.appearance import theme

    monkeypatch.setattr(textures.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(textures, "_texture_urls", {})
    monkeypatch.setattr(theme, "textures_on", textured)
    too_big = {}
    for name in theme.THEMES:
        monkeypatch.setattr(textures, "_glow_cache", OrderedDict())
        css = theme.stylesheet(name)
        tiles = {u: QImage(u) for u in re.findall(r'background-image:url\("([^"]+)"\)', css)}
        assert bool(tiles) == textured or not theme.THEMES[name].get("texture"), name
        held = sum(t.width() * t.height() * 4 for t in tiles.values())
        if textured:
            tk = dict(theme.THEMES[name])
            glow = textures._glow_pixmap(2560, 1400, 1.0, palettes.is_light_colour(tk["bg"]), tk)
            held += textures._pixmap_bytes(glow)
        if held > PICTURES_MB * 2**20:
            too_big[name] = math.ceil(held / 2**20)
    assert not too_big, f"MB of pictures a theme keeps in RAM: {too_big}"
