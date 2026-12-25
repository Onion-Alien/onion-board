"""Quitting with several things that don't answer (soundboard.core.runtime.quitclock): the
polite waits share one limit instead of adding up, and what's the user's is still kept."""
import ctypes
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from soundboard.core.diagnostics import exitwatch
from soundboard.core.reports import usage
from soundboard.core.runtime import quitclock
from soundboard.core.userdata import trash
from soundboard.features.setup import discordtalk
from soundboard.online.network import netlog, tor
from soundboard.online.youtube import ytworker
from soundboard.sounds import library, saving
from soundboard.ui.kit import worker
from test_mainwindow import window  # noqa: F401 - the real window, offscreen


@pytest.fixture
def stuck():
    """Set at the end of the test: whatever still waits on it lets go."""
    gate = threading.Event()
    yield gate
    gate.set()


class StuckProc:
    """A helper process that doesn't end, however it's asked."""
    pid, returncode = 1, None

    def __init__(self):
        self.killed = False

    def poll(self):
        return None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        time.sleep(timeout)
        raise subprocess.TimeoutExpired("stuck", timeout)


def test_several_stuck_steps_share_one_limit(window, monkeypatch, stuck):  # noqa: F811
    monkeypatch.setattr(quitclock, "QUIT_S", 0.5)
    ended = []
    monkeypatch.setattr(exitwatch, "stopped", lambda: ended.append("stopped"))
    # Discord's files don't read (4 s), and it's one this app set up
    (library.APP_DIR / "discord-backup" / "discord").mkdir(parents=True)
    window.cfg.discord_restore = True
    monkeypatch.setattr(discordtalk, "restore", lambda *a, **k: stuck.wait(30) and [])
    handed = []
    monkeypatch.setattr(discordtalk, "start_helper", lambda *a, **k: handed.append(a[2]))
    # tor.exe stays (3 s)
    t, tor_proc = tor.Tor(), StuckProc()
    t._proc = tor_proc
    monkeypatch.setattr(tor, "_tor", t)
    # so does a download helper (5 s)
    dl = ytworker._Helper.__new__(ytworker._Helper)
    dl.proc, dl.conn = StuckProc(), SimpleNamespace(close=lambda: None, closed=False)
    monkeypatch.setattr(ytworker, "_idle", [dl])
    # both lists of clips are still at something (5 s each)
    window.apps.shelf._worker = worker.run(lambda: stuck.wait(30), name="stuck-clips")
    window.voice.recordings._worker = worker.run(lambda: stuck.wait(30), name="stuck-takes")
    # the network history's disk (3 s), and a sound device's driver (5 s)
    netlog._io(stuck.wait, 30)
    window.engine.devices.run(lambda: stuck.wait(30))

    window.cfg.mon_vol = 0.37
    t0 = time.monotonic()
    window.shutdown()
    took = time.monotonic() - t0
    # (one after another they took 30 s)
    assert took < 12, f"{took:.1f} s"
    assert json.loads(library.CONFIG_PATH.read_text("utf-8"))["mon_vol"] == 0.37
    assert ended == ["stopped"]
    assert handed == [["discord"]]   # not put back in time: the helper does it
    assert tor_proc.killed and dl.proc.killed
    assert not quitclock.quitting()


def test_quitting_lists_removed_sounds_but_leaves_the_recycle_bin(window, monkeypatch,  # noqa: F811
                                                                 stuck):
    """A removed sound is always in Recently deleted before the app ends. What was in there
    too long goes to Windows' Recycle Bin, which can take ages: that isn't waited out."""
    monkeypatch.setattr(quitclock, "QUIT_S", 0.5)
    old = trash.Item("old", trash.SOUND, "Old", 0, {"id": "old", "name": "Old", "file": ""})
    trash.folder().mkdir(parents=True, exist_ok=True)
    trash._save([old])
    destroying = threading.Event()
    monkeypatch.setattr(trash, "_destroy",
                        lambda _i: (destroying.set(), stuck.wait(30)))
    window.rmctl.remove_sound("s0")
    window.rmctl._finish_removals()   # the Undo bar went
    assert destroying.wait(10)        # Windows is at it...
    window.rmctl.remove_sound("s1")   # ...and one more is removed just before closing
    t0 = time.monotonic()
    window.shutdown()
    assert time.monotonic() - t0 < 12
    assert {i.data["id"] for i in trash.items(trash.SOUND)} == {"s0", "s1"}
    assert trash._read_held() == []
    assert json.loads(library.CONFIG_PATH.read_text("utf-8"))["sounds"] == []


