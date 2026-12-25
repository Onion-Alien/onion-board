"""Updates that survive a bad connection, a locked file or a version that won't start."""
import hashlib
import io
import os
import socket
import ssl
import subprocess
import sys
import urllib.error

import pytest

from soundboard.core.startup import bootmark
from soundboard.core.upkeep import updates

_start_install = updates.start_install


class Response(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}

    def geturl(self):
        return "https://example.com/download"


def fetch(tmp_path, payload):
    path = tmp_path / "payload"
    return updates.fetch("https://example.com/download", hashlib.sha256(payload).hexdigest(),
                         path, ("https://example.com/",), 100, "installer",
                         size=len(payload), resilient=True)


def test_incomplete_transfer_retries_with_range(tmp_path, monkeypatch):
    offsets = []

    def open_part(url, feature, offset=0):
        offsets.append(offset)
        if not offset:
            return Response(b"abcd", headers={"Content-Length": "8"})
        return Response(b"efgh", 206, {"Content-Range": "bytes 4-7/8", "Content-Length": "4"})

    monkeypatch.setattr(updates, "_open", open_part)
    monkeypatch.setattr(updates, "RETRY_DELAYS", (0,))
    assert fetch(tmp_path, b"abcdefgh").read_bytes() == b"abcdefgh"
    assert offsets == [0, 4]
    assert not (tmp_path / "payload.part").exists()


def test_timeout_retries_then_reuses_existing_partial(tmp_path, monkeypatch):
    offsets = []
    (tmp_path / "payload.part").write_bytes(b"abcd")

    def open_part(url, feature, offset=0):
        offsets.append(offset)
        if len(offsets) == 1:
            raise TimeoutError
        return Response(b"abcdefgh", headers={"Content-Length": "8"})

    monkeypatch.setattr(updates, "_open", open_part)
    monkeypatch.setattr(updates, "RETRY_DELAYS", (0,))
    assert fetch(tmp_path, b"abcdefgh").read_bytes() == b"abcdefgh"
    assert offsets == [4, 4]


def test_hash_mismatch_keeps_previous_file(tmp_path, monkeypatch):
    (tmp_path / "payload").write_bytes(b"known previous")
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Response(b"bad!", headers={"Content-Length": "4"}))
    with pytest.raises(updates.UpdateError) as err:
        fetch(tmp_path, b"good")
    assert err.value.reason == "hash-mismatch"
    assert (tmp_path / "payload").read_bytes() == b"known previous"
    assert not (tmp_path / "payload.part").exists()


def test_installer_lock_retries_and_preserves_error(tmp_path, monkeypatch):
    p = tmp_path / "setup.exe"
    p.write_bytes(b"installer")
    monkeypatch.setattr(updates, "installer_env", lambda: {})
    delays = []

    def locked(*args, **kwargs):
        raise OSError(13, "sharing violation", None, 32)

    monkeypatch.setattr(updates.time, "sleep", delays.append)
    monkeypatch.setattr(updates.subprocess, "Popen", locked)
    with pytest.raises(OSError) as err:
        _start_install(p, hashlib.sha256(p.read_bytes()).hexdigest())
    assert updates.failure_reason(err.value) == "process-locked"
    assert delays == [0.5, 1.0, 2.0]
    with pytest.raises(updates.UpdateError, match="checksum"):
        _start_install(p, "0" * 64)


def test_retry_cooldown_ramps_up_and_caps():
    assert [updates.retry_delay(i) for i in range(5)] == [0, 0, 3600, 7200, 14400]
    assert updates.retry_delay(1000) == 86400


@pytest.mark.parametrize("swept, kept", [(True, True), (False, False)])
def test_a_cancelled_download_keeps_its_half_only_where_it_is_swept(tmp_path, monkeypatch,
                                                                    swept, kept):
    """The loading screen cancels a slow one: the next start carries on from it."""
    if swept:
        monkeypatch.setattr(updates, "UPDATES_DIR", tmp_path)
    monkeypatch.setattr(updates, "CHUNK", 4)
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Response(b"abcdefgh", headers={"Content-Length": "8"}))
    seen = []
    with pytest.raises(updates.UpdateError) as err:
        updates.fetch("https://example.com/download", hashlib.sha256(b"abcdefgh").hexdigest(),
                      tmp_path / "payload", ("https://example.com/",), 100, "installer", size=8,
                      progress=lambda done, total: seen.append(done),
                      cancelled=lambda: bool(seen), resilient=True)
    assert err.value.reason == "cancelled"
    assert (tmp_path / "payload.part").exists() is kept


