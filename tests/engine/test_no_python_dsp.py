"""The audio maths lives in engine/native/ (C++). The old Python copies of it (the sounds bus's
mixers, live effects, stereo pitch shifter, bake and voice effects) were deleted; this keeps
them from coming back, under their old names or as a new reference folder."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = [p for top in ("engine", "soundboard") for p in (ROOT / top).rglob("*.py")]
MESSAGE = "audio maths lives in engine/native/ (C++); don't add Python DSP"

# modules and folders that held the Python audio maths
GONE = [
    "soundboard/audio",   # (the engine's old place)
    "soundboard/voicefx",
    "engine/dsp/livefx.py",
    "engine/dsp/reference",
    "engine/playback/reference",
    "engine/dsp/voicefx/stereopitch.py",
    "engine/dsp/voicefx/stereoparts.py",
    "tests/numpyfilters.py",   # the tests' numpy stand-ins for the C++ filters
]
# names that only the Python audio maths had
NAMES = re.compile(r"\b(livefx|LivePitch|stereopitch|stereoparts|mixlegacy|enginelegacy|"
                   r"bakelegacy|ReferenceMix|ReferencePump)\b")


def there(path):
    """A file, or a folder with a module in it: git leaves a moved folder's __pycache__."""
    return path.is_file() or any(path.rglob("*.py"))


def test_the_python_audio_maths_stays_gone():
    back = [p for p in GONE if there(ROOT / p)]
    assert not back, f"{MESSAGE}: {back}"


def test_nothing_in_the_app_names_it():
    hits = []
    for path in APP:
        for k, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if NAMES.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{k}")
    assert not hits, f"{MESSAGE}: {hits[:10]}"


def test_no_new_python_engine_or_effect_module():
    """No module under engine/ named like a Python twin of the C++ (a new
    *legacy / reference module)."""
    odd = [str(p.relative_to(ROOT)) for p in (ROOT / "engine").rglob("*.py")
           if re.search(r"legacy|reference", p.stem + "/" + p.parent.name)]
    assert not odd, f"{MESSAGE}: {odd}"
