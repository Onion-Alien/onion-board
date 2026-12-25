"""brokenstart.py: one of the app's own files missing, held or damaged as it starts."""
from __future__ import annotations

import runpy
import sys
import types
from pathlib import Path

import pytest

from soundboard.core.startup import bootmark, brokenstart, earlystart

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _installed(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OnionBoard.exe"))
    monkeypatch.setattr(brokenstart, "came_back", False)


def _gone():
    return ModuleNotFoundError("No module named 'PySide6.QtNetwork'", name="PySide6.QtNetwork")


class _Time:
    def __init__(self):
        self.now = 0.0

    def sleep(self, s):
        self.now += s

    def clock(self):
        return self.now


def test_a_file_back_a_moment_later_starts_the_app():
    t, tries = _Time(), []

    def load():
        tries.append(1)
        if len(tries) < 4:
            raise _gone()
        return "main"
    assert brokenstart.try_again(_gone(), load, sleep=t.sleep, clock=t.clock) == "main"
    assert brokenstart.came_back and t.now < 3


def test_it_gives_up_on_a_file_that_stays_away_and_for_an_installer():
    t = _Time()

    def load():
        raise _gone()
    assert brokenstart.try_again(_gone(), load, sleep=t.sleep, clock=t.clock) is None
    assert brokenstart.WAIT_S <= t.now <= brokenstart.WAIT_S + 1
    t = _Time()
    assert brokenstart.try_again(_gone(), load, lambda: True, t.sleep, t.clock) is None
    assert t.now == 0 and not brokenstart.came_back


def test_an_error_of_our_own_or_a_run_from_source_is_left_alone(monkeypatch, tmp_path):
    def never():
        raise AssertionError("tried")
    assert brokenstart.try_again(KeyError("x"), never) is None
    assert not brokenstart.explain(KeyError("x"), tmp_path, box=never)
    monkeypatch.delattr(sys, "frozen")
    assert brokenstart.try_again(_gone(), never) is None
    assert not brokenstart.explain(_gone(), tmp_path, box=never)


def test_the_uninstallers_own_command_never_waits_on_a_box(monkeypatch, tmp_path):
    """--quit-running on a broken install sat in the box, and the uninstall with it."""
    monkeypatch.setattr(brokenstart, "_message_box", lambda text: pytest.fail("a box"))
    monkeypatch.setattr(brokenstart, "try_again", lambda *a, **k: pytest.fail("waited"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OnionBoard.exe"))
    monkeypatch.setattr(sys, "argv", ["OnionBoard.exe", "--quit-running"])

    class Gone(types.ModuleType):
        def __getattr__(self, name):
            raise ModuleNotFoundError("No module named 'PySide6.QtNetwork'")
    monkeypatch.setitem(sys.modules, "soundboard.core.app", Gone("soundboard.core.app"))
    with pytest.raises(SystemExit) as out:
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")
    assert out.value.code == 1


def test_what_is_up_with_the_file(tmp_path):
    (tmp_path / "PySide6").mkdir()
    assert brokenstart.file_state(_gone(), tmp_path) == "gone"
    file = tmp_path / "PySide6" / "QtNetwork.pyd"
    file.write_bytes(b"MZ")
    assert brokenstart.file_state(_gone(), tmp_path) == "there"
    assert brokenstart.file_state(ImportError("DLL load failed", path=str(file))) == "there"
    assert brokenstart.file_state(KeyError("x")) == ""


@pytest.mark.windows
def test_a_file_another_program_holds_or_windows_refuses(tmp_path):
    """The real thing, as open() calls both "permission denied"."""
    import _winapi
    file = tmp_path / "QtNetwork.pyd"
    file.write_bytes(b"x")
    exc = ImportError("DLL load failed", path=str(file))
    held = _winapi.CreateFile(str(file), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        assert brokenstart.file_state(exc) == "held"
    finally:
        _winapi.CloseHandle(held)
    assert brokenstart.file_state(exc) == "there"
    file.unlink()
    file.mkdir()   # a folder can't be opened as a file: access denied
    assert brokenstart.file_state(exc) == "refused"


@pytest.mark.windows
def test_the_box_says_what_to_do_and_ok_opens_the_download_page(tmp_path):
    said, opened = [], []
    assert brokenstart.explain(_gone(), tmp_path, lambda t: said.append(t) or True, opened.append)
    assert "install Onion Board again" in said[0] and "Traceback" not in said[0]
    assert opened == [brokenstart.RELEASES]
    assert brokenstart.explain(_gone(), tmp_path, lambda t: False, opened.append)
    assert len(opened) == 1   # Cancel


def _main(monkeypatch, tmp_path, app):
    monkeypatch.setattr(sys, "argv", ["OnionBoard.exe"])
    monkeypatch.setattr(earlystart, "show", lambda *a, **k: False)
    monkeypatch.setattr(bootmark, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(brokenstart.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "soundboard.core.app", app)
    runpy.run_path(str(ROOT / "main.py"), run_name="__main__")


@pytest.mark.windows
def test_main_opens_the_app_once_the_file_is_back(monkeypatch, tmp_path):
    ran, tries = [], []

    class App(types.ModuleType):
        def __getattr__(self, name):
            if name != "main":
                raise AttributeError(name)
            tries.append(1)
            if len(tries) < 3:
                raise _gone()
            return lambda: ran.append(1)
    monkeypatch.setattr(brokenstart, "_message_box", lambda t: 1 / 0)
    _main(monkeypatch, tmp_path, App("soundboard.core.app"))
    assert ran == [1] and brokenstart.came_back


@pytest.mark.windows
@pytest.mark.parametrize("later", [False, True])   # as app.py loads, or as main() does
def test_main_says_so_in_plain_words_when_the_file_stays_away(monkeypatch, tmp_path, later):
    monkeypatch.setattr(brokenstart, "WAIT_S", 0.05)

    class App(types.ModuleType):
        def __getattr__(self, name):
            if name != "main":
                raise AttributeError(name)
            if not later:
                raise _gone()

            def main():
                raise _gone()
            return main
    said = []
    monkeypatch.setattr(brokenstart, "_message_box", lambda t: said.append(t) and False)
    with pytest.raises(SystemExit) as out:
        _main(monkeypatch, tmp_path, App("soundboard.core.app"))
    assert out.value.code == 1 and len(said) == 1
    assert bootmark.why(tmp_path).startswith("ModuleNotFoundError")   # still counted
    bootmark.clear(tmp_path)