def test_the_clock_only_runs_while_quitting(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(quitclock, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert quitclock.left(5.0) == 5.0 and not quitclock.quitting()
    with quitclock.running():
        assert quitclock.quitting()
        assert quitclock.left(5.0) == quitclock.QUIT_S
        assert quitclock.left(1.0) == 1.0   # its own limit, when that's shorter
        now[0] += quitclock.QUIT_S - 0.5
        assert quitclock.left(5.0) == 0.5
        now[0] += 60
        assert quitclock.left(5.0) == quitclock.LEAST_S
        assert quitclock.left(5.0, least=0.3) == 0.3
        assert quitclock.left(0.01) == 0.01
    assert quitclock.left(5.0) == 5.0


def test_stopping_tor_isnt_held_up_by_a_question_it_never_answered():
    """Asking tor.exe to go waits its turn on the control connection, which another thread
    can hold for 10 s while Tor says nothing."""
    ctrl = tor.ControlClient.__new__(tor.ControlClient)
    ctrl.sock = SimpleNamespace(close=lambda: None)
    ctrl._buf, ctrl._lock = b"", threading.Lock()
    ended = threading.Event()
    with ctrl._lock:
        def end():
            tor.Tor._end(SimpleNamespace(), None, None, ctrl)
            ended.set()
        threading.Thread(target=end, daemon=True).start()
        assert ended.wait(8)


def held_open(path):
    """`path` open the way a virus scanner or backup tool has it: it reads, but can't be
    replaced. Returns what lets go of it."""
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = ctypes.c_void_p
    # read, sharing reads and writes but not deletes, an existing file
    h = k32.CreateFileW(str(path), 0x80000000, 1 | 2, None, 3, 0, None)
    assert h not in (None, ctypes.c_void_p(-1).value)
    return lambda: k32.CloseHandle(ctypes.c_void_p(h))


def counting(window, monkeypatch, send):   # noqa: F811
    monkeypatch.setattr(usage, "enabled", lambda *a: True)
    monkeypatch.setattr(usage, "_off", lambda *a: False)
    monkeypatch.setattr(usage, "send", send)
    window.cfg.stats_events = [usage.event("x")]
    window.cfg.save()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file locks")
def test_a_locked_config_is_waited_for_once(window, monkeypatch):  # noqa: F811
    """The settings are saved, then once more when the usage count went: a file something
    held open was waited for all over again."""
    monkeypatch.setattr(quitclock, "QUIT_S", 0.3)
    monkeypatch.setattr(saving, "CONFIG_LOCK_WAIT_S", 2.0)
    counting(window, monkeypatch, lambda *a, **k: True)
    window.cfg.mon_vol = 0.37
    let_go = held_open(library.CONFIG_PATH)
    t0 = time.monotonic()
    try:
        window.shutdown()
        took = time.monotonic() - t0
    finally:
        let_go()
    assert 2.0 <= took < 3.6, f"{took:.1f} s"


def test_end_task_waits_for_nothing_and_ends_cleanly(window, monkeypatch, stuck):  # noqa: F811
    """Windows ends the app about half a second after Task Manager's End task: a count sent
    then was waited for (2 s at most), so the run was cut off there and counted twice."""
    sent, ended = [], []
    counting(window, monkeypatch, lambda *a, **k: (sent.append(a), stuck.wait(2)))
    monkeypatch.setattr(exitwatch, "stopped", lambda: ended.append("stopped"))
    from soundboard.core import app
    monkeypatch.setattr(app, "end_process", lambda code: ended.append(code))
    window.cfg.mon_vol = 0.37
    t0 = time.monotonic()
    window.end_now()
    assert time.monotonic() - t0 < 1.5   # (0.1 s; a busy test PC)
    assert ended == ["stopped", 0]
    assert not sent
    saved = json.loads(library.CONFIG_PATH.read_text("utf-8"))
    assert saved["mon_vol"] == 0.37
    assert "x" in [e["name"] for e in saved["stats_events"]]   # goes with the next count
    assert not quitclock.hurried()


def test_a_quit_that_never_moved_sounds_writes_no_move_list(window):  # noqa: F811
    window.shutdown()
    assert not window.movectl.mover.path.exists()


def test_every_quit_step_has_a_name_the_report_takes(window, monkeypatch):  # noqa: F811
    """One it doesn't take (too long) would leave the step before it as the slow one."""
    names = []
    monkeypatch.setattr(exitwatch, "quitting_step", names.append)
    window.shutdown()
    assert names[0] == "MainWindow.hide" and len(names) > 30
    assert [n for n in names if not exitwatch._QUIT_STEP.fullmatch(n)] == []


def test_waiting_for_a_locked_file_counts_the_tries_themselves(tmp_path, monkeypatch):
    """On a slow disk each try takes a while too: only the pauses between them were
    counted, and a 4 s limit on config.json took 12 s."""
    tries = []

    def locked(*_a, **_k):
        tries.append(1)
        time.sleep(0.2)
        raise PermissionError("locked")
    t0 = time.monotonic()
    with pytest.raises(PermissionError):
        saving.retry_locked(locked, 0.5)
    assert time.monotonic() - t0 < 1.0 and len(tries) >= 2
    monkeypatch.setattr(saving.tempfile, "mkstemp", locked)
    t0 = time.monotonic()
    with pytest.raises(PermissionError):
        saving._durable_tmp(tmp_path / "x.json", "{}", 0.5)
    assert time.monotonic() - t0 < 1.0