def test_a_dropped_download_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "RETRY_DELAYS", ())
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Response(b"abcd", headers={"Content-Length": "8"}))
    with pytest.raises(updates.UpdateError) as err:
        fetch(tmp_path, b"abcdefgh")
    assert err.value.reason == "incomplete-download"


class Trickle(Response):
    """A slow line: 10 bytes at a time, and read(n) waits for all n of them."""
    def read1(self, n=-1):
        return self.read(10)


def test_a_slow_download_shows_progress_and_stops_when_told(tmp_path, monkeypatch):
    """It read whole MBs: an add-on's 1.4 MB showed nothing for half a minute on a slow
    line, and only then noticed Cancel."""
    data = bytes(range(100))
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Trickle(data, headers={"Content-Length": "100"}))
    monkeypatch.setattr(updates, "PROGRESS_S", 0)
    seen = []

    def get(cancelled):
        return updates.fetch("https://example.com/x", hashlib.sha256(data).hexdigest(),
                             tmp_path / "payload", ("https://example.com/",), 100, "add-on",
                             progress=lambda done, total: seen.append(done), cancelled=cancelled)
    with pytest.raises(updates.UpdateError):
        get(lambda: bool(seen))
    assert seen == [10]
    seen.clear()
    assert get(None).read_bytes() == data
    assert seen == list(range(10, 101, 10))


def test_progress_is_told_a_few_times_a_second_and_at_the_end(tmp_path, monkeypatch):
    data = bytes(1000)
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Trickle(data, headers={"Content-Length": "1000"}))
    monkeypatch.setattr(updates, "PROGRESS_S", 3600)
    seen = []
    updates.fetch("https://example.com/x", hashlib.sha256(data).hexdigest(), tmp_path / "x",
                  ("https://example.com/",), 1000, "add-on",
                  progress=lambda done, total: seen.append(done))
    assert seen == [10, 1000]


@pytest.mark.parametrize("ends, wait, reason, warns", [
    ("cancelled", 10, "cancelled", False), ("cancelled", 0, "cancelled-stuck", False),
    ("disabled", 0, "disabled", False), ("http-timeout", 0, "http-timeout", True)])
def test_an_addon_download_always_says_why_it_ended(monkeypatch, caplog, ends, wait, reason,
                                                    warns):
    """A cancelled one was a "download failed" warning with no reason anywhere."""
    from types import SimpleNamespace
    seen = []
    monkeypatch.setattr(updates, "STUCK_S", wait)
    monkeypatch.setattr(updates, "report_failure", lambda *a: seen.append(a))

    def fetch(*a, **k):
        raise updates.UpdateError("words", ends)
    monkeypatch.setattr(updates, "fetch", fetch)
    offer = SimpleNamespace(local=None, version="1.2.3", url="", sha256="", size=1)
    with caplog.at_level("INFO"), pytest.raises(updates.UpdateError):
        updates.fetch_addon(offer, "OnionWatch-module.zip", "", 100, "NOPE")
    assert seen == [("onion-watch", "1.2.3", "download", reason)]
    assert any(r.levelname == "WARNING" for r in caplog.records) is warns


def test_a_cut_off_download_is_said_in_plain_words(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "RETRY_DELAYS", ())
    monkeypatch.setattr(updates, "_open",
                        lambda *a: Response(b"abcd", headers={"Content-Length": "8"}))
    with pytest.raises(updates.UpdateError) as err:
        fetch(tmp_path, b"abcdefgh")
    assert "cut off before the end. Try again" in str(err.value)
    assert "IncompleteRead" not in str(err.value)


def folder(path, text):
    path.mkdir()
    (path / "f").write_text(text)
    return path


def test_a_folder_swap_leaves_no_copy_and_a_failed_one_restores(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "HELD_WAIT_S", ())
    dest = folder(tmp_path / "voice", "old")
    updates.swap_folder(folder(tmp_path / "new", "new"), dest)
    assert (dest / "f").read_text() == "new"
    assert not (tmp_path / "voice.bak").exists()

    staged, replace = folder(tmp_path / "newer", "newer"), updates.os.replace

    def locked(src, dst):
        if src == staged:
            raise PermissionError("locked")
        replace(src, dst)
    monkeypatch.setattr(updates.os, "replace", locked)
    with pytest.raises(PermissionError):
        updates.swap_folder(staged, dest)
    assert (dest / "f").read_text() == "new"


