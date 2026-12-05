"""The built-in voice effects as the Python they were first written in, for one test.

Every built-in effect runs in C++ (voicefx.native). A test that reads an effect's insides
(what a critter heard, the pitch shifter's waits) reads them off the Python reference
(soundboard/audio/reference/voicelegacy) instead: `legacy_fx` puts those classes in the
registry for that test. tests/test_nativevoice.py holds the C++ to the same sound.
"""
from __future__ import annotations

import pytest


def put_legacy(monkeypatch) -> dict:
    """The registry's built-in effects swapped for their Python reference (undone with
    the test). Returns {type: reference class}."""
    from soundboard import voicefx
    from soundboard.audio.reference.voicelegacy import LEGACY
    for t, cls in LEGACY.items():
        monkeypatch.setitem(voicefx.REGISTRY, t, cls)
    return LEGACY


@pytest.fixture
def legacy_fx(monkeypatch) -> dict:
    return put_legacy(monkeypatch)
