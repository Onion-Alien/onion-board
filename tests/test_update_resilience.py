import hashlib
import io

import pytest

from soundboard.core import updates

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
    assert [updates.retry_delay(i) for i in range(5)] == [0, 0, 60, 120, 240]
    assert updates.retry_delay(1000) == 86400



def test_startup_health_tracks_failed_starts_of_the_target(tmp_path, monkeypatch):
    from soundboard.core import bootmark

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
