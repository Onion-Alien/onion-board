"""Telling Voicemeeter to restart its audio (engine/mic/voicemeeter.py), with a fake DLL."""
import pytest

from engine.mic import voicemeeter as vm


class Remote:
    def __init__(self, login=0):
        self.login, self.calls = login, []

    def VBVMR_Login(self):
        self.calls.append("login")
        return self.login

    def VBVMR_SetParameters(self, script):
        self.calls.append(script)
        return 0

    def VBVMR_Logout(self):
        self.calls.append("logout")


@pytest.fixture
def there(monkeypatch, tmp_path):
    """Voicemeeter installed in Program Files."""
    folder = tmp_path / "Program Files (x86)" / "VB" / "Voicemeeter"
    folder.mkdir(parents=True)
    (folder / vm.DLL).write_bytes(b"")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "Program Files (x86)"))
    monkeypatch.setattr(vm, "_uninstaller", lambda: f'"{folder / "setup.exe"}"')
    monkeypatch.setattr(vm, "TOLD_S", 0.0)
    return folder


def _remote(monkeypatch, login=0):
    r = Remote(login)
    monkeypatch.setattr(vm, "_load", lambda path: r)
    return r


def test_it_is_told_to_restart_its_audio(there, monkeypatch):
    r = _remote(monkeypatch)
    assert vm.restart_audio()
    assert r.calls == ["login", b"Command.Restart=1;", "logout"]


def test_closed_it_stays_closed(there, monkeypatch):
    r = _remote(monkeypatch, login=1)
    assert not vm.restart_audio() and r.calls == ["login", "logout"]


def test_a_dll_that_wont_load_or_a_refusal_is_a_no(there, monkeypatch):
    r = _remote(monkeypatch, login=-1)
    assert not vm.restart_audio() and r.calls == ["login"]

    def broken(path):
        raise OSError("not a DLL")
    monkeypatch.setattr(vm, "_load", broken)
    assert not vm.restart_audio()


def test_nothing_is_loaded_from_outside_program_files(there, monkeypatch, tmp_path):
    monkeypatch.setattr(vm, "_load", lambda path: pytest.fail("loaded it"))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / vm.DLL).write_bytes(b"")
    monkeypatch.setattr(vm, "_uninstaller", lambda: str(elsewhere / "setup.exe"))
    assert not vm.restart_audio()
    monkeypatch.setattr(vm, "_uninstaller", lambda: "")   # not installed
    assert not vm.restart_audio()


def test_which_mics_are_its():
    assert vm.is_its_mic("Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)")
    assert not vm.is_its_mic("CABLE Output (VB-Audio Virtual Cable)")
    assert not vm.is_its_mic(None)
