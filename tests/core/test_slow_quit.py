"""Quitting with several things that don't answer (soundboard.core.runtime.quitclock): the
polite waits share one limit instead of adding up, and what's the user's is still kept."""
import json
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from soundboard.core.diagnostics import exitwatch
from soundboard.core.runtime import quitclock
from soundboard.core.userdata import trash
from soundboard.features.setup import discordtalk
from soundboard.online.network import netlog, tor
from soundboard.online.youtube import ytworker
from soundboard.sounds import library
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
