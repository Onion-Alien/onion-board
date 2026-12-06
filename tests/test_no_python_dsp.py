"""The audio maths lives in native/ (C++). The old Python copies of it (the sounds bus's
mixers, live effects, stereo pitch shifter and bake) were deleted; this keeps them from
coming back, under their old names or as a new reference folder."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "soundboard"
MESSAGE = "audio maths lives in native/ (C++); don't add Python DSP"

# modules and folders that held the Python audio maths
GONE = [
    "audio/livefx.py",
    "audio/reference/__init__.py",
    "audio/reference/mixlegacy.py",
    "audio/reference/enginelegacy.py",
    "audio/reference/bakelegacy.py",
    "audio/reference/filters.py",
    "audio/reference/micpump.py",
    "voicefx/stereopitch.py",
    "voicefx/stereoparts.py",
]
# names that only the Python audio maths had
NAMES = re.compile(r"\b(livefx|LivePitch|stereopitch|stereoparts|mixlegacy|enginelegacy|"
                   r"bakelegacy|ReferenceMix|ReferencePump)\b")


def test_the_python_audio_maths_stays_gone():
    back = [p for p in GONE if (APP / p).exists()]
    assert not back, f"{MESSAGE}: {back}"


def test_nothing_in_the_app_names_it():
    hits = []
    for path in APP.rglob("*.py"):
        if "voicelegacy" in path.parts:   # (removed on its own)
            continue
        for k, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if NAMES.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{k}")
    assert not hits, f"{MESSAGE}: {hits[:10]}"


def test_no_new_python_engine_or_effect_module():
    """No module under soundboard/audio named like a Python twin of the C++ (a new
    *legacy / reference module)."""
    odd = [str(p.relative_to(ROOT)) for p in (APP / "audio").rglob("*.py")
           if "voicelegacy" not in p.parts
           and re.search(r"legacy|reference", p.stem + "/" + p.parent.name)]
    assert not odd, f"{MESSAGE}: {odd}"
