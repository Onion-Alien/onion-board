"""Why one of the app's two audio DLLs didn't load, as a safe word for the usage count."""
import ctypes
import sys

import pytest

from engine.dsp import nativedsp
from engine.playback import nativeengine
from soundboard.core.reports import usage


def _built_apps(cause):
    """The error the built app's ctypes raises: PyInstaller's own, from Windows' one."""
    try:
        raise OSError("Failed to load dynlib/dll 'x.dll'.") from cause
    except OSError as e:
        return e


def test_fault_is_one_safe_word(tmp_path):
    there = tmp_path / "x.dll"
    there.write_bytes(b"not a dll")
    blocked = OSError("a policy blocked it")
    blocked.winerror = 4551
    policy = OSError("Smart App Control blocked it")
    policy.winerror = 0xC0E90002 - (1 << 32)
    for path, ex, word in (
            (tmp_path / "gone.dll", FileNotFoundError("Could not find module"), "missing"),
            (there, FileNotFoundError("(or one of its dependencies)"), "err-126"),
            (there, blocked, "err-4551"),
            (there, policy, "err-3236495362"),
            (there, _built_apps(blocked), "err-4551"),
            (there, _built_apps(FileNotFoundError("(or a dependency)")), "err-126"),
            (tmp_path / "gone.dll", _built_apps(FileNotFoundError("no module")), "missing"),
            (there, OSError("it's version 1, this app needs 7"), "abi-1"),
            (there, OSError("its settings block doesn't match this app's"), "settings-size"),
            (there, AttributeError("function 'ob_vc_bank' not found"), "no-ob-vc-bank"),
            (there, AttributeError("something else"), "no-function"),
            (there, OSError("exception: access violation reading 0x0000000000000010"),
             "crash-access-violation"),
            (there, OSError("exception code 0xc000001d"), "crash-0xc000001d"),
            (there, OSError("who knows"), "other")):
        assert nativedsp.fault(path, ex) == word and usage._DETAIL.fullmatch(word)
        assert "_" not in word   # the count server keeps letters, digits and - . / : only


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' error numbers")
def test_a_damaged_dll_says_windows_error(tmp_path, monkeypatch):
    bad = tmp_path / "obdsp.dll"
    bad.write_bytes(b"MZ, then nothing")
    monkeypatch.setattr(nativedsp, "_path", lambda: bad)
    monkeypatch.setattr(nativedsp, "FAULT", "")
    old = ctypes.windll.kernel32.SetErrorMode(1)   # no "bad image" box
    try:
        assert nativedsp._load() == (None, None)
    finally:
        ctypes.windll.kernel32.SetErrorMode(old)
    assert nativedsp.FAULT == "err-193"


def test_the_engine_keeps_its_word_too(tmp_path):
    assert nativeengine.load(tmp_path / "gone.dll") is None
    assert nativeengine.FAULT == "missing"


def test_a_dll_one_test_lost_is_not_the_next_tests():
    """conftest starts every test with the DLL that loaded (a test that loads a missing one
    left its word behind, and the next window's count had it)."""
    assert nativeengine.FAULT == "" and nativeengine._WHY is None


def test_the_window_counts_each_once(qapp, monkeypatch):
    got = []
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    monkeypatch.setattr(nativedsp, "FAULT", "err-126")
    monkeypatch.setattr(nativeengine, "FAULT", "")
    usage.audio_dlls()
    assert got == [("audio-dll", "obdsp", "err-126")]