def test_a_folder_swap_cut_off_half_way_gets_the_old_one_back(tmp_path):
    folder(tmp_path / "voice.bak", "old")
    with pytest.raises(OSError):
        updates.swap_folder(tmp_path / "missing", tmp_path / "voice")
    assert (tmp_path / "voice" / "f").read_text() == "old"



def test_startup_health_tracks_failed_starts_of_the_target(tmp_path, monkeypatch):
    from soundboard.core.startup import bootmark

    bootmark.arm_update(tmp_path, "2.15.0", "Recovery", "Download")
    monkeypatch.setattr(bootmark, "still_running", lambda pid: False)
    for pid in range(1000, 1004):
        monkeypatch.setattr(bootmark.os, "getpid", lambda pid=pid: pid)
        bootmark.update_started("2.14.1", tmp_path)
        bootmark.update_started("2.15.0", tmp_path)
        assert bootmark._update_recovery == (pid == 1003)
    assert bootmark.update_ready(tmp_path)
    assert bootmark._update_state(tmp_path) == {}
    bootmark.update_started("2.15.0", tmp_path)


def test_updated_while_in_the_tray_the_new_version_starts_there_once(tmp_path, monkeypatch):
    import time
    from soundboard.core.startup import bootmark

    def armed(hidden, ago=0):
        bootmark.arm_update(tmp_path, "2.15.0", "Recovery", "Download", hidden)
        state = bootmark._update_state(tmp_path)
        bootmark._save_update_state(tmp_path, state | {"at": time.time() - ago})
    monkeypatch.setattr(bootmark, "still_running", lambda pid: False)
    armed(True)
    assert not bootmark.update_started("2.14.1", tmp_path)   # the old one, opened by hand
    assert bootmark.update_started("2.15.0", tmp_path)
    monkeypatch.setattr(bootmark.os, "getpid", lambda: 4242)
    assert not bootmark.update_started("2.15.0", tmp_path)   # opened again: on screen
    armed(True, ago=3600)
    assert not bootmark.update_started("2.15.0", tmp_path)
    armed(False)
    assert not bootmark.update_started("2.15.0", tmp_path)


@pytest.mark.parametrize("hidden", [True, False])
def test_the_installer_shows_nothing_for_an_app_in_the_tray(tmp_path, monkeypatch, hidden):
    p = tmp_path / "setup.exe"
    p.write_bytes(b"installer")
    ran = []
    monkeypatch.setattr(updates, "installer_env", lambda: {})
    monkeypatch.setattr(updates.subprocess, "Popen", lambda args, **k: ran.append(args))
    _start_install(p, hashlib.sha256(p.read_bytes()).hexdigest(), "", hidden)
    assert ("/VERYSILENT" in ran[0]) == hidden and ("/SILENT" in ran[0]) != hidden
    assert "/RELAUNCH=1" in ran[0]


@pytest.mark.parametrize("text, reason", [
    (None, "installer-never-ran"),
    ("Installation process succeeded.", "installed-elsewhere"),
    ("A file in x is in use; stopping before anything is deleted", "files-in-use"),
    ("Rolling back changes.", "rolled-back"),
    ("Setup version: Inno Setup", "installer-cut-off"),
])
def test_the_installers_log_says_why_it_didnt_finish(tmp_path, monkeypatch, text, reason):
    logfile = tmp_path / "install.log"
    monkeypatch.setattr(updates, "INSTALL_LOG", logfile)
    if text is not None:
        logfile.write_text(text, encoding="utf-8")
    assert updates.install_failure() == reason


def test_a_virus_scanner_on_the_finished_download_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(updates.time, "sleep", lambda s: None)
    real, tries = os.replace, []

    def held(src, dst):
        tries.append(src)
        if len(tries) < 3:
            raise PermissionError(13, "held")
        real(src, dst)
    monkeypatch.setattr(updates, "_open", lambda *a, **k: Response(b"setup"))
    monkeypatch.setattr(updates.os, "replace", held)
    assert fetch(tmp_path, b"setup").read_bytes() == b"setup" and len(tries) == 3


