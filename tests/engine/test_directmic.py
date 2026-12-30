"""Straight into my mic (engine.mic.directmic + engine/native/directmic/obmic.cpp).

The end-to-end tests run the real mic effect DLL in testhost.exe (built by
tools/directmic/build_directmic.py --testhost), which loads it the way Windows' audio engine
does; they're skipped when it isn't built. Nothing touches the PC's audio devices.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from conftest import devices_done, own_module, real_pc_timing, said
from test_mainwindow import window  # noqa: F401  (fixture)
from usage_flat import name as flat_name

from ringfeeder import RingFeeder
from engine.mic import directmic as dm
from soundboard.ui.kit import toast
from soundboard.win import systools
from soundboard.ui.kit.dialogs import modalframe

TASKKILL = systools.tool("taskkill")   # Windows' own, by its full path
_REAL_ELEVATED = dm._elevated   # (before the conftest guard replaces it)
# (before the conftest guard replaces them)
_REAL_UNMARK, _REAL_MARKED = dm._unmark, dm._marked
_REAL_EFFECT_RUNS, _REAL_MICS_OPEN = dm._effect_runs, dm._mics_open
_REAL_UNWRITTEN = dm._unwritten
_REAL_MIC_IS_SILENT = dm._mic_is_silent
_REAL_SAC = getattr(dm, "smart_app_control_on", None)

BUILD = Path(__file__).resolve().parent.parent.parent / "build" / "directmic"
HOST = BUILD / "testhost.exe"
DLL = BUILD / "obmic.dll"


@pytest.fixture(autouse=True)
def _no_windows_mics(monkeypatch):
    """mic_lookup's last try asks Windows for its mics: none here (the tests' made-up
    mics would otherwise meet this PC's real ones)."""
    monkeypatch.setattr(dm, "_windows_mics", lambda: [])
    monkeypatch.setattr(dm, "_processes", lambda exe: [])   # no mic apps (MIC_APPS) running
    monkeypatch.setattr(dm, "_sonar_saved", None)
    monkeypatch.setattr(dm, "_sonar_fixed", None)
    monkeypatch.setattr(dm, "_sonar_ended", False)
    # the admin copy's redirection guard can't be switched off again: not in pytest's own
    # process (a CI runner is admin, and later tests make junctions)
    monkeypatch.setattr(dm.safefs, "guard", lambda: None)


SONAR = dm.MIC_APPS[0]
SONAR_MIC = "{sonar-mic}"


def _mic_app_kit(monkeypatch, runs, heard, parent=SONAR[1]):
    """_mic_apps_back with Windows faked: `runs` is the pids of the mic app each look at
    the processes finds, in turn (the last one repeats); `heard` what each listen to its
    mic says (True: exact zeros). -> the taskkill commands and the listens."""
    calls = []
    looks = list(runs)
    monkeypatch.setattr(dm, "_processes", lambda exe: [
        (pid, parent.lower()) for pid in (looks.pop(0) if len(looks) > 1 else looks[0])])
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": SONAR_MIC, "name": SONAR[2] + " (SteelSeries Sonar Virtual Audio Device)",
         "active": True},
        {"guid": GUID, "name": "Microphone (Realtek(R) Audio)", "active": True}])
    monkeypatch.setattr(dm, "_silent", lambda g: calls.append(("listen", g)) or heard.pop(0))
    monkeypatch.setattr(dm.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    return calls


def test_a_mic_app_left_silent_by_the_audio_restart_is_restarted(monkeypatch):
    """SteelSeries Sonar's mic (what the voice chat records) sends only silence after
    Windows' audio restarts, until Sonar starts again: so it's ended, for SteelSeries' own
    app to start it again, and its mic is listened to once more."""
    calls = _mic_app_kit(monkeypatch, [[100], [100], [200]], [True, False])
    dm._mic_apps_back()
    assert calls == [("listen", SONAR_MIC), [TASKKILL, "/F", "/PID", "100"],
                     ("listen", SONAR_MIC)]


def test_a_mic_app_with_sound_is_left_alone(monkeypatch):
    calls = _mic_app_kit(monkeypatch, [[100]], [False])
    dm._mic_apps_back()
    assert calls == [("listen", SONAR_MIC)]


def test_a_mic_app_nothing_would_start_again_is_never_ended(monkeypatch, caplog):
    """Started by hand (not by its own app): ended, it would stay gone, so it's left."""
    calls = _mic_app_kit(monkeypatch, [[100]], [True], parent="explorer.exe")
    dm._mic_apps_back()
    assert not [c for c in calls if isinstance(c, list)]
    assert "nothing would start it again" in caplog.text


def test_a_mic_app_that_doesnt_come_back_is_reported(monkeypatch, caplog):
    calls = _mic_app_kit(monkeypatch, [[100]], [True])
    ticks = iter(range(0, 1000, 5))
    monkeypatch.setattr(dm.time, "monotonic", lambda: next(ticks))
    dm._mic_apps_back()
    assert [TASKKILL, "/F", "/PID", "100"] in calls
    assert "didn't start again" in caplog.text


def test_no_mic_app_running_listens_to_nothing(monkeypatch):
    calls = _mic_app_kit(monkeypatch, [[]], [])
    dm._mic_apps_back()
    assert calls == []


def test_a_failing_mic_app_check_never_fails_the_step(monkeypatch, caplog):
    def boom(exe):
        raise RuntimeError("no WMI")
    monkeypatch.setattr(dm, "_processes", boom)
    dm._mic_apps_back()
    assert "couldn't check the mic apps" in caplog.text


@pytest.fixture
def ring_file(tmp_path):
    d = tmp_path / "OnionBoard" / "MicPlugin"
    d.mkdir(parents=True)
    p = d / "ring2.bin"
    p.write_bytes(dm.new_ring_bytes())
    return p


def noise(n: int, start: int = 0, level: float = 0.3) -> np.ndarray:
    """testhost's fake mic with mic_hz < 0: frame f is noise(f)."""
    z = (np.arange(start, start + n, dtype=np.uint64) * np.uint64(2654435761)) \
        & np.uint64(0xFFFFFFFF)
    z ^= z >> np.uint64(15)
    z = (z * np.uint64(2246822519)) & np.uint64(0xFFFFFFFF)
    z ^= z >> np.uint64(13)
    return (level * ((z & np.uint64(0xFFFF)).astype(np.float32) / 32768.0 - 1.0)).astype(np.float32)


# ---------------------------------------------------------------------- the ring

def test_ring_layout_matches_the_effect(ring_file):
    """The offsets obmic.cpp's RingHeader / Slot use."""
    assert dm.HEAD.fields["write_pos"][1] == 16 and dm.HEAD.fields["enabled"][1] == 32
    assert dm.HEAD.fields["mic_write_pos"][1] == 56 and dm.HEAD.fields["mic_tick"][1] == 72
    assert dm.HEAD.fields["effect_version"][1] == 80
    assert dm.SLOT.itemsize == 64 and dm.SLOT.fields["read_pos"][1] == 24
    assert dm.SLOT.fields["underruns"][1] == 36 and dm.SLOT.fields["blocks"][1] == 40
    src = (Path(__file__).resolve().parent.parent.parent / "engine" / "native" / "directmic"
           / "obmic.cpp").read_text()
    assert f"HEADER_BYTES = {dm.HEADER};" in src and f"SLOTS = {dm.SLOTS};" in src
    assert f"RING_VERSION = {dm.VERSION};" in src
    assert f"EFFECT_VERSION = {dm.EFFECT_VERSION};" in src
    w = dm.RingWriter(ring_file)
    try:
        assert len(ring_file.read_bytes()) == dm.FILE_BYTES
        h = w.h[0]
        assert h["rate"] == dm.RATE and h["capacity"] == dm.CAPACITY
        assert h["gain"] == 1.0 and h["mic_gain"] == 1.0 and h["mode"] == dm.MODE_REPLACE
        assert h["enabled"] == 0   # off until a stream starts
    finally:
        w.close()


def test_ring_tells_the_effect_which_mic(ring_file):
    """The effect can be on several mics: the board names the one it sends into (the
    hash obmic.cpp's micHash makes of the mic's endpoint GUID), and leaving clears it."""
    src = (Path(__file__).resolve().parent.parent.parent / "engine" / "native" / "directmic"
           / "obmic.cpp").read_text()
    assert dm.HEAD.fields["only_mic"][1] == 112 and "only_mic;    // 112" in src
    assert "2166136261u" in src and "16777619u" in src
    guid = "{0.0.1.00000000}.{AbCd}"
    assert dm.mic_hash(guid) == dm.mic_hash(guid.lower()) != 0
    assert dm.mic_hash("{a}") != dm.mic_hash("{b}") and dm.mic_hash(None) == 0
    h = 2166136261
    for c in "{a}":
        h = ((h ^ ord(c)) * 16777619) & 0xFFFFFFFF
    assert dm.mic_hash("{A}") == h
    w = dm.RingWriter(ring_file)
    try:
        w.set_only_mic(guid)
        assert int(w._get("only_mic")) == dm.mic_hash(guid)
        w.set_only_mic(None)
        assert int(w._get("only_mic")) == 0
        w.set_only_mic(guid)
    finally:
        w.close()
    w = dm.RingWriter(ring_file)
    try:
        assert int(w._get("only_mic")) == 0   # an older board, next, sends into its mic
    finally:
        w.close(owner=False)


def test_ring_write_wraps(ring_file):
    w = dm.RingWriter(ring_file)
    try:
        w.jump(dm.CAPACITY - 3)
        w.write(np.arange(1, 8, dtype=np.float32))
        assert w.write_pos == dm.CAPACITY + 4
        assert list(w.data[-3:]) == [1, 2, 3]
        assert list(w.data[:4]) == [4, 5, 6, 7]
        assert w.h[0]["board_tick"] > 0   # heartbeat
    finally:
        w.close()


def test_ring_reads_the_clean_mic_across_the_wrap(ring_file):
    w = dm.RingWriter(ring_file)
    try:
        w.mic[-2:] = [[1, 1], [2, 2]]
        w.mic[:3] = [[3, 3], [4, 4], [5, 5]]
        x = w.read_mic(dm.MIC_CAPACITY * 7 - 2, 5)
        assert x.shape == (5, 2) and list(x[:, 0]) == [1, 2, 3, 4, 5]
    finally:
        w.close()


def test_ring_rejects_other_versions(ring_file):
    raw = bytearray(ring_file.read_bytes())
    raw[4] = 9
    ring_file.write_bytes(bytes(raw))
    with pytest.raises(RuntimeError):
        dm.RingWriter(ring_file)


@pytest.mark.windows   # looks the other board up with OpenProcess
def test_a_second_board_backs_off(ring_file, monkeypatch):
    """Two copies of the app (one on a test profile) never both write the mic's ring:
    the second one says so, and takes over once the first one has gone."""
    first = RingFeeder(lambda out, *a: out.fill(0.5), ring_file)
    first.start()
    try:
        time.sleep(0.05)
        real_getpid = dm.os.getpid
        other = real_getpid() + 1
        monkeypatch.setattr(dm.os, "getpid", lambda: other)   # another process
        with pytest.raises(RuntimeError, match="Another Onion Board"):
            RingFeeder(lambda out, *a: out.fill(0.1), ring_file)
        w = dm.RingWriter(ring_file)
        assert w._get("enabled") == 1   # the first one's ring was left alone
        w.close(owner=False)
    finally:
        # just this patch: monkeypatch's undo also drops every fixture's (the real
        # %APPDATA% guard's too)
        monkeypatch.setattr(dm.os, "getpid", real_getpid)
        first.close()
    monkeypatch.setattr(dm.os, "getpid", lambda: other)
    second = RingFeeder(lambda out, *a: out.fill(0.1), ring_file)   # first gone
    second.close()
    # a board that crashed (its process is gone) doesn't block the next one
    w = dm.RingWriter(ring_file)
    w._set("board_pid", 0x7FFFFFF0)
    w.set_enabled(True)
    third = RingFeeder(lambda out, *a: out.fill(0.1), ring_file)
    third.close()
    w.close(owner=False)


def test_make_ring_replaces_an_old_layout(tmp_path):
    p = tmp_path / "ring2.bin"
    assert dm.make_ring(p) and p.stat().st_size == dm.FILE_BYTES
    raw = bytearray(p.read_bytes())
    raw[100] = 7   # someone's data in it: a good file is left alone
    p.write_bytes(bytes(raw))
    assert dm.make_ring(p) and p.read_bytes()[100] == 7
    p.write_bytes(b"x" * 100)   # the wrong size / version: made afresh
    assert dm.make_ring(p)
    dm.RingWriter(p).close()
    assert not dm.make_ring(tmp_path / "no" / "such" / "dir" / "ring2.bin")


def test_make_ring_logs_a_missing_folder_once(tmp_path, caplog):
    """The folder gone (a broken uninstall): status() asks every few seconds, and each
    ask logged a whole traceback (hundreds an hour). Once in full, then a short line."""
    p = tmp_path / "gone" / "ring2.bin"
    with caplog.at_level("DEBUG", logger=dm.__name__):
        for _ in range(5):
            assert not dm.make_ring(p)
    assert sum(r.exc_info is not None for r in caplog.records) == 1
    assert len(caplog.records) == 5


def test_make_ring_ok_while_a_board_writes(tmp_path):
    """A writing board locks a few bytes of the ring (claim). Checking the file must not
    read over them: a buffered read did, so the board's own ring looked bad (status
    "wiped", then a repair) and make_ring tried to replace a file in use."""
    p = tmp_path / "ring2.bin"
    assert dm.make_ring(p)
    w = dm.RingWriter(p)
    try:
        w.claim()
        assert dm.make_ring_ok(p)
        assert dm.make_ring(p)
    finally:
        w.close()


def test_make_ring_replaces_one_with_the_wrong_rate(tmp_path):
    """The effect plays the board's audio at the rate the file says: a damaged (or
    tampered) one with another rate the effect accepts, 44.1 kHz, played every sound
    at the wrong speed and pitch until it was made again. It's made again now."""
    p = tmp_path / "ring2.bin"
    assert dm.make_ring(p)
    raw = bytearray(p.read_bytes())
    head = np.frombuffer(raw, dm.HEAD, count=1)
    head["rate"] = 44100
    p.write_bytes(bytes(raw))
    assert not dm.make_ring_ok(p)
    assert dm.make_ring(p)
    assert np.frombuffer(p.read_bytes(), dm.HEAD, count=1)["rate"][0] == dm.RATE


def test_make_ring_leaves_another_processes_temp_alone(tmp_path):
    """The temp has a name of its own now: a stale one from the old fixed name (or
    another board making the ring at the same moment) is never written through."""
    p = tmp_path / "ring2.bin"
    stale = tmp_path / "ring2.new"
    stale.write_bytes(b"someone else's")
    assert dm.make_ring(p) and dm.make_ring_ok(p)
    assert stale.read_bytes() == b"someone else's"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("values, expected", [
    ({}, ("wrap", 7)),                       # nothing: the endpoint effect (raw gets it)
    ({5: "{S}"}, ("wrap", 7)),               # the driver's SFX stays where it is
    ({7: "{E}", 1: "{E}"}, ("wrap", 7)),     # modern driver (a gaming headset): wrap its EFX
    ({1: "{L}"}, ("wrap", 1)),               # only old-style effects: LFX
    ({1: "{L}", 2: "{G}"}, ("wrap", 1)),
    ({13: ["{X}"], 5: "{S}"}, ("wrap", 7)),  # a stream effect list: left alone
    ({13: ["{X}"], 1: "{L}"}, ("wrap", 7)),
    ({15: ["{X}"], 7: "{E}"}, ("composite", 15)),   # an endpoint effect list: join it
    # ...also beside an old-style LFX (a USB headset's driver): Windows runs no LFX there
    ({15: ["{X}", "{Y}"], 1: "{L}"}, ("composite", 15)),
    ({15: b"\x01", 1: "{L}"}, ("wrap", 7)),         # a list that can't be joined: not LFX
    ({14: ["{X}"], 1: "{L}"}, ("wrap", 7)),         # a mode effect list: modern too
])
def test_pick_slot(values, expected):
    assert dm.pick_slot(values) == expected


@pytest.mark.parametrize("values, pid, expected", [
    ({5: "{S}"}, 5, "{S}"),
    ({1: "{L}"}, 5, "{L}"),             # SFX switches the old LFX off: run it inside
    ({1: "{L}", 7: "{E}"}, 5, ""),      # ...unless an EFX still runs it before us
    ({7: "{E}", 1: "{E}"}, 7, "{E}"),   # EFX: the driver's own endpoint effect first
    ({1: "{L}", 5: "{S}"}, 7, "{L}"),   # no EFX: the LFX it switches off, inside
    ({1: "{L}"}, 1, "{L}"),
    ({}, 5, ""),
])
def test_original_effect_kept(values, pid, expected):
    assert dm._original(values, pid) == expected


# ---------------------------------------------------------------------- putting it on / off

class Killed(BaseException):
    """The admin step killed half-way (nothing after it runs)."""


class FakeReg:
    """The registry keys the admin step touches, {path: {name: (value, kind)}}; with
    `kill_at` set, the kill_at-th write never happens (the process died there)."""

    def __init__(self, keys=None):
        self.keys = {k.lower(): dict(v) for k, v in (keys or {}).items()}
        self.writes = 0
        self.kill_at = None

    def write(self):
        self.writes += 1
        if self.kill_at is not None and self.writes >= self.kill_at:
            raise Killed

    def key(self, path, create=True):
        reg, k = self, path.lower()

        class Key:
            created = k not in reg.keys
            if created and not create:
                raise FileNotFoundError(path)

            def __init__(self):
                if self.created:
                    reg.write()
                    reg.keys[k] = {}
                self.vals = reg.keys[k]

            def get(self, name):
                return self.vals.get(name)

            def set(self, name, kind, value):
                reg.write()
                self.vals[name] = (value, kind)

            def set_raw(self, name, kind, data):
                reg.write()
                value = (data.decode("utf-16-le").rstrip("\0") if kind == 2 else
                         int.from_bytes(data, "little") if kind == 11 else data)
                self.vals[name] = (value, kind)

            def delete(self, name):
                reg.write()
                self.vals.pop(name, None)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

        return Key()

    def delete_key(self, root, path):
        self.write()
        self.keys.pop(path.lower(), None)

    def installed_on(self):
        top = dm.ENDPOINTS_KEY.lower() + "\\"
        return [k[len(top):] for k in self.keys if k.startswith(top)]

    def mics(self):
        """The mics' effect settings (an empty key counts as none)."""
        top = dm.CAPTURE_KEY.lower()
        return {k: v for k, v in self.keys.items() if k.startswith(top) and v}


@pytest.fixture
def fake_reg(monkeypatch):
    reg = FakeReg()
    monkeypatch.setattr(dm, "_BackupKey", lambda path, create=True: reg.key(path, create))
    monkeypatch.setattr(dm, "_StateKey", lambda path: reg.key(path))
    monkeypatch.setattr(dm, "installed_on", reg.installed_on)
    monkeypatch.setattr(dm.winreg, "DeleteKey", reg.delete_key)
    monkeypatch.setattr(dm, "_delete_if_empty",
                        lambda path: None if reg.keys.get(path.lower()) else
                        reg.keys.pop(path.lower(), None))
    return reg


GUID = "{11111111-2222-3333-4444-555555555555}"
FXKEY = rf"{dm.CAPTURE_KEY}\{GUID}\FxProperties"
SZ, MULTI, DWORD, BINARY, EXPAND, QWORD = 1, 7, 4, 3, 2, 11
PROXY = "{889C03C8-ABAD-4004-BF0A-BC7BB825E166}"   # micbase.FX_PROXY
MICS = {
    "no effects at all": None,
    "a stream effect": {dm.FX % 5: ("{S}", SZ), dm.MODES_KEY % 5: ([dm.MODE_DEFAULT], MULTI)},
    "a gaming headset (EFX + old LFX)": {dm.FX % 7: ("{E}", SZ), dm.FX % 1: ("{E}", SZ),
                               dm.MODES_KEY % 7: ([dm.MODE_DEFAULT], MULTI)},
    "old-style effects only": {dm.FX % 1: ("{L}", SZ), dm.FX % 2: ("{G}", SZ)},
    "a stream effect list": {dm.FX % 13: (["{X}", "{Y}"], MULTI), dm.FX % 5: ("{S}", SZ)},
    "a USB headset (old LFX + an endpoint effect list)": {
        dm.FX % 1: ("{L}", SZ), dm.FX % 15: (["{X}", "{Y}"], MULTI),
        dm.MODES_KEY % 7: ([dm.MODE_DEFAULT], MULTI)},
    "a Bluetooth headset's hands-free mic (an effect list with no modes)": {
        dm.FX % 14: (["{M}"], MULTI), dm.FX % 15: ([PROXY], MULTI),
        dm.MODES_KEY % 6: ([dm.MODE_DEFAULT], MULTI)},
    "enhancements off, odd kinds": {dm.DISABLE_SYSFX: (1, DWORD), dm.FX % 1: (b"\x01\x02", BINARY),
                                    dm.FX % 2: ("%x%\\{G}", EXPAND), dm.FX % 5: (7, QWORD)},
}


def _mic(reg, values):
    if values is not None:
        reg.keys[FXKEY.lower()] = dict(values)


def _all_ours(reg):
    return [n for v in reg.mics().values() for n, (x, _) in v.items() if dm._is_ours(x)]


@pytest.mark.parametrize("value, joined", [
    (("{X}", SZ), ["{X}"]),            # one effect held as text: joined whole
    ((b"\x01\x02", BINARY), None)])    # raw bytes: not a list to join
def test_an_endpoint_effect_list_of_another_kind(fake_reg, value, joined):
    """A driver's endpoint effect list that isn't a list of texts: one held as text was
    split into letters, raw bytes raised half-way (exit code 1 at the mic settings, with
    no Windows error number). It goes back exactly as it was either way."""
    _mic(fake_reg, {dm.FX % dm.COMPOSITE_EFX: value})
    before = fake_reg.mics()
    dm._install_endpoint(GUID, None)
    fx = fake_reg.keys[FXKEY.lower()]
    if joined:
        assert fx[dm.FX % dm.COMPOSITE_EFX][0] == [dm.CLSID, *joined]
    else:
        assert fx[dm.FX % dm.COMPOSITE_EFX] == value and dm._is_ours(fx[dm.FX % dm.EFX][0])
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before


@pytest.mark.parametrize("listed, modes, kept", [
    (["{PROXY}"], None, []),                # as a Bluetooth headset's hands-free mic has it
    (["{proxy}", "{X}"], None, ["{X}"]),
    (["{PROXY}"], [dm.MODE_DEFAULT], ["{PROXY}"])])   # Windows runs it there already: stays
def test_a_hands_free_mics_list_doesnt_shut_the_mic(fake_reg, listed, modes, kept):
    """A Bluetooth headset's hands-free mic lists Microsoft's effect proxy with no processing
    modes, so Windows never starts it. With the modes the set-up writes it does, the proxy
    refuses (0x80070057) and no app can open the mic: the set-up failed every time (exit code
    10). Left out of the list, the effect runs; taking it off puts the list back."""
    def real(names):
        return [n.replace("{PROXY}", PROXY).replace("{proxy}", PROXY.lower()) for n in names]
    driver = {dm.FX % 14: (["{M}"], MULTI), dm.FX % 15: (real(listed), MULTI)}
    if modes:
        driver[dm.MODES_KEY % 7] = (modes, MULTI)
    _mic(fake_reg, driver)
    before = fake_reg.mics()
    dm._install_endpoint(GUID, None)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 15][0] == [dm.CLSID, *real(kept)]
    assert fx[dm.MODES_KEY % 7][0] == [dm.MODE_DEFAULT] and fx[dm.FX % 14][0] == ["{M}"]
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before and not fake_reg.installed_on()


def test_an_old_effect_beside_an_endpoint_effect_list_joins_the_list(fake_reg):
    """A driver with an old-style LFX and an endpoint effect list (a USB gaming headset's):
    Windows runs the list and no LFX, so the effect in LFX never started there (exit code
    8, its log never written). It joins the list; a mic an older version left it in LFX
    on gets the same from a repair (off, then on), and goes back exactly as it was."""
    layout = MICS["a USB headset (old LFX + an endpoint effect list)"]
    _mic(fake_reg, layout)
    before = fake_reg.mics()
    dm._install_endpoint(GUID, "lfx")   # where an older version put it
    assert dm._is_ours(fake_reg.keys[FXKEY.lower()][dm.FX % 1][0])
    dm._uninstall_endpoint(GUID)        # the repair's first half
    assert fake_reg.mics() == before
    dm._install_endpoint(GUID, None)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 15][0] == [dm.CLSID, "{X}", "{Y}"]
    assert dm.FX % 1 not in fx   # (Windows runs no LFX here; it goes back with the rest)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before and not fake_reg.installed_on()


@pytest.mark.parametrize("mic", MICS)
def test_taking_it_off_puts_the_mic_back_exactly(fake_reg, mic):
    _mic(fake_reg, MICS[mic])
    before = fake_reg.mics()
    dm._install_endpoint(GUID, None)
    assert _all_ours(fake_reg) and fake_reg.installed_on() == [GUID.lower()]
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before and not fake_reg.installed_on()
    dm._install_endpoint(GUID, None)   # again (an update), via admin_install's way
    for guid in fake_reg.installed_on():
        dm._uninstall_endpoint(guid)
    dm._install_endpoint(GUID, None)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before


@pytest.mark.parametrize("mic", MICS)
def test_a_set_up_cut_off_anywhere_can_be_undone(fake_reg, mic):
    """The admin step killed at every write in turn: taking it off afterwards always
    leaves the mic exactly as it was (the notes are written before any change)."""
    _mic(fake_reg, MICS[mic])
    before = {k: dict(v) for k, v in fake_reg.keys.items()}
    dm._install_endpoint(GUID, None)
    total = fake_reg.writes
    for n in range(1, total + 1):
        fake_reg.keys = {k: dict(v) for k, v in before.items()}
        fake_reg.writes, fake_reg.kill_at = 0, n
        with pytest.raises(Killed):
            dm._install_endpoint(GUID, None)
        fake_reg.kill_at = None
        for guid in fake_reg.installed_on():
            dm._uninstall_endpoint(guid)
        assert fake_reg.mics() == {k: v for k, v in before.items() if v}, n
        assert not _all_ours(fake_reg) and not fake_reg.installed_on()


def test_deleting_an_empty_effect_key_reaches_windows(monkeypatch, caplog):
    """The real RegDeleteKeyW call, on a key that isn't there: HKEY_LOCAL_MACHINE used
    to overflow ctypes' C int (ArgumentError) and stop the uninstall."""
    from engine.mic import micadmin

    class Empty:
        h = None
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    monkeypatch.setattr(micadmin, "_BackupKey", lambda path, create=True: Empty())
    monkeypatch.setattr(micadmin.winreg, "QueryInfoKey", lambda h: (0, 0, 0))
    with caplog.at_level("WARNING", logger=dm.log.name):
        micadmin._delete_if_empty(r"SOFTWARE\OnionBoardTest\NotThere-7f3c\FxProperties")
    assert "couldn't delete" in caplog.text


@pytest.mark.parametrize("mic", MICS)
def test_an_uninstall_cut_off_anywhere_finishes_on_the_next_run(fake_reg, mic):
    """Taking it off killed part-way (a crash, a reboot): the effect may already be out
    of the slot while the rest of the change is still there. A second uninstall must
    still leave the mic exactly as it was (it used to see the effect gone from the slot
    and mistake it for Windows having reset the mic, leaving the rest changed)."""
    _mic(fake_reg, MICS[mic])
    before = {k: dict(v) for k, v in fake_reg.keys.items()}
    dm._install_endpoint(GUID, None)
    installed = {k: dict(v) for k, v in fake_reg.keys.items()}
    fake_reg.writes = 0
    dm._uninstall_endpoint(GUID)
    total = fake_reg.writes
    for n in range(1, total + 1):
        fake_reg.keys = {k: dict(v) for k, v in installed.items()}
        fake_reg.writes, fake_reg.kill_at = 0, n
        with pytest.raises(Killed):
            dm._uninstall_endpoint(GUID)
        fake_reg.kill_at = None
        for guid in fake_reg.installed_on():   # the retry (a later uninstall)
            dm._uninstall_endpoint(guid)
        assert fake_reg.mics() == {k: v for k, v in before.items() if v}, n
        assert not _all_ours(fake_reg) and not fake_reg.installed_on()


def test_repair_after_windows_reset_keeps_the_new_driver_effects(fake_reg):
    """A driver update / "Reset sound settings" rewrote the mic's effects: repairing and
    later taking it off leave the driver's new ones, not the stale ones from before."""
    _mic(fake_reg, MICS["a gaming headset (EFX + old LFX)"])
    dm._install_endpoint(GUID, None)
    fake_reg.keys[FXKEY.lower()] = {dm.FX % 7: ("{NEW}", SZ)}   # Windows reset it
    for guid in fake_reg.installed_on():   # what admin_install does: repair
        dm._uninstall_endpoint(guid)
    assert fake_reg.mics()[FXKEY.lower()] == {dm.FX % 7: ("{NEW}", SZ)}
    dm._install_endpoint(GUID, None)
    assert fake_reg.keys[dm.ENDPOINTS_KEY.lower() + "\\" + GUID.lower()]["Original"][0] == "{NEW}"
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics()[FXKEY.lower()] == {dm.FX % 7: ("{NEW}", SZ)}


def test_lost_notes_never_leave_the_effect_behind(fake_reg):
    """Our notes gone (someone cleaned the registry) while the effect is on the mic: a
    new set-up doesn't note the effect itself as the mic's own, so taking it off never
    leaves a dead effect on the mic."""
    _mic(fake_reg, MICS["a stream effect"])
    dm._install_endpoint(GUID, None)
    fake_reg.keys.pop(dm.ENDPOINTS_KEY.lower() + "\\" + GUID.lower())
    dm._install_endpoint(GUID, None)
    notes = fake_reg.keys[dm.ENDPOINTS_KEY.lower() + "\\" + GUID.lower()]
    assert notes["Original"][0] == ""
    dm._uninstall_endpoint(GUID)
    assert not _all_ours(fake_reg)


DEAD = "{99999999-8888-7777-6666-555555555555}"


@pytest.mark.parametrize("again", [False, True])   # True: the app repaired the mic in between
@pytest.mark.parametrize("left, stays", [
    ({dm.FX % 15: ([dm.CLSID, DEAD], MULTI)}, {dm.FX % 15: ([DEAD], MULTI)}),
    ({dm.FX % 15: ([dm.CLSID.lower()], MULTI)}, {}),
    ({dm.FX % 7: (dm.CLSID, SZ), dm.FX % 6: ("{M}", SZ)}, {dm.FX % 6: ("{M}", SZ)})])
def test_an_uninstall_takes_the_effect_out_of_every_slot(fake_reg, left, stays, again):
    """The mic's effects written over by another program, with this effect in a slot the
    notes don't name: taking it off only looked at the noted slot, said it was done and
    removed the effect's file, so the mic still named an effect that wasn't there."""
    _mic(fake_reg, None)
    dm._install_endpoint(GUID, "sfx")
    fake_reg.keys[FXKEY.lower()] = dict(left)
    if again:
        dm._uninstall_endpoint(GUID)
        dm._install_endpoint(GUID, "sfx")
        assert len(_all_ours(fake_reg)) == 1   # (in one slot, not in both)
    dm._uninstall_endpoint(GUID)
    assert not _all_ours(fake_reg) and not fake_reg.installed_on()
    assert fake_reg.mics().get(FXKEY.lower(), {}) == stays


def test_a_set_up_with_lost_notes_leaves_the_effect_in_one_slot(fake_reg):
    """The notes gone while the effect is in the stream slot, and the new set-up picks the
    endpoint slot: it isn't left in the first one as well."""
    _mic(fake_reg, None)
    dm._install_endpoint(GUID, "sfx")
    fake_reg.keys.pop(dm.ENDPOINTS_KEY.lower() + "\\" + GUID.lower())
    dm._install_endpoint(GUID, "efx")
    assert _all_ours(fake_reg) == [dm.FX % dm.EFX]
    dm._uninstall_endpoint(GUID)
    assert not _all_ours(fake_reg)


PROPS = rf"{dm.CAPTURE_KEY}\{GUID}\Properties".lower()
IN_USE = bytes.fromhex("4100000001000000b2628c34770b6d46a7dbe2ab84498212010000000200000001000000")
OWN_IN_USE = bytes.fromhex(
    "41000000010000006cb2d5000f4d834abb69c2f12dc5fb10000000000000000001000000")


@pytest.mark.parametrize("props", [
    {dm.EFFECT_SET: (dm.VOICE_CLARITY, SZ), dm.EFFECT_SET_NOW: (IN_USE, BINARY)},   # chosen
    {dm.EFFECT_SET_NOW: (IN_USE, BINARY)}])                              # Windows' own pick
def test_voice_clarity_comes_off_and_goes_back(fake_reg, props):
    """With Windows' Voice Clarity on, Windows never starts the effect, whatever slot it's
    in: the mic goes to its own effects, and an uninstall turns Voice Clarity on again."""
    _mic(fake_reg, MICS["a stream effect"])
    fake_reg.keys[PROPS] = dict(props)
    before = {k: dict(v) for k, v in fake_reg.mics().items()}
    dm._install_endpoint(GUID, None)
    assert fake_reg.keys[PROPS][dm.EFFECT_SET] == (dm.OWN_EFFECTS, SZ)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before


@pytest.mark.parametrize("props", [
    {}, {dm.EFFECT_SET_NOW: (OWN_IN_USE, BINARY)},
    {dm.EFFECT_SET: (dm.OWN_EFFECTS, SZ), dm.EFFECT_SET_NOW: (IN_USE, BINARY)},
    {dm.EFFECT_SET: ("{12345678-0000-0000-0000-000000000000}", SZ)}])
def test_any_other_audio_enhancement_stays(fake_reg, props):
    _mic(fake_reg, MICS["a stream effect"])
    fake_reg.keys[PROPS] = dict(props)
    dm._install_endpoint(GUID, None)
    assert fake_reg.keys[PROPS] == props
    dm._uninstall_endpoint(GUID)
    assert fake_reg.keys[PROPS] == props


def test_an_uninstall_keeps_the_audio_enhancement_chosen_since(fake_reg):
    _mic(fake_reg, MICS["a stream effect"])
    fake_reg.keys[PROPS] = {dm.EFFECT_SET: (dm.VOICE_CLARITY, SZ)}
    dm._install_endpoint(GUID, None)
    fake_reg.keys[PROPS][dm.EFFECT_SET] = ("{OTHER}", SZ)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.keys[PROPS][dm.EFFECT_SET] == ("{OTHER}", SZ)


def test_a_mic_that_is_gone_is_just_forgotten(fake_reg):
    _mic(fake_reg, MICS["a stream effect"])
    dm._install_endpoint(GUID, None)
    fake_reg.keys.pop(FXKEY.lower())   # the driver reinstalled: a new endpoint GUID
    dm._uninstall_endpoint(GUID)
    assert not fake_reg.installed_on()


def test_a_second_mic_keeps_the_first_ones_effect(fake_reg, monkeypatch, tmp_path):
    """Setting the effect up on another mic leaves it on the mics it was on: switching
    back to one needs no set-up (and no admin prompt) again."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): True)
    monkeypatch.setattr(dm, "_register_com", lambda path: None)
    monkeypatch.setattr(dm, "_make_ring", lambda: None)
    other = "{99999999-2222-3333-4444-555555555555}"
    _mic(fake_reg, MICS["a stream effect"])
    fake_reg.keys[rf"{dm.CAPTURE_KEY}\{other}\FxProperties".lower()] = dict(
        MICS["a stream effect"])
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": GUID, "name": "A", "active": True},
        {"guid": other, "name": "B", "active": True}])
    assert dm.admin_install(GUID) == 0
    assert dm.admin_install(other) == 0
    assert sorted(fake_reg.installed_on()) == sorted([GUID, other])
    assert dm.admin_install(GUID) == 0   # done afresh on its own mic, the other kept
    assert sorted(fake_reg.installed_on()) == sorted([GUID, other])
    assert dm.admin_uninstall(GUID) == 0
    assert fake_reg.installed_on() == [other]


def test_admin_step_brings_the_audio_back_whatever_happens(fake_reg, monkeypatch, tmp_path):
    """The audio service is stopped during the admin step: the helper that starts it
    again is running before it stops, and a failure still starts it."""
    calls = []
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: ["midisrv"])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: calls.append(("helper", deps)))
    monkeypatch.setattr(dm, "_audio_service",
                        lambda start, deps=(): calls.append((start, deps)) or True)
    monkeypatch.setattr(dm, "_register_com", lambda path: calls.append("com"))
    monkeypatch.setattr(dm, "_make_ring", lambda: None)
    _mic(fake_reg, MICS["a stream effect"])
    assert dm.admin_install(GUID) == 0
    # the services that ran on the audio (Windows' MIDI one...) come back with it
    assert calls == [("helper", ["midisrv"]), (False, ()), "com", (True, ["midisrv"])]
    assert list((tmp_path / "pf").iterdir()) and not list((tmp_path / "pf").glob("*.new"))
    calls.clear()
    fake_reg.kill_at = fake_reg.writes + 1
    with pytest.raises(Killed):
        dm.admin_install(GUID)
    assert calls[:2] == [("helper", ["midisrv"]), (False, ())]
    assert calls[-1] == (True, ["midisrv"])


def _restart_kit(fake_reg, monkeypatch, tmp_path, heard):
    """admin_install with the audio restart faked: `heard` is what each listen to the
    mic says, in turn (True: exact zeros, False: real sound, None: can't tell). The
    first is the listen before the step (_silent_before)."""
    calls = []
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    for name in ("_enable_privileges", "_register_com", "_make_ring"):
        monkeypatch.setattr(dm, name, lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: ["midisrv"])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_audio_service",
                        lambda start, deps=(): calls.append((start, deps)) or True)
    monkeypatch.setattr(dm, "_mic_is_silent",
                        lambda guid: calls.append(("listen", guid)) or heard.pop(0))
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    _mic(fake_reg, MICS["a stream effect"])
    return calls


def test_a_mic_left_silent_by_the_restart_gets_one_more(fake_reg, monkeypatch, tmp_path):
    """A mic can come back from the audio restart sending only exact zeros (an app
    grabbed it the moment it was back), until the audio restarts again. So it's listened
    to after the restart: digital silence gets one more restart, then a second listen."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, True, True, False])
    assert dm.admin_install(GUID) == 0
    assert calls == [("listen", GUID), (False, ()), (True, ["midisrv"]), ("listen", GUID),
                     ("listen", GUID), (False, ()), (True, ["midisrv"]), ("listen", GUID)]


def test_mic_apps_are_checked_after_the_audio_is_back(fake_reg, monkeypatch, tmp_path):
    """The mic apps' check comes last: after the audio is started again and after any
    extra restart for a silent mic (each restart would cut them off again)."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, True, True, False])
    monkeypatch.setattr(dm, "_mic_apps_back", lambda quiet=(): calls.append("apps"))
    assert dm.admin_install(GUID) == 0
    assert calls[-1] == "apps" and calls.count("apps") == 1


def test_a_mic_app_silent_before_the_step_is_never_ended(monkeypatch, caplog):
    """Its mic sent only silence before the step too (the app switched off, or set up to
    send nothing): not the restart's doing. Ending it lost it for good when its own app
    didn't start it again."""
    calls = _mic_app_kit(monkeypatch, [[100]], [True])
    dm._mic_apps_back({SONAR_MIC})
    assert calls == []   # not even listened to


def test_mic_apps_quiet_before_lists_only_running_apps_silent_mics(monkeypatch):
    calls = _mic_app_kit(monkeypatch, [[100]], [])
    monkeypatch.setattr(dm, "_mic_is_silent", lambda g: calls.append(("listen", g)) or True)
    assert dm._mic_apps_quiet() == {SONAR_MIC}
    monkeypatch.setattr(dm, "_processes", lambda exe: [])   # not running: not listened to
    calls.clear()
    assert dm._mic_apps_quiet() == set() and calls == []


def test_a_mic_still_waking_up_is_listened_to_again(fake_reg, monkeypatch, tmp_path):
    """Silent at first, then sound a moment later: just slow to start, no restart."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, True, False])
    assert dm.admin_install(GUID) == 0
    assert calls == [("listen", GUID), (False, ()), (True, ["midisrv"]), ("listen", GUID),
                     ("listen", GUID)]


def test_a_mic_that_stays_silent_is_tried_a_few_times_then_reported(
        fake_reg, monkeypatch, tmp_path, caplog):
    """Still exact zeros after the extra restart: the audio restarts again, up to
    EXTRA_RESTARTS times, then the admin step says so (MIC_SILENT): the app must never
    call a set-up done while the mic sends nothing."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] + [True] * 40)
    assert dm.admin_install(GUID) == dm.MIC_SILENT
    stops = [c for c in calls if c[0] is False]
    assert len(stops) == 1 + dm.EXTRA_RESTARTS
    assert "still sends only silence" in caplog.text


def test_a_virtual_mic_sending_silence_gets_no_extra_restarts(fake_reg, monkeypatch,
                                                              tmp_path):
    """A virtual mic another app makes (Voicemod's, ROOT) sends exact zeros whenever
    nothing feeds it: that's no sign the step broke it, and three more audio restarts
    only made the set-up a minute longer. A USB mic still gets them (the test above)."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] + [True] * 40)
    _virtual_mic(monkeypatch)
    assert dm.admin_install(GUID) == 0
    assert len([c for c in calls if c[0] is False]) == 1   # the step's own restart only
    assert [c for c in calls if c[0] == "listen"] == [("listen", GUID)]   # before only


def test_a_mic_back_on_a_later_restart_stops_the_restarts(fake_reg, monkeypatch, tmp_path):
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path,
                         [False, True, True, True, True, False])
    assert dm.admin_install(GUID) == 0
    assert len([c for c in calls if c[0] is False]) == 3   # the set-up's and two more


def test_a_silent_mic_never_hides_a_failed_step(fake_reg, monkeypatch, tmp_path):
    """The step's own failure is what it reports, silent mic or not."""
    _restart_kit(fake_reg, monkeypatch, tmp_path, [True] * 40)
    monkeypatch.setattr(dm, "_put_on", lambda *a: 1)
    assert dm.admin_install(GUID) == 1


@pytest.mark.parametrize("heard", [False, None])
def test_a_working_or_unknown_mic_is_left_alone(fake_reg, monkeypatch, tmp_path, heard):
    """Real sound, or can't tell (muted, at 0%, not back yet): no extra restart."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, heard])
    assert dm.admin_install(GUID) == 0
    assert calls == [("listen", GUID), (False, ()), (True, ["midisrv"]), ("listen", GUID)]


def test_a_mic_that_cant_be_listened_to_before_gets_no_extra_restarts(
        fake_reg, monkeypatch, tmp_path, caplog):
    """Windows refused to open the mic before the step, and again a moment later (a mic
    app's own mic, such as SteelSeries Sonar's, right after the board was ended): its
    silence after the step can't be shown to be the step's. Sonar's mic sends only zeros
    in a quiet room, and blaming the step restarted all the PC's sound three more times,
    ended Sonar and called the set-up failed."""
    caplog.set_level("INFO", logger=dm.log.name)
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [None, None] + [True] * 40)
    assert dm.admin_install(GUID) == 0
    assert calls[:2] == [("listen", GUID), ("listen", GUID)]   # asked once more
    assert len([c for c in calls if c[0] is False]) == 1   # the step's own restart only
    assert "can't tell if mic" in caplog.text


def test_a_mic_heard_on_the_second_listen_before_is_still_checked_after(
        fake_reg, monkeypatch, tmp_path):
    """Can't tell at first, real sound a moment later: a working mic, so silence after
    the step is the step's and gets the extra restarts."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [None, False] + [True] * 40)
    assert dm.admin_install(GUID) == dm.MIC_SILENT
    assert len([c for c in calls if c[0] is False]) == 1 + dm.EXTRA_RESTARTS


def test_a_mic_slow_to_say_it_cant_tell_isnt_waited_for_again(monkeypatch):
    """Can't tell after a long wait (the mic isn't there, or not back yet): asking again
    would only wait as long once more."""
    now = [0.0]
    calls = []

    def listen(guid):
        calls.append(guid)
        now[0] += 9
        return None
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    monkeypatch.setattr(dm, "_mic_is_silent", listen)
    assert dm._heard_before(GUID) is None and calls == [GUID]


def test_mic_apps_quiet_before_counts_a_mic_that_cant_be_listened_to(monkeypatch):
    """Not listened to before the step: never ended for its silence after it."""
    _mic_app_kit(monkeypatch, [[100]], [])
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    monkeypatch.setattr(dm, "_mic_is_silent", lambda g: None)
    assert dm._mic_apps_quiet() == {SONAR_MIC}
    monkeypatch.setattr(dm, "_mic_is_silent", lambda g: False)
    assert dm._mic_apps_quiet() == set()


SONAR_DEV = "{0.0.1.00000000}.{11111111-2222-3333-4444-555555555555}"
HEADPHONES = "{0.0.0.00000000}.{66666666-7777-8888-9999-000000000000}"
SPEAKERS = "{0.0.0.00000000}.{aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee}"


class _FakeSonar:
    """Sonar's web server: `states` is what each look at its channels finds, in turn
    (the last one repeats): {channel: (device, running)}. A PUT sets the channel (unless
    `refuse` says no, as while its device isn't back yet)."""

    def __init__(self, states, refuse=0, same_starts=True, refuse_nowhere=()):
        self.states, self.refuse, self.puts = [dict(s) for s in states], refuse, []
        self.same_starts = same_starts   # False: as in streamer mode, only a new device starts it
        self.refuse_nowhere = refuse_nowhere   # channels that refuse no device (HTTP 400)

    def http(self, method, address, path, tls=False):
        if tls:
            assert address == "127.0.0.1:6327" and path == "/subApps"
            return json.dumps({"subApps": {"sonar": {"isRunning": True, "metadata": {
                "webServerAddress": "http://127.0.0.1:5000"}}}}).encode()
        assert address == "http://127.0.0.1:5000"
        if path == "/mode":
            return b'"classic"'
        if method == "PUT":
            self.puts.append(path)
            if path.split("/")[2] in self.refuse_nowhere and path.endswith(dm._NO_DEVICE):
                raise OSError("HTTP 400")
            if self.refuse:
                self.refuse -= 1
                raise OSError("HTTP 400")
            _, kind, rid, _, dev = path.split("/")
            old, ran = self.states[-1].get(rid, ("", False))
            self.states[-1][rid] = (dev, ran if old == dev and not self.same_starts
                                    else not dev.endswith(dm._NO_DEVICE))
            return b""
        if path == "/classicRedirections":
            now = self.states[0] if len(self.states) == 1 else self.states.pop(0)
            return json.dumps([{"id": k, "deviceId": d, "isRunning": r}
                               for k, (d, r) in now.items()]).encode()
        return json.dumps([{"streamRedirectionId": "streaming", "deviceId": "",
                            "isRunning": False}]).encode()


def _sonar_kit(monkeypatch, tmp_path, sonar):
    props = tmp_path / "coreProps.json"
    props.write_text(json.dumps({"ggEncryptedAddress": "127.0.0.1:6327"}), encoding="utf-8")
    monkeypatch.setattr(dm, "GG_PROPS", props)
    monkeypatch.setattr(dm, "_processes", lambda exe: [(100, "steelseriesggez.exe")])
    monkeypatch.setattr(dm, "_local_http", sonar.http)
    now = [0.0]

    def sleep(s):
        now[0] += s
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "sleep", sleep)


BEFORE = {"mic": (SONAR_DEV, True), "game": (HEADPHONES, True), "chat": (HEADPHONES, True)}


def test_sonars_devices_are_set_back_after_the_audio_restart(monkeypatch, tmp_path):
    """A restart of Windows' audio drops Sonar's mic device (its mic sends only zeros)
    and moves its channels onto other devices. Set back through its own server, it
    works again at once, without ending Sonar (SteelSeries GG starts it again only 3
    times a session)."""
    after = {"mic": ("", False), "game": (SPEAKERS, True), "chat": (SPEAKERS, True)}
    sonar = _FakeSonar([BEFORE, after])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    assert dm._sonar_saved == {("classicRedirections", k): v for k, v in BEFORE.items()}
    dm._sonar_back()
    assert sorted(sonar.puts) == sorted(f"/classicRedirections/{k}/deviceId/{d}"
                                        for k, (d, _r) in BEFORE.items())
    assert dm._sonar_fixed is True


def test_a_stopped_sonar_channel_on_its_device_is_set_again(monkeypatch, tmp_path):
    """After a restart Sonar can keep its mic's device but say it stopped: setting the
    same device again starts it."""
    sonar = _FakeSonar([BEFORE, {**BEFORE, "mic": (SONAR_DEV, False)}])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    assert f"/classicRedirections/mic/deviceId/{SONAR_DEV}" in sonar.puts
    assert dm._sonar_fixed is True


def test_a_stopped_channel_the_same_device_doesnt_start_is_moved_and_back(monkeypatch,
                                                                          tmp_path):
    """In streamer mode Sonar keeps its mic's device after a restart but stops it, and
    setting the same device again doesn't start it (Sonar was ended for it, using up
    SteelSeries GG's restarts): set to no device and back, it runs."""
    sonar = _FakeSonar([BEFORE, {**BEFORE, "mic": (SONAR_DEV, False)}], same_starts=False)
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    nowhere = "{0.0.1.00000000}." + dm._NO_DEVICE
    mic = [p for p in sonar.puts if p.startswith("/classicRedirections/mic/")]
    assert mic == [f"/classicRedirections/mic/deviceId/{SONAR_DEV}",
                   f"/classicRedirections/mic/deviceId/{nowhere}",
                   f"/classicRedirections/mic/deviceId/{SONAR_DEV}"]
    assert dm._DEVICE_ID.fullmatch(nowhere)
    assert dm._sonar_fixed is True


def test_sonar_channels_it_wont_start_dont_get_sonar_ended_when_its_mic_is_back(monkeypatch,
                                                                              tmp_path):
    """Found on a real PC: after a restart Sonar's Game / Chat channels sat on their
    devices but said stopped, and it refused them no device (HTTP 400, tried every
    second). The put-back gave up and Sonar was ended, 3 times in 12 steps: GG's 3
    restarts, then Sonar stays off. With its mic set back, Sonar is left running, and a
    channel that refused no device isn't tried again."""
    stuck = {**BEFORE, "game": (HEADPHONES, False), "chat": (HEADPHONES, False)}
    sonar = _FakeSonar([BEFORE, stuck], same_starts=False, refuse_nowhere=("game", "chat"))
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    assert dm._sonar_fixed is True
    nowhere = "{0.0.0.00000000}." + dm._NO_DEVICE
    assert sonar.puts.count(f"/classicRedirections/game/deviceId/{nowhere}") == 1


def test_a_sonar_mic_that_wont_go_back_still_gets_sonar_ended(monkeypatch, tmp_path):
    """Its mic stopped and refusing no device too: Sonar still needs the restart."""
    stuck = {**BEFORE, "mic": (SONAR_DEV, False)}
    sonar = _FakeSonar([BEFORE, stuck], same_starts=False, refuse_nowhere=("mic",))
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    assert dm._sonar_fixed is False


def test_sonar_picking_a_device_of_its_own_later_is_set_back_again(monkeypatch, tmp_path):
    """Sonar picks devices of its own for a few seconds after a restart: what it moves
    after being set back is set back again."""
    moved = {**BEFORE, "mic": (SPEAKERS.replace("0.0.0", "0.0.1"), True)}
    sonar = _FakeSonar([BEFORE, BEFORE, BEFORE, moved, moved])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    sonar.states = [dict(BEFORE), dict(moved), dict(moved)]
    dm._sonar_back()
    assert sonar.puts.count(f"/classicRedirections/mic/deviceId/{SONAR_DEV}") == 2
    assert dm._sonar_fixed is True


def test_a_device_not_back_yet_is_tried_again(monkeypatch, tmp_path):
    sonar = _FakeSonar([BEFORE, {**BEFORE, "mic": ("", False)}], refuse=2)
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    assert sonar.puts.count(f"/classicRedirections/mic/deviceId/{SONAR_DEV}") == 2
    assert sonar.puts.count(f"/classicRedirections/game/deviceId/{HEADPHONES}") == 2
    assert dm._sonar_fixed is True


def test_sonars_devices_that_wont_go_back_say_so(monkeypatch, tmp_path):
    sonar = _FakeSonar([BEFORE, {**BEFORE, "mic": ("", False)}], refuse=10 ** 6)
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    dm._sonar_back()
    assert dm._sonar_fixed is False


def test_no_sonar_asks_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(dm, "_processes", lambda exe: [])
    monkeypatch.setattr(dm, "_local_http", lambda *a, **k: pytest.fail("asked"))
    dm._sonar_keep()
    dm._sonar_back()
    assert dm._sonar_saved is None and dm._sonar_fixed is None


def test_a_sonar_that_doesnt_answer_never_fails_the_step(monkeypatch, tmp_path):
    """Its server not answering before the step: nothing to set back (the old way,
    ending it when its mic is silent, is what's left)."""
    def down(*a, **k):
        raise OSError("refused")
    _sonar_kit(monkeypatch, tmp_path, _FakeSonar([BEFORE]))
    monkeypatch.setattr(dm, "_local_http", down)
    dm._sonar_keep()
    dm._sonar_back()
    assert not dm._sonar_saved and dm._sonar_fixed is None


@pytest.mark.parametrize("address", ["203.0.113.5:80", "example.com:80", "127.0.0.1:x",
                                     "127.0.0.1:0", "http://127.0.0.2:80", "[::1]:80"])
def test_sonars_server_is_only_ever_reached_on_this_pc(address):
    """Its address comes from a file any user can write (SteelSeries GG's coreProps.json):
    nothing but 127.0.0.1 is ever connected to."""
    with pytest.raises(OSError, match="not a local address"):
        dm._local_http("GET", address, "/subApps")


def test_only_sonars_own_device_ids_are_kept(monkeypatch, tmp_path):
    """A channel whose device isn't a Windows device id (or whose name isn't a plain
    word) is never sent back in a URL."""
    sonar = _FakeSonar([{"mic": (SONAR_DEV, True), "game": ("../../x", True),
                         "a/b": (HEADPHONES, True)}])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    assert dm._sonar_saved == {("classicRedirections", "mic"): (SONAR_DEV, True)}


def test_a_sonar_mic_dropped_before_the_step_gets_sonar_restarted(monkeypatch, tmp_path):
    """Coming from a version that restarted Windows' audio and left Sonar alone, Sonar's
    mic has no device before the step already: nothing to set back. Restarting Sonar
    picks the device it's set up with, so it's asked for."""
    dropped = {"game": (HEADPHONES, True), "mic": ("", False)}
    sonar = _FakeSonar([dropped])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    dm._sonar_keep()
    assert dm._sonar_saved == {("classicRedirections", "game"): (HEADPHONES, True)}
    dm._sonar_back()
    assert dm._sonar_fixed is False


def test_in_streamer_mode_sonars_streamer_mic_counts(monkeypatch, tmp_path):
    sonar = _FakeSonar([BEFORE])
    _sonar_kit(monkeypatch, tmp_path, sonar)
    real = sonar.http

    def http(method, address, path, tls=False):
        if path == "/mode":
            return b'"stream"'
        return real(method, address, path, tls)
    monkeypatch.setattr(dm, "_local_http", http)
    dm._sonar_keep()
    dm._sonar_back()
    assert dm._sonar_fixed is False   # its streamer mode's mic has no device


def test_sonar_is_restarted_once_a_step_and_its_new_devices_noted(monkeypatch):
    """Ended for GG to start it again: the devices it picks are noted for the step's
    later audio restarts, and it isn't ended again in that step (GG starts it again only
    3 times a session)."""
    calls = _mic_app_kit(monkeypatch, [[100], [200]], [False, False])
    monkeypatch.setattr(dm, "_sonar_fixed", False)
    monkeypatch.setattr(dm, "_sonar_keep_again", lambda: calls.append("noted"))
    dm._mic_apps_back()
    assert [TASKKILL, "/F", "/PID", "100"] in calls and "noted" in calls
    calls.clear()
    monkeypatch.setattr(dm, "_sonar_fixed", False)
    dm._mic_apps_back()
    assert calls == []
    dm._sonar_keep()   # the next step: once again at most
    assert dm._sonar_ended is False


def test_a_sonar_whose_devices_wont_go_back_is_restarted_before_its_mic_is_listened_to(
        fake_reg, monkeypatch, tmp_path):
    """Its mic sends only zeros until Sonar restarts: listening to it first cost three
    more restarts of all the PC's sound for nothing."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] * 10)
    monkeypatch.setattr(dm, "_sonar_back", lambda: setattr(dm, "_sonar_fixed", False))
    monkeypatch.setattr(dm, "_mic_apps_back", lambda quiet=(): calls.append("apps"))
    assert dm.admin_install(GUID) == 0
    i = calls.index("apps")
    assert calls[i - 1] == (True, ["midisrv"]) and ("listen", GUID) in calls[i:]

def test_a_restart_of_the_audio_sets_sonars_devices_back(monkeypatch):
    calls = []
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): calls.append(start) or True)
    monkeypatch.setattr(dm, "_sonar_back", lambda: calls.append("sonar"))
    assert dm._restart_audio() is True
    assert calls == [False, True, "sonar"]


@pytest.mark.parametrize("fixed, killed", [(True, False), (False, True)])
def test_sonar_is_only_ended_when_its_devices_wont_go_back(monkeypatch, fixed, killed):
    """Set back: left running. Its server answered but its devices wouldn't go back:
    ended for GG to start it again, even with its mic silent before (it sends only zeros
    in a quiet room)."""
    calls = _mic_app_kit(monkeypatch, [[100], [200]], [False])
    monkeypatch.setattr(dm, "_sonar_fixed", fixed)
    dm._mic_apps_back({SONAR_MIC})
    assert ([TASKKILL, "/F", "/PID", "100"] in calls) is killed


def test_cleanup_restarts_the_audio_and_sets_sonar_back(monkeypatch):
    """A leftover of ours on a mic it isn't (by our notes) on: taken out with the audio
    stopped, then Sonar's devices and the mic apps seen to."""
    calls = []
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    monkeypatch.setattr(dm, "anything_installed", lambda: False)
    monkeypatch.setattr(dm, "_fx_values", lambda guid: {dm.FX % 5: dm.CLSID})
    monkeypatch.setattr(dm, "_mic_apps_quiet", lambda: {GUID.lower()})
    monkeypatch.setattr(dm, "_sonar_keep", lambda: calls.append("keep"))
    monkeypatch.setattr(dm, "_sonar_back", lambda: calls.append("sonar"))
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_strip_endpoint", lambda guid: calls.append(("strip", guid)))
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): calls.append(start) or True)
    monkeypatch.setattr(dm, "_mic_apps_back", lambda quiet=(): calls.append(("apps", quiet)))
    assert dm.admin_cleanup(GUID) == 0
    assert calls == ["keep", False, ("strip", GUID), True, "sonar", ("apps", {GUID.lower()})]


def test_mics_open_lists_only_the_ones_that_open(monkeypatch):
    from engine.capture import appaudio
    said = {"{a}": True, "{b}": False, "{c}": None}

    def opens(g):
        if g == "{d}":
            raise RuntimeError("no COM")
        return said[g]
    monkeypatch.setattr(appaudio, "mic_opens", opens)
    assert _REAL_MICS_OPEN(["{A}", "{b}", "{c}", "{d}"]) == {"{a}"}


def test_a_mic_check_that_hangs_counts_as_not_opening(monkeypatch, caplog):
    """A call into a stuck Windows audio service hung for 5 minutes in the step's check
    after its audio restart: the step's log went silent and the app gave the set-up up
    as stuck. Past MIC_OPEN_S the mic counts as not opening (the audio restarts once
    more) and the step says why, while the other mics are still checked."""
    import logging

    from engine.capture import appaudio
    from engine.mic import micadmin
    hung = threading.Event()

    def opens(g):
        if g == "{a}":
            hung.wait(6)   # Windows' audio not answering
        return True
    monkeypatch.setattr(appaudio, "mic_opens", opens)
    monkeypatch.setattr(micadmin, "MIC_OPEN_S", 0.2, raising=False)
    try:
        with caplog.at_level(logging.WARNING):
            start = time.monotonic()
            assert _REAL_MICS_OPEN(["{A}", "{b}"]) == {"{b}"}
            assert time.monotonic() - start < 5
        assert "mic {a} didn't answer within 0 s: Windows' audio is stuck" in caplog.text
    finally:
        hung.set()


def test_a_mic_windows_refuses_doesnt_open(monkeypatch):
    """appaudio.mic_opens: Windows refusing (the 0x887C003A every app got from a mic
    left broken) is a No, not a "can't tell"."""
    from engine.capture import appaudio

    class Dev:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    monkeypatch.setattr(appaudio, "_win", True)
    monkeypatch.setattr(appaudio, "_co_init", lambda: False)
    monkeypatch.setattr(appaudio, "_active_capture", lambda guid, wait, muted_too=False: Dev())

    def refuse(dev):
        raise appaudio.ComError(0x887C003A, "Initialize")
    monkeypatch.setattr(appaudio, "_open_briefly", refuse)
    assert appaudio.mic_opens("{a}") is False
    monkeypatch.setattr(appaudio, "_open_briefly", lambda dev: None)
    assert appaudio.mic_opens("{a}") is True
    monkeypatch.setattr(appaudio, "_active_capture", lambda guid, wait, muted_too=False: None)
    assert appaudio.mic_opens("{a}") is None   # not back: can't tell


@pytest.mark.parametrize("op", ["install", "reinstall"])
def test_a_mic_already_silent_before_gets_no_extra_restarts(fake_reg, monkeypatch,
                                                           tmp_path, caplog, op):
    """Only zeros before the step too (a headset switched off, or its mic muted): not
    the step's doing. Restarting the audio again only cut everyone's sound (up to four
    times) and then blamed the step; it's done, and the card says the mic is silent."""
    caplog.set_level("INFO", logger=dm.log.name)
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [True] * 40)
    step = dm.admin_install if op == "install" else dm.admin_reinstall
    assert step(GUID) == 0
    assert len([c for c in calls if c[0] is False]) == 1   # the step's own restart only
    assert "switched off or muted?" in caplog.text


def test_a_retry_after_a_silent_mic_still_restarts_for_it(fake_reg, monkeypatch, tmp_path):
    """The step left the mic silent (MIC_SILENT): on the retry it's silent before the
    step too, but that's the stuck mic the retry is for, so it still gets the restarts."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] + [True] * 40)
    dm.data_dir().mkdir(parents=True, exist_ok=True)   # (the admin step secures it first)
    assert dm.admin_install(GUID) == dm.MIC_SILENT
    assert dm._left_silent() == {GUID.lower()}
    calls.clear()
    _restart_kit(fake_reg, monkeypatch, tmp_path, [True] * 5 + [False])
    assert dm.admin_reinstall(GUID) == 0   # silent before, back after the extra restarts
    assert dm._left_silent() == set()      # it's working: forgotten


def test_an_old_silent_note_is_no_retry(fake_reg, monkeypatch, tmp_path):
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [True] * 40)
    (dm.data_dir()).mkdir(parents=True, exist_ok=True)
    (dm.data_dir().parent / dm.LEFT_SILENT).write_text(json.dumps(
        {"at": time.time() - dm.RETRY_S - 5, "mics": [GUID]}), encoding="utf-8")
    assert dm.admin_install(GUID) == 0
    assert len([c for c in calls if c[0] is False]) == 1   # silent before: left alone


def test_a_mic_the_effect_came_off_gets_no_extra_restarts(fake_reg, monkeypatch, tmp_path,
                                                          caplog):
    """Removing the effect from a mic that's switched off: it sent sound while the effect
    was on it and only zeros once it came off, even with a note that the last step left
    it silent. That silence isn't ours to fix: three more restarts of all the PC's sound
    came half a minute after the removal, each showing the speakers muted a moment."""
    caplog.set_level("INFO", logger=dm.log.name)
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, False])
    assert dm.admin_install(GUID) == 0
    dm.data_dir().mkdir(parents=True, exist_ok=True)
    (dm.data_dir().parent / dm.LEFT_SILENT).write_text(json.dumps(
        {"at": time.time(), "mics": [GUID]}), encoding="utf-8")
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] + [True] * 40)
    assert dm.admin_uninstall(GUID) == 0
    assert len([c for c in calls if c[0] is False]) == 1   # the removal's own restart only
    assert [c for c in calls if c[0] == "listen"] == [("listen", GUID)]   # before only
    assert dm._left_silent() == set()
    assert "the effect came off it" in caplog.text


def test_cleanup_of_the_last_leftover_restarts_the_audio_once(monkeypatch):
    """The leftover was the effect's last mic: its registration and files go too, right
    after the strip's restart, without a second restart of all the PC's sound."""
    calls = []
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    monkeypatch.setattr(dm, "anything_installed", lambda: True)
    monkeypatch.setattr(dm, "_fx_values", lambda guid: {dm.FX % 5: dm.CLSID})
    for name in ("_mic_apps_quiet", "_sonar_keep", "_sonar_back", "_mic_apps_back",
                 "_audio_comes_back", "_strip_endpoint"):
        monkeypatch.setattr(dm, name, lambda *a, **k: set())
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): calls.append(start) or True)
    monkeypatch.setattr(dm, "_take_off", lambda only: calls.append(("take off", only)) or 0)
    assert dm.admin_cleanup(GUID) == 0
    assert calls == [False, True, ("take off", None)]


EAPO_POST = dm.EAPO_CLSIDS[1]


@pytest.fixture
def eapo(fake_reg, monkeypatch):
    """Equalizer APO's notes for the test mic ({name: value}), read and written the way
    directmic does."""
    notes = {}
    monkeypatch.setattr(dm, "eapo_runs_us",
                        lambda guid: [n for n, v in notes.items() if dm._is_ours(v)])

    def hand_back(guid, original):
        names = dm.eapo_runs_us(guid)
        for n in names:
            notes[n] = original or (dm.EAPO_NONE if n.startswith("{") else "")
        return bool(names)
    monkeypatch.setattr(dm, "_eapo_hand_back", hand_back)
    return notes


def _eapo_takes_the_slot(reg, notes, pid=7):
    """What Equalizer APO's set-up does to a mic: notes the slot's effect, takes it."""
    fx = reg.keys[FXKEY.lower()]
    notes[dm.FX % pid] = notes["PostMixChild"] = fx[dm.FX % pid][0]
    fx[dm.FX % pid] = (EAPO_POST, SZ)


def test_equalizer_apo_already_on_the_mic_runs_first(fake_reg, eapo):
    _mic(fake_reg, {dm.FX % 7: (EAPO_POST, SZ), dm.MODES_KEY % 7: ([dm.MODE_DEFAULT], MULTI)})
    eapo.update({dm.FX % 7: "{E}", "PostMixChild": "{E}"})
    before = fake_reg.mics()
    dm._install_endpoint(GUID, None)
    state = fake_reg.keys[rf"{dm.ENDPOINTS_KEY}\{GUID}".lower()]
    assert state["Original"][0] == EAPO_POST and _all_ours(fake_reg)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.mics() == before and eapo == {dm.FX % 7: "{E}", "PostMixChild": "{E}"}


def test_equalizer_apo_put_on_after_it_is_never_wrapped_back(fake_reg, eapo):
    """Equalizer APO set up on the mic after this effect runs this effect: a repair must
    not wrap it back (each would start the other), and taking ours off hands Equalizer
    APO the mic's own effect again."""
    _mic(fake_reg, MICS["a gaming headset (EFX + old LFX)"])
    dm._install_endpoint(GUID, None)
    _eapo_takes_the_slot(fake_reg, eapo)
    dm._install_endpoint(GUID, None)   # a repair or an update
    assert fake_reg.keys[FXKEY.lower()][dm.FX % 7][0] == EAPO_POST
    state = fake_reg.keys[rf"{dm.ENDPOINTS_KEY}\{GUID}".lower()]
    assert state["Original"][0] == "{E}"
    dm._uninstall_endpoint(GUID)
    assert fake_reg.keys[FXKEY.lower()][dm.FX % 7][0] == EAPO_POST
    assert eapo == {dm.FX % 7: "{E}", "PostMixChild": "{E}"} and not fake_reg.installed_on()


def test_equalizer_apo_running_it_with_our_notes_lost(fake_reg, eapo):
    _mic(fake_reg, {dm.FX % 7: (EAPO_POST, SZ)})
    eapo.update({dm.FX % 7: dm.CLSID, "PostMixChild": dm.CLSID})
    dm._install_endpoint(GUID, None)
    assert fake_reg.keys[FXKEY.lower()] == {dm.FX % 7: (EAPO_POST, SZ)}
    assert fake_reg.installed_on() == [GUID.lower()]
    dm._uninstall_endpoint(GUID)
    assert eapo == {dm.FX % 7: dm.EAPO_NONE, "PostMixChild": ""}
    assert fake_reg.keys[FXKEY.lower()] == {dm.FX % 7: (EAPO_POST, SZ)}


def test_the_uninstall_leaves_the_mic_it_took_the_effect_off_alone(fake_reg, monkeypatch,
                                                                    tmp_path):
    """Silent after the effect came off (a mic that's switched off): no extra restart
    of all the PC's sound for it (test_a_mic_the_effect_came_off_gets_no_extra_restarts)."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path,
                         [False, False, False, True, True, False])
    assert dm.admin_install(GUID) == 0
    calls.clear()
    assert dm.admin_uninstall() == 0
    assert not fake_reg.installed_on()
    assert calls == [("listen", GUID), (False, ()), (True, ["midisrv"])]


def test_no_listen_when_the_audio_never_stopped(fake_reg, monkeypatch, tmp_path):
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False])
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): start)   # stop fails
    assert dm.admin_install(GUID) == 6
    assert calls == [("listen", GUID)]   # only the one before the step


def _after_kit(fake_reg, monkeypatch, tmp_path, runs, opens):
    """_restart_kit with the checks after the restart faked: `runs` is what each look
    for the effect in its log says, `opens` the mics that open at each look (the first:
    before the step), in turn."""
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False] * 10)
    monkeypatch.setattr(dm, "_effect_runs",
                        lambda guids, mark, **kw: calls.append(("effect?", sorted(guids))) or
                        runs.pop(0))
    monkeypatch.setattr(dm, "_mics_open", lambda guids: calls.append("opens?") or
                        {g.lower() for g in guids} & opens.pop(0))
    return calls


def test_an_effect_that_doesnt_start_after_the_restart_gets_one_more(fake_reg, monkeypatch,
                                                                    tmp_path):
    """Windows' audio restarted, but the effect didn't start on its mic (nothing in its
    log): all of the audio restarts once more, which started it."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, True], [{GUID}] * 3)
    assert dm.admin_install(GUID) == 0
    i = calls.index(("effect?", [GUID.lower()]))
    assert calls[i + 2:i + 4] == [(False, ()), (True, ["midisrv"])]
    assert calls.count((False, ())) == 2


def _slots_read_from(reg, monkeypatch):
    """installed_slot and stream_only reading `reg` instead of the real registry."""
    def slot(guid):
        got = reg.keys.get(rf"{dm.ENDPOINTS_KEY}\{guid}".lower(), {}).get("Slot")
        return got[0] if got else None

    def only(guid):
        return bool(reg.keys.get(dm.STREAM_ONLY_KEY.lower(), {}).get(guid.lower()))
    monkeypatch.setattr(dm, "installed_slot", slot)
    monkeypatch.setattr(dm, "stream_only", only)
    return slot, only


def test_an_effect_that_never_starts_is_reported(fake_reg, monkeypatch, tmp_path):
    """Not after one more restart, nor in the mic's other slot: the step says so
    (EFFECT_NOT_STARTED) rather than done, while the sounds never reach the mic. Its work
    stays done, and nothing is remembered about the mic: it goes back in its endpoint slot,
    with the audio stopped, where raw streams get it too and the app doesn't call it old."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, False], [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    wrote = []
    real_install = dm._install_endpoint
    monkeypatch.setattr(dm, "_install_endpoint", lambda g, s: (
        wrote.append((calls.count((False, ())), calls.count((True, ["midisrv"])), s)),
        real_install(g, s))[1])
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert fake_reg.installed_on() == [GUID.lower()]
    assert calls.count((False, ())) == 4
    assert wrote[-2:] == [(3, 2, "sfx"), (4, 3, "efx")]   # both with the audio stopped
    assert slot(GUID) == dm.EFX and not only(GUID)
    fx = fake_reg.keys[FXKEY.lower()]
    assert dm._is_ours(fx[dm.FX % dm.EFX][0]) and fx[dm.FX % dm.SFX][0] == "{S}"   # the mic's own
    assert dm.EFFECT_NOT_STARTED in dm.DONE_CODES and dm.EFFECT_NOT_STARTED in dm.FAIL_CODES


def test_the_restored_endpoint_slot_is_checked_before_code_8(fake_reg, monkeypatch, tmp_path):
    """The last restart can start the original slot, even when the stream slot failed."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path,
                       [False, False, False, True], [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.EFX and not only(GUID)
    assert calls.count((False, ())) == 4
    assert calls.count(("effect?", [GUID.lower()])) == 4


def test_a_mic_with_its_own_stream_effect_gets_it_back_after_a_failed_move(fake_reg, monkeypatch,
                                                                          tmp_path):
    """The move and the way back leave the mic as it was: its own stream effect in its
    slot, and an uninstall after it still clears everything."""
    fake_reg.keys[FXKEY.lower()] = dict(MICS["a stream effect"])
    _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, False], [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert slot(GUID) == dm.EFX and not only(GUID)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % dm.SFX][0] == "{S}" and dm._is_ours(fx[dm.FX % dm.EFX][0])

    monkeypatch.setattr(dm, "_effect_runs", lambda guids, mark, **kw: True)
    monkeypatch.setattr(dm, "_mics_open", lambda guids: {g.lower() for g in guids})
    assert dm.admin_uninstall() == 0
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % dm.SFX][0] == "{S}" and dm.FX % dm.EFX not in fx


def test_a_driver_that_never_runs_the_endpoint_slot_gets_the_stream_slot(fake_reg, monkeypatch,
                                                                        tmp_path):
    """Found on a test PC, a virtual mic: the effect in its endpoint slot never started,
    after any number of restarts (exit code 8, nothing in the effect's log), and started
    at once in its stream slot. So that's tried before giving up, with the audio stopped,
    and the mic's kept there: a repair doesn't go through all the restarts again."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, True], [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    wrote = []
    real_install = dm._install_endpoint
    monkeypatch.setattr(dm, "_install_endpoint", lambda g, s: (
        wrote.append((calls.count((False, ())), calls.count((True, ["midisrv"])), s)),
        real_install(g, s))[1])
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.SFX and only(GUID)
    fx = fake_reg.keys[FXKEY.lower()]
    assert dm._is_ours(fx[dm.FX % dm.SFX][0]) and dm.FX % dm.EFX not in fx
    assert calls.count((False, ())) == 3
    assert wrote[-1] == (3, 2, "sfx")   # written while the audio is stopped
    # the mic's own stream effect still runs, inside it
    assert fake_reg.keys[rf"{dm.ENDPOINTS_KEY}\{GUID}".lower()]["Original"][0] == "{S}"

    calls.clear()   # a repair goes straight there, one restart
    monkeypatch.setattr(dm, "_effect_runs", lambda guids, mark, **kw: True)
    monkeypatch.setattr(dm, "_mics_open", lambda guids: {g.lower() for g in guids})
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.SFX and calls.count((False, ())) == 1


@pytest.mark.parametrize("streams", [None, ["{S1}"]])
def test_a_mic_with_an_effect_list_gets_the_stream_list_too(fake_reg, monkeypatch, tmp_path,
                                                            streams):
    """Realtek's mics (an endpoint effect list): the effect never started there (exit code 8)
    and no other slot was tried. It joins the stream effect list, the driver's or a new one,
    and leaves the endpoint list as the driver had it. Uninstalling puts all of it back."""
    driver = {dm.FX % 15: (["{E1}"], MULTI)}
    if streams:
        driver[dm.FX % 13] = (streams, MULTI)
    _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, True], [{GUID}] * 4)
    fake_reg.keys[FXKEY.lower()] = dict(driver)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.COMPOSITE_SFX and only(GUID)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 13][0] == [dm.CLSID, *(streams or [])]
    assert fx[dm.FX % 15][0] == ["{E1}"]

    monkeypatch.setattr(dm, "_effect_runs", lambda guids, mark, **kw: True)
    monkeypatch.setattr(dm, "_mics_open", lambda guids: {g.lower() for g in guids})
    assert dm.admin_install(GUID) == 0   # a repair stays there
    assert slot(GUID) == dm.COMPOSITE_SFX
    assert dm.admin_uninstall() == 0
    assert fake_reg.keys[FXKEY.lower()] == driver


def test_a_mic_with_an_effect_list_goes_back_in_it_when_no_slot_starts(fake_reg, monkeypatch,
                                                                       tmp_path):
    _after_kit(fake_reg, monkeypatch, tmp_path, [False] * 4, [{GUID}] * 4)
    fake_reg.keys[FXKEY.lower()] = {dm.FX % 15: (["{E1}"], MULTI)}
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert slot(GUID) == dm.COMPOSITE_EFX and not only(GUID)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 15][0] == [dm.CLSID, "{E1}"] and dm.FX % 13 not in fx


def _windows_runs_whole_lists(reg, monkeypatch, tmp_path, missing, slots=(13, 15)):
    """Windows as a test PC's was, with the mic settings of a set-up that failed: it starts
    the effect only in a list whose effects are all on the PC (`missing` isn't), and in the
    list slots `slots`."""
    calls = _after_kit(reg, monkeypatch, tmp_path, [], [{GUID}] * 6)
    slot, _only = _slots_read_from(reg, monkeypatch)

    def the_list(pid):
        return reg.keys[FXKEY.lower()].get(dm.FX % pid, ([], MULTI))[0]
    monkeypatch.setattr(dm, "_effect_runs", lambda guids, mark, **kw: not guids or (
        slot(GUID) in slots and missing not in the_list(slot(GUID))))
    monkeypatch.setattr(dm, "list_stops_it", lambda guid, slots=(13, 15): any(
        missing in the_list(p) for p in slots), raising=False)
    return calls, slot


def test_an_effect_missing_beside_it_is_left_out_of_the_list(fake_reg, monkeypatch, tmp_path):
    """A Realtek mic: its driver's effect in the list wasn't on the PC, so Windows
    ran none of the list, went back to Voice Clarity whatever was chosen, and the set-up
    failed (exit code 8) after four restarts. Alone in the list it starts, at the second
    restart; the lists it isn't in stay. Taking it off puts the whole list back."""
    calls, slot = _windows_runs_whole_lists(fake_reg, monkeypatch, tmp_path, "{GONE}")
    driver = {dm.FX % 13: (["{GONE}"], MULTI), dm.FX % 14: (["{GONE2}"], MULTI),
              dm.FX % 15: (["{GONE}"], MULTI)}
    fake_reg.keys[FXKEY.lower()] = dict(driver)
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.COMPOSITE_EFX and calls.count((False, ())) == 2
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 15] == ([dm.CLSID], MULTI)
    assert fx[dm.FX % 13][0] == ["{GONE}"] and fx[dm.FX % 14][0] == ["{GONE2}"]

    monkeypatch.setattr(dm, "_mics_open", lambda guids: {g.lower() for g in guids})
    assert dm.admin_uninstall() == 0
    assert fake_reg.keys[FXKEY.lower()] == driver


def test_an_effect_missing_in_the_stream_list_is_left_out_too(fake_reg, monkeypatch, tmp_path):
    calls, slot = _windows_runs_whole_lists(fake_reg, monkeypatch, tmp_path, "{GONE}", (13,))
    fake_reg.keys[FXKEY.lower()] = {dm.FX % 13: (["{GONE}"], MULTI),
                                    dm.FX % 15: (["{GONE}"], MULTI)}
    assert dm.admin_install(GUID) == 0
    fx = fake_reg.keys[FXKEY.lower()]
    assert slot(GUID) == dm.COMPOSITE_SFX and fx[dm.FX % 13][0] == [dm.CLSID]
    assert fx[dm.FX % 15][0] == ["{GONE}"]   # the driver's own, as it was


def test_a_set_up_that_fails_anyway_leaves_the_drivers_list_whole(fake_reg, monkeypatch,
                                                                  tmp_path):
    _calls, slot = _windows_runs_whole_lists(fake_reg, monkeypatch, tmp_path, "{GONE}", ())
    fake_reg.keys[FXKEY.lower()] = {dm.FX % 15: (["{GONE}"], MULTI)}
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    fx = fake_reg.keys[FXKEY.lower()]
    assert slot(GUID) == dm.COMPOSITE_EFX and fx[dm.FX % 15][0] == [dm.CLSID, "{GONE}"]


def test_a_drivers_effect_that_is_there_keeps_its_place(fake_reg, monkeypatch, tmp_path):
    """Not started for another reason (a slow PC, a scan): the second restart is a plain
    one, and the driver's own effect goes on running beside this one."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, True], [{GUID}] * 4)
    _slots_read_from(fake_reg, monkeypatch)
    monkeypatch.setattr(dm, "list_stops_it", lambda guid, slots=(): False, raising=False)
    fake_reg.keys[FXKEY.lower()] = {dm.FX % 15: (["{E1}"], MULTI)}
    assert dm.admin_install(GUID) == 0
    assert fake_reg.keys[FXKEY.lower()][dm.FX % 15][0] == [dm.CLSID, "{E1}"]
    assert calls.count((False, ())) == 2


def test_a_mic_windows_refuses_isnt_asked_hundreds_of_times_a_second(monkeypatch, tmp_path):
    """With Windows' microphone access off a try fails at once: 9,000 to 11,000 of them in
    20 s, each logged, pushed the set-up's own lines out of the admin log."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    monkeypatch.setattr(dm, "_silent_how", lambda guids: "silent")
    monkeypatch.setattr(dm, "_unwritten", lambda: "")
    now, tries = [0.0], []
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(dm, "_mics_open", lambda guids: (
        tries.append(1), now.__setitem__(0, now[0] + 0.002)) and set())
    assert not _REAL_EFFECT_RUNS(["{aaaa}"], 0)
    assert 20 <= len(tries) <= 100


def test_a_plain_stream_effect_beside_an_effect_list_keeps_its_slot():
    assert not dm._joins_stream_list({15: ["{E}"], 5: "{S}"})
    assert not dm._joins_stream_list({15: ["{E}"], 13: b"odd"})
    assert not dm._joins_stream_list({7: "{E}"})
    assert dm._joins_stream_list({15: ["{E}"]})


DEAD = "{99999999-8888-7777-6666-555555555555}"   # another mic the effect is on


def _a_dead_mic_too(reg, monkeypatch, tmp_path, picked_runs=True):
    """The effect is already on DEAD, a mic Windows never starts it on (a set-up that failed
    leaves it there), and starts on GUID as `picked_runs` says."""
    calls = _after_kit(reg, monkeypatch, tmp_path, [], [{GUID.lower(), DEAD}] * 9)
    _slots_read_from(reg, monkeypatch)
    monkeypatch.setattr(dm, "_effect_runs", lambda guids, mark, **kw: all(
        picked_runs and g.lower() == GUID.lower() for g in guids))
    dm._install_endpoint(DEAD, None)
    assert reg.installed_on() == [DEAD]
    return calls


@pytest.mark.parametrize("step", ["install", "reinstall"])
def test_a_dead_mic_doesnt_fail_the_set_up_of_another(fake_reg, monkeypatch, tmp_path, step):
    """The effect stays on every mic it was put on, one Windows never started it on
    included. Every one of them had to run it: the next mic's set-up restarted Windows' audio
    four times and said "Windows didn't start Onion Board on your mic", though it ran there."""
    calls = _a_dead_mic_too(fake_reg, monkeypatch, tmp_path)
    fx = rf"{dm.CAPTURE_KEY}\{DEAD}\FxProperties".lower()
    dead = dict(fake_reg.keys[fx])
    assert getattr(dm, f"admin_{step}")(GUID) == 0
    assert calls.count((False, ())) == 1   # one restart: the step's own
    assert sorted(fake_reg.installed_on()) == sorted([GUID.lower(), DEAD])
    assert fake_reg.keys[fx] == dead


def test_taking_it_off_a_mic_isnt_failed_by_a_dead_one(fake_reg, monkeypatch, tmp_path):
    """"Removing failed (code 8)" after four restarts, though it had come off."""
    calls = _a_dead_mic_too(fake_reg, monkeypatch, tmp_path)
    dm._install_endpoint(GUID, None)
    calls.clear()
    assert dm.admin_uninstall(GUID.lower()) == 0
    assert calls.count((False, ())) == 1 and fake_reg.installed_on() == [DEAD]


def test_only_the_mic_set_up_is_moved_to_the_stream_slot(fake_reg, monkeypatch, tmp_path):
    """The picked mic doesn't start it: that one gets the other slot and the failure, and
    the effect on another mic stays in the slot it's in."""
    calls = _a_dead_mic_too(fake_reg, monkeypatch, tmp_path, picked_runs=False)
    wrote = []
    real = dm._install_endpoint
    monkeypatch.setattr(dm, "_install_endpoint",
                        lambda g, s: (wrote.append(g.lower()), real(g, s))[1])
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert calls.count((False, ())) == 4 and set(wrote) == {GUID.lower()}


def _virtual_mic(monkeypatch, enum="ROOT"):
    """The test mic GUID found by `enum` (ROOT: a virtual mic another app makes)."""
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": GUID.lower(), "name": "Microphone (Some App)", "active": True, "out": False,
         "device": "Some App", "bt": False, "enum": enum}])


def test_a_virtual_mic_goes_to_the_stream_slot_without_a_second_restart(fake_reg, monkeypatch,
                                                                       tmp_path):
    """NVIDIA Broadcast's mic (ROOT): the second restart never started the effect on a
    virtual mic, it only made the set-up 40 s longer before it said so. The stream slot is
    tried right after the first, and works where it can."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, True], [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch)
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.SFX and only(GUID)
    assert calls.count((False, ())) == 2   # the step's restart and the move's: no other


def test_a_device_mic_still_gets_the_second_restart(fake_reg, monkeypatch, tmp_path):
    """A USB mic keeps the second restart: on real devices that's what started it."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, True], [{GUID}] * 4)
    slot, _only = _slots_read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch, "USB")
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.EFX and calls.count((False, ())) == 2


def test_code_8_on_a_virtual_mic_says_use_the_cable(monkeypatch, tmp_path):
    """Restarting the PC doesn't make Windows run the effect in another app's virtual mic:
    the message says what does (the cable), not "Restart your PC"."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    _virtual_mic(monkeypatch)
    err = dm.install_on(GUID)
    assert err.kind == "code-8" and str(err).startswith(dm.effect_not_started_virtual())
    _virtual_mic(monkeypatch, "USB")
    assert str(dm.install_on(GUID)).startswith(dm.effect_not_started())


@pytest.mark.parametrize("how", ["never-logged", "silent", None])
def test_code_8_where_the_effect_never_ran_leads_with_the_cable(window, monkeypatch,  # noqa: F811
                                                                 tmp_path, how):
    """Exit code 8 with the effect never having run on the PC at all (both slots, every
    restart): most of those PCs never got it working, and the ones told "Restart your PC
    and try again" mostly failed again, each try restarting Windows' sound several times.
    That case says so and offers the cable, with no "try again". The effect having run
    before (silent), or the step not saying (an older helper), keeps the restart advice."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    log_file = tmp_path / "directmic-admin.log"
    log_file.write_text("the effect didn't start on its mic after the audio restart\n"
                        + (f"{dm.UNSTARTED} {how}\n" if how else ""), "utf-8")
    monkeypatch.setattr(dm, "admin_logs", lambda: [log_file])
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    _virtual_mic(monkeypatch, "USB")
    err = dm.install_on(GUID)
    assert err.kind == "code-8"
    w, told = window, []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append((a, k)))
    w.micctl._mic_fail_kind = err.kind
    w._attaching = True
    w.micctl._mic_attached("A mic", str(err))
    (_title, text, _tone), said = told[0]
    assert said["action"][0] == "Use the cable"
    if how == "never-logged":
        assert str(err) == dm.effect_never_ran() + " (code 8)"
        assert "Restart" not in text and text == str(err)   # (no "Try again any time")
    else:
        assert str(err).startswith(dm.effect_not_started())
        assert "Try again any time" in text


def test_code_8_with_enhancements_off_says_so(window, monkeypatch, tmp_path):  # noqa: F811
    """Exit code 8 with DISABLE_SYSFX set on the mic: tell the user Audio enhancements
    are off and how to turn them back on, instead of generic restart advice."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    log_file = tmp_path / "directmic-admin.log"
    log_file.write_text(f"the effect didn't start\n{dm.UNSTARTED} enh-off\n", "utf-8")
    monkeypatch.setattr(dm, "admin_logs", lambda: [log_file])
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    _virtual_mic(monkeypatch, "USB")
    err = dm.install_on(GUID)
    assert err.kind == "code-8"
    assert str(err) == dm.enhancements_off_text() + " (code 8)"
    w, told = window, []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append((a, k)))
    w.micctl._mic_fail_kind = err.kind
    w._attaching = True
    w.micctl._mic_attached("A mic", str(err))
    (_title, text, _tone), said = told[0]
    assert "Audio enhancements" in text
    assert "Try again any time" in text
    assert said["action"][0] == "Use the cable"


@pytest.mark.parametrize("enum", ["USB", "ROOT"])
@pytest.mark.parametrize("code", [dm.EFFECT_NOT_STARTED, dm.MIC_SHUT_UNDONE])
def test_a_set_up_smart_app_control_blocks_says_so(window, monkeypatch, tmp_path,  # noqa: F811
                                                   code, enum):
    """Smart App Control blocks the effect's file: the failed set-up said "Restart your PC
    and try again", which fails the same way each time. It says what blocks it and offers
    the cable, as the mic card does."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: code)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: True)
    _virtual_mic(monkeypatch, enum)
    err = dm.install_on(GUID)
    assert err.kind == f"code-{code}"
    assert "Smart App Control" in str(err) and "Restart" not in str(err)
    w, told = window, []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append((a, k)))
    w.micctl._mic_fail_kind = err.kind
    w._attaching = True
    w.micctl._mic_attached("A mic", str(err))
    (_title, text, _tone), said = told[0]
    assert text == str(err)   # (no "Try again any time")
    assert said["action"][0] == "Use the cable"


@pytest.mark.parametrize("device", ["NVIDIA Broadcast", "Voicemod Virtual Audio Device (WDM)",
                                    "Krisp Microphone", "EaseUS Virtual Device",
                                    "Steam Streaming Microphone", "DroidCam Audio",
                                    "MIXLINE Record", "Maono AI Microphone",
                                    "NVIDIA RTX Voice", "e2eSoft iVCam"])
def test_a_virtual_mic_that_never_runs_effects_skips_the_set_up(monkeypatch, tmp_path, device):
    """Those apps' virtual mics never ran the effect on any PC that sent a log: no admin
    prompt and no audio restarts, the cable message at once. The same name on a real
    device, or another app's virtual mic, still gets the set-up."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)

    def mic(enum, name):
        monkeypatch.setattr(dm, "capture_endpoints", lambda: [
            {"guid": GUID.lower(), "name": f"Microphone ({name})", "active": True,
             "out": False, "device": name, "bt": False, "enum": enum}])
    mic("ROOT", device)
    err = dm.install_on(GUID.upper())
    assert not ran and err.kind == "virtual-mic" and dm.fail_kind(err) == "virtual-mic"
    assert str(err) == dm.app_mic(dm.blocking_app(GUID))
    mic("USB", device)
    assert dm.install_on(GUID) is None and len(ran) == 1
    mic("ROOT", "Some App")
    assert dm.install_on(GUID) is None and len(ran) == 2


def _driver(monkeypatch, modes):
    """The test mic's driver answers `modes` ([]: an old-style one, None: can't tell)."""
    from engine.mic import micdriver
    monkeypatch.setattr(micdriver, "modes", lambda guid: modes)


@pytest.mark.parametrize("device", ["Virtual Mic for AudioRelay", "Iriun Webcam"])
def test_a_virtual_mic_the_effect_runs_on_gets_the_set_up(monkeypatch, tmp_path, device):
    """Both ran it on a test PC, so they aren't stopped by the box."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": GUID.lower(), "name": f"Microphone ({device})", "active": True,
         "out": False, "device": device, "bt": False, "enum": "ROOT"}])
    assert dm.install_on(GUID) is None and len(ran) == 1


def test_a_virtual_mic_with_an_old_style_driver_gets_the_old_slot(fake_reg, monkeypatch,
                                                                  tmp_path):
    """AudioRelay's virtual mic: Windows never starts the effect in the endpoint or stream
    slot there, so each set-up ended in exit code 8 after three audio restarts. It goes
    straight in the old-style slot, one restart, and comes off without a trace."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True] * 2, [{GUID}] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch)
    _driver(monkeypatch, [])
    before = dict(fake_reg.keys[FXKEY.lower()])
    assert dm.admin_install(GUID) == 0
    fx = fake_reg.keys[FXKEY.lower()]
    assert slot(GUID) == dm.LFX and fx == {**before, dm.FX % dm.LFX: (dm.CLSID, SZ)}
    assert calls.count((False, ())) == 1 and not only(GUID)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.keys[FXKEY.lower()] == before


@pytest.mark.parametrize("modes", [["{RAW}"], None])
@pytest.mark.parametrize("enum", ["ROOT", "USB"])
def test_any_other_driver_keeps_the_endpoint_slot(fake_reg, monkeypatch, tmp_path, enum, modes):
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True], [{GUID}] * 4)
    slot, _only = _slots_read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch, enum)
    _driver(monkeypatch, modes)
    assert dm.admin_install(GUID) == 0
    assert slot(GUID) == dm.EFX and calls.count((False, ())) == 1


def test_a_devices_old_style_driver_gets_the_old_slot_once_the_usual_one_failed(
        fake_reg, monkeypatch, tmp_path):
    """A real mic: the slot that works on most is tried first, then the old-style one and
    never the stream slot, and the next set-up goes straight there."""
    _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, True, True], [{GUID}] * 9)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch, "USB")
    _driver(monkeypatch, [])
    before = dict(fake_reg.keys[FXKEY.lower()])
    wrote = []
    real_install = dm._install_endpoint
    monkeypatch.setattr(dm, "_install_endpoint",
                        lambda g, s: (wrote.append(s), real_install(g, s))[1])
    assert dm.admin_install(GUID) == 0
    assert wrote[-1] == "lfx" and "sfx" not in wrote
    assert slot(GUID) == dm.LFX and only(GUID)
    dm._uninstall_endpoint(GUID)
    assert fake_reg.keys[FXKEY.lower()] == before
    dm._install_endpoint(GUID, None)
    assert slot(GUID) == dm.LFX


@pytest.mark.parametrize("modes, was, expected", [
    ([], "efx", "outdated"), ([], "sfx", "outdated"), ([], "lfx", "ready"),
    (["{RAW}"], "efx", "ready"), (None, "efx", "ready")])
def test_a_mic_left_in_a_slot_windows_never_starts_gets_the_update(fake_reg, monkeypatch,
                                                                   modes, was, expected):
    """Set up by an older version: it stayed in a dead slot and the board said it was fine."""
    _mic(fake_reg, MICS["no effects at all"])
    dm._install_endpoint(GUID, was)
    _read_from(fake_reg, monkeypatch)
    _virtual_mic(monkeypatch)
    _driver(monkeypatch, modes)
    monkeypatch.setattr(dm, "stream_only", lambda guid: was == "sfx")
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: True)
    monkeypatch.setattr(dm, "same_dll", lambda a, b: True)
    monkeypatch.setattr(dm, "registered_dll", lambda: Path(__file__))
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    assert dm.status_on(GUID) == expected


def test_a_mic_that_doesnt_open_isnt_moved_to_another_slot(fake_reg, monkeypatch, tmp_path):
    """It not opening says nothing about the slot: an endpoint slot that works isn't given
    up (raw streams would lose the sounds) over a mic an app has to itself."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [False, False], [set()] * 4)
    slot, only = _slots_read_from(fake_reg, monkeypatch)
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert slot(GUID) == dm.EFX and not only(GUID)
    assert calls.count((False, ())) == 2


def test_a_move_that_raises_is_still_exit_code_8(fake_reg, monkeypatch, tmp_path):
    """It runs in the step's `finally`: nothing it does may raise out of there."""
    _after_kit(fake_reg, monkeypatch, tmp_path, [False, False, False], [{GUID}] * 4)
    _slots_read_from(fake_reg, monkeypatch)

    def boom(while_off=None):
        raise OSError("no")
    monkeypatch.setattr(dm, "_restart_audio", lambda while_off=None: (
        boom() if while_off else True))
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED


def test_the_kept_stream_slot_goes_when_the_app_does(monkeypatch):
    from engine.mic import michelper
    gone = []
    monkeypatch.setattr(dm, "admin_uninstall", lambda: 0)
    monkeypatch.setattr(michelper, "is_helper", lambda: True)
    monkeypatch.setattr(dm.winreg, "DeleteKey", lambda root, path: gone.append(path))
    assert dm.admin_remove_all() == 0
    assert gone == [dm.STREAM_ONLY_KEY, dm.STARTED_KEY]


@pytest.mark.parametrize("op", ["install", "uninstall"])
def test_a_mic_that_stops_opening_gets_one_more_restart(fake_reg, monkeypatch, tmp_path, op):
    """A mic the effect came off (or went on) refused every app until all of Windows'
    audio restarted again: so each mic apps could open before the step is opened after
    it, and one that won't gets one more restart."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True] * 4,
                       [{GUID}, {GUID}, {GUID}, set(), {GUID}])
    if op == "uninstall":
        assert dm.admin_install(GUID) == 0
        calls.clear()
        assert dm.admin_uninstall() == 0
    else:
        monkeypatch.setattr(dm, "_mics_open", lambda guids, o=[{GUID}, set(), {GUID}]: (
            calls.append("opens?") or {g.lower() for g in guids} & o.pop(0)))
        assert dm.admin_install(GUID) == 0
    assert calls.count((False, ())) == 2


@pytest.mark.parametrize("without, code", [({GUID}, dm.MIC_SHUT_UNDONE), (set(), dm.MIC_SHUT)])
def test_a_mic_that_never_opens_again_gets_the_effect_off(fake_reg, monkeypatch, tmp_path,
                                                           without, code):
    """A mic that opened before the step and won't after two restarts, with the effect on
    it: the step said so (exit code 9) and left the effect there, so the mic stayed shut
    in every app (its file gone makes the mic refuse, and a PC restart doesn't help). It
    comes off again, one more restart: the mic opens (10) or not even then (9)."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True] * 4,
                       [{GUID}, set(), set(), without])
    assert dm.admin_install(GUID) == code
    assert calls.count((False, ())) == 3
    assert GUID.lower() not in [g.lower() for g in dm.installed_on()]
    assert code in dm.DONE_CODES


def test_a_mic_that_wont_open_without_the_effect_on_it_keeps_it(fake_reg, monkeypatch,
                                                                 tmp_path):
    """The mic it came off (or any other) that won't open isn't the effect's doing."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True] * 4,
                       [{GUID}, set(), set()])
    monkeypatch.setattr(dm, "installed_on", lambda: ["{other}"])
    assert dm._off_shut_mics([GUID]) == dm.MIC_SHUT
    assert calls.count((False, ())) == 0


def test_code_10_says_windows_didnt_start_it():
    err = dm.Failure(dm._CODE_TEXT[dm.MIC_SHUT_UNDONE](), "code-10")
    assert dm.fail_kind(err) == "code-10" and "code-10" in dm.FAIL_KINDS
    from soundboard.core.reports import usagenames
    assert "code-10" in usagenames.MIC_FAILS


def test_a_mic_that_didnt_open_before_isnt_the_steps_doing(fake_reg, monkeypatch, tmp_path):
    """Held by an app on its own (exclusive mode), or not working before: not blamed."""
    calls = _after_kit(fake_reg, monkeypatch, tmp_path, [True], [set(), set()])
    assert dm.admin_install(GUID) == 0
    assert calls.count((False, ())) == 1


class _PendingKey:
    """Windows' list of what goes at the next restart, as winreg sees it."""

    def __init__(self, ops):
        self.ops, self.written = ops, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def test_files_in_use_come_off_the_restart_list(monkeypatch, tmp_path):
    """The ring and the effect copy in use, marked to go at the next restart by an
    earlier step (the board held the ring), come off Windows' list: everything else on
    it, renames and other programs' files, stays exactly as it was."""
    pf = tmp_path / "Onion Board Mic"
    dll, old, ring = pf / "obmic-new.dll", pf / "obmic-old.dll", tmp_path / "data" / "ring2.bin"
    nt, star = "\\??\\", "*1\\??\\"
    key = _PendingKey([
        nt + r"C:\Other\a.dll", "", star + str(ring), "", star + str(ring.parent), "",
        nt + str(old), "", star + str(dll), "", nt + str(pf), "",
        nt + r"C:\x\new.sys", nt + r"C:\x\old.sys"])
    monkeypatch.setattr(dm.winreg, "OpenKey", lambda *a: key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, n: (k.ops, dm.winreg.REG_MULTI_SZ))
    monkeypatch.setattr(dm.winreg, "SetValueEx",
                        lambda k, n, r, kind, v: setattr(k, "written", v))
    _REAL_UNMARK([dll, ring])
    assert key.written == [nt + r"C:\Other\a.dll", "", nt + str(old), "",
                           nt + r"C:\x\new.sys", nt + r"C:\x\old.sys"]


def test_nothing_on_the_restart_list_writes_nothing(monkeypatch, tmp_path):
    key = _PendingKey(["\\??\\" + r"C:\Other\a.dll", ""])
    monkeypatch.setattr(dm.winreg, "OpenKey", lambda *a: key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, n: (k.ops, dm.winreg.REG_MULTI_SZ))
    monkeypatch.setattr(dm.winreg, "SetValueEx", lambda *a: pytest.fail("written"))
    _REAL_UNMARK([tmp_path / "x.dll"])

    def missing(*a):
        raise FileNotFoundError("no list")
    monkeypatch.setattr(dm.winreg, "OpenKey", missing)
    _REAL_UNMARK([tmp_path / "x.dll"])   # no list at all: nothing to do


def test_a_file_on_the_restart_list_is_put_on_it_once(monkeypatch, tmp_path):
    """An old effect copy Windows' audio still holds is marked once, not again on
    every step."""
    f = tmp_path / "obmic-old.dll"
    key = _PendingKey(["*1\\??\\" + str(f), ""])
    monkeypatch.setattr(dm.winreg, "OpenKey", lambda *a: key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, n: (k.ops, dm.winreg.REG_MULTI_SZ))
    assert _REAL_MARKED(f) and not _REAL_MARKED(tmp_path / "other.dll")


def test_the_effect_in_use_is_taken_off_the_restart_list(fake_reg, monkeypatch, tmp_path):
    calls = _restart_kit(fake_reg, monkeypatch, tmp_path, [False, False])
    monkeypatch.setattr(dm, "_unmark", lambda paths: calls.append(("unmark", paths)))
    assert dm.admin_install(GUID) == 0
    unmark = [c for c in calls if c[0] == "unmark"]
    assert len(unmark) == 1 and dm.ring_path() in unmark[0][1]
    assert unmark[0][1][0].parent == tmp_path / "pf"


def test_the_effect_starting_is_read_from_its_log(monkeypatch, tmp_path):
    """Windows starting the effect on a mic shows as "initialize: endpoint <GUID>" in its
    log; a mic that isn't open yet is opened once to make it."""
    log_ = tmp_path / dm.APO_LOG
    log_.write_text("old: initialize: endpoint {GUID-OLD}\n", encoding="utf-8")
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": "{aaaa}", "name": "Mic", "active": True},
        {"guid": "{bbbb}", "name": "Unplugged", "active": False}])
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    mark = dm._apo_log_size()
    opened = []

    def listen(guids):
        opened.extend(guids)
        with open(log_, "a", encoding="utf-8") as f:
            f.write("pid 1: initialize: endpoint {AAAA}, 56 bytes, discovery 0, child no\n")
        return set()
    monkeypatch.setattr(dm, "_mics_open", listen)
    assert _REAL_EFFECT_RUNS(["{AAAA}", "{bbbb}"], mark)   # the unplugged one isn't waited for
    assert opened == ["{aaaa}"]
    opened.clear()
    assert _REAL_EFFECT_RUNS(["{aaaa}"], mark) and opened == []   # in the log already


def test_an_effect_that_never_logs_doesnt_run(monkeypatch, tmp_path):
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    now = [0.0]

    def listen(guids):
        now[0] += 3
        return set()
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm, "_mics_open", listen)
    assert not _REAL_EFFECT_RUNS(["{aaaa}"], 0)
    assert _REAL_EFFECT_RUNS([], 0)   # nothing to check


def test_an_effect_that_starts_late_still_counts(monkeypatch, tmp_path):
    """A slow PC, or a virus scan of the new DLL, can hold up the effect's first start past
    a few seconds: most PCs that failed with exit code 8 ran the effect at other times."""
    log_ = tmp_path / dm.APO_LOG
    log_.write_text("", encoding="utf-8")
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    now = [0.0]

    def listen(guids):
        now[0] += 3
        if now[0] >= 12:
            with open(log_, "a", encoding="utf-8") as f:
                f.write("pid 1: initialize: endpoint {AAAA}, 56 bytes, discovery 0, child no\n")
        return set()
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm, "_mics_open", listen)
    assert _REAL_EFFECT_RUNS(["{aaaa}"], 0)


@pytest.mark.parametrize("comes", [None, 3.0])
def test_a_mic_that_opened_without_the_effect_isnt_waited_for_20_s(monkeypatch, tmp_path, comes):
    """Windows loads a mic's effects while it opens it. A USB mic whose driver never runs one
    opened 186 times in 20 s, four times over: the failure took 148 s. One that does come a
    few seconds later still counts, and so does the time a mic takes to open at all."""
    log_ = tmp_path / dm.APO_LOG
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    now = [0.0]

    def opens(guids):
        now[0] += 0.1
        if now[0] < 10:
            return set()   # (not there yet: a slow PC)
        if comes and now[0] >= 10 + comes:
            log_.write_text("pid 1: initialize: endpoint {AAAA}, 56 bytes\n", "utf-8")
        return set(guids)
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    monkeypatch.setattr(dm, "_mics_open", opens)
    assert _REAL_EFFECT_RUNS(["{aaaa}"], 0) is bool(comes)
    assert (13 if comes else 15) <= now[0] < 16


def _two_chatty_mics(monkeypatch, tmp_path, starts):
    """Three mics with the effect on: {bbbb} and {cccc} start it all the time and keep its log
    full, {aaaa} opens fine and starts it only if `starts` (its line then gets through:
    firstStart). Returns the seconds gone by."""
    import datetime
    log_ = tmp_path / dm.APO_LOG
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": g, "name": g, "active": True} for g in ("{aaaa}", "{bbbb}", "{cccc}")])
    now = [0.0]

    def opens(guids):
        now[0] += 0.15
        stamp = datetime.datetime.fromtimestamp(1_800_000_000 + now[0], datetime.UTC)
        with open(log_, "a", encoding="utf-8") as f:
            for g in ("{BBBB}", "{CCCC}") * 5 + (("{AAAA}",) if starts else ()):
                f.write(f"{stamp:%Y-%m-%d %H:%M:%S} pid 7: (3 lines skipped) initialize: "
                        f"endpoint {g}, 56 bytes, discovery 0, child no\n")
        return set(guids)
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "time", lambda: 1_800_000_000 + now[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    monkeypatch.setattr(dm, "_unwritten", lambda: "")
    monkeypatch.setattr(dm, "_mics_open", opens)
    return now


@pytest.mark.parametrize("starts", [False, True])
def test_two_other_mics_filling_the_log_dont_make_it_a_success(monkeypatch, tmp_path, starts):
    """A mic log: NVIDIA Broadcast's mic never started the effect, two other mics kept its log
    full, so the set-up said "can't tell" and ended as done, twice."""
    now = _two_chatty_mics(monkeypatch, tmp_path, starts)
    assert _REAL_EFFECT_RUNS(["{aaaa}"], 0) is starts
    assert now[0] < 7   # (not the whole 20 s either)


def test_a_mic_windows_only_looked_at_hasnt_started_it(monkeypatch, tmp_path):
    """Its settings page asks the effect what it does: that isn't it running."""
    _two_chatty_mics(monkeypatch, tmp_path, False)
    (tmp_path / dm.APO_LOG).write_text(
        "t pid 7: initialize: endpoint {AAAA}, 80 bytes, discovery 1, child no\n", "utf-8")
    assert not _REAL_EFFECT_RUNS(["{aaaa}"], 0)


def test_what_a_set_up_saw_is_noted_for_that_mic(fake_reg, monkeypatch, tmp_path):
    """Seen starting: noted. Not started: that, and the stream slot an older version noted
    without a start there, are forgotten."""
    keys = dm.STARTED_KEY.lower(), dm.STREAM_ONLY_KEY.lower()
    _after_kit(fake_reg, monkeypatch, tmp_path, [False] * 4, [{GUID}] * 8)
    slot, _only = _slots_read_from(fake_reg, monkeypatch)
    monkeypatch.setattr(dm, "started_on", lambda g: g in fake_reg.keys.get(keys[0], {}))
    for k in keys:
        fake_reg.keys[k] = {GUID.lower(): (1, DWORD), "{other}": (1, DWORD)}
    assert dm.admin_install(GUID) == dm.EFFECT_NOT_STARTED
    assert [list(fake_reg.keys[k]) for k in keys] == [["{other}"]] * 2

    def runs(guids, mark):
        dm.micadmin._proven.update(guids)
        return True
    monkeypatch.setattr(dm, "_effect_runs", runs)
    monkeypatch.setattr(dm, "_mics_open", lambda guids: {g.lower() for g in guids})
    assert dm.admin_install(GUID) == 0
    assert fake_reg.keys[keys[0]][GUID.lower()] == (1, DWORD)


def test_a_nearly_full_effect_log_is_started_again_before_a_step(fake_reg, monkeypatch,
                                                                 tmp_path):
    """The set-up's check began 5 kB before the effect starts its log again: a start written
    before that was gone. What the old one proved is kept, for mics that are there."""
    line = "t pid 7: initialize: endpoint {}, 56 bytes, discovery 0, child no\n"
    log_ = tmp_path / dm.APO_LOG
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    log_.write_text(line.format("{AAAA}") * 20, "utf-8")
    assert dm._log_mark() == log_.stat().st_size and dm.STARTED_KEY.lower() not in fake_reg.keys
    log_.write_text((line.format("{AAAA}") + line.format("{GONE}")) * 1500, "utf-8")
    assert dm._log_mark() == 0 and not log_.exists()
    assert fake_reg.keys[dm.STARTED_KEY.lower()] == {"{aaaa}": (1, DWORD)}


@pytest.mark.parametrize("line, runs", [
    ("t pid 9: initialize: endpoint {AAAA}, 56 bytes, discovery 0, child no", True),
    ("t pid 9: dll loaded, account LOCAL SERVICE", True),   # its start may be past the 10
    (None, False)])   # no events: it didn't start, as before
def test_an_effect_that_cant_write_its_log_isnt_called_not_started(monkeypatch, tmp_path,
                                                                    line, runs):
    """The effect ran fine on a test PC whose log was denied, and the step still said
    exit code 8 ("silent", or "never-logged" when the log was never made). What it
    couldn't write goes to Windows' event log: read from there too."""
    from engine.mic import micdiag
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)   # (no log file at all)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    now = [0.0]
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm, "_mics_open", lambda guids: now.__setitem__(0, now[0] + 3))
    monkeypatch.setattr(dm, "_silent_how", lambda guids: "never-logged")
    asked = []

    def events(channel, query, count=200):
        asked.append((channel, query))
        return ([{"id": 0, "time": "t", "text": f"the effect can't write its log (error 5): "
                                               f"{line}"}] if line else []), ""
    monkeypatch.setattr(micdiag, "_events", events)
    monkeypatch.setattr(dm, "_unwritten", _REAL_UNWRITTEN)
    monkeypatch.setattr(dm, "_marked_at", 0.0)
    assert not _REAL_UNWRITTEN() and not asked   # no step marked yet: nothing to read
    dm._log_mark()
    assert _REAL_EFFECT_RUNS(["{aaaa}"], 0) is runs
    (channel, query), = asked
    assert channel == "Application" and micdiag.EVENT_SOURCE in query


@pytest.mark.parametrize("only, ticks, ring_event, says", [
    ("{aaaa}", (5, 9), "", True),
    ("{aaaa}", (5, 5), "", False),      # sound came, the effect marked nothing
    ("{aaaa}", (5, 5), "t pid 9: can't open C:\\x\\ring2.bin: error 5", None),   # it couldn't
    ("{bbbb}", (5, 5), "", None),       # the ring says nothing about this mic
    ("{bbbb}", (5, 9), "", None)])
def test_with_its_log_denied_the_ring_says_which_mic_it_runs_on(monkeypatch, tmp_path, only,
                                                                ticks, ring_event, says):
    """The effect's log can't be written and the event log only names another mic: a mic it
    never started on counted as done. The ring tells, when it's this mic's; when it can't,
    the step still counts as done, but the mic isn't noted as one it has started on."""
    import struct
    from engine.capture import appaudio
    from engine.mic import micdiag, micring
    ring = tmp_path / "ring2.bin"

    def write(tick):
        data = bytearray(micring.new_ring_bytes())
        struct.pack_into("<Q", data, 72, tick)
        struct.pack_into("<I", data, 112, micring.mic_hash(only))
        ring.write_bytes(data)
    write(ticks[0])
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    monkeypatch.setattr(appaudio, "mic_open_report", lambda g, wait: write(ticks[1]) or {
        "opens": True, "frames": 480})
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    mics = ["{aaaa}", "{bbbb}"]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": g, "name": g, "active": True} for g in mics])
    monkeypatch.setattr(dm, "installed_on", lambda: mics)
    now = [0.0]
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm, "_mics_open", lambda guids: now.__setitem__(0, now[0] + 3) or
                        set(guids))
    texts = ["the effect can't write its log (error 5): t pid 9: initialize: endpoint {BBBB}, "
             "56 bytes, discovery 0, child no",
             "the effect can't write its log (error 5): t pid 9: lock: 48000 Hz, ring open",
             *([ring_event] if ring_event else [])]
    monkeypatch.setattr(micdiag, "_events", lambda channel, query, count=200: (
        [{"id": 0, "time": "t", "text": t} for t in texts], ""))
    monkeypatch.setattr(dm, "_unwritten", _REAL_UNWRITTEN)
    monkeypatch.setattr(dm.micadmin, "_proven", set())
    dm._log_mark()
    assert _REAL_EFFECT_RUNS(["{aaaa}"], 0) is (says is not False)
    assert dm.micadmin._proven == ({"{aaaa}"} if says else set())


@pytest.mark.parametrize("text, how", [
    ("", "silent"),
    ("t pid 7: format asked: tag 3, 48000 hz\n", "no-init"),
    ("t pid 7: initialize: endpoint , 0 bytes, discovery 0, child no\n", "unnamed"),
    ("t pid 7: initialize: endpoint {bbbb}, 80 bytes, discovery 0, child no\n",
     "other-mics")])
def test_an_effect_that_didnt_start_logs_what_its_log_showed(monkeypatch, tmp_path, caplog,
                                                              text, how):
    """Exit code 8 said only that: what the effect's own log showed instead is logged
    for the app to count (unstarted_why), so the next counts name the cause."""
    (tmp_path / dm.APO_LOG).write_text(text, encoding="utf-8")
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "name": "Mic", "active": True}])
    now = [0.0]
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm, "_mics_open", lambda guids: now.__setitem__(0, now[0] + 3))
    monkeypatch.setattr(dm, "_silent_how", lambda guids: "silent")
    with caplog.at_level("WARNING"):
        assert not _REAL_EFFECT_RUNS(["{aaaa}"], 0)
    assert f"{dm.UNSTARTED} {how}" in caplog.text


@pytest.mark.parametrize("dll, enh_off, log_text, how", [
    (None, 0, "x", "no-dll"),            # not registered at all
    ("gone.dll", 0, "x", "no-dll"),      # registered, but the file was taken away
    ("obmic.dll", 1, "x", "enh-off"),    # "Audio enhancements: off" on the mic again
    ("obmic.dll", 0, None, "never-logged"),
    ("obmic.dll", 0, "x", "silent"),
])
def test_an_effect_that_logged_nothing_says_why_it_may_have(monkeypatch, tmp_path, dll,
                                                            enh_off, log_text, how):
    """Exit code 8 "silent" was most of them and told nothing: an effect file gone (an
    antivirus), enhancements switched off on the mic, or no log ever written on the PC
    are told apart now."""
    (tmp_path / "obmic.dll").write_bytes(b"MZ")
    if log_text is not None:
        (tmp_path / dm.APO_LOG).write_text(log_text, encoding="utf-8")
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    values = {rf"SOFTWARE\Classes\CLSID\{dm.CLSID}\InprocServer32".lower():
              {"": str(tmp_path / dll)} if dll else None,
              rf"{dm.CAPTURE_KEY}\{{aaaa}}\FxProperties".lower(): {dm.DISABLE_SYSFX: enh_off}}

    class Key:
        def __init__(self, root, path, *a):
            if values.get(path.lower()) is None:
                raise FileNotFoundError(path)
            self.vals = values[path.lower()]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(dm.winreg, "OpenKey", Key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, name: (k.vals[name], 1))
    monkeypatch.setattr(dm, "_log_seen", False)
    assert dm._unstarted_how("", ["{aaaa}"]) == how
    assert how in dm.UNSTARTED_WHY


def test_a_log_a_repair_removed_isnt_a_log_never_written(monkeypatch, tmp_path):
    """Taking the effect off removes its folder, log and all: PCs where it had worked for
    weeks counted as "never-logged" after a repair. Seen before the step: "silent"."""
    log_file = tmp_path / dm.APO_LOG
    log_file.write_text("x", encoding="utf-8")
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm, "_log_seen", False)
    assert dm._apo_log_size() == 1   # the step's mark
    log_file.unlink()
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"MZ")

    class Key:
        def __init__(self, root, path, *a):
            if "CLSID" not in path:
                raise FileNotFoundError(path)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(dm.winreg, "OpenKey", Key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, name: (str(dll), 1))
    assert dm._unstarted_how("", ["{aaaa}"]) == "silent"


@pytest.mark.parametrize("frames, enh_raw, want", [
    (0, 0, "never-logged"),
    (70_281_600, 0, "silent"),           # ring ran before apo.log was deleted
    (0, b"\x00\x00\x00\x00", "never-logged"),  # zeroed REG_BINARY isn't "off"
    (0, b"\x01\x00\x00\x00", "enh-off"),
])
def test_a_ring_showing_prior_runs_isnt_never_logged(monkeypatch, tmp_path,
                                                     frames, enh_raw, want):
    """After a removal deleted apo.log while the ring survived with prior frames,
    _silent_how used to falsely report 'never-logged'; zeroed binary DISABLE_SYSFX
    also falsely matched bool(b'\\x00...') as 'enh-off'."""
    import struct

    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 56, frames)
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm.micadmin, "ring_path", lambda: ring)
    monkeypatch.setattr(dm, "_log_seen", False)
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"MZ")
    values = {rf"SOFTWARE\Classes\CLSID\{dm.CLSID}\InprocServer32".lower(): {"": str(dll)},
              rf"{dm.CAPTURE_KEY}\{{aaaa}}\FxProperties".lower(): {dm.DISABLE_SYSFX: enh_raw}}

    class Key:
        def __init__(self, root, path, *a):
            if values.get(path.lower()) is None:
                raise FileNotFoundError(path)
            self.vals = values[path.lower()]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(dm.winreg, "OpenKey", Key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, name: (k.vals[name], 1))
    assert dm._unstarted_how("", ["{aaaa}"]) == want


def test_admin_reinstall_records_log_before_take_off(monkeypatch, tmp_path):
    """admin_reinstall calls _take_off, which deletes data_dir() (and apo.log) on a
    1-mic PC. Record _log_seen before taking the effect off so a failed reinstall doesn't
    report 'never-logged'."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"MZ")
    log_file = tmp_path / dm.APO_LOG
    log_file.write_text("prior run", encoding="utf-8")
    monkeypatch.setattr(dm.micadmin, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm.micadmin, "registered_dll", lambda: None)
    monkeypatch.setattr(dm.micadmin, "installed_on", lambda: [])
    monkeypatch.setattr(dm.micadmin, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(dm.micadmin, "_log_seen", False)

    def take_off(_guid):
        log_file.unlink()
        return 0

    monkeypatch.setattr(dm.micadmin, "_take_off", take_off)
    monkeypatch.setattr(dm.micadmin, "_try_put_on", lambda *a: 0)
    monkeypatch.setattr(dm.micadmin, "_audio_off", lambda work, also=(): work())
    assert dm.micadmin.admin_reinstall(GUID) == 0
    assert dm.micadmin._log_seen is True


def test_what_the_effect_showed_is_read_from_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "_log_marks", {})
    log_file = tmp_path / "michelper.log"
    assert dm.unstarted_why() == "unlogged"   # no log (a helper from before)
    log_file.write_text(f"x {dm.UNSTARTED} silent\n", encoding="utf-8")
    assert dm.unstarted_why() == "silent"
    with open(log_file, "a", encoding="utf-8") as f:   # the last one counts
        f.write(f"x {dm.UNSTARTED} other-mics\n")
    assert dm.unstarted_why() == "other-mics"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"x {dm.UNSTARTED} something new\n")
    assert dm.unstarted_why(log_file) == "other"


def test_a_failing_listen_never_fails_the_install(fake_reg, monkeypatch, tmp_path):
    _restart_kit(fake_reg, monkeypatch, tmp_path, [])

    def broken(guid):
        raise OSError("no audio")
    monkeypatch.setattr(dm, "_mic_is_silent", broken)
    assert dm.admin_install(GUID) == 0


def test_a_failed_set_up_puts_the_mic_back(fake_reg, monkeypatch, tmp_path):
    """An error half-way through putting it on the mic (not the process dying): the
    mic goes back as it was before the admin step says it failed."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    for name in ("_enable_privileges", "_register_com", "_make_ring"):
        monkeypatch.setattr(dm, name, lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): True)
    _mic(fake_reg, MICS["a gaming headset (EFX + old LFX)"])
    before = fake_reg.mics()
    real = dm._install_endpoint

    def broken(guid, slot):
        real(guid, slot)
        raise OSError("disk went away")
    monkeypatch.setattr(dm, "_install_endpoint", broken)
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    assert dm.admin_install(GUID) == 1   # (tried twice, then exit code 1)
    assert fake_reg.mics() == before and not fake_reg.installed_on()


def _put_on_kit(fake_reg, monkeypatch, tmp_path):
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    for name in ("_enable_privileges", "_register_com", "_make_ring"):
        monkeypatch.setattr(dm, name, lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps: None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): True)
    monkeypatch.setattr(dm, "_mic_is_silent", lambda guid: False)
    monkeypatch.setattr(dm.time, "sleep", lambda s: None)
    _mic(fake_reg, MICS["a stream effect"])
    return dll


def test_a_set_up_failing_once_is_tried_again(fake_reg, monkeypatch, tmp_path):
    """Something Windows' audio hadn't let go of yet failed the step (exit code 1):
    gone a moment later, so it's tried once more instead of failing the set-up."""
    _put_on_kit(fake_reg, monkeypatch, tmp_path)
    real, tries = dm._put_on, []

    def flaky(guid, slot, dll):
        tries.append(slot)
        if len(tries) == 1:
            raise PermissionError("in use")
        return real(guid, slot, dll)
    monkeypatch.setattr(dm, "_put_on", flaky)
    assert dm.admin_install(GUID) == 0 and len(tries) == 2
    assert GUID in fake_reg.installed_on()


def test_the_same_effect_already_there_is_kept_not_written_over(fake_reg, monkeypatch,
                                                                 tmp_path):
    """Setting it up again with the same version: its file is there already, maybe still
    loaded by a program that hadn't let go of the audio, so writing over it failed
    (exit code 1). The file that's there is kept as it is."""
    _put_on_kit(fake_reg, monkeypatch, tmp_path)
    assert dm.admin_install(GUID) == 0

    def locked(*a):
        raise PermissionError("the file is in use")
    monkeypatch.setattr(dm.shutil, "copyfile", locked)
    monkeypatch.setattr(dm.os, "replace", locked)
    assert dm.admin_install(GUID) == 0
    assert len(list((tmp_path / "pf").glob("obmic-*.dll"))) == 1


def test_a_stop_still_pending_is_waited_for(monkeypatch):
    """net stop gave up while a slow driver kept the audio "stopping": it's waited for
    (exit code 6 came on PCs where it stopped a moment later)."""
    ran, checks, now = [], [False, False, True], [0.0]
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: ran.append(cmd) or 0)
    monkeypatch.setattr(dm, "_services_stopped", lambda: checks.pop(0))
    monkeypatch.setattr(dm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    assert dm._audio_service(False) is True
    assert [c[2] for c in ran] == ["audiosrv", "AudioEndpointBuilder"]   # no second stop


def test_the_audio_stopping_is_asked_of_windows_not_powershell(monkeypatch):
    """Exit code 6 with neither service named: PowerShell (slow or blocked) said "not
    stopped" though the audio had. Windows' service manager is asked first now."""
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(a, 15)
    monkeypatch.setattr(dm.subprocess, "run", slow)
    states = {"AudioEndpointBuilder": "Stopped", "Audiosrv": "Stopped"}
    monkeypatch.setattr(dm, "_service_states", lambda: dict(states))
    assert dm._services_stopped() and dm._services_up() == ""
    states["Audiosrv"] = "StopPending"
    assert not dm._services_stopped() and dm._services_up() == "Audiosrv=StopPending"
    monkeypatch.setattr(dm, "_service_states", lambda: None)   # can't tell: PowerShell's
    assert not dm._services_stopped() and dm._services_up() == ""


def test_windows_says_how_its_audio_services_are():
    states = dm._service_states()   # (read only: asks, changes nothing)
    assert states is not None and set(states) == set(dm.AUDIO_SERVICES)
    assert set(states.values()) <= set(dm._SERVICE_STATES.values())


@pytest.mark.parametrize("code, text", [(5, "before it could change anything"),
                                        (6, "wouldn't pause"), (8, "didn't start Onion Board"),
                                        (9, "won't open")])
def test_a_step_that_stopped_says_what_to_do(monkeypatch, code, text):
    """Exit codes 5, 6, 8 and 9 said only "Installing failed (code N)": they say what to do
    now, and still count as their code."""
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: code)
    err = dm.install_on(GUID)
    assert text in err and f"(code {code})" in err and dm.fail_kind(err) == f"code-{code}"


def test_audio_restart_brings_back_what_depended_on_it(monkeypatch):
    ran = []
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: ran.append(cmd) or 0)
    monkeypatch.setattr(dm, "_service_states", lambda: None)
    dm._audio_service(True, ["midisrv", "AarSvc_1a2b", "bad name; rm"])
    assert ran == [["net", "start", "AudioEndpointBuilder"], ["net", "start", "audiosrv"],
                   ["net", "start", "midisrv"], ["net", "start", "AarSvc_1a2b"]]


def test_a_stop_that_wont_take_is_retried_then_reported(monkeypatch):
    """The endpoint builder only re-reads a mic's effects when it starts, so a stop
    that silently failed matters: it's tried once more, and said so if it still won't."""
    ran, stopped = [], [False]
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: ran.append(cmd) or 0)
    monkeypatch.setattr(dm, "_services_stopped", lambda: stopped[0])
    monkeypatch.setattr(dm, "_end_stuck_dependents", lambda: [])
    monkeypatch.setattr(dm, "_end_stuck_engine", lambda: False)
    monkeypatch.setattr(dm, "_end_stuck_audio", lambda: [])
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "STOP_WAIT_S", 0.0)
    assert dm._audio_service(False) is False
    assert [c[2] for c in ran] == ["audiosrv", "AudioEndpointBuilder",
                                    "audiosrv", "AudioEndpointBuilder"]
    ran.clear()
    stopped[0] = True
    assert dm._audio_service(False) is True
    assert [c[2] for c in ran] == ["audiosrv", "AudioEndpointBuilder"]   # no retry needed


def test_a_dependent_stuck_stopping_is_ended_and_the_audio_stops(monkeypatch):
    """A mic log: ASUS's AURA SYNC lighting service hung in its stop, so net stop audiosrv
    failed (error 1051) on every try and the effect never loaded. Its process is ended
    after the first stop doesn't take, and the second stop goes through."""
    ran, checks = [], [False, True]
    line = "LightingService|5120|1|C:/Program Files (x86)/LightingService/LightingService.exe\n"
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_dependent_lines", lambda: line)
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: ran.append(cmd) or 0)
    monkeypatch.setattr(dm, "_services_stopped", lambda: checks.pop(0) if checks else True)
    monkeypatch.setattr(dm, "STOP_WAIT_S", 0.0)
    assert dm._audio_service(False) is True
    kill = ran.index(["taskkill", "/F", "/PID", "5120"])
    assert [c[2] for c in ran[kill + 1:]] == ["audiosrv", "AudioEndpointBuilder"]


def test_only_a_service_alone_in_its_own_process_is_ended():
    text = "\n".join([
        "LightingService|5120|1|C:/Program Files/Asus/LightingService.exe",
        "midisrv|900|3|C:/Windows/system32/midisrv.exe",                  # shared
        "AarSvc_1a2b|901|1|C:/Windows/system32/svchost.exe -k AarSvcGroup",  # a svchost
        "Audiosrv|902|1|C:/Windows/audio.exe",                             # the audio itself
        "Gone|0|1|C:/x.exe", "bad name; rm|903|1|C:/x.exe", "half|line", ""])
    assert dm._stuck_to_end(text) == [("LightingService", 5120)]


def test_a_dependent_that_refuses_to_stop_is_ended_and_the_audio_stops(monkeypatch):
    """A mic log: "net stop AudioEndpointBuilder /y" couldn't stop Windows' own MIDI service
    (error 1051). It went on running, not "stopping", so nothing ended it, and every set-up
    on that PC gave up (exit code 6). It's told to stop by itself, then its process is
    ended, and started again with the audio. Frozen, it also hung PowerShell's look-up of
    its process, so Windows' service manager is asked for that."""
    ran, alive = [], [True]

    def powershell(cmd, **kw):
        if "Win32_Service" in cmd[-1]:   # it asks the service itself: frozen, so no answer
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, stdout="midisrv\n" if alive[0] else "",
                                           stderr="")

    def run(cmd, timeout=60.0):
        ran.append(cmd)
        if cmd[0] == "taskkill":
            alive[0] = False
        return 2 if alive[0] else 0
    monkeypatch.setattr(dm.subprocess, "run", powershell)
    monkeypatch.setattr(dm, "_dependent_lines",
                        lambda: "midisrv|900|1|C:/Windows/system32/midisrv.exe", raising=False)
    monkeypatch.setattr(dm, "_run", run)
    monkeypatch.setattr(dm, "_services_stopped", lambda: not alive[0])
    monkeypatch.setattr(dm, "STOP_WAIT_S", 0.0)
    assert dm._audio_service(False) is True
    kill = ran.index(["taskkill", "/F", "/PID", "900"])
    assert ["net", "stop", "midisrv", "/y"] in ran[:kill]   # asked by itself first
    assert [c[2] for c in ran[kill + 1:]] == ["audiosrv", "AudioEndpointBuilder"]


def test_windows_says_what_runs_on_its_audio():
    """(Read only.) Asked of the service manager, with no PowerShell to hang."""
    text = dm._dependent_lines()
    assert text is not None
    for line in text.splitlines():
        name, pid, shared, path = line.split("|", 3)
        assert dm._SERVICE_NAME.fullmatch(name) and int(pid) > 4 and int(shared) >= 1 and path


def test_no_answer_about_the_dependents_ends_nothing(monkeypatch, caplog):
    ran = []
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: ran.append(cmd) or 0)
    monkeypatch.setattr(dm, "_dependent_lines", lambda: None)
    assert dm._end_stuck_dependents() == [] and not ran
    assert "couldn't look up" in caplog.text


def test_krisps_virtual_mic_skips_the_set_up(monkeypatch, tmp_path):
    """Krisp's mic is on its own bus (KRISPVUSB), not ROOT: a mic log had four set-ups on
    it and the effect never ran once. It's told to use the cable at once, like the other
    apps' virtual mics."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    ran = []
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: ran.append(a) or 0)
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": GUID.lower(), "name": "Krisp Microphone (Krisp Audio)", "active": True,
         "out": False, "device": "Krisp Audio", "bt": False, "enum": "KRISPVUSB"}])
    err = dm.install_on(GUID)
    assert not ran and err.kind == "virtual-mic"


def test_which_services_depend_on_the_audio(monkeypatch):
    out = "midisrv\nAarSvc_1a2b\nAudiosrv\n\nmidisrv\nodd name\n"
    monkeypatch.setattr(dm.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    assert dm._running_dependents() == ["midisrv", "AarSvc_1a2b"]

    def hang(*a, **k):
        raise subprocess.TimeoutExpired(a, 30)
    monkeypatch.setattr(dm.subprocess, "run", hang)
    assert dm._running_dependents() == []


def test_a_hung_command_is_stopped_with_what_it_started_still_there():
    """Four PCs' logs: the set-up went silent for 5 minutes, all sound off. "net" hands its
    work to "net1", which waits as long as Windows' audio is still stopping. Ended after its
    timeout, "net" was gone, but what net1 still held open was read to the end."""
    helper = "import time; time.sleep(20)"
    code = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {helper!r}]);"
            "time.sleep(20)")
    began = time.monotonic()
    assert dm._run([sys.executable, "-c", code], timeout=3) == -1
    assert time.monotonic() - began < 12


def test_a_commands_answer_is_logged_when_it_fails(caplog):
    code = "import sys; print('said this'); print('and that', file=sys.stderr); sys.exit(5)"
    assert dm._run([sys.executable, "-c", code]) == 5
    assert "said this" in caplog.text and "and that" in caplog.text


class _HungAudio:
    """Windows' audio service hanging in its stop, as on a test PC with its audio engine
    (process 77) frozen: every net command on it is refused until the engine is ended, or
    its own process if `engine_helps` is False, and the first start after that fails. Time
    is faked."""

    def __init__(self, monkeypatch, shared=1, state="StopPending", engine_helps=True):
        self.engine_helps, self.engines = engine_helps, [77]
        monkeypatch.setattr(dm.micdiag, "audio_engines", lambda: list(self.engines))
        self.now, self.ran, self.starts = 0.0, [], 0
        self.states = {"AudioEndpointBuilder": "Running", "Audiosrv": "Running"}
        self.hangs = state
        self.line = (f"AudioEndpointBuilder|1200|1|C:/Windows/System32/svchost.exe -k x\n"
                     f"Audiosrv|4242|{shared}|C:/Windows/System32/svchost.exe -k y")
        for name, fake in (("_run", self.run), ("_service_states", lambda: dict(self.states)),
                           ("_running_dependents", lambda: []),
                           ("_dependent_lines", lambda: self.line)):
            monkeypatch.setattr(dm, name, fake)
        monkeypatch.setattr(dm.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(dm.time, "sleep", lambda s: setattr(self, "now", self.now + s))

    def run(self, cmd, timeout=60.0):
        self.ran.append(cmd)
        if cmd[0] == "taskkill":
            if cmd[-1] == "77":
                self.engines = []
            if cmd[-1] != "77" or self.engine_helps:
                self.states["Audiosrv"] = "Stopped"
            return 0
        verb, name = cmd[1], {"audiosrv": "Audiosrv"}.get(cmd[2], cmd[2])
        if verb == "stop":
            if name == "Audiosrv" and self.states[name] == "Running":
                self.states[name] = self.hangs
                self.now += timeout   # net1 waits on
                return -1
            if self.states["Audiosrv"] != "Stopped":
                return 2   # "The service is starting or stopping."
            self.states[name] = "Stopped"
        elif self.states[name] != "Running":
            if self.states[name] == "StopPending":
                return 2
            self.starts += name == "Audiosrv"
            if name == "Audiosrv" and self.starts == 1:
                return 2   # error 1067, just after its process was ended
            self.states[name] = "Running"
        return 0

    @property
    def killed(self):
        return [c[-1] for c in self.ran if c[0] == "taskkill"]


@pytest.mark.parametrize("engine_helps, killed", [(True, ["77"]), (False, ["77", "4242"])])
def test_windows_audio_hung_in_its_stop_comes_back(monkeypatch, caplog, engine_helps, killed):
    """The state in all four logs: Audiosrv "StopPending", the endpoint builder running.
    It never stopped by itself, and Windows refused to start it: no sound until a restart.
    The frozen engine goes first: with only the service ended, the mic stayed silent."""
    pc = _HungAudio(monkeypatch, engine_helps=engine_helps)
    assert dm._audio_service(False) is True
    assert pc.killed == killed and "hangs in its stop" in caplog.text
    assert set(pc.states.values()) == {"Stopped"}
    assert pc.now < (60 if engine_helps else 120)
    dm._audio_service(True)
    assert set(pc.states.values()) == {"Running"}


@pytest.mark.parametrize("shared, state, killed", [(3, "StopPending", ["77"]), (1, "Running", [])])
def test_windows_audio_is_only_ended_alone_and_hung(monkeypatch, shared, state, killed):
    """A PC with little memory runs it in one svchost with other services of Windows. One
    that isn't stopping is left alone, its engine too."""
    pc = _HungAudio(monkeypatch, shared, state, engine_helps=False)
    assert dm._audio_service(False) is False and pc.killed == killed
    dm._audio_service(True)   # (it can't start: tried for a while, never for good)
    assert pc.now < 200


def test_the_sound_comes_back_late_too(monkeypatch):
    """Still stopping when the step gives up: the helper left behind tries on."""
    ran = []
    monkeypatch.setattr(dm.subprocess, "Popen", lambda cmd, **k: ran.append(cmd[-1]))
    dm._audio_comes_back(["midisrv"])
    [script] = ran
    assert script.index("Wait-Process") < script.index("foreach") < script.index("Audiosrv")
    assert "Start-Service 'midisrv'" in script and "'Running') { break }" in script


def test_an_admin_step_says_it_started(monkeypatch, caplog, tmp_path):
    """Its log changing is how the app knows the prompt was answered (run_elevated): a step
    that hung before its first line was told "If its prompt is still open, answer it"."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "log_to", lambda path: None)
    monkeypatch.setattr(dm, "_admin_lock", lambda: 1)
    monkeypatch.setattr(dm, "_release", lambda lock: None)
    monkeypatch.setattr(dm, "_secure_start", lambda: None)
    monkeypatch.setattr(dm.safefs, "guard", lambda: None)
    seen = []
    monkeypatch.setattr(dm, "admin_uninstall", lambda only=None: seen.append(caplog.text) or 3)
    with caplog.at_level("INFO"):
        assert dm.cli(["uninstall", dm.NO_HELPER]) == 3
    assert "admin step started: uninstall" in seen[0]


def test_a_tool_answering_in_another_code_page_is_read(monkeypatch):
    """A German Windows tool's "ü" is byte 0x81 in its code page, which the default text
    decoding can't read: that raised instead of returning the exit code."""
    import sys
    monkeypatch.setattr(dm, "_CREATE_NO_WINDOW", 0)
    cmd = [sys.executable, "-c",
           "import sys; sys.stdout.buffer.write(b'Ger\\x81t nicht gefunden'); sys.exit(3)"]
    assert dm._run(cmd, timeout=30) == 3


# ---------------------------------------------------------------------- the stream

def test_stream_keeps_time_without_the_effect(ring_file):
    """Nobody records the mic: the board renders at real-time speed by its own clock."""
    calls = []

    def cb(out, frames, t, status):
        out.fill(0.25)
        calls.append(frames)

    s = RingFeeder(cb, ring_file)
    s.start()
    try:
        assert s._ring.h[0]["enabled"] == 1
        time.sleep(0.5)
        assert not s.mic_live
    finally:
        s.close()
    made = sum(calls)
    assert 0.35 * dm.RATE < made < 0.65 * dm.RATE
    assert set(calls) == {dm.BLOCK}   # whole blocks, as a sound card's would come


def test_publisher_change_restores_the_lead_without_a_stale_heartbeat(ring_file):
    stream = RingFeeder(lambda out, *args: out.fill(0.4), ring_file)
    stream.active = True
    ring = stream._ring
    try:
        ring._set("publisher", 1)
        _publish(ring, np.zeros((480, 2), np.float32))
        stream.pump()
        slot = ring.slots[0]
        slot["owner"], slot["tick"] = 2, dm._tick()
        slot["read_pos"], slot["lead"] = ring.write_pos + 480, 960
        target = int(slot["read_pos"]) + int(slot["lead"]) + 2 * dm.BLOCK
        # The new effect takes over inside MIC_LIVE_MS; the board never went idle.
        ring._set("publisher", 2)
        _publish(ring, np.zeros((480, 2), np.float32))
        stream.pump()
        assert stream.mic_live and stream._publisher == 2
        assert ring.write_pos == target
        assert np.all(ring.data[:target] == 0)
        _publish(ring, np.zeros((480, 2), np.float32))
        stream.pump()
        assert np.allclose(ring.data[target:target + 480], 0.4)
    finally:
        stream.close()


def test_stream_sleeps_between_blocks_when_nobody_listens(ring_file):
    """Nobody records the mic: the thread wakes about once a block (10 ms), not every
    2 ms (that was 500 wakeups a second, a third of the board's CPU while idle)."""
    s = RingFeeder(lambda out, frames, t, status: out.fill(0), ring_file)
    wakes = []
    pump = s.pump
    s.pump = lambda: (wakes.append(1), pump())[1]
    s.start()
    try:
        time.sleep(1.0)
    finally:
        s.close()
    assert 50 <= len(wakes) <= 150, len(wakes)


def test_feed_looks_again_just_in_time(ring_file):
    """When the thread looks again: just before the next mic block when it takes the
    mic itself, just after it when the mic callback does (the thread is only the
    stand-in then), every 2 ms once a block is due, and never more than a block away."""
    s = RingFeeder(lambda out, frames, t, status: out.fill(0), ring_file)
    try:
        s.mic_live = True
        now = time.perf_counter()
        s._fed_at, s._fed_period, s._fed_here = now, dm.BLOCK_S, True
        assert dm.BLOCK_S - dm.EARLY_S - 0.002 < s._wait() <= dm.BLOCK_S - dm.EARLY_S
        s._fed_here = False   # the mic callback took it
        assert dm.BLOCK_S < s._wait() <= dm.BLOCK_S + dm.POLL_S
        s._fed_period = 0.003   # a mic with short blocks
        assert s._wait() <= 0.003 + dm.POLL_S
        s._fed_at = now - 1.0   # overdue: look every POLL_S
        assert s._wait() == dm.POLL_S
        s._fed_at = None        # mic just (re)started
        assert s._wait() == dm.POLL_S
        s.mic_live, s._due_at = False, time.perf_counter() + 0.007   # on its own clock
        assert 0.005 < s._wait() <= 0.007
        s._due_at = time.perf_counter() + 5.0
        assert s._wait() == dm.BLOCK_S + dm.POLL_S
        s._due_at = None        # the effect reads on its own clock: keep it topped up
        assert s._wait() == dm.POLL_S
    finally:
        s.close()


def test_stream_renders_whole_blocks_ahead_while_the_effect_reads(ring_file):
    """The effect runs but sends no clean mic (it reads on its own clock): the ring stays
    a block ahead, rendered a whole block (10 ms) at a time, about 100 engine calls a
    second. In small steps every 2 ms it was 400, four times the CPU, and the window
    froze waiting for the audio thread."""
    calls, ahead = [], []
    s = RingFeeder(lambda out, frames, t, status: (calls.append(frames),
                                                           out.fill(0))[1], ring_file)
    w = dm.RingWriter(ring_file)
    stop = threading.Event()

    def effect():   # alive, reading LEAD_S (20 ms) behind the board
        t0, start = time.perf_counter(), w.write_pos - int(dm.LEAD_S * dm.RATE)
        while not stop.is_set():
            slot = w.slots[0]
            slot["owner"], slot["tick"] = 2, dm._tick()
            slot["read_pos"] = start + int((time.perf_counter() - t0) * dm.RATE)
            ahead.append(w.write_pos - int(slot["read_pos"]))
            time.sleep(0.01)
    t = threading.Thread(target=effect, daemon=True)
    try:
        s.start()
        time.sleep(0.1)
        t.start()
        time.sleep(0.2)
        calls.clear()
        ahead.clear()
        time.sleep(1.0)
    finally:
        stop.set()
        t.join()
        w.close()
        s.close()
    assert set(calls) == {dm.BLOCK}, set(calls)
    assert 50 <= len(calls) <= 150, len(calls)
    assert min(ahead) >= 0, min(ahead)   # never behind the effect


def test_two_blocks_at_once_still_wait_for_only_one(ring_file):
    """After a hiccup two blocks of mic can come at once: the thread still looks again a
    block later, not two (that would make the board late with the next one)."""
    s = RingFeeder(lambda out, frames, t, status: out.fill(0), ring_file)
    w = dm.RingWriter(ring_file)
    try:
        s.active = True
        _publish(w, np.zeros((480, 2), np.float32))
        s.pump()
        _publish(w, np.zeros((960, 2), np.float32))
        s.pump()
        assert s._fed_period == dm.BLOCK_S
        assert s._wait() <= dm.BLOCK_S + dm.POLL_S   # (pumped here: the mic callback's timing)
    finally:
        w.close()
        s.close()


def _publish(w: dm.RingWriter, x: np.ndarray, rate: int = 48000):
    """Stand in for the effect: append clean mic (frames, 2)."""
    pos = w.mic_write_pos
    for i, frame in enumerate(x):
        w.mic[(pos + i) % dm.MIC_CAPACITY] = frame
    h = w.h[0]
    h["mic_rate"] = rate
    h["mic_write_pos"] = pos + len(x)
    h["mic_tick"] = dm._tick()


def _reader(w: dm.RingWriter, lead_s: float):
    """Stand in for an instance of the effect reading the ring `lead_s` behind (its slot)."""
    slot = w.slots[0]
    slot["owner"], slot["tick"], slot["lead"] = 2, dm._tick(), int(lead_s * dm.RATE)


def _batch_kit(ring_file, lead_s=None, batch_ok=None):
    got, made = [], []
    s = RingFeeder(lambda out, frames, t, status: (made.append(frames), out.fill(0))[1],
                           ring_file, mic_callback=lambda x, rate: got.append(len(x)),
                           lead_s=dm.CUSHION_S if lead_s is None else lead_s, batch_ok=batch_ok)
    s.active = True   # no thread: pump by hand
    return s, dm.RingWriter(ring_file), got, made


def _blocks(s, w, n, reader_lead=dm.CUSHION_S, rate=48000, frames=480):
    for _ in range(n):
        _publish(w, np.zeros((frames, 2), np.float32), rate)
        _reader(w, reader_lead)
        s.pump()


def test_with_the_cushion_the_clean_mic_is_taken_a_few_blocks_at_a_time(ring_file):
    """While the effect reads CUSHION_S behind, the board takes the clean mic BATCH_S at a
    time. Others hear it no later (the effect reads that far behind anyway), and the board
    makes a third of the calls: each one is a point where a busy UI thread held it up for
    a whole Qt call, and with everything on a slower PC fell behind and the effect ran dry."""
    s, w, got, made = _batch_kit(ring_file)
    try:
        _blocks(s, w, 1)   # the first block only finds where the mic is
        start = s._ring.write_pos
        _blocks(s, w, 2)
        assert got == [] and made == []   # (waiting for the rest of the batch)
        assert s._wait() <= dm.BLOCK_S + dm.POLL_S   # ...which is a block away
        _blocks(s, w, 4)
        assert got == [1440, 1440] and made == [1440, 1440]   # one engine call each
        assert s._ring.write_pos == start + 2880
        _blocks(s, w, 4, rate=44100, frames=441)   # a mic at 44.1 kHz: the same 30 ms
        assert got[2:] == [1323]   # (it starts over at the new rate first)
    finally:
        w.close()
        s.close()


@pytest.mark.parametrize("lead_s, reader_lead, ok", [
    (dm.LEAD_S, dm.LEAD_S, True),          # no cushion: each block, as it comes
    (dm.CUSHION_S, dm.LEAD_S, True),       # an effect still reading the short lead
    (dm.CUSHION_S, 0.0, True),             # an older effect that doesn't say its lead
    (dm.CUSHION_S, dm.CUSHION_S, False),   # your voice also goes somewhere live
])
def test_the_clean_mic_comes_each_block_unless_everyone_has_the_cushion(ring_file, lead_s,
                                                                        reader_lead, ok):
    s, w, got, made = _batch_kit(ring_file, lead_s, batch_ok=lambda: ok)
    try:
        _blocks(s, w, 1, reader_lead)
        _blocks(s, w, 3, reader_lead)
        assert got == [480] * 3 and made == [480] * 3
    finally:
        w.close()
        s.close()


def test_after_the_effect_finds_the_board_late_it_gets_each_block_for_a_while(ring_file,
                                                                              monkeypatch):
    """A batch uses part of the cushion: once the effect says the board was late (the UI
    thread busy for 100 ms at a time, say), the board sends each block as it comes for
    BATCH_REST_S, so it has the whole cushion while that lasts."""
    clock = [100.0]
    monkeypatch.setattr(dm.time, "perf_counter", lambda: clock[0])
    s, w, got, made = _batch_kit(ring_file)
    try:
        _blocks(s, w, 4)
        assert got == [1440]
        w.slots[0]["underruns"] = 1   # late once
        _blocks(s, w, 3)
        assert got == [1440, 480, 480, 480]
        clock[0] += dm.BATCH_REST_S + 0.1
        _blocks(s, w, 3)
        assert got[4:] == [1440]   # calm again: batches
    finally:
        w.close()
        s.close()


def test_the_engine_batches_the_clean_mic_only_while_your_voice_goes_nowhere_else():
    """Mic check and your voice on the stream output have a 15 ms cushion of their own:
    30 ms at once would run them dry."""
    from engine.playback.engine import Engine
    e = Engine()
    assert e._direct_batch_ok()
    e.mic_check, e.mon_stream = True, object()
    assert not e._direct_batch_ok()
    e.mic_check = False
    e.voice_test = True
    assert not e._direct_batch_ok()
    e.voice_test, e.obs_voice, e.obs_stream = False, True, object()
    assert not e._direct_batch_ok()
    e.obs_stream = None
    assert e._direct_batch_ok()


def test_stream_runs_on_the_clean_mic(ring_file):
    """Each stretch of clean mic in, the same stretch of output out, right away."""
    got, made = [], []

    def mic_cb(x, rate):
        got.append((x.copy(), rate))

    def cb(out, frames, t, status):
        out.fill(0.5)
        made.append(frames)

    s = RingFeeder(cb, ring_file, mic_callback=mic_cb)
    w = dm.RingWriter(ring_file)
    try:
        s.active = True   # no thread: pump by hand
        _publish(w, np.zeros((480, 2), np.float32))
        s.pump()          # the first block only finds where the mic is
        assert s.mic_live and not got
        x = np.stack([noise(441, 0), noise(441, 9)], 1)
        _publish(w, x, 44100)
        s.pump()   # a new rate: start over there
        _publish(w, x, 44100)
        s.pump()
        assert len(got) == 1 and np.array_equal(got[0][0], x) and got[0][1] == 44100
        assert sum(made) == 480   # 441 frames at 44.1 kHz = 480 at 48 kHz
        _publish(w, x[:100], 44100)
        s.pump()
        assert sum(made) == 480 + 108   # (the fraction carries over)
        assert s._ring.write_pos == sum(made)
    finally:
        w.close()
        s.close()


def test_a_mic_callback_that_fails_once_doesnt_stop_the_feed(ring_file):
    """One exception from the mic callback ended the feed's thread for good, silently:
    that block is lost, and the next ones still go to the callback and out."""
    got, made = [], []

    def mic_cb(x, rate):
        got.append(len(x))
        if len(got) == 1:
            raise RuntimeError("boom")

    def cb(out, frames, t, status):
        out.fill(0.5)
        made.append(frames)

    s = RingFeeder(cb, ring_file, mic_callback=mic_cb)
    w = dm.RingWriter(ring_file)
    try:
        s.active = True   # no thread: pump by hand
        x = np.zeros((480, 2), np.float32)
        _publish(w, x)
        s.pump()          # (finds where the mic is)
        for _ in range(3):
            _publish(w, x)
            assert s.pump()
        assert got == [480] * 3 and sum(made) == 3 * 480
    finally:
        w.close()
        s.close()


def test_the_feeds_thread_goes_on_after_an_exception(ring_file, monkeypatch):
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file)
    calls = []

    def pump():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        if len(calls) == 3:
            s._stop.set()
        return True

    monkeypatch.setattr(s, "pump", pump)
    monkeypatch.setattr(dm.time, "sleep", lambda t: None)
    try:
        s._run()   # the thread's loop, here: it used to end at the first exception
        assert len(calls) == 3
    finally:
        s.close()


def test_the_feeds_thread_goes_on_when_its_sleep_fails(ring_file, monkeypatch):
    """time.sleep raising OSError (Windows' timer) used to end the thread for good."""
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file)
    calls = []

    def pump():
        calls.append(1)
        if len(calls) == 3:
            s._stop.set()
        return True

    def sleep(t):
        raise OSError("timer")

    monkeypatch.setattr(s, "pump", pump)
    monkeypatch.setattr(dm.time, "sleep", sleep)
    try:
        s._run()
        assert len(calls) == 3
    finally:
        s.close()


def test_the_engines_clean_mic_failing_is_counted_not_fatal():
    """Engine._mic_direct is guarded like the device mic's callback: the failure shows
    in cb_errors and errors (so the window can say so), and the next block goes in."""
    from engine.playback.engine import Engine
    e = Engine()
    seen = []

    def mic(x, direct=False):
        seen.append(direct)
        if len(seen) == 1:
            raise RuntimeError("boom")

    e._mic = mic
    block = np.zeros((480, 2), np.float32)
    e._mic_direct(block, e.rates["mic"])   # raised out of the feed's thread before
    e._mic_direct(block, e.rates["mic"])
    assert seen == [True, True]
    assert e.cb_errors["mic"] == 1 and "boom" in e.errors["mic"]


@pytest.mark.parametrize("on,mic_sends,want", [
    (GUID, True, False),       # your voice is switched off on the board: the mic works
    (GUID, False, True),       # the mic itself sends nothing: silent, as before
    ("{other}", True, True),   # the ring is another mic's: says nothing about this one
    (None, True, True),        # no board on it: nor this
])
@pytest.mark.parametrize("start", [0, 3 * dm.MIC_CAPACITY - 700])   # (and going round)
def test_a_mic_the_board_keeps_quiet_is_not_a_silent_mic(ring_file, monkeypatch, on,
                                                         mic_sends, want, start):
    """The set-up listens behind the effect. With "Others hear it" unticked on the board
    that's exact zeros from a working mic, which then got three more restarts of all the
    PC's sound and "Your mic sends no sound"."""
    from engine.capture import appaudio
    monkeypatch.setattr(dm.micdiag, "ring_path", lambda: ring_file)
    w = dm.RingWriter(ring_file)
    try:
        w.set_only_mic(on)
        w.h[0]["mic_write_pos"] = start
        _publish(w, noise(480)[:, None].repeat(2, 1))   # sound from before the listen: old

        def listen(guid):
            _publish(w, np.full((960, 2), 1e-6 if mic_sends else 0.0, np.float32))
            return True
        monkeypatch.setattr(appaudio, "mic_is_silent", listen)
        assert _REAL_MIC_IS_SILENT(GUID) is want
        monkeypatch.setattr(appaudio, "mic_is_silent", lambda guid: None)
        assert _REAL_MIC_IS_SILENT(GUID) is None   # can't tell stays can't tell
    finally:
        w.close()


def test_stream_knows_how_long_the_mic_sent_only_silence(ring_file, monkeypatch):
    """A mic stuck sending exact zeros (after an audio restart Windows thinks went fine)
    is seen for free in the clean mic the effect already hands over: how long it's been
    nothing but zeros, back to 0 at the first real sample or when it stops coming."""
    clock = [100.0]
    monkeypatch.setattr(dm.time, "perf_counter", lambda: clock[0])
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file)
    w = dm.RingWriter(ring_file)
    try:
        s.active = True
        zeros = np.zeros((480, 2), np.float32)
        assert s.mic_silent_s() == 0.0   # no clean mic at all: can't tell
        _publish(w, zeros)
        s.pump()          # (finds where the mic is)
        _publish(w, zeros)
        s.pump()
        clock[0] += 25.0
        _publish(w, zeros)
        s.pump()
        assert s.mic_silent_s() == pytest.approx(25.0)
        _publish(w, np.full((480, 2), 1e-6, np.float32))   # the faintest real sound
        s.pump()
        assert s.mic_silent_s() == 0.0
        _publish(w, zeros)
        s.pump()
        clock[0] += 5.0
        assert s.mic_silent_s() == pytest.approx(5.0)
        w.h[0]["mic_tick"] = dm._tick() - 10 * dm.MIC_LIVE_MS   # nobody records it now
        s.pump()
        assert s.mic_silent_s() == 0.0
    finally:
        w.close()
        s.close()


@pytest.mark.parametrize("gone_s, heard", [(0.3, True), (5.0, False)])
def test_stream_knows_the_mic_gave_sound(ring_file, monkeypatch, gone_s, heard):
    """A mic muted in Windows (or at 0% there) comes as about 1e-10, not as zeros: silence
    too, never heard. Sound marks it as working, also through the zeros its noise removal
    sends after and a hiccup in Windows' audio, until another mic is picked or it's gone
    for longer (Windows' audio restarted: it can come back stuck)."""
    clock = [100.0]
    monkeypatch.setattr(dm.time, "perf_counter", lambda: clock[0])
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file)
    w = dm.RingWriter(ring_file)

    def send(level, secs=0.0):
        _publish(w, np.full((480, 2), level, np.float32))
        s.pump()
        clock[0] += secs

    try:
        s.active = True
        s.only_mic("{a}")
        send(1e-10)   # (finds where the mic is)
        send(1e-10, 25.0)
        send(1e-10)
        assert s.mic_silent_s() == pytest.approx(25.0) and not s.mic_heard()
        send(0.1)
        assert s.mic_silent_s() == 0.0 and s.mic_heard()
        send(0.0, 25.0)
        assert s.mic_silent_s() == pytest.approx(25.0) and s.mic_heard()
        s.only_mic("{a}")   # (its stream opened again: the same mic)
        w.h[0]["mic_tick"] = dm._tick() - 10 * dm.MIC_LIVE_MS
        s.pump()
        assert not s.mic_heard()   # nothing comes: nothing to tell
        clock[0] += gone_s
        send(0.0)
        send(0.0)
        assert s.mic_heard() is heard
        send(0.1)
        s.only_mic("{b}")
        assert not s.mic_heard()
    finally:
        w.close()
        s.close()


def test_mic_rate_goes_back_to_the_devices_when_the_clean_mic_stops(ring_file):
    """The clean mic from the mic effect switched the board's mic to the effect's rate,
    and nothing switched it back: once it stopped, the mic device's 44.1 kHz blocks were
    taken as 48 kHz (mic check, voice effects and recordings at the wrong pitch)."""
    from engine.playback.engine import Engine
    e = Engine()
    e.rates["main"] = e.rates["mon"] = e.rates["obs"] = 48000
    e._mic_dev_rate = e.rates["mic"] = 44100   # the mic device's rate
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file,
                           mic_callback=e._mic_direct, mic_stopped=e._mic_direct_stopped)
    w = dm.RingWriter(ring_file)
    try:
        s.active = True
        block = np.zeros((480, 2), np.float32)
        _publish(w, block)
        s.pump()          # (finds where the mic is)
        _publish(w, block)
        s.pump()
        assert s.mic_live and e.rates["mic"] == 48000
        w.h[0]["mic_tick"] = dm._tick() - 10 * dm.MIC_LIVE_MS   # the clean mic stops
        s.pump()
        assert not s.mic_live
        assert e.rates["mic"] == 44100
        _publish(w, block)   # live again, then the stream closes while it is
        s.pump()
        _publish(w, block)
        s.pump()
        assert e.rates["mic"] == 48000
    finally:
        w.close()
        s.close()
    assert e.rates["mic"] == 44100


def test_the_device_mic_is_taken_under_the_feeds_lock(ring_file):
    """While straight-into-the-mic is on, the mic device's block runs under the feed's
    lock: its thread can go live on the clean mic (and switch the mic's rate) meanwhile,
    and _mic ran on both threads at once at that flip."""
    from engine.playback.engine import Engine
    e = Engine()
    s = RingFeeder(lambda out, *a: out.fill(0), ring_file)
    e.main_direct, e.main_stream = True, s
    held = []
    e._mic = lambda x, direct=False: held.append(s.lock.locked())
    try:
        e._cb_mic(np.zeros((480, 1), np.float32), 480, None, None)
        assert held == [True]
        s.lock.acquire()   # the feed's thread is at it and goes live meanwhile
        s.mic_live = True
        threading.Timer(0.005, s.lock.release).start()
        e._cb_mic(np.zeros((480, 1), np.float32), 480, None, None)
        assert held == [True]   # the clean mic carries that block now
    finally:
        e.main_stream = None
        s.mic_live = False
        s.close()


# ---------------------------------------------------------------------- the real effect

_have_host = pytest.mark.skipif(not (HOST.is_file() and DLL.is_file()),
                                reason="run tools/directmic/build_directmic.py --testhost")


def needs_host(test):
    """Skipped without the test host; marked `host`: run with other tests side by side,
    the effect can miss its moment (CI runs these alone)."""
    return pytest.mark.host(_have_host(test))


def realtime(test):
    """These run the effect in real time against a Python board in this process: on a
    PC busy with the rest of the suite that board can miss its moment. One retry; a
    real break fails both times."""
    import functools

    @functools.wraps(test)
    def run(*args, **kwargs):
        try:
            return test(*args, **kwargs)
        except AssertionError:
            ring = kwargs.get("ring_file")
            if ring is not None:
                ring.write_bytes(dm.new_ring_bytes())
            return test(*args, **kwargs)
    return run


def _run_host(ring_file, rate, ch, seconds, mic=0.0, instances=1, mic_hz=0.0,
              callback=None, mic_callback=None, mode=dm.MODE_ADD, during=None,
              lead_s=dm.LEAD_S, fmt="f32", only=0):
    """The board runs DirectMicStream (a 440 Hz tone at 0.5 unless `callback`) while the
    real effect runs in testhost on `instances` apps at `rate` / `ch` (`only`: the mic's
    sound is on that input alone, 1 the first). Returns each
    app's output (frames, ch), testhost's stdout and the stream's stats."""
    phase = [0]

    def tone(out, frames, t, status):
        n = np.arange(phase[0], phase[0] + frames)
        out[:] = (0.5 * np.sin(2 * np.pi * 440 * n / dm.RATE)).astype(np.float32)[:, None]
        phase[0] += frames

    s = RingFeeder(callback or tone, ring_file, mic_callback=mic_callback, mode=mode,
                           lead_s=lead_s)
    s.start()
    out = ring_file.parent / "out.f32"
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    stats = {}
    try:
        p = subprocess.Popen([str(HOST), str(DLL), str(out), str(rate), str(ch), str(seconds),
                              str(mic), str(instances), str(mic_hz), fmt, str(only)], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if during is not None:
            during(s)
        time.sleep(min(1.0, seconds / 2))
        stats = {"apps": s.apps(), "late": s.late(), "alive": s.effect_alive(),
                 "mic_live": s.mic_live}
        stdout, _ = p.communicate(timeout=seconds + 20)
    finally:
        s.close()
    assert p.returncode == 0, stdout
    outs = [np.fromfile(out if n == 0 else f"{out}.{n}", np.float32).reshape(-1, ch)
            for n in range(instances)]
    return outs, stdout, stats


def _block_rms(y, rate):
    b = rate // 100
    return np.sqrt((y[: len(y) // b * b].reshape(-1, b) ** 2).mean(axis=1))


@needs_host
def test_each_mics_first_start_gets_into_a_full_log(ring_file):
    """At most 40 lines per 10 s: two mics starting the effect over and over filled that, and
    a third one's start was dropped. Nothing else gets past the cap."""
    a, b, late = ("{%s}" % (c * 8 + "-1111-2222-3333-444444444444") for c in "ABC")
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    r = subprocess.run([str(HOST), str(DLL), "starts", *[a, b] * 40, late, late], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    text = (ring_file.parent / "apo.log").read_text("utf-8")
    on = dm.micstate.starts(text)
    assert on.count(late.lower()) == 1 and {a.lower(), b.lower()} <= set(on)
    assert len(text.splitlines()) <= 45, text


@needs_host
@pytest.mark.parametrize("rate, ch", [(48000, 2), (44100, 1), (16000, 4)])
@realtime
def test_effect_adds_the_board_to_the_mic(ring_file, rate, ch):
    (x,), log, stats = _run_host(ring_file, rate, ch, 2.0)
    assert "float format supported: 0x00000000" in log
    assert stats["alive"] and stats["apps"] == 1 and stats["mic_live"]
    assert np.all(np.isfinite(x)) and np.abs(x).max() <= 1.0
    assert np.allclose(x[:, 0:1], x)   # every channel gets it
    y = x[int(0.3 * rate):, 0]           # after it settled
    rms = _block_rms(y, rate)
    # a steady 0.5 sine is 0.354 rms: no block dropped out or doubled up
    assert rms.min() > 0.3 and rms.max() < 0.4, (rms.min(), rms.max())
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    freqs = np.fft.rfftfreq(len(y), 1 / rate)
    assert abs(freqs[spec.argmax()] - 440) < 3
    # clean: everything away from the tone is far below it (no clicks or gaps)
    assert spec[np.abs(freqs - 440) > 40].max() < spec.max() * 0.01


@needs_host
@realtime
def test_effect_keeps_the_mic_in_add_mode(ring_file):
    (x,), _, _ = _run_host(ring_file, 48000, 2, 1.0, mic=0.1)
    y = x[int(0.3 * 48000):, 0]
    assert abs(y.mean() - 0.1) < 0.01   # the mic (a constant here) is still in there
    assert y.max() > 0.55               # ...with the tone on top


@needs_host
@realtime
def test_add_mode_mic_gain_mutes_the_mic_only(ring_file):
    def during(s):
        s.set_mic_gain(0.0)

    (x,), _, _ = _run_host(ring_file, 48000, 1, 1.0, mic=0.1, during=during)
    y = x[int(0.4 * 48000):, 0]
    assert abs(y.mean()) < 0.01 and y.max() > 0.45   # the tone without the mic


@needs_host
def test_effect_leaves_the_mic_alone_when_the_board_is_off(ring_file):
    w = dm.RingWriter(ring_file)
    w.close()   # never enabled: the effect must leave the mic alone
    out = ring_file.parent / "out.f32"
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    r = subprocess.run([str(HOST), str(DLL), str(out), "48000", "2", "0.5", "0.2"], env=env,
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0
    assert np.allclose(np.fromfile(out, np.float32), 0.2)


# testhost's integer formats: (name, full scale, low bits a 24-in-32 container leaves empty)
INT_FORMATS = {"pcm16": (2 ** 15, 0), "pcm24": (2 ** 23, 0), "pcm32": (2 ** 31, 0),
               "pcm16plain": (2 ** 15, 0), "pcm24in32": (2 ** 31, 8)}


def _as_int_format(v, fmt):
    """`v` the way testhost hands the effect in `fmt` and reads it back as float."""
    full, empty = INT_FORMATS[fmt]
    x = int(np.floor(v * full + 0.5)) >> empty << empty
    return np.float32(x / full)


@needs_host
@pytest.mark.parametrize("fmt, rate, ch", [("pcm16", 48000, 1), ("pcm24", 96000, 1),
                                           ("pcm32", 48000, 1), ("pcm16plain", 48000, 2),
                                           ("pcm24in32", 48000, 1)])
@realtime
def test_effect_runs_on_integer_pcm_mics(ring_file, fmt, rate, ch):
    """Some mics' audio engines (a USB mic through Intel's Smart Sound Technology, mono,
    48 or 96 kHz) only offer the effect integer PCM: it takes it, same format out, and
    the board's sound gets in as cleanly as with float."""
    (x,), log, stats = _run_host(ring_file, rate, ch, 2.0, fmt=fmt)
    assert f"{fmt} format supported: 0x00000000" in log, log
    assert stats["alive"] and stats["apps"] == 1 and stats["mic_live"]
    assert np.all(np.isfinite(x)) and np.abs(x).max() <= 1.0
    assert np.allclose(x[:, 0:1], x)
    y = x[int(0.3 * rate):, 0]
    rms = _block_rms(y, rate)
    assert rms.min() > 0.3 and rms.max() < 0.4, (rms.min(), rms.max())
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    freqs = np.fft.rfftfreq(len(y), 1 / rate)
    assert abs(freqs[spec.argmax()] - 440) < 3
    assert spec[np.abs(freqs - 440) > 40].max() < spec.max() * 0.01


@needs_host
@realtime
def test_integer_pcm_mic_keeps_the_mic_in_add_mode(ring_file):
    (x,), _, _ = _run_host(ring_file, 48000, 1, 1.0, mic=0.1, fmt="pcm16")
    y = x[int(0.3 * 48000):, 0]
    assert abs(y.mean() - 0.1) < 0.01 and y.max() > 0.55


@needs_host
@pytest.mark.parametrize("fmt", sorted(INT_FORMATS))
def test_integer_pcm_mic_is_left_exactly_as_it_is_when_the_board_is_off(ring_file, fmt):
    """Nothing to add: every block comes out byte for byte as it went in (no round trip
    through float: 32-bit integer samples don't all fit in one)."""
    w = dm.RingWriter(ring_file)
    w.close()
    out = ring_file.parent / "out.f32"
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    r = subprocess.run([str(HOST), str(DLL), str(out), "48000", "1", "0.5", "0.2", "1", "0",
                        fmt], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"{fmt} format supported: 0x00000000" in r.stdout
    assert np.all(np.fromfile(out, np.float32) == _as_int_format(0.2, fmt))
    # noise: every sample a different value, the low bits of a 32-bit one too
    r = subprocess.run([str(HOST), str(DLL), str(out), "48000", "1", "0.5", "0.7", "1", "-1",
                        fmt], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "blocks 50, with sound 50, exact 50" in r.stdout, r.stdout


class Echo:
    """A board in replace mode whose send mix is its (clean) mic, gain `gain`, plus
    `tone` if set; mic blocks it got are kept in `blocks`."""

    def __init__(self, gain=1.0, tone=0.0):
        self.gain, self.tone = gain, tone
        self.pending = np.zeros(0, np.float32)
        self.lock = threading.Lock()
        self.blocks = []
        self.phase = 0

    def mic(self, x, rate):
        assert rate == dm.RATE
        self.blocks.append(len(x))
        with self.lock:
            self.pending = np.concatenate([self.pending, x[:, 0]])

    def __call__(self, out, frames, t, status):
        with self.lock:
            k = min(frames, len(self.pending))
            out.fill(0)
            out[:k, 0] = self.pending[:k] * self.gain
            self.pending = self.pending[k:]
        if self.tone:
            n = np.arange(self.phase, self.phase + frames)
            out[:, 0] += self.tone * np.sin(2 * np.pi * 440 * n / dm.RATE).astype(np.float32)
            self.phase += frames
        out[:, 1] = out[:, 0]


def _delay(y, rate, start_s=0.6, span_s=1.0, level=0.3, most_s=0.1):
    """Frames by which output y lags the fake noise mic (at the end of the span), and
    the share of 10 ms blocks in the span that are exactly it, that late."""
    a, n = int(start_s * rate), int(span_s * rate)
    seg = y[a:a + n]
    tail = slice(n - rate // 5, n)
    lags = range(0, int(most_s * rate))
    best = max(lags, key=lambda lag: float(np.dot(seg[tail], noise(n, a - lag, level)[tail])))
    err = np.abs(seg - noise(n, a - best, level))
    b = rate // 100
    return best, float((err[: n // b * b].reshape(-1, b).max(axis=1) < 1e-4).mean())


@needs_host
@pytest.mark.parametrize("ch, only", [(4, 1), (4, 3), (8, 3), (8, 8)])
@realtime
def test_the_board_gets_a_voice_on_any_input(ring_file, ch, only):
    """The board's mix replaces the mic, so a voice the board never got was heard by nobody:
    an audio interface that is one mic with many inputs, the mic in the third."""
    board = Echo()
    (x,), _, _ = _run_host(ring_file, 48000, ch, 2.0, mic=0.3, mic_hz=330, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE, only=only)
    for c in range(ch):   # what apps record: every input has it
        rms = _block_rms(x[:, c], 48000)[100:190]
        assert np.median(rms) == pytest.approx(0.3 / np.sqrt(2), rel=0.05), c


@needs_host
@pytest.mark.parametrize("instances", [1, 3])
@realtime
def test_replace_mode_sends_the_boards_voice_soon(ring_file, instances):
    """Replace mode: what comes out of the mic is the board's send mix (here its own
    clean mic, halved), sample for sample, about LEAD_S later, for every app."""
    board = Echo(gain=0.5)
    outs, _, stats = _run_host(ring_file, 48000, 1, 2.5, mic=0.3, instances=instances,
                               mic_hz=-1, callback=board, mic_callback=board.mic,
                               mode=dm.MODE_REPLACE)
    # (how often the board was late, stats["late"], isn't checked: on a loaded test PC
    # this test's own Python board can be late a dozen times. The mic fades in for
    # those moments; what counts is that nearly every block is exact, below)
    assert stats["apps"] == instances
    assert 230 < len(board.blocks) <= 250   # the clean mic: each 10 ms block, once
    lags = []
    for x in outs:
        lag, exact = _delay(x[:, 0], 48000, level=0.15)
        assert lag <= 0.05 * 48000, lag / 48             # under 50 ms
        assert exact > 0.9, exact                        # exact: not a trace of the mic
        lags.append(lag)
    # every app hears it at about the same time (each starts reading on its own block)
    assert max(lags) - min(lags) <= 480 + 48 * 5


@needs_host
@realtime
def test_with_the_cushion_the_voice_goes_out_whole_a_batch_at_a_time(ring_file):
    """The cushion on: the real effect reads CUSHION_S behind, the board takes the clean
    mic BATCH_S at a time, and what comes out is still the board's voice sample for
    sample, no later than the cushion."""
    board = Echo(gain=0.5)
    outs, _, _ = _run_host(ring_file, 48000, 1, 2.5, mic=0.3, mic_hz=-1, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE, lead_s=dm.CUSHION_S)
    batched = sum(n >= 1440 for n in board.blocks)
    assert batched >= len(board.blocks) * 0.8, board.blocks   # (it starts on single blocks)
    assert sum(board.blocks) >= 2.2 * 48000   # every block of the mic, once
    lag, exact = _delay(outs[0][:, 0], 48000, start_s=1.0, span_s=1.2, level=0.15, most_s=0.2)
    assert lag <= (dm.CUSHION_S + 0.02) * 48000, lag / 48
    assert exact > 0.9, exact


class Stalling(Echo):
    """An Echo board that stalls for `stall` s at each of `at` (seconds of its output)."""

    def __init__(self, at, stall, **kw):
        super().__init__(**kw)
        self.at, self.stall, self.made = list(at), stall, 0

    def __call__(self, out, frames, t, status):
        super().__call__(out, frames, t, status)
        self.made += frames
        if self.at and self.made >= self.at[0] * dm.RATE:
            self.at.pop(0)
            time.sleep(self.stall)


@needs_host
@pytest.mark.parametrize("stall", [0.03, 0.08])
@realtime
def test_a_late_board_is_filled_in_with_the_mic_from_then(ring_file, stall):
    """Replace mode, the board late (a busy PC): the effect fills in with the clean mic
    from the moment the board's audio was made from, so the voice goes on without a skip
    or a repeat. (It used to fill in with the mic as it is now, a lead ahead: each
    hiccup cut a bit out of the voice, then the resync played a bit twice.) Here the
    board's voice is the clean mic itself: the output is the mic, a fixed time later,
    sample for sample, hiccups and all."""
    board = Stalling([0.9, 1.5], stall, gain=1.0)
    (x,), _, _ = _run_host(ring_file, 48000, 1, 2.5, mic=0.3, mic_hz=-1, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE)
    lag, exact = _delay(x[:, 0], 48000, start_s=0.6, span_s=1.6)
    assert lag <= 0.05 * 48000, lag / 48
    assert exact > 0.98, exact


class Gated(Echo):
    """An Echo board whose voice has a pause every quarter second (speech has them)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.taken = 0

    def mic(self, x, rate):
        k = (self.taken + np.arange(len(x))) % (dm.RATE // 4)
        self.taken += len(x)
        super().mic(x * (k < 0.15 * dm.RATE)[:, None].astype(np.float32), rate)


@needs_host
@realtime
def test_extra_delay_left_by_a_stall_goes_back_to_the_lead(ring_file):
    """After a stall the board sends what it owes in a burst; an effect that resynced part
    way through read the rest of it late from then on (70 ms here: less than the jump
    that resyncs). It goes back to its lead, skipping only where it's quiet."""
    board = Gated(gain=1.0)

    def during(s):
        time.sleep(1.2)
        with s.lock:   # the rest of the burst, all at once
            s._ring.write(np.zeros(int(0.07 * dm.RATE), np.float32))

    (x,), _, _ = _run_host(ring_file, 48000, 1, 6.0, mic=0.3, mic_hz=-1, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE, during=during)
    early, _ = _delay(x[:, 0], 48000, start_s=1.4, span_s=0.6, most_s=0.2)
    assert early >= (dm.LEAD_S + 0.05) * 48000, early / 48   # (the burst did land)
    lag, _ = _delay(x[:, 0], 48000, start_s=4.8, span_s=1.0, most_s=0.2)
    assert lag <= 0.05 * 48000, lag / 48


@needs_host
@realtime
def test_the_feed_keeps_up_with_a_busy_board_while_mostly_asleep(ring_file):
    """Replace mode with a busy thread beside the board (a UI at work): every block of
    its voice is in time, sample for sample the mic a lead later, while the thread
    wakes a couple of times a block instead of every 2 ms."""
    board = Echo(gain=1.0)
    stop = threading.Event()
    wakes = []

    def busy():
        while not stop.is_set():
            sum(i * i for i in range(20000))
            time.sleep(0.001)

    def during(s):
        pump = s.pump

        def counted():
            if threading.current_thread().name == "direct-mic":
                wakes.append(time.perf_counter())
            return pump()
        s.pump = counted
        threading.Thread(target=busy, daemon=True).start()

    try:
        (x,), _, _ = _run_host(ring_file, 48000, 1, 4.0, mic=0.3, mic_hz=-1, callback=board,
                               mic_callback=board.mic, mode=dm.MODE_REPLACE, during=during)
    finally:
        stop.set()
    lag, exact = _delay(x[:, 0], 48000, start_s=0.6, span_s=3.0)
    assert lag <= 0.05 * 48000, lag / 48
    assert exact > 0.98, exact
    assert len(wakes) / (wakes[-1] - wakes[0]) < 300   # was about 450 a second


def _feed_beside_busy_ui(ring_file, taker, seconds, poll_every=None):
    """A stand-in for the effect publishes a 10 ms block of clean mic in real time while
    a UI thread beside the board keeps the interpreter busy (at the app's GIL switch interval).
    Returns the blocks the board took later than the 20 ms lead the effect reads behind
    it (any later and the effect fills in with the clean mic: a gap in the sounds), how
    long it took with those, and the feed thread's wakeups a second. `poll_every`: the
    feed thread looks that often instead (how it was: every 2 ms)."""
    import sys

    from soundboard.core.app import SWITCH_S
    block, block_s = dm.BLOCK, dm.BLOCK / dm.RATE
    seen = {}   # block number -> when the board took it

    def mic(x, rate):
        now = time.perf_counter()
        for k in np.unique(np.rint(x[:, 0] * 1e4).astype(int)):
            seen.setdefault(int(k), now)

    ring_file.write_bytes(dm.new_ring_bytes())
    s = RingFeeder(lambda out, frames, t, status: out.fill(0.25), ring_file,
                           mic_callback=mic)
    if poll_every is not None:
        s._wait = lambda: poll_every
    w = dm.RingWriter(ring_file)
    stop = threading.Event()
    wakes = [0]
    pump = s.pump

    def counted():
        if threading.current_thread() is s._thread:
            wakes[0] += 1
        return pump()
    s.pump = counted

    def ui():   # 50 ms of pure-Python work at a time: holds the GIL all it can
        while not stop.is_set():
            end = time.perf_counter() + 0.05
            while time.perf_counter() < end:
                sum(i * i for i in range(500))
            time.sleep(0.002)

    sent, blocks = {}, int(seconds / block_s)
    old = sys.getswitchinterval()
    sys.setswitchinterval(SWITCH_S)
    s.start()
    threading.Thread(target=ui, daemon=True).start()
    try:
        t0 = time.perf_counter()
        for k in range(1, blocks + 1):
            while (d := t0 + k * block_s - time.perf_counter()) > 0:
                time.sleep(d)
            pos = w.mic_write_pos
            w.mic[np.arange(pos, pos + block) % dm.MIC_CAPACITY] = k * 1e-4   # its number
            h = w.h[0]
            h["mic_rate"], h["mic_write_pos"], h["mic_tick"] = 48000, pos + block, dm._tick()
            sent[k] = time.perf_counter()
            if taker == "mic callback":
                s.pump()
        time.sleep(3 * block_s)
        elapsed = time.perf_counter() - t0
    finally:
        stop.set()
        s.close()
        w.close()
        sys.setswitchinterval(old)
    # (the first 0.3 s: the stream starts on whichever block it sees first)
    took = {k: seen[k] - sent[k] if k in seen else float("inf") for k in sent if k > 30}
    late = sorted(k for k, t in took.items() if t >= dm.LEAD_S)
    return late, [round(took[k] * 1e3, 1) for k in late[:5]], wakes[0] / elapsed


@pytest.mark.parametrize("taker", ["feed", "mic callback"])
@real_pc_timing
@realtime
def test_no_underruns_beside_a_busy_ui_thread(ring_file, taker):
    """5 s of clean mic beside a busy UI thread: the board takes every block in time, as
    often as it did when the feed thread looked every 2 ms (run alongside, the same way,
    as the yardstick: on a PC this busy that one misses some too), whether the feed
    thread takes the mic or the board's mic callback does, and the feed thread sleeps
    between blocks."""
    late, ms, rate = _feed_beside_busy_ui(ring_file, taker, 5.0)
    if late:   # how often did looking every 2 ms miss, on this PC right now?
        before, _, _ = _feed_beside_busy_ui(ring_file, taker, 5.0, poll_every=dm.POLL_S)
        assert len(late) <= max(2, 2 * len(before)), (late[:5], ms, len(before))
    assert rate < (350 if taker == "feed" else 150), rate   # was about 450 a second


@needs_host
@realtime
def test_a_late_board_never_lets_a_muted_mic_out(ring_file):
    """Replace mode, the mic muted on the board (it sends silence), the board late: the
    effect's fill-in stays muted. (It used to put the plain mic out for the hiccup.)"""
    board = Stalling([0.9, 1.4], 0.08, gain=0.0)

    def during(s):
        s.set_mic_gain(0.0)

    (x,), _, _ = _run_host(ring_file, 48000, 1, 2.0, mic=0.3, mic_hz=-1, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE, during=during)
    assert np.abs(x[int(0.6 * 48000):, 0]).max() < 0.01


def test_board_tells_the_effect_where_its_audio_came_from(ring_file):
    """Each stretch the board renders on the mic's clock comes with the sync pair: ring
    frame -> the clean-mic frame it was made from (minus the board's own voice delay)."""
    w = dm.RingWriter(ring_file)
    w._set("mic_rate", 48000)
    w.close()
    s = RingFeeder(lambda out, frames, t, st: out.fill(0), ring_file,
                           voice_delay=lambda: 144.0)
    try:
        ring = s._ring
        s.active = True
        ring._mtick[0] = dm._tick()
        ring._mwp[0] = 1000
        s._pump()                      # starts here
        ring._mtick[0] = dm._tick()
        ring._mwp[0] = 1960
        s._pump()                      # 960 frames of mic -> 960 rendered
        assert ring.write_pos == 960
        assert int(ring._get("sync_wp")) == 960 and int(ring._get("sync_mic")) == 1960 - 144
        assert int(ring._get("sync_seq")) % 2 == 0
    finally:
        s.close()


@needs_host
@realtime
def test_replace_mode_falls_back_to_the_mic_when_the_board_stops(ring_file):
    board = Echo(gain=0.0, tone=0.4)   # the board sends only a tone

    def during(s):
        time.sleep(0.8)
        s.close()   # the board quits mid-way

    (x,), _, _ = _run_host(ring_file, 48000, 1, 2.0, mic=0.3, mic_hz=-1, callback=board,
                           mic_callback=board.mic, mode=dm.MODE_REPLACE, during=during)
    y = x[:, 0]
    mid = y[int(0.4 * 48000):int(0.7 * 48000)]
    t = np.arange(int(0.4 * 48000), int(0.7 * 48000))
    tone = 0.4 * np.sin(2 * np.pi * 440 * t / 48000)
    assert np.corrcoef(mid, tone)[0, 1] > 0.99 or np.abs(mid).max() > 0.35   # the board's
    end = y[int(1.4 * 48000):]
    assert np.abs(end - noise(len(end), int(1.4 * 48000))).max() < 1e-6   # the mic again
    rms = _block_rms(y[int(0.3 * 48000):], 48000)
    assert rms.min() > 0.1, np.round(rms[rms.argmin() - 4:rms.argmin() + 4], 3)   # no gap


@needs_host
@pytest.mark.parametrize("instances", [1, 2])
@realtime
def test_audio_engine_restart_keeps_the_board_on_the_mic(ring_file, instances, monkeypatch):
    """Windows' audio engine exits and reloads the effect while the board keeps sending."""
    from test_engine import tone

    from engine.playback.engine import Engine
    monkeypatch.setattr(dm, "ring_path", lambda: ring_file)
    engine = Engine()
    engine.set_main_device(dm.DEVICE)
    engine.play("tone", tone(10), 1.0)
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    processes = []
    try:
        for index in range(2):
            out = ring_file.parent / f"restart-{index}.f32"
            p = subprocess.Popen([str(HOST), str(DLL), str(out), "48000", "1", "2",
                                  "0.3", str(instances), "300"], env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            processes.append(p)
            if index == 0:
                time.sleep(0.7)
                p.kill()
                p.communicate(timeout=5)
            else:
                log, _ = p.communicate(timeout=10)
                assert p.returncode == 0, log
                for app in range(instances):
                    path = out if app == 0 else Path(f"{out}.{app}")
                    samples = np.fromfile(path, np.float32)[48000:]
                    assert len(samples) == 48000
                    t = np.arange(len(samples)) / dm.RATE
                    level = 2 * abs(np.mean(samples * np.exp(-2j * np.pi * 440 * t)))
                    assert level > 0.1
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
                p.communicate(timeout=5)
        engine.shutdown()


@needs_host
@pytest.mark.parametrize("gap", [0.0, 0.005])
@realtime
def test_a_quick_reopen_keeps_the_board_on_the_mic(ring_file, gap):
    """The stream closed and opened again at once (a buffering change reopens every
    stream): the effect read on meanwhile, and the board, paced by the mic, never got
    a lead ahead of it again. Its sounds stayed off the mic until the app restarted."""
    board = Echo(gain=0.0, tone=0.4)   # the board sends only a tone
    held = []

    def during(s):
        time.sleep(0.7)
        s.close()
        time.sleep(gap)
        s2 = RingFeeder(board, ring_file, mic_callback=board.mic, mode=dm.MODE_REPLACE)
        s2.start()
        held.append(s2)

    try:
        (x,), _, _ = _run_host(ring_file, 48000, 1, 2.5, mic=0.3, mic_hz=-1, callback=board,
                               mic_callback=board.mic, mode=dm.MODE_REPLACE, during=during)
    finally:
        for s in held:
            s.close()
    y = x[int(1.5 * 48000):int(2.4 * 48000), 0]
    t = np.arange(len(y)) / 48000
    assert 2 * abs(np.mean(y * np.exp(-2j * np.pi * 440 * t))) > 0.3   # the tone, not the mic


def ramp(seconds):
    """A board whose send mix is a ramp from 0.1 to 0.45 over `seconds`: every ring
    frame has its own value, so a replayed stretch shows."""
    pos = [0]
    total = seconds * dm.RATE

    def cb(out, frames, t, status):
        n = np.arange(pos[0], pos[0] + frames)
        out[:] = (0.1 + 0.35 * np.minimum(n, total) / total).astype(np.float32)[:, None]
        pos[0] += frames
    return cb, pos


def _dips(y):
    """Stretches where the board's ramp is (nearly) gone from y: the mic took over."""
    low = np.abs(y) < 0.01
    return int(np.sum(low[1:] & ~low[:-1]) + low[0])


@needs_host
@pytest.mark.parametrize("how", ["killed", "frozen"])
@realtime
def test_a_dead_or_frozen_board_never_repeats_itself(ring_file, how):
    """The board killed (no word to the effect: its last writes just stop) or frozen for
    150 ms: the mic (silent here) fades back in once, and nothing the board already sent
    is played again. That used to stutter the last 25 ms over and over for 0.2 s."""
    cb, pos = ramp(3)

    def board(out, frames, t, status):
        cb(out, frames, t, status)
        if how == "frozen" and 0.8 * dm.RATE <= pos[0] < 0.8 * dm.RATE + frames:
            time.sleep(0.15)

    def during(s):
        if how == "killed":
            time.sleep(0.8)
            s._stop.set()   # the board's thread stops, the ring stays "on": a crash

    (x,), _, _ = _run_host(ring_file, 48000, 1, 2.0, callback=board, mode=dm.MODE_REPLACE,
                           during=during)
    y = x[int(0.3 * 48000):, 0]
    assert _dips(y) == 1, _dips(y)   # once: it went to the mic (and came back, frozen)
    first = int(np.argmax(np.abs(y) < 0.01))
    last_sent = float(y[:first].max())
    later = y[first:]
    steady = np.abs(np.diff(later)) < 5e-5   # full level, not a fade
    replayed = (later[1:] > 0.01) & (later[1:] < last_sent - 0.003) & steady
    assert not replayed.any(), np.where(replayed)[0][:5] / 48
    if how == "killed":
        assert np.abs(later).max() < 0.01   # the mic alone from then on
    else:
        assert np.abs(x[int(1.7 * 48000):, 0]).min() > 0.1   # the board is back


@needs_host
def test_effect_survives_a_hostile_ring(ring_file):
    """Anyone signed in can write the ring: NaN, huge values and nonsense header
    fields must not crash the audio engine or put garbage on the mic."""
    def evil(out, frames, t, status):
        out[:] = np.float32(np.nan)
        out[::7] = np.float32(1e30)

    def during(s):
        h = s._ring.h[0]
        for _ in range(30):
            h["gain"] = np.float32(np.inf)
            h["mic_gain"] = np.float32(-5)
            h["lead"] = 0xFFFFFFFF
            h["mode"] = 77
            h["publisher"] = 12345
            h["capacity"] = 3          # (read once, when the effect opened the ring)
            time.sleep(0.02)

    (x,), _, _ = _run_host(ring_file, 48000, 2, 1.0, mic=0.1, callback=evil, during=during)
    assert np.all(np.isfinite(x)) and np.abs(x).max() <= 1.0


@needs_host
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_effect_survives_a_fuzzed_ring(ring_file, seed):
    """Every header field and slot overwritten with random values, many times a second,
    while the board and the effect run: nothing crashes, nothing but sound in range
    comes out, and once the ring is sane again the effect is back to normal."""
    rng = np.random.default_rng(seed)
    fields = [n for n in dm.HEAD.names if n not in ("magic", "version", "capacity",
                                                    "mic_capacity", "rate")]

    def junk(kind):
        if kind.kind == "f":
            return rng.choice([np.nan, np.inf, -np.inf, -1e30, 1e30, rng.normal() * 10, 0.5])
        top = np.iinfo(kind).max
        return rng.choice([0, 1, top, rng.integers(0, top, dtype=np.uint64 if kind.kind == "u"
                                                    else np.int64) if top > 2**31 else
                           rng.integers(0, top)])

    def during(s):
        ring = s._ring
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.2:
            for name in rng.choice(fields, 4):
                v = ring._f_fields[name]
                try:
                    with np.errstate(invalid="ignore"):
                        v[0] = junk(v.dtype)
                except (OverflowError, ValueError):
                    v[0] = 0
            raw = ring.slots.view(np.uint8)
            raw[:] = rng.integers(0, 256, raw.shape, dtype=np.uint8) if rng.random() < 0.3 \
                else raw
            time.sleep(0.003)
        # sane again (what the board itself keeps setting)
        for name, v in (("enabled", 1), ("mode", dm.MODE_ADD), ("gain", 1.0), ("mic_gain", 1.0),
                        ("lead", 0), ("publisher", 0), ("mic_rate", 48000)):
            ring._set(name, v)
        ring.slots.view(np.uint8)[:] = 0

    (x,), _, _ = _run_host(ring_file, 48000, 2, 3.0, mic=0.1, during=during)
    assert np.all(np.isfinite(x)) and np.abs(x).max() <= 1.0
    y = x[int(2.2 * 48000):, 0]
    assert abs(y.mean() - 0.1) < 0.02 and y.max() > 0.5, (y.mean(), y.max())


@needs_host
@pytest.mark.parametrize("damage", ["truncated", "tiny", "empty", "capacity", "version"])
def test_a_damaged_ring_file_leaves_the_mic_exactly_as_it_is(ring_file, damage):
    """A ring file cut short, emptied or with a layout the effect doesn't know: it never
    reads past what's there and hands on the mic untouched."""
    raw = bytearray(ring_file.read_bytes())
    if damage == "truncated":
        raw = raw[:len(raw) // 2]   # the header promises more than the file has
    elif damage == "tiny":
        raw = raw[:100]
    elif damage == "empty":
        raw = bytearray()
    elif damage == "capacity":
        raw[12:16] = (3).to_bytes(4, "little")
    else:
        raw[4:8] = (99).to_bytes(4, "little")
    ring_file.write_bytes(bytes(raw))
    out = ring_file.parent / "out.f32"
    env = dict(os.environ, ProgramData=str(ring_file.parent.parent.parent))
    r = subprocess.run([str(HOST), str(DLL), str(out), "48000", "2", "0.3", "0.2"], env=env,
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stdout + r.stderr
    assert np.all(np.fromfile(out, np.float32) == np.float32(0.2))


@needs_host
@realtime
def test_a_header_gone_bad_puts_the_mic_back_until_it_is_right(ring_file):
    """The layout changing under a running effect (only junk does that: the board makes a
    new file instead): the plain mic until it's right again, then the board is back."""
    def during(s):
        h = s._ring
        time.sleep(0.8)
        h._set("magic", 0)
        time.sleep(0.8)
        h._set("magic", dm.MAGIC)

    (x,), _, _ = _run_host(ring_file, 48000, 2, 2.6, mic=0.1, during=during)
    y = x[:, 0]
    assert np.abs(y[int(0.4 * 48000):int(0.6 * 48000)] - 0.1).max() > 0.3   # board + mic
    bad = y[int(1.0 * 48000):int(1.35 * 48000)]
    assert np.all(bad == np.float32(0.1)), np.abs(bad - 0.1).max()        # the mic alone
    assert np.abs(y[int(2.0 * 48000):int(2.5 * 48000)] - 0.1).max() > 0.3   # board back


FUZZ_HOST = BUILD / "fuzzhost.exe"
FUZZ_DLL = BUILD / "obmic_fuzz.dll"
_have_fuzz = pytest.mark.skipif(not (FUZZ_HOST.is_file() and FUZZ_DLL.is_file()),
                                reason="run tools/directmic/build_directmic.py --fuzz")


def needs_fuzz(test):
    """Skipped without the fuzz host; marked `host` (CI's mic-effect job runs these)."""
    return pytest.mark.host(_have_fuzz(test))


@needs_fuzz
def test_a_fault_in_the_effect_puts_the_mic_back(tmp_path):
    """The guard: a fault while the effect runs (the fuzz build's test switch) hands on
    the block exactly as it came in, rests a moment, then the board is back."""
    r = subprocess.run([str(FUZZ_HOST), str(FUZZ_DLL), str(tmp_path), "--selftest"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "SELFTEST OK" in r.stdout, r.stdout + r.stderr


@needs_fuzz
def test_lead_grows_just_enough_and_comes_back(tmp_path):
    """fuzzhost --lead, block by block (no timing luck): a board late by a block once
    takes the lead one step; late every other block, two steps (the same lag counted
    again while a step was still owed took it to 50 ms); then back to the normal lead,
    really read that far behind, with the board's sync pair and without."""
    r = subprocess.run([str(FUZZ_HOST), str(FUZZ_DLL), str(tmp_path), "--lead"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "LEAD OK" in r.stdout, r.stdout + r.stderr


@needs_fuzz
def test_silence_stays_on_time_when_mic_blocks_come_in_pairs(tmp_path):
    """fuzzhost --pairs, block by block: at the lead the board asks for with nothing
    playing, the effect isn't left waiting by two mic blocks in a row. (At 20 ms it was,
    and each 2 s on time took it back there: about one late block a second, in silence,
    and each one put the raw mic in place of what the board sent.)"""
    def late(lead):
        r = subprocess.run([str(FUZZ_HOST), str(FUZZ_DLL), str(tmp_path), "--pairs", str(lead)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        return int(r.stdout.split("late ")[1].split()[0])

    assert late(int(dm.LEAD_S * dm.RATE)) == 0
    assert late(2 * dm.BLOCK) > 5   # the old lead: this is what the test tells apart


@needs_fuzz
def test_effect_survives_a_short_fuzz(tmp_path):
    """A few seconds of fuzzhost (hostile, truncated and half-written ring files; the
    effect with sanitizer traps): no crash, hang, caught fault or sound out of range.
    tools/directmic/fuzz_directmic.py runs it for longer."""
    r = subprocess.run([str(FUZZ_HOST), str(FUZZ_DLL), str(tmp_path), "4", "12345"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "0 findings" in r.stdout, r.stdout[-3000:] + r.stderr


def test_board_uses_the_mic_rate_it_checked(ring_file, monkeypatch):
    """The ring is shared: another process can change its mic rate between the check and
    the use. The value checked is the one used, so a 1 Hz rate that slipped past the
    check never has the board render a gigantic stretch."""
    w = dm.RingWriter(ring_file)
    w._set("mic_rate", 48000)
    w.close()
    rendered = []
    s = RingFeeder(lambda out, frames, t, st: rendered.append(frames) or out.fill(0),
                           ring_file)
    try:
        ring = s._ring
        s.active = True
        ring._mtick[0] = dm._tick()
        ring._mwp[0] = 1000
        s._pump()
        reads = iter([48000, 1] * 50)   # good when checked, bad when read again
        monkeypatch.setattr(type(ring), "mic_rate", property(lambda self: next(reads)))
        for i in range(1, 5):
            ring._mtick[0] = dm._tick()
            ring._mwp[0] = 1000 + 960 * i
            s._pump()
        assert sum(rendered) <= 4 * 960
    finally:
        s.close()


def test_board_ignores_a_nonsense_mic_rate(ring_file):
    """A ring claiming a 1 Hz mic would make the board render a gigantic stretch for a
    handful of mic frames (a hang): such a rate doesn't count as a live mic."""
    w = dm.RingWriter(ring_file)
    try:
        w._set("mic_rate", 1)
        w._mtick[0] = dm._tick()
        assert not w.mic_live()
        w._set("mic_rate", 48000)
        assert w.mic_live()
    finally:
        w.close()


@needs_host
@pytest.mark.parametrize("stall", [0.03, 0.08])
@realtime
def test_delay_shrinks_back_after_a_hiccup(ring_file, stall):
    """The board late once: the effect reads further behind it (more delay) to ride it
    out, then, once the board has kept time for a while, closes the gap again in a quiet
    moment, back to the normal delay."""
    phase = [0]
    hiccup = [False]

    def bursts(out, frames, t, status):   # 100 ms of tone, 100 ms of silence
        n = np.arange(phase[0], phase[0] + frames)
        on = (n // 4800) % 2 == 0
        out[:] = (0.4 * on * np.sin(2 * np.pi * 440 * n / dm.RATE)).astype(np.float32)[:, None]
        phase[0] += frames
        if phase[0] > 0.6 * dm.RATE and not hiccup[0]:
            hiccup[0] = True
            time.sleep(stall)   # the board stalls (a GIL hog, a page fault storm)

    leads = {}
    base = int(dm.LEAD_S * dm.RATE)

    # "Once the board has kept time": each time it's late again (this Python board, on a
    # PC busy with the rest of the suite, can be) the effect rightly keeps the bigger
    # lead and starts counting again. So: back to normal within ~3 s of the last late
    # block (2 s on time, then a quiet moment per 20 ms step), however long that takes.
    def during(s):
        lead = lambda: int(s._ring.live_slots()["lead"].max())  # noqa: E731
        time.sleep(1.5)
        leads["after"] = lead()
        late, since, end = s.late(), time.monotonic(), time.monotonic() + 7.0
        while time.monotonic() < end and lead() != base:
            if s.late() != late:
                late, since = s.late(), time.monotonic()
            if time.monotonic() - since > 3.2:
                leads["on time"] = "3.2 s and it didn't come back"
                break
            time.sleep(0.05)
        else:
            if lead() != base:
                leads["on time"] = "never 3.2 s on end: the PC was too busy to tell"
        leads["end"], leads["late"] = lead(), s.late()

    (x,), _, _ = _run_host(ring_file, 48000, 1, 9.5, callback=bursts, mode=dm.MODE_REPLACE,
                           during=during)
    assert leads["after"] > base, leads             # it rode the hiccup out
    assert leads["end"] == base, leads              # ...and came back
    assert np.all(np.isfinite(x)) and np.abs(x).max() <= 0.41


@needs_host
@pytest.mark.parametrize("rate, tone, most", [
    (16000, 12000, -60),    # above a 16 kHz mic's top: must not fold back down as noise
    (16000, 20000, -60),
    (44100, 23000, -60),
])
def test_highs_above_the_mic_rate_dont_fold_back(ring_file, rate, tone, most):
    phase = [0]

    def hi(out, frames, t, status):
        n = np.arange(phase[0], phase[0] + frames)
        out[:] = (0.5 * np.sin(2 * np.pi * tone * n / dm.RATE)).astype(np.float32)[:, None]
        phase[0] += frames

    (x,), _, _ = _run_host(ring_file, rate, 1, 1.5, callback=hi, mode=dm.MODE_REPLACE)
    y = x[int(0.6 * rate):, 0]
    level = 20 * np.log10(np.sqrt(np.mean(y ** 2)) / (0.5 / np.sqrt(2)) + 1e-12)
    assert level < most, level


@needs_host
@pytest.mark.parametrize("rate, tone", [(16000, 1000), (16000, 6500), (44100, 1000),
                                        (44100, 19000)])
@realtime
def test_tones_in_the_mics_range_come_through_clean(ring_file, rate, tone):
    phase = [0]

    def sine(out, frames, t, status):
        n = np.arange(phase[0], phase[0] + frames)
        out[:] = (0.5 * np.sin(2 * np.pi * tone * n / dm.RATE)).astype(np.float32)[:, None]
        phase[0] += frames

    (x,), _, _ = _run_host(ring_file, rate, 1, 1.5, callback=sine, mode=dm.MODE_REPLACE)
    y = x[int(0.6 * rate):, 0]
    win = np.blackman(len(y))
    spec = np.abs(np.fft.rfft(y * win)) ** 2
    f = np.fft.rfftfreq(len(y), 1 / rate)
    near = np.abs(f - tone) < 40
    thdn = 10 * np.log10(spec[~near].sum() / spec[near].sum())
    assert thdn < -60, thdn
    rms = np.sqrt(np.mean(y ** 2))
    assert abs(20 * np.log10(rms / (0.5 / np.sqrt(2)))) < 0.5   # level kept


@needs_host
def test_more_apps_than_slots(ring_file):
    """Past SLOTS apps the rest still get the mic (and the sounds, from no slot)."""
    outs, _, stats = _run_host(ring_file, 48000, 1, 1.0, instances=dm.SLOTS + 2)
    assert stats["apps"] == dm.SLOTS
    for x in outs:
        assert np.all(np.isfinite(x)) and np.abs(x[int(0.4 * 48000):, 0]).max() > 0.4


# ---------------------------------------------------------------------- the engine

def _native_pump_on(s, w, most_s=5.0):
    """Pump until the native mic pump has started: it waits while a device is being opened
    on the device thread (a slow one on a test runner), tried again a little later."""
    end = time.monotonic() + most_s
    while not s._nat_on and time.monotonic() < end:
        _publish(w, np.zeros((480, 2), np.float32))
        s.pump()
        time.sleep(0.01)
    assert s._nat_on


def _pump_until(s, w, block, done, most_s=5.0):
    """Pump `block` until done() (the native pump's own thread applies a change a few
    blocks later): at least 10 blocks, then until it shows or most_s passes."""
    end = time.monotonic() + most_s
    n = 0
    while n < 10 or (not done() and time.monotonic() < end):
        _publish(w, block)
        s.pump()
        n += 1
        if n >= 10:
            time.sleep(0.005)
    return done()


def _voice_sent(s, w, frames=4800):
    """Say 0.2 into the clean mic until `frames` of it are in what's sent (the native pump
    sends them from its own thread, when it gets to it): those, from half a block in."""
    at, voice = w.write_pos, np.full((480, 2), 0.2, np.float32)

    def sent():
        x = w.data[np.arange(at, w.write_pos) % dm.CAPACITY]
        on = np.flatnonzero(np.abs(x) > 0.05)
        return x[on[0] + 240:] if len(on) else x[:0]
    assert _pump_until(s, w, voice, lambda: len(sent()) >= frames), "your voice isn't sent"
    return sent()


def test_engine_runs_on_the_clean_mic(ring_file, monkeypatch):
    """Route "mic": the board's mic is the clean mic the effect hands over (the
    board's own mic stream carries its sounds by then, so it's ignored), and in
    replace mode the send mix carries the processed voice."""
    from engine.playback.engine import Engine
    monkeypatch.setattr(dm, "ring_path", lambda: ring_file)
    e = Engine()
    e.set_main_device(dm.DEVICE)
    s = e.main_stream
    try:
        assert e.main_direct and isinstance(s, dm.DirectMicStream)
        assert "main" not in e.errors and e.rates["main"] == dm.RATE
        s.stop()   # pump by hand from here
        s.active = True
        w = dm.RingWriter(ring_file)
        _native_pump_on(s, w)
        e.mic_vol = 0.5
        voice = np.full((480, 2), 0.2, np.float32)
        assert _pump_until(s, w, voice * 0, lambda: s.mic_live)
        for _ in range(10):
            e._cb_mic(np.full((480, 1), 0.9, np.float32), 480, None, None)   # ignored
        # the voice at mic volume, mono, and no hole in it
        assert np.allclose(_voice_sent(s, w), 0.1, atol=1e-3)
        assert abs(e.level_mic - 0.2) < 1e-6   # the clean mic, not the 0.9 block
        e.mic_muted = True   # (the pump's thread takes it, and the limiter looks ahead)
        assert _pump_until(s, w, voice, lambda: np.abs(
            w.data[w.write_pos - 480:w.write_pos]).max() < 1e-6)
        w.close()
    finally:
        e.shutdown()


@pytest.mark.parametrize("how", ["a check failed", "a start refused"])
def test_your_voice_is_back_after_the_native_pump_starts_again(ring_file, monkeypatch, how):
    """Its lane starts over with empty settings (mic volume 0): they weren't sent again
    unless one had changed, and others heard your sounds but never your voice."""
    from engine.playback.engine import Engine
    monkeypatch.setattr(dm, "ring_path", lambda: ring_file)
    monkeypatch.setattr("engine.mic.micring.NATIVE_RETRY_S", 0.05)
    e = Engine()
    e.mic_vol = 0.5
    e.set_main_device(dm.DEVICE)
    s = e.main_stream
    try:
        s.stop()   # pump by hand from here
        s.active = True
        w = dm.RingWriter(ring_file)
        where, name = ((e, "_native_ok") if how == "a check failed"
                       else (s._link().engine, "mic_start"))
        real, went = getattr(where, name), []

        def once(*a, **k):
            if not went:
                went.append(1)
                if name == "mic_start":
                    return -4
                raise MemoryError
            return real(*a, **k)
        if name == "_native_ok":
            _native_pump_on(s, w)
        monkeypatch.setattr(where, name, once)
        assert _pump_until(s, w, np.zeros((480, 2), np.float32), lambda: went)
        _native_pump_on(s, w)
        assert np.allclose(_voice_sent(s, w), 0.1, atol=1e-3)
        w.close()
    finally:
        e.shutdown()


def test_engine_add_mode_leaves_the_voice_to_the_effect(ring_file, monkeypatch):
    from engine.playback.engine import Engine
    monkeypatch.setattr(dm, "ring_path", lambda: ring_file)
    e = Engine()
    e.direct_mode = dm.MODE_ADD
    e.set_main_device(dm.DEVICE)
    s = e.main_stream
    try:
        s.stop()
        s.active = True
        w = dm.RingWriter(ring_file)
        _native_pump_on(s, w)
        e.mic_vol = 0.7

        def gain_is(g):   # (the pump's own thread writes the level)
            return _pump_until(s, w, np.full((480, 2), 0.2, np.float32),
                               lambda: abs(w.h[0]["mic_gain"] - g) < 1e-6)
        assert gain_is(0.7)                                # the effect keeps it, at 70%
        assert not (np.abs(w.data[:w.write_pos]) > 1e-6).any()   # no voice in the ring
        e.sending = False   # "Others hear" off: your plain voice still goes (mic_only)...
        assert gain_is(0.7)
        e.mic_enabled = False   # ...unless it isn't sent
        assert gain_is(0.0)
        w.close()
    finally:
        e.shutdown()


def test_engine_reports_a_missing_effect(tmp_path, monkeypatch):
    from engine.playback.engine import Engine
    monkeypatch.setattr(dm, "ring_path", lambda: tmp_path / "nope" / "ring2.bin")
    e = Engine()
    e.set_main_device(dm.DEVICE)
    assert e.main_stream is None and "attached" in e.errors["main"]


# ---------------------------------------------------------------------- set-up states

def test_new_users_go_straight_into_their_mic_old_settings_keep_the_cable(app_dir):
    from soundboard.sounds import library
    assert library.Config.load().route == "mic"   # no settings yet: a first start
    assert library.Config().route == "cable"
    # 1.9.1: settings on the cable move to the mic once; other routes stay put, and a
    # route picked after that move stays as picked
    assert library.Config.from_raw({"version": 4}).route == "mic"
    assert library.Config.from_raw({"version": 4, "route": "cable"}).route == "mic"
    assert library.Config.from_raw({"version": 4, "route": "device"}).route == "device"
    assert library.Config.from_raw({"version": 4, "route": "off"}).route == "off"
    moved = library.Config.from_raw({"version": 4, "route": "cable"})
    assert moved.mic_first
    moved.route = "cable"   # picked by hand afterwards
    assert library.Config.from_raw(moved.to_raw()).route == "cable"


@pytest.mark.parametrize("on, here, in_place, same, expected", [
    ([], True, True, True, "missing"),
    (["{b}"], True, True, True, "other"),
    (["{a}"], True, False, True, "wiped"),       # a driver update took it off
    (["{a}"], True, True, False, "outdated"),    # an older copy (still works)
    (["{a}"], True, True, True, "ready"),
    (["{a}"], False, True, True, "wiped"),       # its DLL deleted: repaired, not "fine"
    (["{a}"], None, True, True, "wiped"),        # its registration gone
])
@pytest.mark.parametrize("slot", [None, 7])
def test_status(monkeypatch, tmp_path, on, here, in_place, same, expected, slot):
    dll = tmp_path / "obmic-1.dll"
    if here:
        dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "installed_slot", lambda guid: slot)
    monkeypatch.setattr(dm, "installed_on", lambda: on)
    monkeypatch.setattr(dm, "endpoint_for", lambda name: "{a}")
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: in_place)
    monkeypatch.setattr(dm, "same_dll", lambda a, b: same)
    monkeypatch.setattr(dm, "registered_dll", lambda: None if here is None else dll)
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    dm.forget_status()
    assert dm.status("My mic") == expected
    assert dm.needs_repair(expected) == (expected == "wiped")
    assert dm.works(expected) == (expected in ("ready", "outdated"))


def test_a_mic_kept_in_the_stream_slot_isnt_outdated(monkeypatch):
    """Else the app keeps offering to update it, back to the slot that never ran there."""
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}"])
    monkeypatch.setattr(dm, "endpoint_for", lambda name: "{a}")
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: True)
    monkeypatch.setattr(dm, "same_dll", lambda a, b: True)
    monkeypatch.setattr(dm, "registered_dll", lambda: Path(__file__))
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    monkeypatch.setattr(dm, "installed_slot", lambda guid: dm.SFX)
    monkeypatch.setattr(dm, "stream_only", lambda guid: False)
    dm.forget_status()
    assert dm.status("My mic") == "outdated"
    monkeypatch.setattr(dm, "stream_only", lambda guid: True)
    dm.forget_status()
    assert dm.status("My mic") == "ready"


@pytest.mark.parametrize("slot, expected", [(5, "outdated"), (13, "outdated"), (1, "ready"),
                                            (7, "ready"), (15, "ready")])
def test_status_offers_the_move_out_of_the_stream_effect(monkeypatch, tmp_path, slot,
                                                         expected):
    """On in the stream effect (before the endpoint one), raw streams (Chrome, Edge,
    Discord Studio) skip it: the update that moves it is offered."""
    dll = tmp_path / "obmic-1.dll"
    dll.write_bytes(b"dll")
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}"])
    monkeypatch.setattr(dm, "endpoint_for", lambda name: "{a}")
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: True)
    monkeypatch.setattr(dm, "same_dll", lambda a, b: True)
    monkeypatch.setattr(dm, "registered_dll", lambda: dll)
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    monkeypatch.setattr(dm, "installed_slot", lambda guid: slot)
    dm.forget_status()
    assert dm.status("My mic") == expected
    assert dm.endpoint_wide() == (slot in (7, 15))


def test_a_gaming_headset_gets_it_in_the_endpoint_effect(fake_reg):
    _mic(fake_reg, MICS["a gaming headset (EFX + old LFX)"])
    dm._install_endpoint(GUID, None)
    fx = fake_reg.keys[FXKEY.lower()]
    state = fake_reg.keys[dm.ENDPOINTS_KEY.lower() + "\\" + GUID.lower()]
    assert fx[dm.FX % 7][0] == dm.CLSID and dm.FX % 1 not in fx
    assert state["Original"][0] == "{E}" and state["Slot"][0] == 7


def _read_from(reg, monkeypatch):
    """micstate's own reads of the registry, from `reg`."""
    from contextlib import nullcontext

    def open_key(_root, path, *a):
        if path.lower() not in reg.keys:
            raise FileNotFoundError(path)
        return nullcontext(reg.keys[path.lower()])
    monkeypatch.setattr(dm.winreg, "OpenKey", open_key)
    monkeypatch.setattr(dm.winreg, "QueryValueEx", lambda k, name: k[name] if name in k else
                        (_ for _ in ()).throw(FileNotFoundError(name)))


COMMUNICATIONS = "{98951333-B9CD-48B1-A0A3-FF40682D73F7}"   # what a voice chat's stream is
MEDIA = "{4780004E-7133-41D8-8C74-660DADD2C0EE}"            # ...and game chat's


def test_the_stream_slot_covers_voice_calls(fake_reg):
    """In the stream slot of a mic with no effects of its own, the effect was listed for the
    default kind of stream only: on a test PC's virtual mic Windows then left it out of
    every stream opened as a voice call or game chat, while the set-up said done."""
    dm._install_endpoint(GUID, "sfx")
    modes = fake_reg.keys[FXKEY.lower()][dm.MODES_KEY % 5][0]
    assert modes[0] == dm.MODE_DEFAULT and {COMMUNICATIONS, MEDIA} <= set(modes)
    dm._uninstall_endpoint(GUID)
    assert not fake_reg.mics().get(FXKEY.lower())


def test_a_drivers_own_list_of_streams_stays(fake_reg):
    """The driver's own stream effect runs inside this one: only where its driver says."""
    _mic(fake_reg, MICS["a stream effect"])
    dm._install_endpoint(GUID, "sfx")
    assert fake_reg.keys[FXKEY.lower()][dm.MODES_KEY % 5][0] == [dm.MODE_DEFAULT]


@pytest.mark.parametrize("mic, old, expected", [
    ("no effects at all", True, "outdated"), ("no effects at all", False, "ready"),
    ("a stream effect", True, "ready")])   # (the driver's own short list: nothing to update)
def test_a_mic_whose_voice_calls_skip_the_effect_gets_the_update(fake_reg, monkeypatch, mic,
                                                                 old, expected):
    """Set up by an older version in the stream slot: it said it worked, and voice chats
    got the plain mic. The update writes the whole list, once."""
    from engine.mic import micadmin
    if old:
        monkeypatch.setattr(micadmin, "STREAM_MODES", (dm.MODE_DEFAULT,), raising=False)
    _mic(fake_reg, MICS[mic])
    dm._install_endpoint(GUID, "sfx")
    _read_from(fake_reg, monkeypatch)
    monkeypatch.setattr(dm, "stream_only", lambda guid: True)
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: True)
    monkeypatch.setattr(dm, "same_dll", lambda a, b: True)
    monkeypatch.setattr(dm, "registered_dll", lambda: Path(__file__))
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    assert dm.status_on(GUID) == expected


@pytest.mark.parametrize("slot, pid", [(None, 7), ("sfx", 5)])
def test_a_mic_that_lost_its_list_of_streams_is_repaired(fake_reg, monkeypatch, slot, pid):
    """A virtual mic's list was taken out 40 minutes after the set-up, with the effect left
    in its slot: Windows stopped running it, and the app went on saying the mic was fine."""
    _mic(fake_reg, MICS["no effects at all"])
    dm._install_endpoint(GUID, slot)
    _read_from(fake_reg, monkeypatch)
    monkeypatch.setattr(dm, "stream_only", lambda guid: slot == "sfx")
    monkeypatch.setattr(dm, "same_dll", lambda a, b: True)
    monkeypatch.setattr(dm, "registered_dll", lambda: Path(__file__))
    monkeypatch.setattr(dm, "make_ring", lambda path=None: True)
    assert dm.status_on(GUID) == "ready"
    del fake_reg.keys[FXKEY.lower()][dm.MODES_KEY % pid]
    assert dm.status_on(GUID) == "wiped" and dm.needs_repair("wiped")
    dm._install_endpoint(GUID, slot)   # the repair puts it back
    assert dm.status_on(GUID) == "ready"


def test_a_mic_without_effects_gets_the_endpoint_modes(fake_reg):
    dm._install_endpoint(GUID, None)
    fx = fake_reg.keys[FXKEY.lower()]
    assert fx[dm.FX % 7][0] == dm.CLSID
    assert fx[dm.MODES_KEY % 7][0] == [dm.MODE_DEFAULT]
    dm._uninstall_endpoint(GUID)
    assert not fake_reg.mics()


def test_same_dll(tmp_path):
    a, b, c = tmp_path / "a.dll", tmp_path / "b.dll", tmp_path / "c.dll"
    a.write_bytes(b"one")
    b.write_bytes(b"one")
    c.write_bytes(b"two")
    assert dm.same_dll(a, b) and not dm.same_dll(a, c)
    assert not dm.same_dll(None, b) and not dm.same_dll(tmp_path / "gone.dll", b)
    assert dm.same_dll(a, tmp_path / "none-of-ours.dll")   # a build without one: fine


def _effect_dll(path, code: bytes, version=(1 << 16 | 10159, 60449 << 16)):
    """A stand-in for a built effect DLL: some code, and Windows' version block."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ" + code + struct.pack("<4I", 0xFEEF04BD, 0x10000, *version) + bytes(36))
    return path


def _put_on(folder, dll):
    """`dll` as the set-up leaves it: named after its bytes."""
    digest = hashlib.sha256(dll.read_bytes()).hexdigest()[:12]
    folder.mkdir(exist_ok=True)
    return Path(shutil.copy(dll, folder / f"obmic-{digest}.dll"))


def test_the_same_effect_from_another_compiler_is_this_apps_own(tmp_path):
    """2.16.0's effect was built by another compiler than 2.15.1's and 2.17.0's, from the
    same source: each update called it old and asked for one that does the same."""
    old = _put_on(tmp_path / "on", _effect_dll(tmp_path / "a" / "obmic.dll", b"gcc 16.1"))
    ours = _effect_dll(tmp_path / "b" / "obmic.dll", b"another gcc")
    assert dm.same_dll(old, ours)
    changed = _effect_dll(tmp_path / "c" / "obmic.dll", b"gcc 16.1", (1 << 16 | 7, 8 << 16))
    assert not dm.same_dll(old, changed)
    # damaged since it was put there (and shorter: micstate._digest knows a file by its size
    # and time, and this is written within one tick of Windows' file clock)
    old.write_bytes(old.read_bytes().replace(b"gcc", b"\0"))
    assert not dm.same_dll(old, ours)


@pytest.mark.parametrize("inputs, version, expected", [
    (1, (1 << 16 | 10159, 60449 << 16), "ready"),
    (2, (1 << 16 | 10159, 60449 << 16), "ready"),
    (0, (1 << 16 | 10159, 60449 << 16), "ready"),      # Windows doesn't say
    (4, (1 << 16 | 10159, 60449 << 16), "outdated"),   # it only hears the first two
    (2, (1 << 16 | 7, 8 << 16), "outdated")])          # an even older one
def test_only_a_mic_with_many_inputs_is_offered_the_new_effect(
        monkeypatch, tmp_path, one_mic, inputs, version, expected):  # noqa: F811
    """Everyone else's does the same as it is: no Windows prompt and sound dropout for it."""
    old = _put_on(tmp_path / "on", _effect_dll(tmp_path / "a" / "obmic.dll", b"old", version))
    ours = _effect_dll(tmp_path / "b" / "obmic.dll", b"new", (1 << 16 | 5, 6 << 16))
    monkeypatch.setattr(dm, "registered_dll", lambda: old)
    monkeypatch.setattr(dm, "bundled_dll", lambda: ours)
    fmt = struct.pack("<II2H2I2H", 0x41, 40, 0xFFFE, inputs, 48000, 0, 0, 32) + bytes(24)

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    monkeypatch.setattr(dm.micstate.winreg, "OpenKey", lambda *a, **k: Key())
    real = dm.micstate._value
    monkeypatch.setattr(dm.micstate, "_value", lambda k, name: (fmt if inputs else None)
                        if isinstance(k, Key) else real(k, name))
    assert dm.micstate.mic_inputs("{old}") == inputs
    monkeypatch.setattr(dm, "skips_calls", lambda guid: False)
    monkeypatch.setattr(dm, "never_starts_there", lambda guid: False)
    assert _again() == expected


def test_the_built_effect_says_which_source_its_from():
    if not DLL.is_file():
        pytest.skip("run tools/directmic/build_directmic.py")
    sys.path.insert(0, str(BUILD.parents[1] / "tools" / "directmic"))
    import build_directmic
    _one, a, b = map(int, build_directmic.effect_version().split("."))
    assert dm.source_version(DLL) == (1 << 16 | a, b << 16)


@pytest.mark.parametrize("version", [(1 << 16 | 10159, 60449 << 16), (1 << 16 | 7, 8 << 16)])
def test_a_moved_mic_is_repaired_by_the_helper_of_the_version_before(
        window, monkeypatch, tmp_path, one_mic, version):  # noqa: F811
    """Mic log 1500: updated from 2.16.0 to 2.17.0, then the headset came back under
    another id, without the effect. The helper 2.16.0 left didn't count, for its effect's
    bytes only: no repair by itself, a click and Windows' prompt instead. Nor after an
    update that did change the effect (`version`; logs 1419, 1437 and 1447)."""
    from engine.mic import michelper as mh
    w = window
    mics, _on = one_mic
    bundled = tmp_path / "bundled"
    monkeypatch.setattr(mh, "bundled_helper", lambda: bundled)
    monkeypatch.setattr(mh, "installed", lambda: True)
    monkeypatch.setattr(mh, "state", mh.HelperState())
    for folder, code, v in ((mh.helper_dir(), b"gcc 16.1", version),
                            (bundled, b"another gcc", (1 << 16 | 10159, 60449 << 16))):
        dll = _effect_dll(folder / "_internal" / "directmic" / "obmic.dll", code, v)
        (folder / mh.EXE_NAME).write_bytes(b"MZ")
        (folder / mh.STAMP).write_text(mh.make_stamp(dll))
        mh.write_manifest(folder)
    w.cfg.route, w.cfg.mic_device = "mic", "My mic"
    assert _again() == "ready"
    mics.append({**mics[0], "guid": "{new}"})
    mics[0].update(active=False, out=True)
    assert _again() == "wiped"
    mh.ready(via="test")
    threads = _no_threads(monkeypatch)
    w.statusctl._update_flow()
    _qt_run()
    assert [s[:3] for s in threads.setups()] == [("My mic", False, True)]   # auto


def test_uninstaller_asks_nothing_when_nothing_is_installed(monkeypatch):
    from engine.mic import michelper
    monkeypatch.setattr(dm, "anything_installed", lambda: False)
    monkeypatch.setattr(michelper, "leftover", lambda: False)   # no helper either
    assert dm.cli(["remove"]) == 0   # (_elevated would raise: the conftest guard)


def test_uninstaller_takes_it_off_the_mic(monkeypatch):
    from engine.mic import michelper
    asked = []
    monkeypatch.setattr(dm, "anything_installed", lambda: True)
    monkeypatch.setattr(dm, "_is_admin", lambda: False)
    monkeypatch.setattr(dm, "_elevated", lambda args, wait_s=90.0, **k: asked.append(args) or 0)
    monkeypatch.setattr(michelper, "leftover", lambda: False)
    assert dm.cli(["remove"]) == 0 and asked == [["remove-all"]]
    monkeypatch.setattr(dm, "_elevated", lambda args, wait_s=90.0, **k: None)   # turned down
    assert dm.cli(["remove"]) == 1


def test_uninstall_keeps_going_when_one_mic_wont_go_back(monkeypatch):
    """One mic that can't be put back (a locked value, say) mustn't strand the others,
    and mustn't unregister the effect out from under it: everything is left as it is
    for a later uninstall to finish."""
    tried, com = [], []
    other = "{22222222-3333-4444-5555-666666666666}"
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps=(): None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): True)
    monkeypatch.setattr(dm, "installed_on", lambda: [GUID, other])
    monkeypatch.setattr(dm, "_unregister_com", lambda: com.append("com"))

    def take(guid):
        tried.append(guid)
        if guid != GUID:
            raise OSError("the mic's registry is locked")
    monkeypatch.setattr(dm, "_uninstall_endpoint", take)
    assert dm.admin_uninstall() == 1
    assert tried == [GUID, other]   # the second mic was still tried
    assert com == []                # the effect wasn't unregistered while it's on a mic


def test_an_uninstall_with_nothing_installed_leaves_the_audio_alone(monkeypatch, tmp_path):
    """The app's uninstall after the effect came off (the helper still there, so the
    uninstaller runs remove-all): no mic, no registration, no files. Windows' audio
    isn't stopped for it: a restart cut everyone's sound and moved Sonar's devices
    (found on a real PC: Sonar's channels stayed stopped and it was ended)."""
    calls = []
    d = tmp_path / "MicPlugin"
    d.mkdir()
    monkeypatch.setattr(dm, "anything_installed", lambda: False)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): calls.append(start) or True)
    monkeypatch.setattr(dm, "_sonar_keep", lambda: calls.append("keep"))
    monkeypatch.setattr(dm, "_unregister_com", lambda: None)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    monkeypatch.setattr(dm, "_old_install_dirs", lambda: [])
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    monkeypatch.setattr(dm.winreg, "DeleteKey", lambda *a: None)
    assert dm.admin_uninstall() == 0
    assert calls == [] and not d.exists()   # the folder still goes, the audio untouched


def test_uninstall_removes_the_ring_folder(monkeypatch, tmp_path):
    """A clean uninstall takes the ring file with it, not just the mic and the keys."""
    d = tmp_path / "MicPlugin"
    d.mkdir()
    (d / "ring2.bin").write_bytes(b"x")
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)
    monkeypatch.setattr(dm, "_running_dependents", lambda: [])
    monkeypatch.setattr(dm, "_audio_comes_back", lambda deps=(): None)
    monkeypatch.setattr(dm, "_audio_service", lambda start, deps=(): True)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    monkeypatch.setattr(dm, "_unregister_com", lambda: None)
    monkeypatch.setattr(dm, "install_dir", lambda: tmp_path / "pf")
    monkeypatch.setattr(dm, "_old_install_dirs", lambda: [])
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    monkeypatch.setattr(dm.winreg, "DeleteKey", lambda *a: None)
    assert dm.admin_uninstall() == 0
    assert not d.exists()


def test_cli_refuses_odd_arguments():
    assert dm.cli(["install", "not-a-guid"]) == 2
    assert dm.cli(["install", "{00000000-0000-0000-0000-000000000000}", "efx"]) == 2
    assert dm.cli(["frobnicate"]) == 2


@pytest.mark.windows   # Windows' named mutex
def test_one_admin_step_at_a_time(monkeypatch):
    monkeypatch.setattr(dm, "_LOCK_NAME", "Local\\OnionBoardMicEffectTest")
    held = dm._admin_lock()
    assert held is not None
    other = []
    t = threading.Thread(target=lambda: other.append(dm._admin_lock()))
    t.start()
    t.join()
    assert other == [None]   # another copy is at it
    dm._release(held)
    t = threading.Thread(target=lambda: other.append(dm._admin_lock()))
    t.start()
    t.join()
    assert other[-1] is not None
    dm._release(other[-1])
    monkeypatch.setattr(dm, "_admin_lock", lambda: None)
    monkeypatch.setattr(dm, "LOCK_WAIT_S", 0.0)
    said = []
    monkeypatch.setattr("engine.mic.micadmin.event", said.append)
    assert dm.cli(["uninstall"]) == 4
    assert len(said) == 1 and said[0].startswith("another set-up still runs after 0 s")


def _older_step(monkeypatch, *, frozen, busy_s):
    """Another copy's step holds the lock: until the frozen audio engine is ended, or for
    `busy_s`. Returns the clock and what was done."""
    clock, did = [0.0], []

    def end_engine():
        did.append(("engine ended", clock[0]))
        return True

    def lock():
        over = bool(did) if frozen else clock[0] >= busy_s
        return "lock" if over else None
    monkeypatch.setattr(dm.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(dm.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(dm, "_admin_lock", lock)
    monkeypatch.setattr(dm, "_release", lambda h: None)
    monkeypatch.setattr(dm, "_end_stuck_engine", end_engine)
    monkeypatch.setattr(dm, "_service_states", lambda: {
        "AudioEndpointBuilder": "Running",
        "Audiosrv": "StopPending" if frozen and not did else "Running"})
    monkeypatch.setattr(dm, "_secure_start", lambda: None)
    monkeypatch.setattr(dm, "log_to", lambda path: None)
    monkeypatch.setattr("engine.mic.micadmin.event", lambda text: did.append(("event", text)))
    monkeypatch.setattr(dm, "admin_uninstall", lambda: did.append(("step", clock[0])) or 0)
    return clock, did


def test_a_step_hung_on_a_frozen_audio_engine_doesnt_refuse_the_next_one(monkeypatch):
    """2.16.0's mic helper hung in its audio stop and kept the lock; the update to 2.17.0
    came meanwhile, and its own set-up was refused twice at once (code 4), all sound off."""
    clock, did = _older_step(monkeypatch, frozen=True, busy_s=0)
    assert dm.cli(["uninstall"]) == 0
    assert [what for what, _ in did] == ["engine ended", "step"]
    assert dm.AUDIO_HUNG_S <= did[0][1] < dm.LOCK_WAIT_S


def test_a_step_still_at_work_is_waited_for_and_its_audio_left_alone(monkeypatch):
    clock, did = _older_step(monkeypatch, frozen=False, busy_s=60.0)
    assert dm.cli(["uninstall"]) == 0
    assert did == [("step", 60.0)]


def test_a_step_that_never_ends_is_refused_with_what_to_do(monkeypatch):
    clock, did = _older_step(monkeypatch, frozen=False, busy_s=1e9)
    assert dm.cli(["uninstall"]) == 4
    assert clock[0] == dm.LOCK_WAIT_S < 300.0   # (_elevated's limit for a silent step)
    assert [what for what, _ in did] == ["event"]
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(__file__))
    monkeypatch.setattr(dm, "blocking_app", lambda g: "")
    monkeypatch.setattr(dm, "blocking_driver", lambda g: "")
    monkeypatch.setattr(dm, "_elevated", lambda args, **k: 4)
    err = dm._install_on("{00000000-0000-0000-0000-000000000000}", clean=True, ask_windows=True)
    assert err == dm.stuck_half_way() + " (code 4)" and dm.fail_kind(err) == "code-4"


def test_a_data_folder_that_cant_be_made_safe_stops_the_admin_step(monkeypatch):
    ran = []
    monkeypatch.setattr(dm, "_admin_lock", lambda: "lock")
    monkeypatch.setattr(dm, "_release", lambda h: ran.append("released"))
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)

    def unsafe():
        raise PermissionError("not a plain folder")
    monkeypatch.setattr(dm, "secure_data_dirs", unsafe)
    monkeypatch.setattr(dm, "admin_uninstall", lambda: ran.append("uninstall") or 0)
    assert dm.cli(["uninstall"]) == 5 and ran == ["released"]


def test_an_admin_step_that_stops_before_its_log_says_why_in_the_event_log(monkeypatch):
    """Code 5: no log file is safe to write yet, so the mic log said only "no report from
    this step: none at all". The reason goes to Windows' event log under the effect's
    name (the mic log lists those): which part failed, its error, what came before."""
    from engine.mic import micadmin
    said = []
    monkeypatch.setattr(dm, "_admin_lock", lambda: "lock")
    monkeypatch.setattr(dm, "_release", lambda h: None)
    monkeypatch.setattr(micadmin, "event", said.append)
    monkeypatch.setattr(dm, "_enable_privileges", lambda *a: None)

    def unsafe():
        micadmin.log.warning("the data folder was made by S-1-5-21-1: replaced")
        raise PermissionError("couldn't remove mic-start.log (in use)")
    monkeypatch.setattr(dm, "secure_data_dirs", unsafe)
    assert dm.cli(["uninstall"]) == 5
    assert len(said) == 1 and said[0].startswith(dm.micdiag.ADMIN_START_FAILED)
    assert "safe: PermissionError: couldn't remove mic-start.log (in use)" in said[0]
    assert "was made by S-1-5-21-1: replaced" in said[0]

    def no_rights(*a):
        raise PermissionError("can't enable SeBackupPrivilege")
    monkeypatch.setattr(dm, "_enable_privileges", no_rights)
    said.clear()
    assert dm.cli(["uninstall"]) == 5
    assert "the backup privileges: PermissionError: can't enable SeBackupPrivilege" in said[0]


def test_the_mic_log_names_an_admin_step_that_couldnt_start(monkeypatch):
    from engine.mic import micdiag
    text = f"{micdiag.ADMIN_START_FAILED}: the backup privileges: PermissionError: no"
    monkeypatch.setattr(micdiag, "_events", lambda channel, query, count=200: (
        [{"id": 1, "time": "2026-11-11T01:02:03", "text": text}]
        if "Onion Board mic" in query else [], ""))
    lines, causes = micdiag.event_lines()
    assert "admin-start-failed" in causes and any(text in x for x in lines)


def test_a_cut_short_name_two_mics_share_picks_neither(monkeypatch):
    mics = [{"guid": "{a}", "name": "Microphone (USB Audio Device)", "active": True},
            {"guid": "{b}", "name": "Microphone (USB Audio Device 2)", "active": True},
            {"guid": "{c}", "name": "Headset Microphone (USB headset)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    assert dm.endpoint_for("Microphone (USB Audio Device)") == "{a}"   # exact wins
    assert dm.endpoint_for("Microphone (USB Audio") is None             # which one?
    assert dm.endpoint_for("Headset Microphone (USB") == "{c}"


def test_a_name_spaced_or_cased_differently_still_finds_the_mic(monkeypatch):
    mics = [{"guid": "{a}", "name": "Microphone  (USB Audio)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: None)
    assert dm.mic_lookup("microphone (usb audio)") == ("{a}", "")


def test_the_mic_the_engine_opened_is_the_one_set_up(monkeypatch):
    # the meter showed the mic working while the set-up said it wasn't plugged in:
    # the engine had opened it under a looser match than the set-up's
    mics = [{"guid": "{a}", "name": "Microphone (2- USB Audio)", "active": True},
            {"guid": "{b}", "name": "Line In (Realtek Audio)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: "Microphone (2- USB Audio)")
    assert dm.mic_lookup("USB Audio") == ("{a}", "")
    monkeypatch.setattr(dm, "_engine_name", lambda name: None)   # nothing opened: as before
    assert dm.mic_lookup("USB Audio") == (None, "gone")


def test_a_mic_moved_to_another_usb_port_is_still_found(monkeypatch):
    # Windows numbers it again there ("2- "): the set-up said it didn't know the mic
    # (no-mic-gone), with the mic plugged in and working
    mics = [{"guid": "{a}", "name": "Microphone (2- USB Audio)", "active": True},
            {"guid": "{b}", "name": "Line In (Realtek Audio)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: None)
    assert dm.mic_lookup("Microphone (USB Audio)") == ("{a}", "")
    mics[0]["name"] = "Microphone (USB Audio)"   # and back to the first port
    assert dm.mic_lookup("Microphone (3- USB Audio)") == ("{a}", "")
    # two of the same mic plugged in: either could be it, so neither
    mics.append({"guid": "{c}", "name": "Microphone (2- USB Audio)", "active": True})
    assert dm.mic_lookup("Microphone (4- USB Audio)")[0] is None


def test_a_mic_the_engine_cant_place_on_one_endpoint_isnt_guessed(monkeypatch):
    mics = [{"guid": "{a}", "name": "Microphone (USB Audio)", "active": True},
            {"guid": "{b}", "name": "Microphone (USB  Audio)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: "Microphone (USB Audio)")
    assert dm.mic_lookup("USB")[0] is None


# ---------------------------------------------------------------------- the data folder
# The admin step writes into %ProgramData%, where anyone signed in can make folders:
# it must never be steered through a link someone planted there.

def _junction(link, target):
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def _dacl(path) -> str:
    """The folder's access list as stored (GetFileSecurityW: the raw descriptor, not
    GetNamedSecurityInfo's version, which re-works it against the parent folder)."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL("advapi32")
    kernel = ctypes.WinDLL("kernel32")
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                                        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.c_void_p]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(8192)
    need = wintypes.DWORD()
    assert advapi.GetFileSecurityW(str(path), 4, buf, len(buf), ctypes.byref(need))
    text = ctypes.c_wchar_p()
    assert advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, 4,
                                                                       ctypes.byref(text), None)
    value = text.value
    kernel.LocalFree(text)
    return value


_TEST_SDDL = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;AU)"   # no owner: not admin


@pytest.mark.windows   # Windows' links and access lists
def test_a_planted_link_is_replaced_not_followed(tmp_path):
    victim = tmp_path / "Windows"
    victim.mkdir()
    (victim / "system.ini").write_text("keep")
    before = _dacl(victim)
    link = tmp_path / "MicPlugin"
    _junction(link, victim)
    dm._secure_dir(link, _TEST_SDDL)
    assert not dm._is_link(link) and link.is_dir() and not list(link.iterdir())
    assert (victim / "system.ini").read_text() == "keep" and _dacl(victim) == before


@pytest.mark.windows   # Windows' access lists
def test_the_folder_gets_exactly_its_access_and_nothing_inside_changes(tmp_path, monkeypatch):
    d = tmp_path / "MicPlugin"
    (d / "inside").mkdir(parents=True)
    monkeypatch.setattr(dm, "_handle_owner", lambda h: "S-1-5-32-544")   # the admin step's
    inside = _dacl(d / "inside")
    dm._secure_dir(d, _TEST_SDDL)
    assert _dacl(d) == _TEST_SDDL
    assert _dacl(d / "inside") == inside   # no walk through what's in it


def test_the_mic_folder_lets_users_write_files_but_not_swap_it():
    """MicPlugin: signed-in users and the audio engine make and change files, but can't
    delete or rename the folder itself, or make folders in it."""
    sddl = dm._MIC_SDDL
    for sid in ("AU", "LS", "WR"):
        assert f"(A;;{dm._FOLDER_WRITE};;;{sid})" in sddl
        assert f"(A;OICIIO;{dm._MODIFY};;;{sid})" in sddl
    rights = int(dm._FOLDER_WRITE, 16)
    assert rights & 0x2 and not rights & 0x4                  # files yes, subfolders no
    assert not rights & 0x10000 and not rights & 0x40         # no DELETE, no DELETE_CHILD
    assert dm._BASE_SDDL.startswith("O:BAD:P") and "AU" not in dm._BASE_SDDL


@pytest.mark.windows   # Windows' access lists
def test_the_admin_log_folder_drops_what_others_left(tmp_path, monkeypatch):
    base = tmp_path / "OnionBoard"
    (base / "MicPlugin").mkdir(parents=True)
    outside = tmp_path / "hosts"
    outside.write_text("keep")
    os.link(outside, base / "directmic-admin.log")        # a hard link to a system file
    _junction(base / "planted", tmp_path)
    (base / "mine.log").write_text("x")
    owners = {"mine.log": "S-1-5-32-544"}
    monkeypatch.setattr(dm, "_owner", lambda p: owners.get(p.name, "S-1-5-21-1-2-3-1001"))
    dm._clean_base(base)
    assert sorted(p.name for p in base.iterdir()) == ["MicPlugin", "mine.log"]
    assert outside.read_text() == "keep" and (tmp_path / "hosts").exists()


def test_the_admin_ring_never_writes_through_a_link(tmp_path, monkeypatch):
    d = tmp_path / "MicPlugin"
    d.mkdir()
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    monkeypatch.setattr(dm, "ring_path", lambda: d / "ring2.bin")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"keep")
    os.link(outside, d / "ring2.bin")
    dm._make_ring()
    assert dm.make_ring_ok(d / "ring2.bin")
    assert outside.read_bytes() == b"keep"
    assert not list(d.glob("*.tmp"))


@pytest.mark.windows   # Windows' junctions
def test_the_admin_ring_never_goes_through_a_folder_turned_into_a_link(tmp_path, monkeypatch):
    """Signed-in users may write in MicPlugin, so they can empty it and make it a junction
    (to a folder of theirs, or \\RPC Control and its symlinks): the admin step then made
    and deleted files wherever it pointed. Now it's made safe again first."""
    d, theirs = tmp_path / "MicPlugin", tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "ring.bin").write_text("keep")
    _junction(d, theirs)
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    monkeypatch.setattr(dm, "ring_path", lambda: d / "ring2.bin")
    secured = []

    def secure():
        secured.append(True)
        os.rmdir(d)   # (the link itself)
        d.mkdir()
    monkeypatch.setattr(dm, "secure_data_dirs", secure)
    dm._make_ring()
    assert secured and dm.make_ring_ok(d / "ring2.bin")
    assert sorted(p.name for p in theirs.iterdir()) == ["ring.bin"]   # nothing made or gone


@pytest.mark.windows   # Windows' junctions
def test_removing_a_folder_never_follows_a_link_in_it(tmp_path, monkeypatch):
    """A planted %ProgramData%\\OnionBoard junction (the cleanup tool) or one deep inside
    a folder: only the link goes, nothing behind it is removed or marked for removal."""
    victim = tmp_path / "victim"
    (victim / "deep").mkdir(parents=True)
    (victim / "deep" / "system.ini").write_text("keep")
    marked = []
    monkeypatch.setattr(dm, "_gone_at_restart", marked.append)
    top = tmp_path / "OnionBoard"
    _junction(top, victim)
    dm._remove(top)
    assert not os.path.lexists(top) and (victim / "deep" / "system.ini").exists()
    tree = tmp_path / "ours"
    (tree / "a").mkdir(parents=True)
    _junction(tree / "a" / "j", victim)
    (tree / "a" / "f.txt").write_text("x")
    dm._remove(tree)
    assert not tree.exists() and (victim / "deep" / "system.ini").exists() and not marked


@pytest.mark.windows   # Windows' access lists
def test_a_folder_someone_else_made_is_replaced_not_re_secured(tmp_path, monkeypatch):
    """%ProgramData%\\OnionBoard made by another account before the first set-up: a handle
    they opened then keeps its rights after the folder is re-secured in place. Their
    folder goes (with what's in it) and a new one is made."""
    d = tmp_path / "OnionBoard"
    (d / "x" / "y").mkdir(parents=True)
    monkeypatch.setattr(dm, "_handle_owner", lambda h: "S-1-5-21-1-2-3-1001")
    assert dm._secure_dir(d, _TEST_SDDL) == "S-1-5-21-1-2-3-1001"
    assert d.is_dir() and not list(d.iterdir()) and _dacl(d) == _TEST_SDDL


@pytest.mark.windows   # Windows' access lists
def test_a_folder_made_again_the_moment_it_goes_is_never_secured(tmp_path, monkeypatch):
    """Someone keeps the folder's name taken: each time theirs is removed they make it
    again before the step can. It's never secured in place (the handle they keep would
    still change it); after a few tries the step stops."""
    d = tmp_path / "OnionBoard"
    d.mkdir()
    before = _dacl(d)
    monkeypatch.setattr(dm, "_handle_owner", lambda h: "S-1-5-21-1-2-3-1001")
    removed = []

    def theirs_again(path):
        removed.append(path)
        os.rmdir(path)
        path.mkdir()   # (theirs: before the step's own create call)
    monkeypatch.setattr(dm, "_remove_entry", theirs_again)
    with pytest.raises(PermissionError):
        dm._secure_dir(d, _TEST_SDDL)
    assert len(removed) == dm._MAKE_TRIES and _dacl(d) == before


@pytest.mark.windows   # Windows' access lists
def test_a_folder_made_again_once_is_replaced_by_one_made_safe(tmp_path, monkeypatch):
    """They win once, then the step makes it itself, with its access in the create call;
    an admins' folder already there is read on its handle, not by its path again."""
    d = tmp_path / "OnionBoard"
    d.mkdir()
    owners = ["S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-1001"]
    monkeypatch.setattr(dm, "_handle_owner", lambda h: owners.pop(0))
    real_remove = dm._remove_entry
    raced = []

    def theirs_once(path):
        real_remove(path)
        if not raced:
            raced.append(True)
            path.mkdir()
    monkeypatch.setattr(dm, "_remove_entry", theirs_once)
    assert dm._secure_dir(d, _TEST_SDDL) == "S-1-5-21-1-2-3-1001"
    assert raced and not owners and _dacl(d) == _TEST_SDDL
    asked = []
    monkeypatch.setattr(dm, "_handle_owner", lambda h: asked.append(h) or "S-1-5-32-544")
    monkeypatch.setattr(dm, "_owner", lambda p: pytest.fail("looked up by path"))
    assert dm._secure_dir(d, _TEST_SDDL) == "S-1-5-32-544" and asked   # kept: admins'


@pytest.mark.windows
def test_a_new_folder_is_never_made_without_its_access(tmp_path, monkeypatch):
    """A create call that fails for any reason but "it's there" stops: never a plain
    folder with what it would inherit from %ProgramData% until it's set."""
    with pytest.raises(OSError):
        dm._make_dir(tmp_path / "no" / "such" / "parent", _TEST_SDDL)
    assert not (tmp_path / "no").exists()
    assert dm._make_dir(tmp_path / "x", _TEST_SDDL) is True
    assert dm._make_dir(tmp_path / "x", _TEST_SDDL) is False
    assert _dacl(tmp_path / "x") == _TEST_SDDL


def test_the_effects_log_is_read_from_its_tail_only(tmp_path, monkeypatch):
    """The log is in the users' folder: a huge one is read only APO_LOG_READ bytes from
    its end, a shorter one than the mark (started again) from its start."""
    d = tmp_path / "MicPlugin"
    d.mkdir()
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    log = d / dm.APO_LOG
    log.write_bytes(b"x" * (dm.APO_LOG_READ * 3) + b"pid 1: Initialize: endpoint {g}\n")
    text = dm._effect_started(0)
    assert len(text) == dm.APO_LOG_READ and text.endswith("initialize: endpoint {g}\n")
    log.write_bytes(b"pid 1: started again\n")
    assert dm._effect_started(10 ** 6) == "pid 1: started again\n"
    assert dm._effect_started(7) == "started again\n"
    log.unlink()
    assert dm._effect_started(0) == ""


@pytest.mark.windows   # Windows' hard links
def test_the_effects_log_is_never_read_through_a_second_name(tmp_path, monkeypatch):
    d = tmp_path / "MicPlugin"
    d.mkdir()
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    secret = tmp_path / "secret.txt"
    secret.write_text("initialize: endpoint {g}")
    os.link(secret, d / dm.APO_LOG)
    assert dm._effect_started(0) == ""


def test_the_ring_is_made_under_a_name_nobody_can_guess(tmp_path, monkeypatch):
    """The folder is the users': a name they could work out ahead (the pid and the
    clock) could be taken first. A random one, and one taken anyway is tried again."""
    d = tmp_path / "MicPlugin"
    d.mkdir()
    monkeypatch.setattr(dm, "data_dir", lambda: d)
    monkeypatch.setattr(dm, "ring_path", lambda: d / "ring2.bin")
    names = []
    real = dm.safefs.Folder.write_new

    def write_new(self, name, data):
        names.append(name)
        if len(names) == 1:
            raise FileExistsError(name)   # theirs
        return real(self, name, data)
    monkeypatch.setattr(dm.safefs.Folder, "write_new", write_new)
    dm._make_ring()
    assert dm.make_ring_ok(d / "ring2.bin") and len(names) == 2 and names[0] != names[1]
    assert all(len(n) == len("ring2.") + 32 + len(".tmp") for n in names)
    assert not list(d.glob("*.tmp"))


def test_the_mic_folders_come_from_windows_not_the_environment(monkeypatch, tmp_path):
    """The admin step and the helper run with the asking account's environment: a
    %ProgramData% or %ProgramFiles% of theirs must not move where they write."""
    from engine.mic import micbase
    monkeypatch.setenv("ProgramData", str(tmp_path))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    for p in (micbase.program_data(), micbase.program_files()):   # (the tests' guard
        assert tmp_path not in p.parents and p != tmp_path       # moves data_dir)
    assert micbase.program_data().name.lower() == "programdata"


def test_asking_for_the_mic_folders_again_makes_nothing_new():
    """The mic effect's status asks for these every few seconds: each ask made two
    WinDLLs (a function class each), garbage that piled up between full collections."""
    import ctypes
    import gc
    import sys

    from engine.mic import micbase
    if sys.platform != "win32":
        pytest.skip("Windows only")

    def dlls():
        return sum(isinstance(o, ctypes.CDLL) for o in gc.get_objects())
    micbase.program_data()
    was = gc.isenabled()
    gc.disable()
    try:
        before = dlls()
        for _ in range(50):
            micbase.program_data()
            micbase.program_files()
        assert dlls() == before
    finally:
        if was:
            gc.enable()


def test_the_admin_copy_turns_on_the_redirection_guard(monkeypatch):
    guarded = []
    monkeypatch.setattr(dm.safefs, "guard", lambda: guarded.append(True))
    monkeypatch.setattr(dm, "_admin_lock", lambda: None)
    monkeypatch.setattr(dm, "LOCK_WAIT_S", 0.0)
    monkeypatch.setattr("engine.mic.micadmin.event", lambda text: None)
    assert dm.cli(["uninstall"]) == 4 and guarded
    guarded.clear()
    assert dm.cli(["frobnicate"]) == 2 and not guarded   # (not the admin copy's work)


def test_the_silent_mics_note_is_kept_where_only_admins_write(tmp_path):
    """MicPlugin is the users' folder: the note's name there could be a link that SYSTEM
    then wrote or deleted through."""
    dm.data_dir().mkdir(parents=True, exist_ok=True)
    dm._remember_silent([GUID])
    assert (dm.data_dir().parent / dm.LEFT_SILENT).exists()
    assert not (dm.data_dir() / dm.LEFT_SILENT).exists()
    assert dm._left_silent() == {GUID.lower()}
    dm._remember_silent([])
    assert not (dm.data_dir().parent / dm.LEFT_SILENT).exists()


def test_who_is_listening_looks_at_the_mic_itself(window, monkeypatch):  # noqa: F811
    """The simple sound modes find Discord / the game by who records the voice
    device: with straight into my mic that's the real mic, not the cable."""
    w = window
    w.cfg.route = "mic"
    w.cfg.mic_device = "Microphone (Test Headset)"
    monkeypatch.setattr(w.engine, "direct_stream", lambda: object())
    from engine.playback import engine as eng
    monkeypatch.setattr(eng, "virtual_pairs", lambda: [])
    assert w.appsetctl._heard_device() == ("Microphone (Test Headset)",)
    monkeypatch.setattr(eng, "virtual_pairs",   # (no real cable needed: CI has none)
                        lambda: [("CABLE Input (VB-Audio Virtual Cable)",
                                  "CABLE Output (VB-Audio Virtual Cable)")])
    # an app on the cable hears nothing of the board here, so it doesn't count
    assert w.appsetctl._heard_device() == ("Microphone (Test Headset)",)
    monkeypatch.setattr(w.engine, "direct_stream", lambda: None)
    assert w.appsetctl._heard_device() is None   # not sending into it: nobody hears the board there
    w.cfg.route = "cable"
    monkeypatch.setattr(dm, "status", lambda name=None: "missing")
    assert w.appsetctl._heard_device() != "Microphone (Test Headset)"


def test_listeners_look_at_every_device_given():
    from engine.mic import voicesdk

    class A:
        def __init__(self, exe):
            self.exe, self.path, self.name = exe, "", exe
    seen = {"Mic": [A("Discord.exe")], "CABLE Output": [A("chrome.exe")]}
    lis = voicesdk.Listeners(lister=lambda d: seen.get(d, []), scanner=lambda p: None)
    both = lis.look(("Mic", "CABLE Output"))
    assert both == (voicesdk.VOICE_APPS["discord.exe"], voicesdk.VOICE_APPS["chrome.exe"])
    assert lis.look("Mic") == lis.look(("Mic",)) == (voicesdk.VOICE_APPS["discord.exe"],)


# ---------------------------------------------------------------------- 1.9.1: mic first

CABLE_IN = "CABLE Input (VB-Audio Virtual Cable)"


def _routes(w, monkeypatch, state, cables=(CABLE_IN,)):
    from engine.playback import engine as eng
    monkeypatch.setattr(dm, "status", lambda name=None: state)
    monkeypatch.setattr(eng, "virtual_outputs", lambda: list(cables))
    w.cfg.route = "mic"
    w.cfg.main_device = None
    w.cfg.mon_device = "Headphones"
    w.cfg.mic_device = w.cfg.mic_device or "Microphone"   # (none) is its own card state


@pytest.mark.parametrize("state", ["missing", "wiped", "other"])
def test_nobody_goes_silent_before_the_mic_is_set_up(window, monkeypatch, state):  # noqa: F811
    """On the mic route but not (yet) on the mic: what others hear goes through the
    cable meanwhile, so a voice app set to it still hears you."""
    w = window
    _routes(w, monkeypatch, state)
    assert w.routectl._main_name() == CABLE_IN
    _routes(w, monkeypatch, state, cables=())
    assert w.routectl._main_name() is None   # no cable either: nothing to send into
    w.cfg.main_device = CABLE_IN   # one picked once, not installed now: still nothing
    assert w.routectl._main_name() is None
    assert w.routectl._cable_out() is None


def test_a_mixer_is_no_spare_cable(window, monkeypatch):  # noqa: F811
    """Not on the mic yet, no cable, but Voicemeeter: its inputs are someone's mixer
    strips, so nothing goes into one unasked. A real cable next to it still stands in."""
    w = window
    vm = "Voicemeeter In 4 (VB-Audio Voicemeeter VAIO)"
    _routes(w, monkeypatch, "missing", cables=(vm,))
    assert w.routectl._main_name() is None
    _routes(w, monkeypatch, "missing", cables=(vm, CABLE_IN))
    assert w.routectl._main_name() == CABLE_IN
    w.cfg.route = "cable"          # picked by hand: Virtual cable still uses it
    w.cfg.main_device = vm
    monkeypatch.setattr(w.routectl, "_cable_out", lambda: vm)
    assert w.routectl._main_name() == vm


def test_sounds_follow_the_mic_effect_once_it_works(window, monkeypatch):  # noqa: F811
    """The effect started working after the app opened what others hear on the cable
    (Windows loaded it late): the next check switches to it, no restart needed. And
    back to the cable if Windows takes it off."""
    from engine.mic import micring
    w = window
    runs = [False]
    monkeypatch.setattr(micring, "effect_ran_lately", lambda *a, **k: runs[0])
    _routes(w, monkeypatch, "missing")
    opened = []
    monkeypatch.setattr(w.engine, "set_main_device",
                        lambda name: (opened.append(name), w.engine.names.update(main=name)))
    monkeypatch.setattr(w.devctl, "_device_job", lambda plan, then=None: then(plan()()))
    monkeypatch.setattr(w.micctl, "_cable_ends", lambda *_a: None)
    w.engine.names["main"] = CABLE_IN
    w.micctl._follow_mic_effect()
    assert opened == []   # nothing changed: nothing reopened
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    runs[0] = True
    w.micctl._follow_mic_effect()
    assert opened == [dm.DEVICE]
    w.micctl._follow_mic_effect()
    assert opened == [dm.DEVICE]   # only once
    monkeypatch.setattr(dm, "status", lambda name=None: "wiped")
    w.micctl._follow_mic_effect()
    assert opened == [dm.DEVICE, CABLE_IN]
    w._attaching = True   # being set up: set_route applies it when it's on
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    w.micctl._follow_mic_effect()
    assert opened == [dm.DEVICE, CABLE_IN]
    w._attaching = False


@pytest.mark.parametrize("state", ["ready", "missing", "wiped"])
def test_on_the_mic_the_setup_tab_never_talks_about_the_cable(window, monkeypatch, state):  # noqa: F811
    """Straight into the mic is the way: working or not set up yet, the Setup tab
    doesn't say the cable is in use, or tell anyone to pick one. The cable comes up
    only as the "Use the virtual cable instead" fallback button."""
    w = window
    _routes(w, monkeypatch, state)
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.statusctl._update_status()
        for lbl in (w.mic_line, w.mic_reason, w.setup_hint, w.how_title, w.pill):
            assert "cable" not in lbl.text().lower(), lbl.text()
    finally:
        w.engine.main_stream = None


@pytest.mark.parametrize("state, dead", [("ready", True), ("wiped", True),
                                         ("missing", False), ("other", False)])
def test_effect_not_running_check_reads_no_registry(window, monkeypatch, state, dead):  # noqa: F811
    """Checked every second on the UI thread: it uses the cached status instead of
    walking the registry's recording devices each time."""
    w = window
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: state)

    def registry(*_a):
        raise AssertionError("walked the registry on the UI thread")
    monkeypatch.setattr(dm, "endpoint_for", registry)
    monkeypatch.setattr(dm, "installed_on", registry)
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    assert w.micctl._direct_not_running() is dead


def test_an_older_mic_part_asks_for_the_update(window, monkeypatch):  # noqa: F811
    """Sounds in the mic with an older mic part: it still counts as connected, but the
    tab says the part needs updating (an old part may not reach every app), with one
    Update now button, never "nothing to set" or "optional"."""
    w = window
    _routes(w, monkeypatch, "outdated", cables=())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.statusctl._update_status()
        assert w.statusctl.setup_state == "ok"
        assert w.mic_reason.isHidden()
        assert not w.mic_update_note.isHidden()
        assert "Update your mic part" in w.mic_update_text.text()
        assert "Optional" not in w.mic_update_text.text()
        assert w.btn_install.isHidden() and w.btn_micupdate.objectName() == "primary"
        _routes(w, monkeypatch, "ready", cables=())
        w.statusctl._update_flow()
        assert w.mic_update_note.isHidden()
        # working: one quiet line, no step and no button
        assert "Your sounds go into your mic" in w.mic_line.text()
        assert w.mic_reason.isHidden() and w.btn_install.isHidden()
    finally:
        w.engine.main_stream = None


@pytest.mark.parametrize("state", ["ready", "outdated"])
def test_on_the_mic_the_cable_gets_nothing(window, monkeypatch, state):  # noqa: F811
    """Driver said "your sounds go into your mic" while CABLE Output kept playing them, after
    Driver -> Virtual cable -> Driver and on every start with a cable installed."""
    w = window
    _routes(w, monkeypatch, state)
    e = w.engine
    opened = []
    monkeypatch.setattr(type(e), "set_main_device",
                        lambda self, name: (opened.append(name),
                                            self.names.__setitem__("main", name)))
    monkeypatch.setattr(type(e), "set_copy_devices",
                        lambda self, names: opened.extend(names))
    monkeypatch.setattr(type(e), "set_obs_device", lambda self, name: opened.append(name))
    assert w.routectl._main_name() == dm.DEVICE   # (an older copy of the effect still works)
    w.routectl.set_route("cable")
    devices_done(w)
    assert opened[-1] == CABLE_IN                 # on the cable: it gets the sounds
    del opened[:]
    w.routectl.set_route("mic", attached=True)
    devices_done(w)
    assert opened and CABLE_IN not in opened and opened[0] == dm.DEVICE
    assert CABLE_IN not in w.routectl.sending_to()
    assert CABLE_IN not in w.devctl._device_plan().values()   # ...nor on the next start


def test_also_play_on_can_still_pick_the_cable_on_the_mic(window, monkeypatch):  # noqa: F811
    """Picked by hand, the cable is one more device to copy to: it isn't taken any more."""
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.also_send = [CABLE_IN]
    assert w.routectl._copy_names() == [CABLE_IN]
    assert w.routectl._obs_name(CABLE_IN) == CABLE_IN


@pytest.mark.parametrize("cables", [(CABLE_IN,), ()])
def test_saying_no_to_windows_keeps_the_mic_on_offer(window, monkeypatch, cables):  # noqa: F811
    """The admin prompt turned down: the route stays on the mic (one click still on
    offer, the card saying why), and the cable, if there is one, carries the sounds
    meanwhile. No error box: a No isn't an error."""
    w = window
    _routes(w, monkeypatch, "missing", cables)
    w.micctl._mic_attached("My mic", "Windows' admin prompt was turned down (or didn't finish).")
    assert w.cfg.route == "mic" and w.routectl._main_name() == (cables[0] if cables else None)
    assert not [t for t in toast.shown(w) if t.kind == "error"]
    assert "You clicked <b>No</b>" in w.mic_reason.text()
    assert "cable" not in w.mic_reason.text().lower()   # the mic is the way
    assert w.btn_install.text() == "Put my sounds straight into my mic"
    assert "mic" in w.pill.accessibleName().lower()


def test_an_unfinished_prompt_isnt_called_a_no(window, monkeypatch):  # noqa: F811
    """The admin step didn't finish (the prompt left open for minutes, or a PC that
    won't start it): nobody clicked No, so the card mustn't say so. It's an error box,
    and the one click stays on offer."""
    w = window
    _routes(w, monkeypatch, "missing")
    told = []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append(a))
    w.micctl._mic_attached("My mic", dm.unfinished())
    assert not w.micctl._declined and "You clicked" not in w.mic_reason.text()
    assert told and "didn't finish" in told[0][1]
    assert w.btn_install.text() == "Put my sounds straight into my mic"


@pytest.mark.parametrize("auto,code,counted", [
    (False, dm.NO_ANSWER, "mic-effect-failed-unanswered"),
    (False, 6, "mic-effect-failed-code-6"),
    (True, None, "mic-effect-fix-failed-no-helper"),
    (True, dm.MIC_SILENT, None),   # on the mic, the mic itself silent: not a failure
    (False, None, None)])   # a No: counted as said-no only
def test_why_a_set_up_failed_is_counted_as_its_word(window, monkeypatch, auto, code,  # noqa: F811
                                                    counted):
    """The worker's install() result carries the word; the window counts it for a click
    and for the fix-by-itself (the signal in between hands over a plain str)."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage, "_used", set())
    monkeypatch.setattr(w, "tell", lambda *a, **k: None)
    monkeypatch.setattr(dm, "endpoint_for", lambda name: GUID)
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: code)
    w.micctl._autofixing = auto
    # the worker and its answer, here
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic", auto=auto))
    words = {k for k in usage._used if k.startswith("mic-effect-") and "failed-" in k}
    assert words == ({counted} if counted else set())
    assert not w.micctl._mic_fail_kind   # used once


def test_a_set_up_that_raised_counts_where_and_offers_the_cable(window, monkeypatch,  # noqa: F811
                                                                  tmp_path):
    """Exit code 1 (only Windows 10 PCs so far, the same failure on every try): where in
    the admin step and what Windows said are counted from its log, and the error card
    has the cable one click away (new users who only got "Try again" uninstalled)."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage, "_used", set())
    told = []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append(k))
    monkeypatch.setattr(dm, "endpoint_for", lambda name: GUID)
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: 1)
    monkeypatch.setattr(dm, "raised_why", lambda: ("mic-settings", "denied", "err-5"))
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic"))
    assert {"mic-effect-failed-code-1", "mic-effect-code-1-at-mic-settings",
            "mic-effect-code-1-denied", "mic-effect-code-1-err-5"} <= usage._used
    (kw,) = told
    assert kw["action"][0] == "Use the cable"
    assert w.micctl._raised is None   # used once
    # exit code 6: which of Windows' audio services wouldn't stop
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: 6)
    monkeypatch.setattr(dm, "stuck_why", lambda: "builder")
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic"))
    assert {"mic-effect-failed-code-6", "mic-effect-code-6-builder"} <= usage._used
    # exit code 8: what the effect's own log showed instead
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.EFFECT_NOT_STARTED)
    monkeypatch.setattr(dm, "unstarted_why", lambda: "silent")
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic"))
    assert {"mic-effect-failed-code-8", "mic-effect-code-8-silent"} <= usage._used
    assert all(name in usage.FEATURES for name in usage._used)



def test_a_security_app_refusing_the_registration_says_so(window, monkeypatch):  # noqa: F811
    """Exit code 1 at "register", denied: the elevated step made the effect's own key but
    writing its file into it was refused (every report, every version: an antivirus
    guarding Windows' list of programs). The card says a security app blocked it, with
    the cable one click away, not "Installing failed (code 1)"; still counted once."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage, "_used", set())
    told = []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append((a, k)))
    monkeypatch.setattr(dm, "endpoint_for", lambda name: GUID)
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: 1)
    reads = []
    monkeypatch.setattr(dm, "raised_why", lambda: reads.append(1) or ("register", "denied",
                                                                      "err-5"))
    monkeypatch.setattr(dm, "_has_360", lambda: False)
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic"))
    ((args, kw),) = told
    assert args[1].startswith(dm.security_app_blocks())
    assert "Installing failed" not in args[1]
    assert kw["action"][0] == "Use the cable"
    assert {"mic-effect-failed-code-1", "mic-effect-code-1-at-register",
            "mic-effect-code-1-denied", "mic-effect-code-1-err-5"} <= usage._used
    assert reads == [1]   # read (and counted) once
    assert dm.last_raised() is None   # used once
    # raised anywhere else: the plain "Installing failed" as before
    told.clear()
    monkeypatch.setattr(dm, "raised_why", lambda: ("register", "in-use", "err-32"))
    w.micctl._mic_attached(*w.micctl._attach_mic_work("My mic"))
    ((args, kw),) = told
    assert "(code 1)" in args[1] and dm.security_app_blocks() not in args[1]


def test_360_total_security_is_named_when_it_blocks_the_set_up(monkeypatch, tmp_path):
    """Every PC refused at "register" that listed its security apps had 360 Total Security,
    often beside another antivirus: the message names the one to look in."""
    from engine.mic import micdiag
    monkeypatch.setattr(dm, "endpoint_for", lambda name: GUID)
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: 1)
    monkeypatch.setattr(dm, "raised_why", lambda: ("register", "denied", "err-5"))
    report = tmp_path / "step.log"
    monkeypatch.setattr(micdiag, "report_path", lambda: report)
    asked = []
    monkeypatch.setattr(micdiag, "protection_lines", lambda: asked.append(1) or live)
    live = ["antivirus: Windows Defender state 1"]
    assert dm.install("My mic").startswith(dm.security_app_blocks())   # no report yet
    report.write_text("+ 1.00s antivirus list: TimeoutExpired", "utf-8")
    live = ["antivirus: Norton 360 for Gamers state 1"]                # (not that one)
    assert dm.install("My mic").startswith(dm.security_app_blocks())
    live = ["antivirus: Kaspersky state 1", "antivirus: 360 Total Security state 1"]
    err = dm.install("My mic")
    assert err.startswith("360 Total Security stopped") and err.kind == "code-1"
    asked.clear()
    report.write_text("+ 1.00s antivirus: 360 Total Security state 1", "utf-8")
    assert dm.install("My mic") == err and not asked   # the step's own report was enough


def _fake_shell(monkeypatch, started: bool, error: int = 0, wait: int = 0, code: int = 0):
    """run_elevated's Windows calls: ShellExecuteExW `started` (else failing with
    `error`), WaitForSingleObject giving `wait`, the exit code `code`."""
    class Fn:
        argtypes = restype = None

        def __init__(self, f):
            self.f = f

        def __call__(self, *a):
            return self.f(*a)

    def shell(info):
        if started:
            info._obj.hProcess = 1234   # (byref: the struct is ._obj)
        return int(started)

    def exit_code(h, out):
        out._obj.value = code
        return 1

    class Lib:
        ShellExecuteExW = Fn(shell)
        WaitForSingleObject = Fn(lambda h, ms: wait)
        GetExitCodeProcess = Fn(exit_code)
        CloseHandle = Fn(lambda h: 1)
    monkeypatch.setattr(dm.ctypes, "WinDLL", lambda name, use_last_error=False: Lib())
    monkeypatch.setattr(dm.ctypes, "get_last_error", lambda: error)


def test_run_elevated_can_ask_for_the_real_error(monkeypatch):
    """With Windows' own error box, a program that can't start reads as a No once the box
    is closed (1223); SEE_MASK_FLAG_NO_UI gives its error instead."""
    masks = []
    _fake_shell(monkeypatch, started=False, error=2)
    lib = dm.ctypes.WinDLL("shell32")
    lib.ShellExecuteExW.f = lambda info: masks.append(info._obj.fMask) or 0
    monkeypatch.setattr(dm.ctypes, "WinDLL", lambda name, use_last_error=False: lib)
    assert dm.run_elevated("x.exe", "", own_box=False) == dm.NOT_STARTED
    dm.run_elevated("x.exe", "")
    assert masks == [0x440, 0x40]


def test_run_elevated_tells_a_no_from_no_answer(monkeypatch):
    _fake_shell(monkeypatch, started=False, error=1223)   # ERROR_CANCELLED: a No
    assert dm.run_elevated("x.exe", "") is None
    _fake_shell(monkeypatch, started=False, error=5)      # admin rights denied outright
    assert dm.run_elevated("x.exe", "") == dm.NOT_STARTED
    _fake_shell(monkeypatch, started=True, wait=0x102)    # WAIT_TIMEOUT, no log at all
    assert dm.run_elevated("x.exe", "", wait_s=0.01) == dm.NO_ANSWER
    _fake_shell(monkeypatch, started=True, wait=0, code=7)
    assert dm.run_elevated("x.exe", "", wait_s=0.01) == 7


def test_run_elevated_tells_a_stuck_step_from_an_unanswered_prompt(monkeypatch, tmp_path):
    log_file = tmp_path / "directmic-admin.log"
    _fake_shell(monkeypatch, started=True, wait=0x102)
    assert dm.run_elevated("x.exe", "", wait_s=0.01, progress=log_file) == dm.NO_ANSWER
    marks = iter([None])   # nothing before it ran; its log written once it started
    monkeypatch.setattr(dm, "_file_mark", lambda p: next(marks, (5, 1)))
    assert dm.run_elevated("x.exe", "", wait_s=0.01, progress=log_file) == dm.UNFINISHED


@pytest.mark.parametrize("code", dm.UNFINISHED_CODES)
def test_install_says_what_happened_to_the_prompt(monkeypatch, code):
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: None)
    assert dm.install_on(GUID) == dm.declined()
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: code)
    # one that had started was let through: never "If its prompt is still open"
    if code == dm.NOT_STARTED:   # (its own words: the tests below)
        assert dm.uninstall() == dm.not_started() == dm.cleanup(GUID)
        return
    said = dm.stuck_half_way() if code == dm.UNFINISHED else dm.unfinished()
    assert dm.install_on(GUID) == said
    assert dm.uninstall() == said and dm.cleanup(GUID) == said


@pytest.mark.parametrize("error,smart,says", [
    (4551, True, "smart_app_stopped"), (4559, True, "smart_app_stopped"),
    (4551, False, "security_app_blocks"),   # (another App Control policy)
    (225, True, "security_app_blocks"), (1260, False, "security_app_blocks"),
    (2, True, "start_failed"), (1058, False, "start_failed"), (0, False, "start_failed")])
def test_a_set_up_windows_wont_start_says_what_stopped_it(monkeypatch, tmp_path, error, smart,
                                                          says):
    """A set-up whose admin step Windows refused to start said "If its prompt is still open,
    answer it" with no prompt open, and Windows' error number was lost. Now the number is
    kept, counted and said, with what blocks it when the number tells."""
    from soundboard.core.reports import usage
    from soundboard.online.services import micreport
    from engine.mic import micdiag, michelper
    counted = []
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: smart)
    monkeypatch.setattr(dm, "_via_helper", lambda *a, **k: None)
    monkeypatch.setattr(dm, "_helper_check", lambda *a: True)
    monkeypatch.setattr(michelper, "for_user", lambda args: [])
    monkeypatch.setattr(dm, "START_AGAIN_S", 0)
    monkeypatch.setattr(dm, "_elevated", _REAL_ELEVATED)   # (on _fake_shell: nothing runs)
    _fake_shell(monkeypatch, started=False, error=error)
    err = dm.install_on(GUID)
    said = getattr(dm, says)()
    assert err.kind == "no-start" and err.startswith(said) and f"(error {error})" in err
    assert ("mic-code", "no-start", f"err-{error}") in counted
    # tried twice, unless the second try can only go the same way
    assert (("mic-code", "no-start-first", f"err-{error}") in counted) == \
        (error not in (2, 225, 1260))
    assert str(error) in dm.uninstall()
    # the log it sends names it too, first thing
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "none.log")
    monkeypatch.setattr(micdiag, "snapshot", lambda g: ["verdict: settings-lost"])
    monkeypatch.setattr(micreport, "refusals", lambda: ["its service: DISABLED"])
    whole = micreport.build("recovery-install-no-start", "My mic", GUID)
    head = whole.split("#####")[0]
    assert "its service: DISABLED" in whole
    said = f"error-{error}" if error else "no-error-given"
    assert f"verdict: settings-lost admin-step-not-started-{said}" in head
    assert "Windows couldn't start" in head
    assert "not-started" not in micreport.build("code-8", "My mic", GUID).split("#####")[0]


@pytest.mark.parametrize("first, tries, ends", [
    (4551, 2, 0), (5, 2, 0),
    (1223, 1, None),   # a No is a No: never asked again
    (225, 1, dm.NOT_STARTED)])
def test_a_start_windows_refused_once_is_tried_again(monkeypatch, tmp_path, first, tries, ends):
    """A PC whose first set-up Windows wouldn't start had its mic working on the second
    try: the app makes that second try itself."""
    from engine.mic import michelper
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "START_AGAIN_S", 0)
    monkeypatch.setattr(dm, "_via_helper", lambda *a, **k: None)
    monkeypatch.setattr(dm, "_helper_check", lambda *a: True)
    monkeypatch.setattr(michelper, "for_user", lambda args: [])
    _fake_shell(monkeypatch, started=False, error=first)
    lib, asked = dm.ctypes.WinDLL("shell32"), []

    def shell(info):
        asked.append(info._obj.lpParameters)
        if len(asked) == 1:
            return 0
        info._obj.hProcess = 1234
        return 1
    lib.ShellExecuteExW.f = shell
    monkeypatch.setattr(dm.ctypes, "WinDLL", lambda name, use_last_error=False: lib)
    assert _REAL_ELEVATED(["install", GUID]) == ends
    assert len(asked) == tries and len(set(asked)) == 1
    assert dm.start_error == (225 if first == 225 else None)


def test_the_admin_step_never_gets_windows_own_error_box(monkeypatch, tmp_path):
    """Closing that box reads as a No (1223): a program Windows couldn't start was counted
    and shown as "turned down", with no log sent."""
    from engine.mic import michelper
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "_via_helper", lambda *a, **k: None)
    monkeypatch.setattr(dm, "_helper_check", lambda *a: True)
    monkeypatch.setattr(michelper, "for_user", lambda args: [])
    _fake_shell(monkeypatch, started=False)
    lib = dm.ctypes.WinDLL("shell32")

    def shell(info):   # as Windows answers for a file that's gone (measured)
        monkeypatch.setattr(dm.ctypes, "get_last_error",
                            lambda: 2 if info._obj.fMask & 0x400 else 1223)
        return 0
    lib.ShellExecuteExW.f = shell
    monkeypatch.setattr(dm.ctypes, "WinDLL", lambda name, use_last_error=False: lib)
    assert _REAL_ELEVATED(["install", GUID]) == dm.NOT_STARTED and dm.start_error == 2


@pytest.mark.parametrize("code,ask,kind", [
    (dm.NO_ANSWER, True, "unanswered"), (dm.NOT_STARTED, True, "no-start"),
    (dm.UNFINISHED, True, "stuck"), (dm.MIC_SILENT, True, "silent"),
    (None, False, "no-helper"), (3, True, "code-3"), (6, True, "code-6"),
    (99, True, "code-other")])
def test_install_says_why_as_a_fixed_word(monkeypatch, code, ask, kind):
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: code)
    err = dm.install_on(GUID, ask_windows=ask)
    assert dm.fail_kind(err) == kind and kind in dm.FAIL_KINDS
    assert kind not in err   # the word is counted, never shown


def test_install_failures_before_any_step_have_their_word(monkeypatch):
    assert dm.fail_kind(dm.install_on(None)) == "no-mic"
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path("nowhere/x.dll"))
    assert dm.fail_kind(dm.install_on(GUID)) == "no-effect"
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: None)
    assert dm.install_on(GUID).kind == "said-no"   # counted as said-no, not a failure
    assert dm.fail_kind("any other text") == "code-other"


def test_a_silent_mic_is_never_called_done(monkeypatch):
    """The admin step put the effect on, but the mic still sends only silence after
    every restart: install / uninstall say what to do, so Bun never cheers over it."""
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: dm.MIC_SILENT)
    assert dm.install_on(GUID) == dm.mic_silent()
    assert dm.uninstall() == dm.mic_silent()
    assert "switched off" in dm.mic_silent() and "Restart your PC" in dm.mic_silent()


def test_a_slow_status_check_never_holds_up_the_window(monkeypatch):
    """A 1.9.7 freeze: the window asks for the status every second, and re-checking it
    stat()ed the ring file on the UI thread (6 s on a busy disk). After the first
    answer the re-check runs on a thread and the last answer comes back meanwhile."""
    import threading
    import time
    gate, calls, answer = threading.Event(), [], ["ready"]

    def slow(name):
        calls.append(name)
        if len(calls) > 1:
            gate.wait(5)   # the disk is busy
        return answer[0]
    monkeypatch.setattr(dm, "_status", slow)
    dm.forget_status()
    assert dm.status("My mic") == "ready"            # the first answer: worked out now
    monkeypatch.setattr(dm, "STATUS_S", 0.0)          # ...and stale at once
    answer[0] = "wiped"
    start = time.monotonic()
    for _ in range(5):
        assert dm.status("My mic") == "ready"        # the last answer, no waiting
    assert time.monotonic() - start < 0.5
    end = time.monotonic() + 5   # (the re-check's thread may not have got going yet)
    while len(calls) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    time.sleep(0.05)
    assert len(calls) == 2                            # one re-check at a time
    gate.set()
    end = time.monotonic() + 5
    while dm._status_busy and time.monotonic() < end:
        time.sleep(0.01)
    monkeypatch.setattr(dm, "STATUS_S", 60.0)
    assert dm.status("My mic") == "wiped"


def test_status_re_checks_keep_one_thread(monkeypatch):
    """A 2.2.1 freeze: every re-check started a new thread, and the window waited in
    Thread.start until Windows had it running. They share one kept thread now."""
    import threading
    import time
    started = []
    real_start = threading.Thread.start

    def counting_start(self, *a, **kw):
        if self.name == "mic-effect-status":
            started.append(self.name)
        return real_start(self, *a, **kw)
    monkeypatch.setattr(threading.Thread, "start", counting_start)
    monkeypatch.setattr(dm, "_status", lambda name: "ready")
    dm.forget_status()
    dm.status("My mic")
    monkeypatch.setattr(dm, "STATUS_S", 0.0)
    for _ in range(3):
        dm.status("My mic")                # stale: a re-check on the thread
        end = time.monotonic() + 5
        while dm._status_busy and time.monotonic() < end:
            time.sleep(0.01)
    assert len(started) <= 1


def test_a_status_check_from_before_forget_status_is_dropped(monkeypatch):
    import threading
    import time
    gate = threading.Event()
    monkeypatch.setattr(dm, "_status", lambda name: "ready")
    dm.forget_status()
    dm.status(None)
    monkeypatch.setattr(dm, "STATUS_S", 0.0)
    monkeypatch.setattr(dm, "_status", lambda name: gate.wait(5) and "wiped")
    dm.status(None)                  # a re-check starts...
    dm.forget_status()               # ...then the user set it up again
    gate.set()
    end = time.monotonic() + 5
    while dm._status_busy and time.monotonic() < end:
        time.sleep(0.01)
    assert None not in dm._status_cache   # the old re-check's answer wasn't kept


def test_the_banner_never_sends_mic_users_to_the_cable(window, monkeypatch):  # noqa: F811
    w = window
    for state in ("missing", "wiped", "other"):
        _routes(w, monkeypatch, state)
        dm.forget_status()
        w.statusctl._update_flow()
        assert "virtual cable" not in w.pill.accessibleName(), (state, w.pill.accessibleName())
        assert "mic" in w.pill.accessibleName()
        assert "straight into my mic" in w.btn_install.text() or "Repair" in w.btn_install.text()
        assert not w.btn_install.isHidden() and w.btn_install.objectName() == "primary"
    w.cfg.route = "cable"   # on the cable route, and no cable: its install is the one button
    monkeypatch.setattr(w.statusctl, "virtual_mic", None)
    w.statusctl._update_flow()
    assert "virtual cable" not in w.pill.accessibleName()
    assert w.btn_install.objectName() == "primary" and "Driver" in w.mic_reason.text()


class _NoThread:
    """worker's thread stand-in: counts starts; runs the target there and then if
    `run`, else never (the admin prompt still waiting)."""
    started = 0
    run = False

    def __init__(self, target=None, args=(), kwargs=None, **_kw):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    @classmethod
    def setups(cls) -> list:
        """The mic set-ups started (attach_mic's thread), by their args."""
        return cls.__dict__.get("_setups", [])

    def start(self):
        cls = type(self)
        cls.started += 1
        fn = self.args[0] if self.args else None   # (worker.call's)
        if getattr(fn, "__name__", "") == "_attach_mic_work":
            cls._setups = [*cls.setups(), self.kwargs["args"]]
        if cls.run:
            self.target(*self.args, **self.kwargs)


def _no_threads(monkeypatch, run=False):
    from soundboard.ui.kit import worker
    t = type("T", (_NoThread,), {"started": 0, "run": run})
    monkeypatch.setattr(worker, "_spawn",
                        lambda target, args, kwargs, name: t(target, args, kwargs).start())
    return t


def test_setting_up_the_mic_shows_it_and_takes_one_click(window, monkeypatch):  # noqa: F811
    """Clicking the one-click button: it says "Setting up…" and ignores more clicks
    until Windows has it running, instead of offering Repair again straight away."""
    from soundboard.ui.kit import busy
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    threads = _no_threads(monkeypatch)
    w.micctl.attach_mic()
    assert busy.is_busy(w.btn_install) and w.btn_install.text() == "Setting up…"
    assert w.btn_install.isHidden() and not w.route_switch.isEnabled()
    assert "setting up" in w.pill.accessibleName().lower()
    assert w.setup_show.on   # Bun's building it, in the button's place
    w.micctl.attach_mic()
    w.btn_install.click()   # spam-clicked: still the one admin prompt
    assert threads.started == 1
    # done: Windows loads it, and until the effect runs it's "starting…", still held
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: False)
    w.micctl._mic_attached("My mic", "")
    assert "Starting" in w.mic_line.text() and busy.is_busy(w.btn_install)
    assert "Repair" not in w.btn_install.text() and not w.route_switch.isEnabled()
    assert w.setup_show.on   # still at it while Windows loads it
    w._settle_until, w._settle_more = 0.0, True   # the wait is over: the button is a button again
    w.statusctl._update_flow()
    assert not busy.is_busy(w.btn_install) and w._attach_release is None
    assert not w.setup_show.on   # (off screen here, so no ending to watch)


def test_a_mic_left_silent_by_the_set_up_is_still_set_up(window, monkeypatch):  # noqa: F811
    """The effect went on, but the mic itself sends only silence after every audio
    restart (a headset switched off): the effect still sends the sounds on that
    silence, so it's set up and the sounds go into the mic, with a warning, not a
    failed set-up and its error box."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    told, said, counted = [], [], []
    monkeypatch.setattr(w, "tell", lambda *a, **k: told.append(a))
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: said.append((text, kind)))
    monkeypatch.setattr(usage, "used", counted.append)
    w.micctl.attach_mic()
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")   # (it is on the mic)
    w.micctl._mic_attached("My mic", dm.mic_silent())
    assert not told and w.cfg.route == "mic"
    assert [k for t, k in said if "sends no sound" in t] == ["warn"]
    assert "mic-effect-on" in counted and "mic-silent-after-setup" in counted
    assert not [c for c in counted if c.startswith("mic-effect-failed")]
    assert "mic-effect-stream-slot" not in counted


def test_a_set_up_in_the_stream_slot_is_counted(window, monkeypatch):  # noqa: F811
    """How many mics the stream slot saves from exit code 8: the only way to see it."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    counted = []
    monkeypatch.setattr(w, "tell", lambda *a, **k: None)
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(dm, "install", lambda *a, **k: None)
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}"])
    monkeypatch.setattr(dm, "stream_only", lambda guid: True)
    w.micctl._attach_mic_work("My mic")
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    w.micctl._mic_attached("My mic", "")
    assert "mic-effect-on" in counted and "mic-effect-stream-slot" in counted
    assert "mic-effect-on-virtual" not in counted


def test_a_set_up_on_a_virtual_mic_is_counted(window, monkeypatch):  # noqa: F811
    """Only the failed ones on virtual mics were counted: no telling how many work."""
    from soundboard.core.reports import usage, usagenames
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    counted = []
    monkeypatch.setattr(w, "tell", lambda *a, **k: None)
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(dm, "install", lambda *a, **k: None)
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}"])
    monkeypatch.setattr(dm, "mic_kind", lambda name: "virtual")
    monkeypatch.setattr(dm, "virtual_app", lambda name: "sonar")
    w.micctl._attach_mic_work("My mic")
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    w.micctl._mic_attached("My mic", "")
    assert "mic-effect-on-virtual" in counted and set(counted) <= set(usagenames.FEATURES)
    assert "mic-effect-on-virtual-sonar" in counted
    # one it doesn't start on says whose too
    counted.clear()
    monkeypatch.setattr(dm, "install", lambda *a, **k: dm.Failure("no (code 8)", "code-8"))
    w.micctl._attach_mic_work("My mic")
    w.micctl._mic_attached("My mic", "no (code 8)")
    assert "mic-effect-code-8-on-virtual-sonar" in counted
    assert set(counted) <= set(usagenames.FEATURES)


def test_a_failed_mic_update_never_cheers(window, monkeypatch):  # noqa: F811
    """The optional update fails (No to Windows' prompt) while the older mic part still
    works: the status reads fine, but it mustn't be cheered. Bun's show is only for the
    first set-up (the update says it in the card), so it never starts here."""
    from PySide6.QtWidgets import QMessageBox
    w = window
    _routes(w, monkeypatch, "outdated")
    monkeypatch.setattr(w.engine, "main_stream", object())   # the old part's running
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    monkeypatch.setattr(type(w.setup_show), "isVisible", lambda self: True)   # watched
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: said.append((text, kind)))
    w.micctl.attach_mic()
    assert not w.setup_show.on
    w.micctl._mic_attached("My mic", "Windows said no")
    w.statusctl._update_flow()
    assert not w.setup_show.on and not [k for _t, k in said if k == "ok"]


def test_setting_up_the_mic_shows_no_device_error_for_the_audio_restart(window, monkeypatch):  # noqa: F811
    """Setting it up restarts Windows' audio, so the headphones drop for a moment and
    come back by themselves: no "Audio device problem" meanwhile. Still failing once
    the wait is over, it shows, in plain words."""
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    w.micctl.attach_mic()
    w.engine.errors["mon"] = "Device unavailable"
    w.statusctl._update_status()
    assert "problem" not in said(w)
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    w.micctl._mic_attached("My mic", "")
    assert "problem" not in said(w)
    w._settle_until, w._settle_more = 0.0, True
    w.statusctl._update_status()
    assert "headphones: Device unavailable" in said(w)
    assert "mon:" not in said(w)


def test_turning_windows_down_lets_go_of_the_button(window, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox

    from soundboard.ui.kit import busy
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: None)
    w.micctl.attach_mic()
    w.micctl._mic_attached("My mic", "Windows' admin prompt was turned down (or didn't finish).")
    assert not busy.is_busy(w.btn_install) and w._attach_release is None


def test_voicemeeter_alone_isnt_a_cable_to_remove(window, monkeypatch):  # noqa: F811
    """VB-Cable's setup program left behind, only Voicemeeter's devices there: no Remove."""
    from engine.playback import engine as eng
    w = window
    vm = "Voicemeeter In 1 (VB-Audio Voicemeeter VAIO)"
    _working_on_the_mic(w, monkeypatch, cables=(vm,))
    w._vb_setup = True
    monkeypatch.setattr(eng, "virtual_outputs", lambda: [vm])
    assert not w.micctl._spare_cable()
    monkeypatch.setattr(eng, "virtual_outputs", lambda: [vm, CABLE_IN])
    assert w.micctl._spare_cable()


def _working_on_the_mic(w, monkeypatch, cables=(CABLE_IN,), vbcable=True):
    from pathlib import Path

    from engine.mic import cableremove
    _routes(w, monkeypatch, "ready", cables)
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(cableremove, "setup_exe",
                        lambda: Path("VBCABLE_Setup_x64.exe") if vbcable else None)
    w._vb_setup = None            # looked up again (on a thread)


def _flow_settled(w):
    """_update_flow, then again once the thread looking for VB-Cable's setup is back."""
    from conftest import process_events
    from PySide6.QtWidgets import QApplication
    w.statusctl._update_flow()
    assert process_events(QApplication.instance(), lambda: not w._vb_setup_asking, 3)
    w.statusctl._update_flow()


def test_the_cable_is_removed_from_its_own_side_of_the_switch(window, monkeypatch):  # noqa: F811
    """The cable's Remove is on the Virtual cable side, as the driver's is on the Driver
    side; not with none installed, or none of VB-Cable's."""
    w = window
    _working_on_the_mic(w, monkeypatch)
    _flow_settled(w)
    assert "virtual cable" not in w.mic_line.text()
    assert w.btn_rmcable_on.isHidden()   # (on the driver)
    w.cfg.route = "cable"
    _flow_settled(w)
    assert not w.btn_rmcable_on.isHidden() and w.btn_rmcable_on.toolTip()
    for cables, vbcable in (((), True), ((CABLE_IN,), False)):   # none, or not VB-Cable's
        w.cfg.route = "mic"
        _working_on_the_mic(w, monkeypatch, cables, vbcable)
        w.cfg.route = "cable"
        _flow_settled(w)
        assert w.btn_rmcable_on.isHidden()


def test_redraws_never_look_for_the_cable_setup_on_the_ui_thread(window, monkeypatch):  # noqa: F811
    """_update_flow runs on every status redraw (and each time you start / stop
    talking): it checked Program Files for VB-Cable's setup every time, which stalls
    on a slow disk. It's looked up once, on a thread, and again after a re-scan."""
    from conftest import process_events
    from PySide6.QtWidgets import QApplication

    from engine.mic import cableremove
    w = window
    _working_on_the_mic(w, monkeypatch)
    w.cfg.route = "cable"   # (its Remove is what it's looked up for)
    gate, asked = threading.Event(), []
    # (the look a window opened on the cable did for its own Remove: over first)
    process_events(QApplication.instance(), lambda: not w._vb_setup_asking, 3)
    w._vb_setup = None
    monkeypatch.setattr(cableremove, "setup_exe",
                        lambda: (asked.append(1), gate.wait(3), Path("VBCABLE_Setup_x64.exe"))[2])
    t0 = time.monotonic()
    for _ in range(5):
        w.statusctl._update_flow()
    assert time.monotonic() - t0 < 0.5
    assert w.btn_rmcable_on.isHidden()       # not known yet: not offered
    gate.set()
    app = QApplication.instance()
    assert process_events(app, lambda: not w.btn_rmcable_on.isHidden(), 3)   # shown when known
    for _ in range(5):
        w.statusctl._update_flow()
    assert len(asked) == 1                   # asked once, not on every redraw
    monkeypatch.setattr(w.engine, "close_streams", lambda: None)
    monkeypatch.setattr(w.devctl, "_init_devices", lambda: None)
    monkeypatch.setattr(w.routectl, "_prepare_all", lambda: None)
    w.devctl.refresh_devices()                      # devices re-scanned: looked up again
    w.statusctl._update_flow()
    assert process_events(app, lambda: len(asked) == 2 and not w._vb_setup_asking, 3)


def test_removing_the_cable(window, monkeypatch):  # noqa: F811
    from engine.mic import cableremove
    from soundboard.ui.kit import busy
    w = window
    _working_on_the_mic(w, monkeypatch)
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="": said.append((text, kind)))
    _no_threads(monkeypatch, run=True)
    monkeypatch.setattr(cableremove, "remove", lambda: cableremove.Failed("declined", "No."))
    w.micctl.remove_cable()
    assert not w._cable_gone and not busy.is_busy(w.btn_rmcable_on)
    assert said[-1][1] == "warn"
    monkeypatch.setattr(cableremove, "remove", lambda: None)
    w.micctl.remove_cable()
    assert w._cable_gone and w.routectl._cable_out() is None and not busy.is_busy(w.btn_rmcable_on)
    assert "Restart" in said[-1][0]
    w.statusctl._update_flow()
    assert w.btn_rmcable_on.isHidden()


def test_a_worker_that_raises_still_clears_the_busy_state(window, monkeypatch):  # noqa: F811
    """VB-Audio's uninstaller, the cable's set-up lookup or the mic set-up raising on
    their thread: the answer still comes back as a failure, so the button and the
    "already asking" flags go back instead of staying busy until a restart."""
    from engine.mic import cableremove
    from soundboard.ui.kit import busy
    from PySide6.QtWidgets import QMessageBox
    w = window
    _working_on_the_mic(w, monkeypatch)
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: said.append((text, kind)))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    _no_threads(monkeypatch, run=True)

    def boom(*_a, **_k):
        raise OSError("the uninstaller vanished")
    monkeypatch.setattr(cableremove, "remove", boom)
    w.micctl.remove_cable()
    assert not busy.is_busy(w.btn_rmcable_on) and not w._cable_gone
    assert said[-1][1] == "warn"

    monkeypatch.setattr(cableremove, "setup_exe", boom)
    w._vb_setup_asking, w._vb_setup = False, None
    w.micctl._ask_cable_setup()
    assert not w._vb_setup_asking and w._vb_setup is False

    monkeypatch.setattr(dm, "install", boom)
    w.cfg.mic_device = "My mic"
    w._attaching = False
    w.micctl.attach_mic()
    assert not w._attaching and w._attach_release is None
    assert not busy.is_busy(w.btn_install)


def test_a_removed_cable_is_never_sent_to(window, monkeypatch):  # noqa: F811
    """Removed: Windows lists the cable until a restart, but it won't open. "Use the
    virtual cable instead" switched to it anyway: sounds went nowhere and the mic had
    to be set up again."""
    from engine.mic import cableremove
    w = window
    _working_on_the_mic(w, monkeypatch)
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="": said.append((text, kind)))
    _no_threads(monkeypatch, run=True)
    monkeypatch.setattr(cableremove, "remove", lambda: None)
    w.micctl.remove_cable()
    w.statusctl._update_flow()
    assert "Restart" in said[-1][0]
    assert not w.btn_restart_pc.isVisibleTo(w)   # (back on the mic: nothing waits on it yet)
    w.seg_cable.click()   # (Windows still lists it till a restart)
    assert w.cfg.route == "cable" and w.seg_cable.isChecked()   # the click counts...
    assert w.routectl._main_name() is None      # ...and nothing goes into it
    devices_done(w)
    assert "Restart" in w.mic_line.text() and "restart" in w.mic_reason.text()
    assert w.btn_restart_pc.isVisibleTo(w) and w.btn_install.isHidden()
    w.seg_mic.click()   # and back
    w.statusctl._update_flow()   # (the streams opened on the device thread)
    assert w.cfg.route == "mic" and w.seg_mic.isChecked() and w.btn_restart_pc.isHidden()


def test_a_removed_cable_leaves_no_dead_end_without_a_mic(window, monkeypatch):  # noqa: F811
    """No mic and the cable removed: the card said to pick the virtual cable, over and
    over, and that couldn't work until the PC restarted."""
    w = window
    w.cb_mic.clear()
    w.cfg.mic_device = None
    w.cfg.route = "mic"
    w._cable_gone = True
    w.statusctl._update_flow()
    assert "restart your PC" in w.mic_reason.text()
    assert "<b>Virtual cable</b>" not in w.mic_reason.text()
    w._cable_gone = False
    w.statusctl._update_flow()
    assert "<b>Virtual cable</b>" in w.mic_reason.text()


def _spin(qapp, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        qapp.processEvents()
        time.sleep(0.01)
    return cond()


def test_restart_button_asks_then_restarts(window, qapp, monkeypatch):  # noqa: F811
    import subprocess
    w = window
    ran = []
    monkeypatch.setattr(subprocess, "Popen", lambda a, **k: ran.append(a))
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: False)
    w.micctl.restart_pc()
    assert not _spin(qapp, lambda: ran, 0.3)
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    w.micctl.restart_pc()
    assert _spin(qapp, lambda: ran) and ran == [[systools.tool("shutdown"), "/r", "/t", "5"]]


def test_restart_never_holds_the_window_while_windows_starts_it(window, qapp,  # noqa: F811
                                                                monkeypatch):
    """Starting Windows' shutdown tool held the window for 30 s to 2 minutes on a PC
    short of memory ("Not responding" right after the Restart click). It starts on a
    thread: the button says it's restarting at once."""
    import subprocess
    import threading
    w = window
    go = threading.Event()
    monkeypatch.setattr(subprocess, "Popen", lambda a, **k: go.wait(3))
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    t0 = time.monotonic()
    w.micctl.restart_pc()
    took = time.monotonic() - t0
    go.set()
    assert took < 1.0
    assert "Restarting" in w.btn_restart_pc.text()


def test_restart_that_cant_start_says_so_and_frees_the_button(window, qapp,  # noqa: F811
                                                             monkeypatch):
    import subprocess
    w = window
    said = _toasts(w, monkeypatch)

    def fail(*a, **k):
        raise OSError(2, "The system cannot find the file specified")
    monkeypatch.setattr(subprocess, "Popen", fail)
    monkeypatch.setattr(modalframe, "confirm", lambda *a, **k: True)
    w.micctl.restart_pc()
    assert _spin(qapp, lambda: said)
    assert "Start menu" in said[-1] and "Couldn't restart" in said[-1]
    assert "Restarting" not in w.btn_restart_pc.text()


def _toasts(w, monkeypatch):
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: said.append(text))
    return said


def test_done_is_said_when_it_works_not_while_it_starts(window, monkeypatch):  # noqa: F811
    """Set up, then Windows takes a few seconds to load it ("starting…", Bun still
    building). "Done" came at once, beside the "starting…" card and the hammering:
    it comes when the card turns green, once."""
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    said = _toasts(w, monkeypatch)
    w.micctl.attach_mic()
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: False)
    w.micctl._mic_attached("My mic", "")
    assert "Starting" in w.mic_line.text() and w.setup_show.on
    assert not [t for t in said if t.startswith("Done")]
    monkeypatch.setattr(w.engine, "main_stream", object())   # Windows has it running
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    w.statusctl._update_flow()
    w.statusctl._update_flow()
    assert "Starting" not in w.mic_line.text()
    assert [t for t in said if t.startswith("Done")] == [
        "Done: Discord and games hear your sounds through your mic now."]


def test_no_done_when_windows_never_loads_it(window, monkeypatch):  # noqa: F811
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    said = _toasts(w, monkeypatch)
    w.micctl.attach_mic()
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: False)
    w.micctl._mic_attached("My mic", "")
    w._settle_until, w._settle_more = 0.0, True   # the wait ran out and it still isn't running
    w.statusctl._update_flow()
    assert not w.setup_show.on or w.setup_show._result is False
    assert not [t for t in said if t.startswith("Done")] and w._done_toast is None
    monkeypatch.setattr(w.engine, "main_stream", object())   # later on it works:
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.statusctl._update_flow()
    assert not [t for t in said if t.startswith("Done")]   # (no stale "Done" then)


def test_a_slow_load_gets_one_longer_wait(window, monkeypatch):  # noqa: F811
    """Not running yet when the wait ran out (the board's sending into the mic comes
    back on its next retry after the audio restart): one longer wait, still
    "starting..." and not counted, before it counts as not working, with why."""
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    _toasts(w, monkeypatch)
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    w.micctl.attach_mic()
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: False)
    w.micctl._mic_attached("My mic", "")
    monkeypatch.setattr(w.engine, "main_stream", None)
    w._settle_until = 0.0   # the first wait ran out: not reopened yet
    w.statusctl._update_flow()
    assert w._settle_more and w._settle_until > 0 and "Starting" in w.mic_line.text()
    assert not [c for c in counted if c.startswith("mic-effect-no-load")]
    w._settle_until = 0.0   # the longer one too
    w.statusctl._update_flow()
    assert "mic-effect-no-load" in counted and "mic-effect-no-load-no-stream" in counted
    assert not w._settle_more


def test_a_set_up_on_a_mic_windows_forgot_uses_the_default(window, monkeypatch):  # noqa: F811
    """The picked mic is gone (an old headset, renamed): Windows' default mic, which the
    board records meanwhile, is set up instead of failing, and becomes the picked mic."""
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "Old headset"
    _no_threads(monkeypatch)
    said = _toasts(w, monkeypatch)
    reopened = []
    monkeypatch.setattr(w.devctl, "_reopen_devices", lambda: reopened.append(1))
    tried = []

    def install(mic, clean=False, ask_windows=True, force=False):
        tried.append(mic)
        return dm.Failure(dm.mic_gone(), "no-mic-gone") if mic == "Old headset" else None
    monkeypatch.setattr(dm, "install", install)
    monkeypatch.setattr(dm, "fallback_mic", lambda name: "Microphone (USB)")
    mic, err = w.micctl._attach_mic_work("Old headset")
    assert (mic, err) == ("Microphone (USB)", "") and tried == ["Old headset", mic]
    w.micctl._mic_attached(mic, err)
    assert w.cfg.mic_device == "Microphone (USB)" and reopened
    assert [t for t in said if "Microphone (USB)" in t]


@pytest.mark.parametrize("kind", ["no-mic-off", "no-mic-unsure"])
def test_an_unplugged_or_unclear_mic_is_never_swapped(window, monkeypatch, kind):  # noqa: F811
    """Unplugged, or two alike: that's still the mic meant, so no other one is set up."""
    w = window
    monkeypatch.setattr(dm, "install",
                        lambda mic, clean=False, ask_windows=True, force=False:
                        dm.Failure("x", kind))
    monkeypatch.setattr(dm, "fallback_mic", lambda name: pytest.fail("swapped"))
    assert w.micctl._attach_mic_work("My headset") == ("My headset", "x")


def test_the_fallback_mic_is_windows_default_never_a_cable(monkeypatch):
    from engine.playback import engine as eng
    default = ["Microphone (USB)"]
    monkeypatch.setattr(eng, "default_device_name", lambda kind: default[0])
    monkeypatch.setattr(dm, "endpoint_for", lambda name: "{g}" if name else None)
    assert dm.fallback_mic("Old headset") == "Microphone (USB)"
    assert dm.fallback_mic("Microphone (USB)") is None   # (that one is gone)
    default[0] = "CABLE Output (VB-Audio Virtual Cable)"
    assert dm.fallback_mic("Old headset") is None
    default[0] = None
    assert dm.fallback_mic("Old headset") is None
    default[0] = "Microphone (USB)"
    monkeypatch.setattr(dm, "endpoint_for", lambda name: None)   # Windows has it off
    assert dm.fallback_mic("Old headset") is None


def test_bun_stays_on_while_it_starts(window, monkeypatch):  # noqa: F811
    """Bun's show ends by itself when nobody watches (another tab): coming back while
    it's still starting showed a clickable Repair beside "starting…"."""
    from soundboard.ui.kit import busy
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    w.micctl.attach_mic()
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: False)
    w.micctl._mic_attached("My mic", "")
    w.setup_show._stop()   # (what finish() does while it can't be seen)
    assert w.setup_show.on and "Starting" in w.mic_line.text()
    assert w.btn_install.isHidden() and busy.is_busy(w.btn_install)
    w._settle_until, w._settle_more = 0.0, True   # over: the button's back, and Bun's off for good
    w.statusctl._update_flow()
    assert not w.setup_show.on and not busy.is_busy(w.btn_install)


@pytest.mark.parametrize("state", ["ready", "missing", "wiped"])
def test_no_cable_or_speaker_hint_on_the_mic(window, monkeypatch, state):  # noqa: F811
    """Straight into the mic has no "send into" device: the Devices card never warns
    "that's a normal speaker, only you will hear the sounds" (it said so on 1.9.2)."""
    w = window
    _routes(w, monkeypatch, state)
    w.statusctl._update_status()
    hint = w.setup_hint.text()
    assert "speaker" not in hint and "virtual cable" not in hint and "only you" not in hint


def test_cable_remover_finds_vb_audios_setup(tmp_path, monkeypatch):
    from engine.mic import cableremove
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "x86"))
    assert cableremove.setup_exe() is None
    assert cableremove.remove().why == "no-setup"
    exe = tmp_path / "VB" / "CABLE" / "VBCABLE_Setup_x64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert cableremove.setup_exe() == exe
    ran = []
    monkeypatch.setattr(cableremove, "_listed", lambda: False)
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: ran.append(a) or 0)
    assert cableremove.remove() is None and ran == [(str(exe), "-u -h")]
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: None)
    assert cableremove.remove().why == "declined"


@pytest.mark.parametrize("code,listed,why", [
    (None, True, "declined"), (dm.NOT_STARTED, True, "no-start"),
    (dm.NO_ANSWER, True, "unfinished"), (dm.UNFINISHED, True, "unfinished"),
    (0, True, "still-there"), (1, True, "still-there"),
    (dm.NO_ANSWER, False, None), (0, False, None)])   # (gone by the time the wait ran out)
def test_a_failed_cable_removal_says_which_way_it_failed(tmp_path, monkeypatch, code, listed,
                                                         why):
    """All a report said was "not removed". And the message for a slow setup asked for an
    answer to a prompt that had been answered: the wait only starts after it."""
    from engine.mic import cableremove
    from soundboard.sounds import library
    monkeypatch.setattr(library, "APP_DIR", tmp_path)
    monkeypatch.setattr(cableremove, "setup_exe", lambda: Path("VBCABLE_Setup_x64.exe"))
    monkeypatch.setattr(cableremove, "_GONE_WAIT_S", 0.0)
    now = [True]
    monkeypatch.setattr(cableremove, "_listed", lambda: now[0])
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: (now.__setitem__(0, listed), code)[1])
    failed = cableremove.remove()
    assert (failed and failed.why) == why
    assert cableremove.removed_pending() == (why is None)
    if failed:
        assert failed.why in cableremove.FAILS and "answer it" not in failed.text


@pytest.mark.parametrize("took,why", [(3.0, "declined"), (122.3, "unanswered")])
def test_a_prompt_nobody_answers_is_not_a_no(monkeypatch, took, why):
    """Windows closes its prompt after 2 minutes and calls it turned down."""
    from engine.mic import cableremove
    clock = [1000.0]
    monkeypatch.setattr(cableremove.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cableremove, "setup_exe", lambda: Path("VBCABLE_Setup_x64.exe"))
    monkeypatch.setattr(cableremove, "_listed", lambda: True)

    def prompt(*_a, **_k):
        clock[0] += took
    monkeypatch.setattr(dm, "run_elevated", prompt)
    assert cableremove.remove().why == why


def test_a_slow_removal_of_a_cable_windows_never_listed_is_not_called_done(tmp_path,
                                                                           monkeypatch):
    from engine.mic import cableremove
    from soundboard.sounds import library
    monkeypatch.setattr(library, "APP_DIR", tmp_path)
    monkeypatch.setattr(cableremove, "setup_exe", lambda: Path("VBCABLE_Setup_x64.exe"))
    monkeypatch.setattr(cableremove, "_listed", lambda: False)
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: dm.NO_ANSWER)
    assert cableremove.remove().why == "unfinished" and not cableremove.removed_pending()


def test_cable_removals_are_counted_with_the_reason(window, monkeypatch):  # noqa: F811
    from engine.mic import cableremove
    from soundboard.core.reports import usage, usagenames
    assert usagenames.CABLE_REMOVE_FAILS == cableremove.FAILS
    w = window
    _working_on_the_mic(w, monkeypatch)
    said, counted = [], []
    monkeypatch.setattr(w, "toast", lambda text, kind="": said.append(text))
    monkeypatch.setattr(usage, "used", counted.append)
    _no_threads(monkeypatch, run=True)

    def boom():
        raise OSError("the uninstaller vanished")
    for remove, why in ((lambda: cableremove.Failed("still-there", "Do this."), "still-there"),
                        (boom, "error")):
        counted.clear()
        monkeypatch.setattr(cableremove, "remove", remove)
        w.micctl.remove_cable()
        assert counted == ["cable-remove-failed", f"cable-remove-failed-{why}"]
        assert not w._cable_gone and set(counted) <= set(usagenames.FEATURES)
    assert "Do this." in said[0]
    counted.clear()
    monkeypatch.setattr(cableremove, "remove", lambda: None)
    w.micctl.remove_cable()
    assert counted == ["cable-removed"] and w._cable_gone
    assert set(counted) <= set(usagenames.FEATURES)


def test_cable_removal_goes_by_windows_list_not_the_exit_code(tmp_path, monkeypatch):
    """VB-Audio's setup exits with 1 after a removal that worked, and its codes aren't
    documented: whether it went is read from Windows' list of installed apps."""
    from engine.mic import cableremove
    from soundboard.sounds import library
    monkeypatch.setattr(library, "APP_DIR", tmp_path)
    monkeypatch.setattr(cableremove, "setup_exe", lambda: Path("VBCABLE_Setup_x64.exe"))
    monkeypatch.setattr(cableremove, "_GONE_WAIT_S", 0.0)
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: 1)
    monkeypatch.setattr(cableremove, "_listed", lambda: False)
    assert cableremove.remove() is None and cableremove.removed_pending()
    (library.APP_DIR / cableremove._MARKER).unlink()
    monkeypatch.setattr(cableremove, "_listed", lambda: True)
    assert cableremove.remove().why == "still-there"
    assert not cableremove.removed_pending()


def test_cable_removed_lasts_until_the_pc_restarts(tmp_path, monkeypatch):
    """Restarting the app forgot it: the card offered an install that can't work yet. A
    marker written before the PC last started no longer counts."""
    from engine.mic import cableremove
    from soundboard.sounds import library
    monkeypatch.setattr(library, "APP_DIR", tmp_path)
    marker = library.APP_DIR / cableremove._MARKER
    assert not cableremove.removed_pending()
    marker.write_text("x", encoding="ascii")
    assert cableremove.removed_pending()
    long_ago = time.time() - 10 * 365 * 86400
    os.utime(marker, (long_ago, long_ago))
    assert not cableremove.removed_pending()


def test_window_starts_on_the_mic_with_a_cable_there(qapp, app_dir, monkeypatch):
    """A whole start-up on the mic route with the effect working and a cable there
    (an upgraded 1.9.0 cable config): no crash, live in the mic, nothing into the cable."""
    from engine.playback import engine as eng
    from soundboard.control.hotkeys import winkeys
    from soundboard.sounds import library
    from soundboard.ui.window import mainwindow as main
    monkeypatch.setattr(dm, "status", lambda name=None: "outdated")
    monkeypatch.setattr(eng, "virtual_outputs", lambda: [CABLE_IN])
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(eng.Engine, name, lambda self, n, _k=name: setattr(
            self, "names", {**self.names, _k.split("_")[1]: n}))
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    raw = library.Config(setup_done=True, main_device=CABLE_IN).to_raw()
    raw["route"] = "cable"
    raw.pop("mic_first")   # saved by 1.9.0
    import json
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    w = main.MainWindow()
    try:
        assert w.cfg.route == "mic" and w.cfg.mic_first
        assert w.engine.names["main"] == dm.DEVICE and not w.engine.copy_names
        w.statusctl._update_flow()
        assert "virtual cable" not in w.pill.accessibleName()
    finally:
        w.soundctl._load_thread.join(15)
        w.close()


def test_picking_the_mic_asks_for_admin_only_when_it_doesnt_work(window, monkeypatch):  # noqa: F811
    """An older copy of the effect still works: picking the mic route never asks for
    admin for it (the update stays optional). Right after it was put on, Windows may
    still be loading it: the route is applied, not attached (and asked) again."""
    w = window
    w.cfg.mic_device = "My mic"
    tried = []
    monkeypatch.setattr(w.micctl, "attach_mic", lambda: tried.append(1))
    for state in ("outdated", "ready"):
        w.cfg.route = "cable"
        monkeypatch.setattr(dm, "status", lambda name=None, s=state: s)
        w.routectl.set_route("mic")
        assert w.cfg.route == "mic" and not tried
    for state in ("wiped", "missing", "other"):
        w.cfg.route = "cable"
        monkeypatch.setattr(dm, "status", lambda name=None, s=state: s)
        w.routectl.set_route("mic")
        assert w.cfg.route == "cable" and tried == [1]
        tried.clear()
        w.routectl.set_route("mic", attached=True)
        assert w.cfg.route == "mic" and not tried


def test_a_held_old_copy_goes_at_the_next_restart(monkeypatch, tmp_path):
    """The update takes the old effect off completely: a copy Windows still holds is
    marked for removal at the next restart, never left behind for good."""
    marked = []
    monkeypatch.setattr(dm, "_gone_at_restart", lambda p: marked.append(p))
    old = tmp_path / "obmic-old.dll"
    old.write_bytes(b"old")
    with open(old, "rb"):   # held (no FILE_SHARE_DELETE), as Windows' audio holds it
        dm._remove(old)
    assert marked == [old]
    dm._remove(tmp_path / "gone.dll")   # already gone: nothing to mark
    assert marked == [old]


# ---------------------------------------------------------------- the mic helper's card

def _helper(monkeypatch, ready):
    """michelper.ready()'s last answer, as the window's check on a thread left it."""
    from engine.mic import michelper
    state = (michelper.HelperState() if ready is None
             else michelper.HelperState({True: ready, False: ready}, "test"))
    monkeypatch.setattr(michelper, "state", state)
    monkeypatch.setattr(dm, "helper_undoes", lambda name: bool(ready))


def _said(w, monkeypatch):
    said = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: said.append((text, kind)))
    return said


def _qt_run(ms=50):
    from PySide6.QtTest import QTest
    QTest.qWait(ms)


def test_windows_taking_it_off_is_fixed_by_itself(window, monkeypatch):  # noqa: F811
    """A Windows or driver update took the effect off the mic, and the mic helper is
    there: it goes back on with no click and no Windows prompt, a toast saying so, then
    "Done". No button, no Bun."""
    w = window
    _routes(w, monkeypatch, "wiped")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, True)
    threads = _no_threads(monkeypatch)
    said = _said(w, monkeypatch)
    w.statusctl._update_flow()
    _qt_run()   # (it starts from the event loop, not mid-redraw)
    assert [s[:3] for s in threads.setups()] == [("My mic", False, True)]   # auto
    assert said[-1][0].startswith("Fixing your mic")
    assert "Fixing your mic" in w.mic_line.text()
    assert w.btn_install.isHidden() and not w.setup_show.on
    assert "going back on" in w.mic_reason.text() and "Yes" not in w.mic_reason.text()
    assert w.mic_pill.text() == "Fixing…"
    w.statusctl._update_flow()
    _qt_run()
    assert len(threads.setups()) == 1   # redraws while it runs: still the one fix
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.micctl._mic_attached("My mic", "")
    w.statusctl._update_flow()
    assert ("Done: your sounds are back in your mic.", "ok") in said
    assert "Your sounds go into your mic" in w.mic_line.text()


@pytest.fixture
def one_mic(monkeypatch, tmp_path):
    """Windows' mics and our notes, for status(): the effect works on "My mic" as {old}."""
    dll = tmp_path / "obmic.dll"
    dll.write_bytes(b"dll")
    mics = [{"guid": "{old}", "name": "My mic", "active": True, "out": False}]
    on = ["{old}"]
    monkeypatch.setattr(dm.micstate, "_worked_on", {})
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [dict(m) for m in mics])
    monkeypatch.setattr(dm, "installed_on", lambda: list(on))
    monkeypatch.setattr(dm, "effect_in_place", lambda guid: guid in on)
    monkeypatch.setattr(dm, "registered_dll", lambda: dll)
    monkeypatch.setattr(dm, "bundled_dll", lambda: dll)
    monkeypatch.setattr(dm, "make_ring", lambda: True)
    monkeypatch.setattr(dm, "installed_slot", lambda guid: 7)
    monkeypatch.setattr(dm, "_engine_name", lambda name: name)
    for look in ("clownfish_in", "voice_clarity_on", "enh_off_on"):
        monkeypatch.setattr(dm, look, lambda guid: False)
    dm.forget_status()
    yield mics, on
    dm.forget_status()


def _again(name="My mic"):
    dm.forget_status()
    return dm.status(name)


@pytest.mark.parametrize("left", [False, True])
def test_a_mic_back_under_a_new_id_needs_the_repair(one_mic, left):
    """The same driver put on again: Windows makes the mic anew, with another id and none
    of its effects, and the old one is gone (or left as unplugged). It read as "on another
    mic", which waits for a click; it's the mic Windows took the effect off."""
    mics, on = one_mic
    assert _again() == "ready"
    mics.append({**mics[0], "guid": "{new}"})
    if left:
        mics[0].update(active=False, out=True)
    else:
        del mics[0]
    assert _again() == "wiped"
    on.append("{new}")   # put back: our notes still name the old one too
    assert _again() == "ready" and dm.worked_on("My mic") == "{new}"


def test_only_the_same_mic_counts_as_back_under_a_new_id(one_mic):
    """Taken off by the user, another mic picked, two mics with one name, or a mic the
    effect was never seen working on: nothing is put on by itself."""
    mics, on = one_mic
    assert _again() == "ready"
    mics.append({**mics[0], "guid": "{b}", "name": "Webcam"})
    assert _again("Webcam") == "other"
    mics[0]["guid"] = "{new}"
    on[:] = ["{b}"]   # Remove was clicked on it: its note is gone
    assert _again() == "other"
    on[:] = ["{old}"]
    assert _again() == "wiped"
    mics.append({**mics[0], "guid": "{old}", "name": "My mic 2"})   # the old one is there
    assert _again() == "other"
    del mics[-1]
    dm.micstate._worked_on.clear()
    assert _again() == "other"


def test_the_mic_it_worked_on_is_kept_for_the_next_start(window, monkeypatch, one_mic):  # noqa: F811
    """The driver is often put on while the app is closed: the next start still knows."""
    w = window
    mics, _on = one_mic
    w.cfg.route, w.cfg.mic_device = "mic", "My mic"
    saved = []
    monkeypatch.setattr(w, "_save_now", lambda *a: saved.append(list(w.cfg.mic_worked)))
    w.statusctl._update_flow()
    w.statusctl._update_flow()
    assert saved == [["My mic", "{old}"]]   # once, not on every redraw
    dm.micstate._worked_on.clear()   # a new start
    mics[0]["guid"] = "{new}"
    dm.remember_worked(saved[0])
    assert _again() == "wiped"
    for bad in ([], ["My mic"], ["My mic", 3]):   # a hand-edited file
        dm.remember_worked(bad)


def test_a_mic_sending_only_silence_still_sends_the_sounds(window, monkeypatch):  # noqa: F811
    """Set up and working, but the mic itself has sent nothing but exact zeros for a
    while (switched off, muted, or a headset with its boom mic pulled out): the effect
    still sends the sounds on that silence, so the card stays green and says others
    hear only the sounds, with no Repair button and no warning toast. Back to the plain
    card at the first real sound."""
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    silent = [w.MIC_SILENT_S - 1]
    monkeypatch.setattr(type(w.engine), "direct_mic_silent_s", lambda self: silent[0])
    said = _said(w, monkeypatch)
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic"
    assert w.mic_reason.isHidden()
    silent[0] = w.MIC_SILENT_S + 1
    assert w.micctl._direct_health() != w._direct_shown   # the once-a-second check redraws it
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic"
    assert w.mic_pill.text() == "Connected"
    assert w.btn_install.isHidden()
    assert not w.mic_reason.isHidden() and "only your sounds" in w.mic_reason.text()
    assert not [t for t, k in said if k == "warn"]
    assert "stays silent until you talk" in w.mic_reason.text()   # (noise removal does that)
    silent[0] = 0.0
    w.statusctl._update_flow()
    assert w.mic_reason.isHidden()


def test_a_mic_that_gave_sound_is_not_called_muted_at_each_pause(window, monkeypatch):  # noqa: F811
    """A headset's noise removal sends exact zeros whenever nobody talks: the card said
    "switched off, muted" at every pause, hundreds of times a day on some PCs. Said only
    while no sound has come from the mic yet; the sound coming is counted, and so is a mic
    going silent later, which isn't said."""
    from types import SimpleNamespace
    from soundboard.core.reports import usage
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    mic = SimpleNamespace(silent=w.MIC_SILENT_S + 1, heard=False, mic_silent_s=lambda: mic.silent,
                          mic_heard=lambda: mic.heard, apps=lambda: 1)
    monkeypatch.setattr(w.engine, "direct_stream", lambda: mic)
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(usage, "_showing", set())

    def look(silent, heard):
        mic.silent, mic.heard = silent, heard
        if w.micctl._direct_health() != w._direct_shown:   # (the once-a-second check)
            w.statusctl._update_flow()
        return not w.mic_reason.isHidden()

    w.statusctl._update_flow()
    assert not w.mic_reason.isHidden() and counted == ["mic-silent"]
    assert not look(0.0, True) and counted == ["mic-silent", "mic-silent-back"]
    for _pause in range(2):
        assert not look(w.MIC_SILENT_S + 1, True)
        assert not look(0.0, True)
    assert counted[2:] == ["mic-silent-later"] * 2
    assert look(w.MIC_SILENT_S + 1, False)   # Windows' audio restarted: not heard since
    w.cfg.mic_device = "Another mic"
    assert not look(0.0, True) and counted.count("mic-silent-back") == 1   # not that one


@pytest.mark.parametrize("reopened", [False, True])
def test_a_mic_with_no_sound_coming_is_not_called_not_running(window, monkeypatch,  # noqa: F811
                                                              tmp_path, reopened):
    """A wireless headset switched off with its dongle still plugged in: Windows opens the
    mic and loads the effect, but no sound ever comes, so the effect has nothing to run on.
    The card says the mic sends no sound, with no Repair (it can't help), and no
    not-running log goes out. `reopened`: the watchdog opened it again since, and it still
    sent nothing. Sound coming again clears it; sound coming with the effect off is still
    "Not running"."""
    from engine.mic import micring
    from soundboard.online.services import micreport
    w, e = window, window.engine
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    ring = tmp_path / "ring2.bin"
    ring.write_bytes(bytes(micring.new_ring_bytes()))   # the effect ran no block
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    monkeypatch.setattr(dm, "unplugged", lambda name: False)
    monkeypatch.setattr(type(e), "effect_alive", lambda self: False)
    monkeypatch.setattr(e, "main_stream", object())
    monkeypatch.setattr(e, "mic_stream", object())
    sent = []
    monkeypatch.setattr(micreport, "send", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    from soundboard.core.reports import usage
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(usage, "_showing", set())
    clock = [time.monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setitem(e._last_cb, "mic", clock[0] - (0.1 if reopened else 60))
    monkeypatch.setattr(e, "_stall_mark", {"mic": e._last_cb["mic"]} if reopened else {})

    def later(sound=False):
        for _i in range(8):   # (the once-a-second check)
            clock[0] += 1
            if sound:
                e._last_cb["mic"] = clock[0]
            w.micctl._direct_health()
        w.statusctl._update_flow()
    later()
    assert w.mic_line.text() == "No sound from your mic"
    assert w.mic_pill.text() == "Mic off"
    assert "Is your headset switched off" in w.mic_reason.text()
    assert w.btn_install.isHidden() and w.btn_mic_cable.isHidden()
    assert not sent
    assert "mic-no-sound" in counted and "mic-silent" not in counted   # a count of its own
    # nor is an app recording it named as skipping Onion Board: no sound reaches either
    polled = []
    with monkeypatch.context() as m:
        m.setattr(type(e), "direct_stream", lambda self: object())
        m.setattr(w.alertctl._raw_poll, "run", polled.append)
        w.alertctl._raw_tick()
    assert not polled
    later(sound=True)   # it's on, and the effect still doesn't run
    assert w.mic_line.text() == "Not running"
    assert len(sent) == 1
    monkeypatch.setattr(type(e), "effect_alive", lambda self: True)
    later(sound=True)
    assert w.mic_line.text() == "Your sounds go into your mic"


@pytest.mark.parametrize("state", ["ready", "other", "missing"])
def test_an_unplugged_mic_asks_to_plug_it_in(window, monkeypatch, state):  # noqa: F811
    """The picked mic is unplugged (or its headset switched off, so Windows lists it as
    unplugged): the card asks whether it's plugged in, with no Repair or set-up button
    (neither can work without it), and goes back by itself once it's there."""
    w = window
    _routes(w, monkeypatch, state)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    out = [True]
    monkeypatch.setattr(dm, "unplugged", lambda name: out[0] and name == "My mic")
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Is your headset plugged in?"
    assert w.mic_pill.text() == "Unplugged"
    assert "My mic" in w.mic_reason.text() and "Repair" not in w.mic_reason.text()
    assert w.btn_install.isHidden()
    # nothing's broken: the sidebar pill asks the same, no "Not working, click to fix"
    assert w._pill_long == "Is your headset plugged in?"
    out[0] = False
    assert w.micctl._direct_health() != w._direct_shown   # the once-a-second check redraws it
    w.statusctl._update_flow()
    assert w.mic_line.text() != "Is your headset plugged in?"


def test_unplugged_follows_the_last_status_check(monkeypatch):
    """status() notes whether the mic it was asked about isn't there: unplugged (or not
    present: a wireless headset switched off), switched off in Windows, or one Windows
    forgot and nothing the engine opens goes by. People pull mics out all the time:
    each is "plugged in?", never a set-up click that can't work."""
    mics = [{"guid": "{a}", "name": "Headset Mic (G733)", "active": False, "out": True},
            {"guid": "{b}", "name": "Line In (Realtek)", "active": False, "out": False},
            {"guid": "{c}", "name": "Webcam Mic (USB)", "active": True, "out": False}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "installed_on", lambda: ["{a}"])
    opens = {"Webcam Mic (USB)", "Odd Mic"}   # what the engine can open, by that name
    monkeypatch.setattr(dm, "_engine_name", lambda name: name if name in opens else None)
    dm.forget_status()
    assert dm.status("Headset Mic (G733)") == "other" and dm.unplugged("Headset Mic (G733)")
    assert dm.status("Line In (Realtek)") == "other" and dm.unplugged("Line In (Realtek)")
    assert dm.status("Nothing (gone)") == "other" and dm.unplugged("Nothing (gone)")
    # the engine opens it though Windows' list has no such name: it's there, not out
    assert dm.status("Odd Mic") == "other" and not dm.unplugged("Odd Mic")
    assert not dm.unplugged("Webcam Mic (USB)") and not dm.unplugged(None)
    mics[0] = {**mics[0], "active": True, "out": False}   # plugged back in
    dm.forget_status()
    dm.status("Headset Mic (G733)")
    assert not dm.unplugged("Headset Mic (G733)")
    monkeypatch.setattr(dm, "installed_on", lambda: [])   # nothing set up yet: still told
    mics[0] = {**mics[0], "active": False, "out": True}
    dm.forget_status()
    assert dm.status("Headset Mic (G733)") == "missing" and dm.unplugged("Headset Mic (G733)")
    dm.forget_status()


def test_a_bluetooth_mic_on_for_sound_only_names_its_headset(monkeypatch):
    """AirPods (any Bluetooth headset) connect their sound and their phone-call mic
    separately, and the mic half drops out while the sound keeps playing. That's still
    unplugged (nothing to set up), but sound_only() names the headset that plays, so the
    card doesn't ask whether a connected headset is plugged in."""
    mics = [{"guid": "{a}", "name": "Headset (AirPods Pro Hands-Free AG Audio)",
             "active": False, "out": True, "device": "AirPods Pro Hands-Free AG Audio",
             "bt": True},
            {"guid": "{b}", "name": "Headset Mic (G733)", "active": False, "out": True,
             "device": "G733", "bt": False}]
    outs = [{"guid": "{c}", "name": "Headphones (AirPods Pro)", "active": True, "out": False,
             "device": "AirPods Pro", "bt": True},
            {"guid": "{d}", "name": "Headphones (G733)", "active": True, "out": False,
             "device": "G733", "bt": False}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "render_endpoints", lambda: outs)
    monkeypatch.setattr(dm, "installed_on", lambda: [])
    monkeypatch.setattr(dm, "_engine_name", lambda name: None)
    airpods = "Headset (AirPods Pro Hands-Free AG Audio)"
    dm.forget_status()
    dm.status(airpods)
    assert dm.unplugged(airpods) and dm.sound_only(airpods) == "AirPods Pro"
    # a wired (USB) headset whose sound half plays: just unplugged, no headset named
    dm.status("Headset Mic (G733)")
    assert dm.unplugged("Headset Mic (G733)") and dm.sound_only("Headset Mic (G733)") is None
    # the AirPods switched off altogether (their sound gone too): "plugged in?" again
    outs[0] = {**outs[0], "active": False}
    dm.forget_status()
    dm.status(airpods)
    assert dm.unplugged(airpods) and dm.sound_only(airpods) is None
    # the mic half back: neither
    outs[0] = {**outs[0], "active": True}
    mics[0] = {**mics[0], "active": True, "out": False}
    dm.forget_status()
    dm.status(airpods)
    assert not dm.unplugged(airpods) and dm.sound_only(airpods) is None
    assert dm.sound_only(None) is None
    dm.forget_status()


def test_a_bluetooth_headset_on_for_sound_only_says_its_mic_is_off(window, monkeypatch):  # noqa: F811
    """The picked mic is a Bluetooth headset's that plays but has its mic half off: the
    card names the headset and says its mic is off, never "Is your headset plugged in?"
    (a user quit over that: their AirPods were connected). And while sound comes in
    from the mic, it's never called unplugged at all."""
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "Headset (AirPods Hands-Free)"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    monkeypatch.setattr(dm, "unplugged", lambda name: bool(name))
    monkeypatch.setattr(dm, "sound_only", lambda name: "AirPods <3" if name else None)
    live = [False]
    monkeypatch.setattr(type(w.engine), "mic_live", lambda self: live[0])
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your headset's mic is off"
    assert w.mic_pill.text() == "Mic off"
    assert "<b>AirPods &lt;3</b> disconnected" in w.mic_reason.text()
    assert "plugged in" not in w.mic_reason.text() and w.btn_install.isHidden()
    assert w._pill_long == "Your headset's mic is off"
    # Windows' list says it's gone, but the mic's sound is coming in: it's there
    live[0] = True
    assert w.micctl._direct_health() != w._direct_shown
    w.statusctl._update_flow()
    assert w.mic_line.text() not in ("Your headset's mic is off", "Is your headset plugged in?")
    assert not w.micctl.mic_unplugged()


def test_the_card_names_clownfish_while_its_on_the_mic_too(window, monkeypatch):  # noqa: F811
    """Others couldn't hear the sounds and nothing said why: Clownfish Voice Changer was on
    the same mic. The card stays green (it may work with both), names it, asks for no click,
    and the note goes when Clownfish does."""
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    there = [False]
    monkeypatch.setattr(dm, "clownfish", lambda name: there[0])
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic" and w.mic_reason.text() == ""
    there[0] = True
    assert w.micctl._direct_health() != w._direct_shown   # (so the next tick redraws it)
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic"
    assert "Clownfish Voice Changer" in w.mic_reason.text() and w.btn_install.isHidden()
    there[0] = False
    w.statusctl._update_flow()
    assert w.mic_reason.text() == ""


def test_voice_clarity_switched_on_later_is_named_on_the_card(window, monkeypatch):  # noqa: F811
    """Windows' Voice Clarity switched on after the set-up keeps the effect from running.
    The card only said "Not running", so people left it: now it names it, and its Repair
    (which switches it off) stays the button."""
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    dead, there = [True], [False]
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: dead[0])
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    monkeypatch.setattr(dm, "clarity_blocks", lambda name: there[0])
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Not running"
    there[0] = True
    assert w.micctl._direct_health() != w._direct_shown   # (so the next tick redraws it)
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Voice Clarity blocks it"
    assert "Voice Clarity" in w.mic_reason.text()
    assert not w.btn_install.isHidden() and w.btn_install.text() == "Repair (one click)"
    dead[0] = False   # it runs: nothing to say, whatever that setting reads
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic" and w.btn_install.isHidden()


def test_enh_off_switched_on_later_is_named_on_the_card(window, monkeypatch):  # noqa: F811
    """Audio enhancements switched off on the mic after set-up: the card names it and
    keeps Repair (one click), which clears DISABLE_SYSFX."""
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    dead, there = [True], [False]
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: dead[0])
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    monkeypatch.setattr(dm, "clarity_blocks", lambda name: False)
    monkeypatch.setattr(dm, "enh_off_blocks", lambda name: there[0])
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Not running"
    there[0] = True
    assert w.micctl._direct_health() != w._direct_shown
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Audio enhancements are off"
    assert "Audio enhancements" in w.mic_reason.text()
    assert not w.btn_install.isHidden() and w.btn_install.text() == "Repair (one click)"
    dead[0] = False
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic" and w.btn_install.isHidden()


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("why, blocks", [("clarity", "clarity_blocks"),
                                         ("enh-off", "enh_off_blocks")])
def test_a_windows_setting_that_stops_it_is_undone_by_itself(window, monkeypatch, why,  # noqa: F811
                                                             blocks, old):
    """Voice Clarity picked (or Audio enhancements switched off) in Windows' Sound
    settings: with the mic helper there, nobody has to find the card and click Repair.
    Once per run: picked again, the card says what Repair would do. A helper from before
    an app update (`old`) does it too, but not one too old to undo it."""
    from soundboard.core.reports import usage, usagenames
    from soundboard.features.routing import miccontrol
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: True)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    monkeypatch.setattr(dm, "clarity_blocks", lambda name: False)
    monkeypatch.setattr(dm, "enh_off_blocks", lambda name: False)
    monkeypatch.setattr(dm, blocks, lambda name: True)
    later, jobs, counted = [], [], []
    helper, undoes = [False], [True]
    monkeypatch.setattr(miccontrol.michelper, "known",
                        lambda same_dll=True: helper[0] and not (old and same_dll))
    monkeypatch.setattr(dm, "helper_undoes", lambda name: undoes[0], raising=False)
    monkeypatch.setattr(miccontrol.QTimer, "singleShot", lambda ms, owner, fn=None:
                        later.append(fn) if ms == 0 else None)
    monkeypatch.setattr(miccontrol.worker, "run",
                        lambda fn, sig=None, name="", **k: jobs.append((name, k.get("args"))))
    monkeypatch.setattr(usage, "used", counted.append)

    def card():
        later.clear()
        w.statusctl._update_flow()
        for fn in [f for f in later if f is not None]:
            fn()
    card()                                    # no helper: Windows would ask, so the card does
    assert jobs == [] and w.btn_install.text() == "Repair (one click)"
    if old:
        helper[0], undoes[0] = True, False
        card()                                # it couldn't: no audio restart for nothing
        assert jobs == [] and w.btn_install.text() == "Repair (one click)"
    helper[0], undoes[0] = True, True
    card()
    (name, args), = [j for j in jobs if j[0] == "mic-attach"]
    assert args[2] is True                    # auto: never Windows' prompt
    assert w.mic_line.text() == "Fixing your mic…" and w.btn_install.isHidden()
    assert counted.count(f"mic-effect-unblock-{why}") == 1
    assert f"mic-effect-unblock-{why}" in usagenames.FEATURES
    w.micctl._mic_attached("My mic", "")
    assert w._done_toast == ("clarity" if why == "clarity" else "fixed")
    w._settle_until, w._done_toast = 0.0, None
    card()                                    # set again after that: left to the card
    assert len([j for j in jobs if j[0] == "mic-attach"]) == 1
    assert w.btn_install.text() == "Repair (one click)" and not w.btn_install.isHidden()


def test_the_fix_never_asks_windows_by_itself(monkeypatch):
    """The app's own fix goes through the helper only: no helper answer, no prompt."""
    monkeypatch.setattr(dm, "endpoint_for", lambda name: "{G}")
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))   # (any file)
    monkeypatch.setattr(dm, "_via_helper", lambda args, wait_s, **k: None)
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: pytest.fail("asked Windows"))
    monkeypatch.setattr(dm, "_elevated", _REAL_ELEVATED)
    assert dm.install("My mic", ask_windows=False) == dm.no_helper()


@pytest.mark.parametrize("prompt, want", [(0, 0), (None, 1), (7, 7)])
def test_a_helper_step_that_raised_asks_windows_once(monkeypatch, tmp_path, prompt, want):
    """The helper's run raising (1): a click's step runs once more through Windows'
    prompt (as the user's admin, not SYSTEM), and helper_fallback says where the
    helper's raised. Turned down, it stays the helper's 1."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    helper_log = tmp_path / "michelper.log"
    helper_log.write_text("x\n", encoding="utf-8")

    def helper_raised(args, wait_s, **k):   # (what this step logs, after mark_logs)
        with open(helper_log, "a", encoding="utf-8") as f:
            f.write("Traceback (most recent call last):\n"
                    '  File "directmic.py", line 1, in _install_endpoint\n'
                    "PermissionError: [WinError 5] Access is denied\n")
        return 1
    monkeypatch.setattr(dm, "_via_helper", helper_raised)
    asked = []
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: asked.append(a) or prompt)
    monkeypatch.setattr(dm, "_helper_check", lambda via="check": True)
    monkeypatch.setattr(dm, "_elevated", _REAL_ELEVATED)
    assert dm._elevated(["install", "{G}"]) == want
    assert len(asked) == 1
    assert dm.helper_fallback() == ("mic-settings", "denied", "err-5")
    assert dm.helper_fallback() is None   # (once)


def test_the_fix_by_itself_never_asks_windows_after_the_helper_raised(monkeypatch):
    """The app's own fix (no prompt allowed): the helper's 1 stands, nothing asked."""
    monkeypatch.setattr(dm, "_via_helper", lambda args, wait_s, **k: 1)
    monkeypatch.setattr(dm, "run_elevated", lambda *a, **k: pytest.fail("asked Windows"))
    monkeypatch.setattr(dm, "_helper_check", lambda via="check": True)
    monkeypatch.setattr(dm, "_elevated", _REAL_ELEVATED)
    assert dm._elevated(["install", "{G}"], ask_windows=False) == 1
    assert dm.helper_fallback() is None


@pytest.mark.parametrize("ready", [False, None])
def test_without_the_helper_the_card_asks_for_the_click(window, monkeypatch, ready):  # noqa: F811
    """No usable helper (missing, too old, or not checked yet): no fix by itself (it
    would need Windows' prompt nobody asked for). Not known yet: "Checking", then the
    answer decides. Missing: one Repair button and the reason, with the Yes."""
    w = window
    _routes(w, monkeypatch, "wiped")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, ready)
    checks = []
    monkeypatch.setattr(w.micctl, "_check_helper", lambda: checks.append(1))
    threads = _no_threads(monkeypatch)
    w.statusctl._update_flow()
    _qt_run()
    assert not threads.setups()
    if ready is None:
        assert checks and "Checking your mic" in w.mic_line.text()
        assert w.btn_install.isHidden()
        return
    assert "Windows took Onion Board off your mic" in w.mic_line.text()
    assert "<b>Yes</b> when Windows asks" in w.mic_reason.text()
    assert w.btn_install.text() == "Repair (one click)" and not w.btn_install.isHidden()


def test_a_helper_too_old_for_the_mic_isnt_tried(window, monkeypatch):  # noqa: F811
    """Windows took the effect off and the helper there can't get it running again: the
    Repair card straight away, never a try that can't work and "couldn't fix it"."""
    from engine.mic import michelper
    w = window
    _routes(w, monkeypatch, "wiped")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, True)
    monkeypatch.setattr(michelper.state, "answers", {True: False, False: True})
    monkeypatch.setattr(dm, "helper_undoes", lambda name: False)
    threads = _no_threads(monkeypatch)
    w.statusctl._update_flow()
    _qt_run()
    w.micctl._auto_fix("wiped")   # (queued before the answer changed)
    assert not threads.setups()
    assert "<b>Yes</b> when Windows asks" in w.mic_reason.text()
    assert w.btn_install.text() == "Repair (one click)" and not w.btn_install.isHidden()


@pytest.mark.parametrize("why, words", [
    ("wiped", "Windows took Onion Board off your mic"), ("clarity", "Voice Clarity"),
    ("enh-off", "Audio enhancements")])
def test_a_mic_that_needs_a_click_says_so_on_every_tab(window, monkeypatch, why, words):  # noqa: F811
    """One click fixes the mic and only the Setup tab said so: a card with the button, once
    a run. Its click goes to the Setup tab and starts the repair, Windows' prompt allowed."""
    from soundboard.core.reports import usage, usagenames
    w = window
    _routes(w, monkeypatch, "wiped" if why == "wiped" else "ready")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, False)
    threads = _no_threads(monkeypatch)
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: True)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: False)
    monkeypatch.setattr(dm, "clarity_blocks", lambda name: why == "clarity")
    monkeypatch.setattr(dm, "enh_off_blocks", lambda name: why == "enh-off")

    def cards():
        w.statusctl._update_flow()
        return [t for t in toast.shown(w) if t.key == "mic-needs-click"]
    w.tabs.setCurrentWidget(w.setup_page)
    assert not cards()                        # the Setup tab says it itself
    w.tabs.setCurrentIndex(0)
    assert w.tabs.currentWidget() is not w.setup_page
    (card,) = cards()
    assert "<" not in card.words()            # (its bold words, not the tags)
    assert words in card.words() and card.card.action.text() == "Repair (one click)"
    assert card.stays() and cards() == [card]
    assert not threads.setups()               # never by itself
    card.card.action.click()
    assert w.tabs.currentWidget() is w.setup_page
    assert threads.setups()[-1][:3] == ("My mic", False, False)
    assert counted.count("mic-repair-told") == counted.count("mic-repair-told-clicked") == 1
    assert {"mic-repair-told", "mic-repair-told-clicked"} <= set(usagenames.FEATURES)
    w.micctl._mic_attached("My mic", dm.declined())
    w.tabs.setCurrentIndex(0)
    assert not cards()                        # they said No: not again


def test_the_card_goes_once_the_mic_works(window, monkeypatch):  # noqa: F811
    """Repaired another way, or another route picked: the card asking for it goes."""
    w = window
    _helper(monkeypatch, False)
    _no_threads(monkeypatch)
    for again in ("works", "route"):
        _routes(w, monkeypatch, "wiped")
        w.cfg.mic_device = "My mic"
        w.micctl._click_told = frozenset()
        w.tabs.setCurrentIndex(0)
        w.statusctl._update_flow()
        assert [t.key for t in toast.shown(w)].count("mic-needs-click") == 1
        if again == "works":
            _routes(w, monkeypatch, "ready")
            monkeypatch.setattr(w.engine, "main_stream", object())
            monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
        else:
            w.cfg.route = "off"
        w.statusctl._update_flow()
        assert "mic-needs-click" not in [t.key for t in toast.shown(w)]
        with monkeypatch.context() as m:   # taken down once, not at every redraw
            m.setattr(w, "unsay", lambda key: pytest.fail(f"took {key} down again"))
            w.statusctl._update_flow()


def test_a_helper_removed_meanwhile_is_noticed_when_the_window_comes_back(window, monkeypatch):  # noqa: F811
    """Another account removed the helper while this window sat behind a game: coming
    back after RECHECK_S checks it again (on a thread), and the card follows the new
    answer without a restart: "click Yes" is back, and Windows taking the effect off is
    no longer fixed by itself (that would need a prompt nobody asked for)."""
    from conftest import process_events
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from engine.mic import michelper
    from soundboard.ui.kit import appstate
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, True)
    w.statusctl._update_flow()
    assert "Windows asks" not in w.mic_reason.text()
    gone = []   # (the same build as this app's, but its task is gone)
    monkeypatch.setattr(michelper, "MIN_HELPER_VERSION", 2)   # (an old one, no manifest)
    monkeypatch.setattr(michelper, "_read_stamp", lambda folder: "8 aaaa")
    monkeypatch.setattr(michelper, "_build_files", lambda folder: {})
    monkeypatch.setattr(michelper, "installed", lambda: gone.append(1) or False)
    monkeypatch.setattr(appstate, "active", lambda: True)
    threads = _no_threads(monkeypatch, run=True)
    w.micctl._app_state(Qt.ApplicationState.ApplicationActive)
    assert not gone   # checked a moment ago: nothing to do
    monkeypatch.setattr(michelper.state, "when", time.monotonic() - michelper.RECHECK_S - 1)
    w.micctl._app_state(Qt.ApplicationState.ApplicationActive)
    assert process_events(QApplication.instance(), lambda: michelper.known() is False)
    _qt_run()
    assert gone and michelper.state.via == "window back"
    assert "Windows asks once: click <b>Yes</b>" in w.mic_reason.text()
    _routes(w, monkeypatch, "wiped")
    w.statusctl._update_flow()
    _qt_run()
    assert not threads.setups()   # no fix by itself
    assert w.btn_install.text() == "Repair (one click)" and not w.btn_install.isHidden()


def test_a_failing_helper_check_backs_off(window, monkeypatch):  # noqa: F811
    """michelper.ready() keeps raising: the card's redraws don't each run another
    check (a schtasks call each), one a minute at most, and back to normal once a
    check works."""
    from conftest import process_events
    from PySide6.QtWidgets import QApplication

    from engine.mic import michelper
    from soundboard.features.routing import miccontrol
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, None)
    asked, fail = [], [True]

    def ready(same_dll=True, via="ready"):
        asked.append(via)
        if fail[0]:
            raise OSError("schtasks broke")
        michelper.state.set({True: True, False: True}, via)
        return True
    monkeypatch.setattr(michelper, "ready", ready)
    now = [1000.0]
    own_module(monkeypatch, miccontrol, "time", monotonic=lambda: now[0])
    _no_threads(monkeypatch, run=True)
    app = QApplication.instance()
    for _ in range(20):
        w.statusctl._update_flow()
        process_events(app, lambda: not w.micctl._helper_checking, timeout=1.0)
    assert len(asked) == 1
    now[0] += miccontrol.HELPER_RETRY_S + 1
    for _ in range(5):
        w.statusctl._update_flow()
        process_events(app, lambda: not w.micctl._helper_checking, timeout=1.0)
    assert len(asked) == 2
    fail[0] = False
    now[0] += miccontrol.HELPER_RETRY_S + 1
    w.statusctl._update_flow()
    process_events(app, lambda: michelper.known() is True)
    assert len(asked) == 3 and not w.micctl._helper_failed


def test_a_failed_fix_asks_once_and_never_loops(window, monkeypatch):  # noqa: F811
    """The fix by itself failed: a warning toast (no error box over the game), the card
    turns into Try again with the reason, and it isn't tried again by itself. Fixed but
    Windows took it off again straight away: the same, not a loop of audio restarts."""
    w = window
    _routes(w, monkeypatch, "wiped")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, True)
    threads = _no_threads(monkeypatch)
    said = _said(w, monkeypatch)
    w.statusctl._update_flow()
    _qt_run()
    w.micctl._mic_attached("My mic", "Installing failed (code 6).")
    w.statusctl._update_flow()
    _qt_run()
    assert len(threads.setups()) == 1
    assert said[-1][1] == "warn" and "by itself" in said[-1][0]
    assert w.btn_install.text() == "Try again" and not w.btn_install.isHidden()
    assert "code 6" in w.mic_reason.text()
    # clicked: tried again (Windows may ask now)
    w.btn_install.click()
    assert threads.setups()[-1][:3] == ("My mic", False, False)
    w.micctl._mic_attached("My mic", "")   # "worked", but it's still (or again) off
    w._settle_until, w._settle_more = 0.0, True
    w.statusctl._update_flow()
    _qt_run()
    assert len(threads.setups()) == 2
    assert w.btn_install.text() == "Try again"   # no third go by itself


def test_the_yes_is_only_mentioned_when_windows_will_ask(window, monkeypatch):  # noqa: F811
    """'Click Yes when Windows asks' only when it will: with the helper set up, a set-up
    or update goes through it without the prompt."""
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    for ready in (False, True):
        _helper(monkeypatch, ready)
        w.statusctl._update_flow()
        assert ("Windows asks once" in w.mic_reason.text()) is not ready
        w._attaching = True
        w.statusctl._update_flow()
        assert ("Yes" in w.mic_reason.text()) is not ready
        w._attaching = False
    _routes(w, monkeypatch, "outdated")
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    for ready in (False, True):
        _helper(monkeypatch, ready)
        w.statusctl._update_flow()
        assert ("Windows asks" in w.mic_update_text.text()) is not ready


def test_bun_builds_only_the_first_set_up(window, monkeypatch):  # noqa: F811
    """Bun's show explains the first set-up's wait; a repair someone clicks says it in
    the card instead."""
    w = window
    w.cfg.mic_device = "My mic"
    _no_threads(monkeypatch)
    _helper(monkeypatch, False)
    _routes(w, monkeypatch, "wiped")
    w.micctl.attach_mic()
    assert not w.setup_show.on and "Setting up" in w.mic_line.text()
    w.micctl._mic_attached("My mic", "Windows said no")
    _routes(w, monkeypatch, "missing")
    w.micctl.attach_mic()
    assert w.setup_show.on


def test_the_working_card_is_one_line(window, monkeypatch):  # noqa: F811
    """Working: the mic's box and its live level, the pill, the switch and the status
    box; no step and no main button."""
    w = window
    _working_on_the_mic(w, monkeypatch, cables=())
    monkeypatch.setattr(w.engine, "mic_stream", object())
    w.cfg.mic_device = "My mic"
    w.statusctl._update_flow()
    assert w.mic_line.text() == "Your sounds go into your mic"
    assert w.mic_sub.isHidden() and not w.card_meter.isHidden()
    assert w.mic_pill.text() == "Connected" and w.mic_pill.property("tone") == "ok"
    for b in (w.btn_install, w.mic_reason, w.mic_update_note):
        assert b.isHidden()
    assert not w.route_switch.isHidden() and w.seg_mic.isChecked()
    assert not w.btn_cableinfo.isHidden()   # (its ⓘ: when the cable is the better pick)
    assert not w.helpcard.isHidden() and w.btn_guide.parentWidget() is w.helpcard


def test_every_time_windows_takes_it_off_it_is_fixed_again(window, monkeypatch):  # noqa: F811
    """Fixed, worked for a while, then another Windows update took it off: fixed by
    itself again (only a fix that doesn't hold stops it)."""
    w = window
    _routes(w, monkeypatch, "wiped")
    w.cfg.mic_device = "My mic"
    _helper(monkeypatch, True)
    threads = _no_threads(monkeypatch)
    w.statusctl._update_flow()
    _qt_run()
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    w.micctl._mic_attached("My mic", "")
    w._settle_until = 0.0
    w.statusctl._update_flow()   # works
    _routes(w, monkeypatch, "wiped")
    w.statusctl._update_flow()
    _qt_run()
    assert len(threads.setups()) == 2 and "Fixing your mic" in w.mic_line.text()


@pytest.mark.windows
@pytest.mark.parametrize("state", ["starting", "stalled"])
def test_board_claim_is_exclusive_before_enable_and_after_stall(ring_file, state):
    first = dm.RingWriter(ring_file)
    second = dm.RingWriter(ring_file)
    try:
        first.claim()
        if state == "stalled":
            first.set_enabled(True)
            first._btick[0] = 0
        with pytest.raises(RuntimeError, match="Another Onion Board"):
            second.claim()
    finally:
        second.close(owner=False)
        first.close()


@pytest.mark.parametrize("seq", [0, 1, 0xFFFFFFFE, 0xFFFFFFFF])
@pytest.mark.parametrize("clear", [False, True])
def test_sync_recovers_an_interrupted_writer(ring_file, monkeypatch, seq, clear):
    w = dm.RingWriter(ring_file)
    try:
        w._set("sync_seq", seq)
        original = w._set
        observed = []

        def observe(name, value):
            if name in ("sync_wp", "sync_mic"):
                observed.append(int(w._get("sync_seq")))
            original(name, value)

        monkeypatch.setattr(w, "_set", observe)
        if clear:
            w.clear_sync()
        else:
            w.set_sync(100, 200)
        assert all(value & 1 for value in observed), observed
        assert int(w._get("sync_seq")) % 2 == 0
    finally:
        w.close()


@needs_fuzz
@pytest.mark.parametrize("case", ["factory", "slot", "add-stop", "add-stall"])
def test_effect_lifecycle_audit(tmp_path, case):
    r = subprocess.run([str(FUZZ_HOST), str(FUZZ_DLL), str(tmp_path), "--audit", case],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("picked,why", [
    ("Microphone (USB Audio Device)", "off"),        # Windows knows it: unplugged / off
    ("Microphone (USB Audio", "unsure"),             # two active mics start like that
    ("Microphone (2- Old Webcam)", "gone"),          # Windows doesn't know it
    ("", "gone")])
def test_no_such_mic_says_why_as_a_fixed_word(monkeypatch, picked, why):
    mics = [{"guid": "{a}", "name": "Microphone (USB Audio Device)", "active": False},
            {"guid": "{b}", "name": "Microphone (USB Audio Device 2)", "active": True},
            {"guid": "{c}", "name": "Microphone (USB Audio Device 3)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: pytest.fail("no mic: no step"))
    err = dm.install(picked)
    assert dm.fail_kind(err) == f"no-mic-{why}" and f"no-mic-{why}" in dm.FAIL_KINDS
    assert why not in err and (not picked or picked not in err)   # counted, never shown
    assert err == {"off": dm.no_mic(), "unsure": dm.mic_unsure()}.get(why, dm.mic_gone())


def test_every_fail_word_is_counted():
    from soundboard.core.reports import usage
    assert set(dm.FAIL_KINDS) == set(usage.MIC_FAILS)


def test_only_python_audio_sent_to_the_mic_needs_the_longer_buffer(monkeypatch):
    from types import SimpleNamespace

    from engine.playback import engine as eng
    from engine.playback.engine import SR, Engine

    class Stream:
        latency = dm.LEAD_S

        def set_lead(self, s):
            self.latency = s

    s = Stream()
    e = Engine()
    monkeypatch.setattr(e, "direct_stream", lambda: s)
    monkeypatch.setattr(e, "active_outputs", lambda: {"main", "mon"})
    e.rates.update(main=SR, mon=SR)
    data = np.zeros((SR, 2), np.float32)
    assert e.play("preview", data, 1.0, preview=True) is not None
    e._check_cushion(90.0)
    assert s.latency == dm.LEAD_S
    assert e.play("pad", data, 1.0) is not None
    assert s.latency == dm.LEAD_S
    app = e.add_aux("music")
    e._check_cushion(91.0)  # silent capture
    assert s.latency == dm.LEAD_S
    app.live = False
    app._heard = time.monotonic()
    e.radio_live = False
    e._radio_heard = time.monotonic()
    e._check_cushion(92.0)  # stream only
    assert s.latency == dm.LEAD_S
    app.live = True
    app._heard = time.monotonic()
    e._check_cushion(93.0)
    assert s.latency == dm.CUSHION_S
    e.cushion(False)
    e.radio_live = True
    app.live = False
    e._radio_heard = time.monotonic()
    e._check_cushion(94.0)
    assert s.latency == dm.CUSHION_S
    e.cushion(False)
    e.radio_live = False
    e.voice_chain = SimpleNamespace(active=True)
    e._nat_voice = True
    e._check_cushion(95.0)
    assert s.latency == dm.LEAD_S
    e._nat_voice = False
    assert e.play("another", data, 1.0) is not None
    assert s.latency == dm.CUSHION_S
    assert dm.CUSHION_S <= 0.12   # the most the effect takes
    e._check_cushion(100.0)        # still playing: stays
    assert s.latency == dm.CUSHION_S
    e.voices = ()
    for t in (101.0, 102.0, 110.0):
        e._last_cb["mic"] = t
        e._note_mic_peak(0.5)   # talking: never cut a word
        e._check_cushion(t)
    assert s.latency == dm.CUSHION_S
    e._last_cb["mic"] = 111.0
    e._note_mic_peak(0.5)   # a word between checks
    e._note_mic_peak(0.0)
    e._check_cushion(111.0)
    e._check_cushion(111.0 + eng.CALM_S - 0.5)
    assert s.latency == dm.CUSHION_S
    e._check_cushion(111.0 + eng.CALM_S)
    assert s.latency == dm.LEAD_S


def test_mic_delay_recovers_independently_of_meter_decay(monkeypatch):
    from unittest.mock import Mock

    from engine.playback.engine import CALM_S, Engine

    e = Engine()
    stream = Mock(latency=dm.LEAD_S)
    monkeypatch.setattr(e, "direct_stream", lambda: stream)
    e.cushion()
    e._native_pump_track(480, 0.8)
    start = time.monotonic()
    e._check_cushion(start)
    e._native_pump_track(480, 0.0)
    assert e.level_mic > 0.5   # no UI ticks in the meantime
    e._check_cushion(start + CALM_S + 0.1)
    stream.set_lead.assert_called_with(dm.LEAD_S)


def test_the_mic_box_flashes_when_it_starts_working(window, monkeypatch):  # noqa: F811
    """Set up and working: the box lights up, instead of the words just changing (nobody
    could tell what had happened)."""
    from soundboard.ui.kit import reveal, toast
    w = window
    _routes(w, monkeypatch, "missing")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "mic_stream", object(), raising=False)
    monkeypatch.setattr(w.engine, "main_stream", object(), raising=False)
    w.show()
    w.tabs.setCurrentWidget(w.setup_page)
    w.statusctl._update_flow()
    assert w.mic_status.findChild(reveal._Flash) is None
    monkeypatch.setattr(toast, "ANIMATE", True)
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.statusctl._update_flow()
    assert w.mic_status.findChild(reveal._Flash) is not None
    w.statusctl._update_flow()   # the once-a-second redraw: no second flash
    assert len(w.mic_status.findChildren(reveal._Flash)) == 1


def test_a_mic_the_registry_names_differently_is_found_by_asking_windows(monkeypatch):
    # new users' first set-up said Windows didn't know the mic they had just picked
    # (no-mic-gone): the registry's copy of its name didn't match the app's list
    mics = [{"guid": "{a}", "name": "Microphone (Realtek Audio)", "active": True}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: None)
    monkeypatch.setattr(dm, "_windows_mics", lambda: [
        ("{a}", "Microphone (Realtek Audio)"), ("{b}", "Headset Mic (Arctis Nova)")])
    assert dm.mic_lookup("Headset Mic (Arctis Nova)") == ("{b}", "")
    assert dm.mic_lookup("Nothing (Like It)") == (None, "gone")
    # two by that name: either could be it, so neither
    monkeypatch.setattr(dm, "_windows_mics", lambda: [
        ("{b}", "Headset Mic (Arctis Nova)"), ("{c}", "Headset Mic (Arctis Nova)")])
    assert dm.mic_lookup("Headset Mic (Arctis Nova)") == (None, "gone")


def test_a_mic_saved_without_its_first_part_is_found_by_its_device(monkeypatch):
    # a USB headset's mic was saved as " (2- onn. USB HEADSET)" (Windows had no first part
    # for it then): in use, with the effect running on it, and the set-up said "gone"
    mics = [{"guid": "{a}", "name": "Microphone (Realtek Audio)", "active": True,
             "device": "Realtek Audio"},
            {"guid": "{b}", "name": "Microphone (onn. USB HEADSET)", "active": True,
             "device": "onn. USB HEADSET"}]
    monkeypatch.setattr(dm, "capture_endpoints", lambda: mics)
    monkeypatch.setattr(dm, "_engine_name", lambda name: name)   # (its list has it so too)
    monkeypatch.setattr(dm, "_windows_mics", lambda: [(e["guid"], e["name"]) for e in mics])
    assert dm.mic_lookup(" (2- onn. USB HEADSET)") == ("{b}", "")
    assert dm.mic_lookup(" (onn. USB HEADSET)") == ("{b}", "")
    assert dm.mic_lookup(" (Other Headset)") == (None, "gone")
    mics.append({**mics[1], "guid": "{c}", "name": "Line (3- onn. USB HEADSET)",
                 "device": "3- onn. USB HEADSET"})   # two of them: either could be it
    assert dm.mic_lookup(" (2- onn. USB HEADSET)") == (None, "gone")


def test_why_the_admin_step_raised_is_read_from_its_log(tmp_path):
    log_file = tmp_path / "directmic-admin.log"
    assert dm.raised_why(log_file) == ("unlogged", "other", "err-none")   # no log
    log_file.write_text(
        "2026-10-20 mic effect install failed\n"
        "Traceback (most recent call last):\n"
        '  File "x/directmic.py", line 2010, in _try_put_on\n'
        "    return _put_on(guid, slot, dll)\n"
        '  File "x/directmic.py", line 1990, in _put_on\n'
        "    _register_com(target)\n"
        '  File "x/directmic.py", line 1500, in _register_com\n'
        "    with winreg.CreateKeyEx(...) as k:\n"
        "PermissionError: [WinError 5] Access is denied\n", encoding="utf-8")
    assert dm.raised_why(log_file) == ("register", "denied", "err-5")
    with open(log_file, "a", encoding="utf-8") as f:   # the last one counts
        f.write("Traceback (most recent call last):\n"
                '  File "x/directmic.py", line 1990, in _put_on\n'
                "    os.replace(tmp, target)\n"
                "OSError: [WinError 32] The process cannot access the file\n")
    assert dm.raised_why(log_file) == ("files", "in-use", "err-32")
    with open(log_file, "a", encoding="utf-8") as f:   # a number not listed, or none
        f.write("Traceback (most recent call last):\n"
                '  File "x/directmic.py", line 1700, in _make_ring\n'
                "OSError: [WinError 1785] odd\n")
    assert dm.raised_why(log_file) == ("ring", "other", "err-other")
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("Traceback (most recent call last):\n"
                '  File "x/directmic.py", line 1700, in somewhere_new\n'
                "KeyError: 'x'\n")
    assert dm.raised_why(log_file) == ("other", "key", "err-none")


def test_the_admin_step_raising_counts_its_type_and_our_line(tmp_path, monkeypatch):
    """"other" told nothing about which error it was: its type and the deepest of our own
    lines go out like an error the app caught itself, never the message or a path."""
    from soundboard import __version__
    from soundboard.core.reports import usage
    monkeypatch.setattr(usage, "_pending", [])
    monkeypatch.setattr(usage, "_warned", set())
    log_file = tmp_path / "directmic-admin.log"
    log_file.write_text(
        "Traceback (most recent call last):\n"
        '  File "C:\\Program Files\\OnionBoard\\engine\\mic\\micadmin.py", line 1406, in work\n'
        "    return _put_on(guid, slot, dll)\n"
        '  File "C:\\Program Files\\OnionBoard\\engine\\mic\\micadmin.py", line 445, in '
        "_install_endpoint\n"
        "    fx.set(FX % pid, winreg.REG_SZ, CLSID)\n"
        '  File "C:\\Python\\Lib\\odd.py", line 3, in f\n'
        "struct.error: Headset Mic (Someone's)\n", encoding="utf-8")
    assert dm.raised_why(log_file) == ("mic-settings", "other", "err-none")
    dm.raised_why(log_file)   # the same again: once
    assert [flat_name(e) for e in usage._pending] == [
        f"warned/{__version__}/struct.error@engine/mic/micadmin.py:445"]


@pytest.mark.parametrize("last, what", [
    ("AttributeError: 'int' object has no attribute 'upper'", "attr"),
    ("TypeError: Objects of type 'int' are not supported", "type"),
    ("OSError: [Errno 22] Invalid argument", "os"),
    ("subprocess.TimeoutExpired: Command 'x' timed out", "timeout"),
    ("SomethingNew: odd", "other"),
    ("PermissionError: can't enable SeBackupPrivilege", "denied")])
def test_an_error_with_no_windows_number_says_its_kind(tmp_path, last, what):
    """Exit code 1 at the mic settings with no Windows error number (2.7.1's counts) said
    "other" twice over: the kind of error is counted instead (a fixed word)."""
    log_file = tmp_path / "directmic-admin.log"
    log_file.write_text("Traceback (most recent call last):\n"
                        '  File "x/directmic.py", line 1, in _install_endpoint\n'
                        f"{last}\n", encoding="utf-8")
    assert dm.raised_why(log_file) == ("mic-settings", what, "err-none")


def test_only_what_this_step_logged_is_read_back(tmp_path, monkeypatch):
    """A step that logged no traceback (or no stuck line) was counted with an older
    step's, still in the log: only what's after mark_logs() counts now."""
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    monkeypatch.setattr(dm, "_log_marks", {})
    admin, helper = tmp_path / "directmic-admin.log", tmp_path / "michelper.log"
    admin.write_text("Traceback (most recent call last):\n"
                     '  File "x/directmic.py", line 1, in _install_endpoint\n'
                     "KeyError: 'x'\n"
                     f"x {dm.AUDIO_STUCK} Audiosrv=StopPending\n", encoding="utf-8")
    helper.write_text("Traceback (most recent call last):\n"
                      '  File "x/directmic.py", line 1, in _register_com\n'
                      "PermissionError: [WinError 5] Access is denied\n", encoding="utf-8")
    dm.mark_logs()
    assert dm.raised_why() == ("unlogged", "other", "err-none")
    assert dm.stuck_why() == "unlogged"
    with open(admin, "a", encoding="utf-8") as f:   # this step's own
        f.write("Traceback (most recent call last):\n"
                '  File "x/directmic.py", line 1, in _make_ring\n'
                "OSError: [WinError 32] in use\n"
                f"x {dm.AUDIO_STUCK} unknown\n")
    assert dm.raised_why() == ("ring", "in-use", "err-32")
    assert dm.stuck_why() == "unknown"
    admin.write_text("Traceback (most recent call last):\n"   # started afresh at its cap
                     '  File "x/directmic.py", line 1, in _remove\n'
                     "FileNotFoundError: [WinError 2] gone\n", encoding="utf-8")
    assert dm.raised_why(admin) == ("files", "missing", "err-2")


def test_each_step_marks_the_logs_first(monkeypatch):
    marked = []
    monkeypatch.setattr(dm, "mark_logs", lambda: marked.append(1))
    monkeypatch.setattr(dm, "_via_helper", lambda args, wait_s, **k: 0)
    monkeypatch.setattr(dm, "_helper_check", lambda via="check": True)
    monkeypatch.setattr(dm, "_elevated", _REAL_ELEVATED)
    assert dm._elevated(["install", GUID]) == 0 and marked == [1]


def test_a_step_the_helper_ran_is_read_from_the_helpers_log(tmp_path, monkeypatch):
    """The mic helper's steps log to michelper.log, not directmic-admin.log: the
    newest of the two is read, so a helper's failure isn't counted as "other"."""
    import os
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    admin, helper = tmp_path / "directmic-admin.log", tmp_path / "michelper.log"
    admin.write_text("Traceback (most recent call last):\n"
                     '  File "x/directmic.py", line 1, in _register_com\n'
                     "PermissionError: [WinError 5] Access is denied\n", encoding="utf-8")
    helper.write_text("Traceback (most recent call last):\n"
                      '  File "x/directmic.py", line 1, in _install_endpoint\n'
                      "OSError: [WinError 87] The parameter is incorrect\n", encoding="utf-8")
    os.utime(admin, (1000, 1000))
    os.utime(helper, (2000, 2000))
    assert dm.raised_why() == ("mic-settings", "other", "err-87")
    os.utime(admin, (3000, 3000))
    assert dm.raised_why() == ("register", "denied", "err-5")


def test_which_audio_service_wouldnt_stop_is_read_from_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "data_dir", lambda: tmp_path / "MicPlugin")
    log_file = tmp_path / "michelper.log"
    assert dm.stuck_why() == "unlogged"   # no log
    log_file.write_text(f"x {dm.AUDIO_STUCK} Audiosrv=StopPending\n", encoding="utf-8")
    assert dm.stuck_why() == "audio"
    with open(log_file, "a", encoding="utf-8") as f:   # the last one counts
        f.write(f"x {dm.AUDIO_STUCK} AudioEndpointBuilder=Running Audiosrv=Running\n")
    assert dm.stuck_why() == "both"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"x {dm.AUDIO_STUCK} AudioEndpointBuilder=StopPending\n")
    assert dm.stuck_why(log_file) == "builder"


def test_audio_that_wont_stop_gets_a_longer_second_wait_and_is_logged(monkeypatch, caplog):
    waits = []
    monkeypatch.setattr(dm, "_run", lambda cmd, timeout=60.0: 0)
    monkeypatch.setattr(dm, "_stopped_soon", lambda wait_s=None: waits.append(wait_s))
    monkeypatch.setattr(dm, "_end_stuck_engine", lambda: False)
    monkeypatch.setattr(dm, "_end_stuck_audio", lambda: [])
    monkeypatch.setattr(dm, "_services_up", lambda: "Audiosrv=StopPending")
    with caplog.at_level("WARNING"):
        assert dm._audio_service(False) is False
    assert waits == [None, dm.STOP_WAIT_S * 3]
    assert f"{dm.AUDIO_STUCK} Audiosrv=StopPending" in caplog.text


def test_every_admin_step_failure_word_can_be_counted():
    from soundboard.core.reports import usage
    assert {f"at-{w}" for w in dm.RAISED_WHERE} | set(dm.RAISED_WHAT) \
        | set(dm.RAISED_ERR) == set(usage.MIC_RAISED)
    assert set(dm.STUCK_WHICH) == set(usage.MIC_STUCK)
    assert set(dm.UNSTARTED_WHY) == set(usage.MIC_UNSTARTED)


@pytest.mark.parametrize("enum, kind", [
    ("USB", "usb"), ("BTHHFENUM", "bluetooth"), ("HDAUDIO", "built-in"),
    ("INTELAUDIO", "built-in"), ("ROOT", "virtual"), ("SWD", "virtual"),
    ("MMDEVAPI", "other"), ("", "other")])
def test_code_8_counts_what_kind_of_mic_it_was(monkeypatch, enum, kind):
    """Error 8 said nothing about the mic: its kind is counted, a fixed word, never a name."""
    from soundboard.core.reports import usage
    from engine.mic import micstate
    monkeypatch.setattr(micstate, "endpoint_for", lambda name: "{aaaa}")
    monkeypatch.setattr(micstate, "capture_endpoints",
                        lambda: [{"guid": "{aaaa}", "enum": enum}])
    assert micstate.mic_kind("Microphone (Some Mic)") == kind
    assert kind in usage.MIC_KINDS


def test_a_mic_windows_wont_run_the_effect_on_offers_the_cable(window, monkeypatch):  # noqa: F811
    """Not running: the card says what it knows (no guessing at "exclusive mode") and has
    the cable one click from Repair; clicking it really leaves the mic route."""
    w = window
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: True)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.statusctl._update_status()
        assert w.statusctl.setup_state == "unrouted"
        assert "exclusive" not in w.mic_reason.text()
        assert "virtual cable" in w.mic_reason.text()
        assert not w.btn_mic_cable.isHidden() and not w.btn_install.isHidden()
        w.btn_mic_cable.click()
        assert w.cfg.route == "cable"
    finally:
        w.engine.main_stream = None


def test_smart_app_control_blocking_the_effect_offers_only_the_cable(window, monkeypatch):  # noqa: F811
    """Not running with Smart App Control on: it blocks the effect's file (not signed), and
    a repair only puts the same kind of file back. The card says so and offers the cable,
    never Repair (an admin prompt and an audio restart for nothing)."""
    w = window
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: True)
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: True, raising=False)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.statusctl._update_status()
        assert w.statusctl.setup_state == "unrouted"
        assert w.mic_line.text() == "Smart App Control blocks it"
        assert "Smart App Control" in w.mic_reason.text()
        assert "Repair" not in w.mic_reason.text()
        assert not w.btn_install.isHidden() and w.btn_install.text() == "Use the cable"
        assert w.btn_mic_cable.isHidden() and w.btn_micredo.isHidden()   # (no twin, no Reinstall)
        assert w._install_icon == ("cable", "on_accent")   # (no admin prompt: no shield)
        monkeypatch.setattr(w.micctl, "attach_mic",
                            lambda *a, **k: pytest.fail("a repair was started"))
        w.btn_install.click()
        assert w.cfg.route == "cable"
    finally:
        w.engine.main_stream = None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' registry")
def test_smart_app_control_is_read_from_its_registry_value(monkeypatch):
    """On = enforced (1); evaluating (2) only watches, and off (0) or no value: not on."""
    import winreg

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    for value, on in ((1, True), (2, False), (0, False), (None, False)):
        def query(_k, name, v=value):
            assert name == "VerifiedAndReputablePolicyState"
            if v is None:
                raise FileNotFoundError
            return v, winreg.REG_DWORD
        monkeypatch.setattr(winreg, "OpenKey", lambda *a: Key())
        monkeypatch.setattr(winreg, "QueryValueEx", query)
        monkeypatch.setattr(dm, "_sac_seen", None)
        assert _REAL_SAC() is on, value


def test_a_working_mic_has_no_cable_button(window, monkeypatch):  # noqa: F811
    w = window
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.statusctl._update_status()
        assert w.btn_mic_cable.isHidden()
    finally:
        w.engine.main_stream = None


def test_the_mic_box_tick_is_level_with_its_headline(window, monkeypatch):  # noqa: F811
    """The big tick/warning icon in the mic box sits level with the headline next to
    it, not a few pixels lower (it is taller than one line of text)."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication
    w = window
    _routes(w, monkeypatch, "ready")
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w.engine, "main_stream", object())
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: False)
    monkeypatch.setattr(type(w.engine), "effect_alive", lambda self: True)
    w.show()
    w.statusctl._update_flow()
    QApplication.processEvents()
    box, icon, line = w.mic_status, w.mic_state_icon, w.mic_line
    mid = lambda wid: wid.mapTo(box, QPoint(0, 0)).y() + wid.height() / 2  # noqa: E731
    assert abs(mid(icon) - mid(line)) <= 1.5


def test_an_unlisted_error_or_exit_code_is_counted_as_its_number(tmp_path, monkeypatch):
    """err-other and code-other told nothing: the number itself goes out (failed())."""
    from soundboard import __version__
    from soundboard.core.reports import usage
    monkeypatch.setattr(usage, "_pending", [])
    monkeypatch.setattr(usage, "_warned", set())
    monkeypatch.setattr(usage, "_failed", set())
    log_file = tmp_path / "directmic-admin.log"
    log_file.write_text("Traceback (most recent call last):\n"
                        '  File "x/directmic.py", line 1700, in _make_ring\n'
                        "OSError: [WinError 1785] odd\n", encoding="utf-8")
    assert dm.raised_why(log_file) == ("ring", "other", "err-other")
    assert f"failed/{__version__}/mic-code-1/err-1785" in [flat_name(e) for e in usage._pending]
    monkeypatch.setattr(dm, "bundled_dll", lambda: Path(dm.__file__))
    monkeypatch.setattr(dm, "_elevated", lambda *a, **k: -1073741819)   # a crash
    assert dm.fail_kind(dm.install_on(GUID)) == "code-other"
    assert flat_name(usage._pending[-1]) == f"failed/{__version__}/mic-code/exit-3221225477"


@pytest.mark.parametrize("sent", [True, False])
def test_the_mic_card_says_when_a_log_went_to_us(window, monkeypatch, sent):  # noqa: F811
    """The log of a failed set-up goes by itself and names the mic, so the card says so,
    and only when one really went (Count me in off: none, no note)."""
    from soundboard.online.services import micreport
    w = window
    _routes(w, monkeypatch, "ready")
    monkeypatch.setattr(w.micctl, "_direct_not_running", lambda: True)
    monkeypatch.setattr(micreport, "send", lambda *a: sent)
    monkeypatch.setattr(w.micctl, "_log_sent", False)

    class S:
        def stop(self):
            pass
        close = stop
    w.engine.main_stream = S()
    try:
        w.routectl._show_route()
        w.micctl._mic_fail_kind = "code-8"
        w._attaching = True
        w.micctl._mic_attached(w.cfg.mic_device or "A mic",
                               dm.Failure(dm.effect_not_started(), "code-8"))
        assert w.mic_log_note.isHidden() is not sent
    finally:
        w.engine.main_stream = None


def test_count_me_in_lists_the_mic_log(qapp):
    from soundboard.features.settings import countdialog
    assert any("Mic log" in what for what, _ex, _why in countdialog.rows())
    d = countdialog.CountDialog()
    try:
        assert any("mic's name" in lab.text() for lab in d.findChildren(countdialog.QLabel))
    finally:
        d.deleteLater()


@pytest.mark.skipif(os.name != "nt", reason="GetTickCount64 is Windows-only")
def test_the_ring_tick_reads_all_64_bits():
    """ctypes reads an undeclared answer as a signed 32-bit int: after 24.8 days of uptime
    the tick came back negative, the ring's u64 tick couldn't take it and the mic effect
    never opened."""
    import ctypes

    from engine.mic import micring
    assert micring._GetTickCount64.restype is ctypes.c_uint64
    k = ctypes.WinDLL("kernel32")
    k.GetTickCount64.restype = ctypes.c_uint64
    assert abs(micring._tick() - k.GetTickCount64()) < 5000
    head = np.zeros(1, dtype=np.uint64)
    head[0] = micring._tick()      # what failed with "out of bounds for uint64"


@pytest.mark.parametrize("ago_ms, dead", [(0, False), (5000, True), (None, True)])
def test_effect_running_per_its_ring_is_never_not_running(window, monkeypatch,  # noqa: F811
                                                          tmp_path, ago_ms, dead):
    """The board's send stream shut or reopening while the effect runs on the mic: the
    ring file says it ran a block just now, so the card never says "Not running" and no
    not-running log goes out. A ring with no recent block still counts as dead."""
    import struct

    from engine.mic import micring
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    if ago_ms is not None:
        struct.pack_into("<Q", raw, 72, micring._tick() - ago_ms)
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)   # no ring open through it
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    sent = []
    monkeypatch.setattr(micreport, "send", lambda *a, **k: sent.append(k["own_mic"]) or True)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    assert w.micctl._direct_not_running() is dead
    assert sent == ([w.engine.own_mic_line] if dead else [])


@pytest.mark.parametrize("on,state,said", [
    ("{aa}", "", "this mic, last sound 0.5 s ago"),
    ("{bb}", "", "ANOTHER mic, last sound 0.5 s ago"),
    (None, "", "can't tell which, last sound 0.5 s ago"),
    ("{aa}", "never", "this mic, no sound since it opened"),
    ("{aa}", "closed", "closed"),
])
def test_the_mic_log_says_which_mic_the_app_itself_hears(window, monkeypatch, on,  # noqa: F811
                                                         state, said):
    """"Not running" rests on the app's own mic getting sound while the effect gets none:
    the log never said which mic that was (two can share a name), or if sound still came."""
    from types import SimpleNamespace

    from engine.playback import engine as eng
    e = window.engine
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(eng, "endpoint_of", lambda index: on)
    monkeypatch.setattr(e, "mic_stream", None if state == "closed" else SimpleNamespace(device=5))
    monkeypatch.setitem(e._last_cb, "mic", now - 0.5)
    monkeypatch.setattr(e, "_no_block", {"mic": now - 0.5} if state == "never" else {})
    monkeypatch.setattr(e, "_stall_mark", {})
    assert e.own_mic_line("{AA}") == f"the app's own mic: {said}"
    monkeypatch.setattr(e, "mic_stream", None)


@pytest.mark.parametrize("why", ["sac", "clarity", "enh-off", "never-ran", "stopped"])
@pytest.mark.parametrize("repaired", [False, True])
def test_not_running_is_counted_with_its_reason(window, monkeypatch, tmp_path,  # noqa: F811
                                                why, repaired):
    """Windows not running the effect on an open mic sent a log and was never counted, so
    the counts said nobody had it: it counts once, with the one word why, and once more
    when it runs again (after a repair, or by itself)."""
    import struct

    from engine.mic import micring
    from soundboard.core.reports import usage, usagenames
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    if why != "never-ran":
        struct.pack_into("<Q", raw, 72, max(1, micring._tick() - 90_000))
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(dm, "smart_app_control_on", lambda: why == "sac")
    monkeypatch.setattr(dm, "clarity_blocks", lambda name: why == "clarity")
    monkeypatch.setattr(dm, "enh_off_blocks", lambda name: why == "enh-off")
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    monkeypatch.setattr(micreport, "send", lambda *a, **k: True)
    counted = []
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    for _ in range(3):   # (the card asks every second)
        assert w.micctl._direct_not_running() is True
    assert counted == ["mic-effect-not-running", f"mic-effect-not-running-{why}"]
    if repaired:
        w.micctl._repair_since = True   # (attach_mic sets it)
    struct.pack_into("<Q", raw, 72, micring._tick())   # it runs again
    ring.write_bytes(bytes(raw))
    for _ in range(3):
        assert w.micctl._direct_not_running() is False
    assert counted[2:] == ["mic-effect-ran-again-" + ("repair" if repaired else "itself")]
    assert set(counted) <= set(usagenames.FEATURES)


@pytest.mark.parametrize("state, kind", [("wiped", "taken-off"), ("ready", "not-running")])
def test_a_mic_windows_took_it_off_is_not_logged_as_not_running(window, monkeypatch,  # noqa: F811
                                                                tmp_path, state, kind):
    """Logs 1437, 1438 and 1447 said "not running" for a mic Windows had taken the effect
    off, which the app already knew (one of those PCs was put right by itself): that log
    has its own name, and it isn't counted as an effect Windows won't run."""
    from engine.mic import micring
    from soundboard.core.reports import usage
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    ring.write_bytes(bytes(micring.new_ring_bytes()))
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: state)
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    sent, counted = [], []
    monkeypatch.setattr(micreport, "send", lambda cfg, k, *a, **kw: sent.append(k) or True)
    monkeypatch.setattr(usage, "used", counted.append)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    for _ in range(3):
        w.micctl._direct_not_running()
    assert sent == [kind]
    assert ("mic-effect-not-running" in counted) is (state == "ready")


@pytest.mark.parametrize("how", ["set-up", "recovery"])
def test_a_set_up_that_didnt_start_sends_one_log(window, monkeypatch, tmp_path, how):  # noqa: F811
    """Seen on one PC: a set-up ended with code 8 (Windows never started the effect),
    and 6 seconds later the card's "not running" sent the same log again. It works after
    another try and then stops: that's a new one, and goes."""
    from engine.mic import micring
    from soundboard.features.setup.devices import audiorecovery
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    ring.write_bytes(bytes(micring.new_ring_bytes()))
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(w, "tell", lambda *a, **k: None)
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    sent = []
    monkeypatch.setattr(micreport, "send", lambda cfg, k, *a, **kw: sent.append(k) or True)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)

    def ended(why):
        if how == "set-up":
            w.micctl._mic_fail_kind = why
            w.micctl._mic_attached("My mic", why and "It didn't start")
        else:
            r = audiorecovery.recovery_of(w)
            r._why = why
            r._finished("reinstall", why and "It didn't start", "ready")

    def dead():   # (recovery opens the devices again: the mic is open here)
        monkeypatch.setattr(w.engine, "mic_stream", object())
        w._attaching = False
        w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
        return w.micctl._direct_not_running()
    ended("code-8")
    assert dead() is True   # (the card still says so)
    assert len(sent) == 1 and sent[0].endswith("code-8")
    ended("")
    assert dead() is True
    assert sent[1:] == ["not-running"]


def test_a_not_running_log_waits_to_see_the_effect_still_off(window, monkeypatch,  # noqa: F811
                                                             tmp_path):
    """Its stream restarting, the effect really stops for a few seconds and the card says
    so; the log takes seconds to build, and by then it can run again: the log asks the
    ring once more and goes only while the effect is still off."""
    import struct

    from engine.mic import micring
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 72, micring._tick() - 9000)   # stopped 9 s ago
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    sent = []
    monkeypatch.setattr(micreport, "send", lambda *a, **k: sent.append(k) or True)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    assert w.micctl._direct_not_running() is True
    (kw,) = sent
    assert kw["still"]() is True   # still off: it would go
    struct.pack_into("<Q", raw, 72, micring._tick())   # running again
    ring.write_bytes(bytes(raw))
    assert kw["still"]() is False   # back by itself: it doesn't


def test_no_not_running_while_the_mic_is_being_set_up(window, monkeypatch,  # noqa: F811
                                                      tmp_path):
    """While the set-up (or the app's own repair) puts the effect on the mic, it waits up
    to a minute and more for Windows to start it, and the card shows that step: the effect
    not running yet is no "Not running", and no not-running log goes out over the
    set-up's own (it sends one itself if it fails)."""
    from engine.mic import micring
    from soundboard.online.services import micreport
    w = window
    ring = tmp_path / "ring2.bin"
    ring.write_bytes(bytes(micring.new_ring_bytes()))   # the effect never ran
    monkeypatch.setattr(micring, "ring_path", lambda: ring)
    w.cfg.mic_device = "My mic"
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(w.engine, "effect_alive", lambda: False)
    monkeypatch.setattr(w.engine, "mic_stream", object())
    monkeypatch.setattr(type(w.engine), "mic_stalled", lambda self: False)   # sound comes
    sent = []
    monkeypatch.setattr(micreport, "send", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr(w.micctl, "_not_running_sent", False)
    monkeypatch.setattr(w, "_attaching", True)
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    assert w.micctl._direct_not_running() is False
    assert not sent
    # set-up done and the effect still off: the grace starts over from here
    monkeypatch.setattr(w, "_attaching", False)
    assert w.micctl._direct_not_running() is False
    w.micctl._direct_dead_since = time.monotonic() - w.DIRECT_GRACE_S - 1
    assert w.micctl._direct_not_running() is True
    assert len(sent) == 1


def test_a_tick_from_before_a_restart_is_not_running(ring_file):
    """The ring file outlives a restart and GetTickCount64 starts again from 0 at boot, so
    the effect's last tick from before it is ahead of the clock (a log read "last block
    -15868.9 s ago"). That read as a fresh block: a dead effect looked like it ran, and the
    card hid the failure. A tick a few ms ahead (the effect wrote it just after we read the
    clock) is still a running effect."""
    w = dm.RingWriter(ring_file)
    try:
        w._set("mic_rate", 48000)
        now = dm._tick()
        before = now + 15_868_900
        w._mtick[0] = before
        slot = w.slots[0]
        slot["owner"], slot["tick"] = 2, before
        assert not w.effect_alive(now)
        assert not w.mic_live(now)
        assert len(w.live_slots(now)) == 0
        w._mtick[0] = now + 10
        slot["tick"] = now + 10
        assert w.effect_alive(now) and w.mic_live(now) and len(w.live_slots(now)) == 1
    finally:
        w.close()


def test_a_board_from_before_a_restart_is_not_another_board(ring_file):
    """The board's last write from before a restart is ahead of the clock too: with its old
    pid now used by another program, that read as another board sending into the mic."""
    w = dm.RingWriter(ring_file)
    try:
        w._set("enabled", 1)
        w._set("board_pid", os.getppid())       # a live process, not this one
        w._btick[0] = dm._tick() + 15_868_900
        w.claim()
        assert int(w._get("board_pid")) == os.getpid()
    finally:
        w.close()


def test_two_mics_with_one_name_get_the_effect_on_the_one_picked(monkeypatch):
    # front and back jacks with the same name: the registry lists them in another order
    # than Windows (and so the app's mic list), so "#2" is Windows' second one
    name = "Microphone (HD Audio)"
    monkeypatch.setattr(dm, "capture_endpoints", lambda: [
        {"guid": "{b}", "name": name, "active": True},
        {"guid": "{a}", "name": name, "active": True}])
    monkeypatch.setattr(dm, "_engine_name", lambda n: None)
    monkeypatch.setattr(dm, "_windows_mics", lambda: [("{a}", name), ("{b}", name)])
    assert dm.mic_lookup(name) == ("{a}", "")
    assert dm.mic_lookup(name + " #2") == ("{b}", "")
    assert dm.mic_lookup(name + " #3") == (None, "off")   # that jack isn't there now


def test_a_second_copys_tile_keeps_its_number():
    from soundboard.features.setup.wizard.wizardkit import _split_name
    assert _split_name("Microphone (HD Audio Device) #2") == ("HD Audio Device #2",
                                                              "Microphone")
    assert _split_name("Microphone (HD Audio Device)") == ("HD Audio Device", "Microphone")