def _armed(tmp_path, monkeypatch, program="C:/x/OnionBoardSetup-2.0.0.exe"):
    monkeypatch.setattr(bootmark, "_program", lambda pid: program if pid == 77 else "")
    bootmark.arm_update(tmp_path, "2.0.0", "t", "a", False)
    bootmark.setup_started(tmp_path, 77)


def test_the_installer_still_at_work_is_seen(tmp_path, monkeypatch):
    assert bootmark.setup_running("1.0.0", tmp_path) == ""       # no update at all
    _armed(tmp_path, monkeypatch)
    assert bootmark.setup_running("1.0.0", tmp_path) == "2.0.0"
    assert bootmark.setup_running("2.0.0", tmp_path) == ""       # the new version itself
    _armed(tmp_path, monkeypatch, "C:/x/notepad.exe")            # the number used again
    assert bootmark.setup_running("1.0.0", tmp_path) == ""
    _armed(tmp_path, monkeypatch)
    now = bootmark.time.time()
    monkeypatch.setattr(bootmark.time, "time", lambda: now + 3600)
    assert bootmark.setup_running("1.0.0", tmp_path) == ""       # never waited for for ever


@pytest.mark.parametrize("installs", [True, False])
def test_opened_again_while_the_installer_starts_it_waits(tmp_path, monkeypatch, installs):
    """Windows can check a new installer for minutes with nothing on screen: the old
    version opened again, said the update had failed and was in its way."""
    from soundboard.core.startup import earlystart
    from soundboard.core.upkeep import installmark
    _armed(tmp_path, monkeypatch)
    slept = []

    def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            if installs:
                monkeypatch.setattr(installmark, "installing", lambda: True)
            else:   # it gave up
                monkeypatch.setattr(bootmark, "_program", lambda pid: "")
    monkeypatch.setattr(installmark, "installing", lambda: False)
    assert earlystart.wait_for_setup("1.0.0", tmp_path, sleep) is installs
    assert len(slept) == 3
    assert earlystart.wait_for_setup("2.0.0", tmp_path, sleep) is False and len(slept) == 3


@pytest.mark.skipif(sys.platform != "win32", reason="Windows locks a folder in use")
def test_a_folder_swap_waits_for_a_program_that_is_closing(tmp_path):
    """A program still running in the old folder (its working folder) refused the swap,
    even when it was gone a second later."""
    dest = folder(tmp_path / "voice", "old")
    p = subprocess.Popen([sys.executable, "-c",
                          "import time; print('in', flush=True); time.sleep(1.2)"],
                         cwd=dest, stdout=subprocess.PIPE,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        assert p.stdout.readline().strip() == b"in"
        with pytest.raises(OSError) as err:       # it really is refused now
            os.replace(dest, tmp_path / "elsewhere")
        assert updates.failure_reason(err.value) in ("process-locked", "access-denied")
        updates.swap_folder(folder(tmp_path / "new", "new"), dest)
    finally:
        p.kill()
        p.communicate()
    assert (dest / "f").read_text() == "new"


def test_only_a_folder_in_use_is_waited_for(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(updates.time, "sleep", waits.append)
    with pytest.raises(FileNotFoundError):
        updates.when_free(os.replace, tmp_path / "missing", tmp_path / "to")
    assert waits == []

    def held(src, to):
        raise PermissionError(5, "Access is denied")
    with pytest.raises(PermissionError):
        updates.when_free(held, tmp_path / "a", tmp_path / "b")
    assert waits == list(updates.HELD_WAIT_S)


def windows_error(number, cls=OSError):
    e = cls("trouble")
    e.winerror = number
    return e


@pytest.mark.parametrize("why, reason", [
    (socket.gaierror(11001, "getaddrinfo failed"), "dns"),
    (ConnectionRefusedError("refused"), "refused"),
    (ConnectionResetError("reset"), "reset"),
    (ssl.SSLCertVerificationError("bad certificate"), "cert"),
    (ssl.SSLError("handshake"), "tls"),
    (windows_error(10013, PermissionError), "net-blocked"),
    (windows_error(10051), "unreachable"),
    (TimeoutError("timed out"), "http-timeout"),
    (OSError("something else"), "io-error")])
def test_a_connection_that_failed_says_how(why, reason):
    """All of these but the time-out were "io-error" or "access-denied"."""
    assert updates.failure_reason(urllib.error.URLError(why)) == reason
    try:
        raise RuntimeError("in the user's words") from why
    except RuntimeError as e:
        assert updates.failure_reason(e) == reason
