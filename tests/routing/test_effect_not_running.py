"""The mic effect is on the mic, but Windows doesn't run it: what others hear goes through the
cable until it does, and never moves only because the mic is quiet or shut."""
import logging
import struct
import time

import pytest
from test_mainwindow import window  # noqa: F401  (fixture)

from engine.mic import directmic as dm
from engine.mic import micring
from engine.playback import engine as eng
from soundboard.online.services import micreport

CABLE_IN = "CABLE Input (VB-Audio Virtual Cable)"
MIC = "Microphone (Realtek(R) Audio)"


class Pc:
    """The window sending into MIC with the effect on it, and what Windows does about it."""

    def __init__(self, w, monkeypatch, tmp_path, caplog):
        self.w, self.patch, self.caplog = w, monkeypatch, caplog
        self.ring = tmp_path / "ring2.bin"
        self.ring.write_bytes(micring.new_ring_bytes())
        self.opened, self.cables, self.state = [], [CABLE_IN], "ready"
        self.sound = True   # the app's own mic is open and gets sound
        self.run = False    # Windows runs the effect
        monkeypatch.setattr(micring, "ring_path", lambda: self.ring)
        monkeypatch.setattr(dm, "status", lambda name=None: self.state)
        monkeypatch.setattr(dm, "endpoint_for", lambda name: "{aa}")
        monkeypatch.setattr(eng, "virtual_outputs", lambda: list(self.cables))
        monkeypatch.setattr(micreport, "send", lambda *a, **k: True)
        monkeypatch.setattr(w.engine, "effect_alive",
                            lambda: self.run and w.engine.names["main"] == dm.DEVICE)
        monkeypatch.setattr(type(w.engine), "mic_stalled", lambda e: not self.sound)
        monkeypatch.setattr(w.engine, "mic_stream", object())
        monkeypatch.setattr(w.engine, "set_main_device", self._open)
        monkeypatch.setattr(w.devctl, "_device_job", lambda plan, then=None: then(plan()()))
        monkeypatch.setattr(w.micctl, "_cable_ends", lambda *_a: None)
        monkeypatch.setattr(type(w), "DIRECT_GRACE_S", 0.0)
        c = w.cfg
        c.route, c.mic_device, c.main_device, c.mon_device = "mic", MIC, None, "Headphones"
        w.engine.names["main"] = dm.DEVICE
        caplog.set_level(logging.INFO, "soundboard.features.routing.miccontrol")

    def _open(self, name):
        self.opened.append(name)
        self.w.engine.names["main"] = name

    def seconds(self, n=1):
        """`n` of the window's once-a-second looks."""
        for _ in range(n):
            if self.run:
                with open(self.ring, "r+b") as f:
                    f.seek(72)
                    f.write(struct.pack("<Q", micring._tick()))
            self.w.micctl._follow_mic_effect()
            time.sleep(0.02)   # (Windows' clock moves every 16 ms)

    def stop(self):
        """Windows stops running it: its last block is a while ago."""
        self.run = False
        with open(self.ring, "r+b") as f:
            f.seek(72)
            f.write(struct.pack("<Q", max(1, micring._tick() - 60_000)))

    @property
    def said(self):
        return [r.getMessage() for r in self.caplog.records if "what others hear" in r.getMessage()]


@pytest.fixture
def pc(window, monkeypatch, tmp_path, caplog):  # noqa: F811
    return Pc(window, monkeypatch, tmp_path, caplog)


def test_never_loaded_the_cable_carries_the_sounds(pc):
    pc.seconds(5)
    assert pc.opened == [CABLE_IN]   # once, and it stays there
    assert pc.said == ["Windows isn't running the mic effect: what others hear goes into the cable"]
    pc.w.engine.main_stream = type("S", (), {"stop": lambda s: None, "close": lambda s: None})()
    try:
        pc.sound = False   # (the mic going quiet changes nothing about that)
        pc.patch.setattr(pc.w.micctl, "mic_no_sound", lambda: False)
        pc.w.statusctl._update_status()
        assert pc.w.statusctl.setup_state == "unrouted"   # never "Your sounds go into your mic"
    finally:
        pc.w.engine.main_stream = None


@pytest.mark.parametrize("why", ["none", "obs", "headphones"])
def test_never_loaded_and_no_cable_to_spare(pc, why):
    """No cable, or it's the stream output or the headphones: nothing moves."""
    if why == "none":
        pc.cables = []
    elif why == "obs":
        pc.w.cfg.obs_device = "CABLE In 16ch (VB-Audio Virtual Cable)"   # its other end
        pc.w.engine.names["obs"] = pc.w.cfg.obs_device
    else:
        pc.w.cfg.mon_device = CABLE_IN
    pc.seconds(5)
    assert pc.opened == [] and pc.said == []


def test_a_failed_set_up_never_says_the_effect_works(pc):
    """The set-up put it on the mic, Windows never loaded it (code 8): the sounds stay on the
    cable. The log said "the mic effect works now" and they went where nobody heard them."""
    pc.w.engine.names["main"] = CABLE_IN
    pc.state = "missing"
    pc.seconds(2)
    pc.state = "ready"
    pc.sound = False   # (before the app's own mic is back after the audio restart too)
    pc.seconds(2)
    pc.sound = True
    pc.seconds(3)
    assert pc.opened == [] and pc.said == []


def test_a_repair_that_fails_with_code_8_goes_to_the_cable_at_once(pc):
    pc.sound = False   # nothing else can tell yet
    pc.patch.setattr(type(pc.w), "tell", lambda *a, **k: None)
    pc.w.micctl._mic_fail_kind = "code-8"
    pc.w.micctl._mic_attached(MIC, "Windows didn't start it (code 8)")
    pc.seconds(2)
    assert pc.opened == [CABLE_IN]


def test_loaded_late_the_sounds_move_into_the_mic(pc):
    pc.w.engine.names["main"] = CABLE_IN
    pc.seconds(3)
    assert pc.opened == []
    pc.run = True
    pc.seconds(4)
    assert pc.opened == [dm.DEVICE]
    assert pc.said == ["the mic effect works now: what others hear goes into the mic"]


@pytest.mark.parametrize("mic", ["quiet", "shut"])
def test_an_idle_mic_moves_nobody(pc, mic):
    """The effect only runs while the mic is recorded: not running then says nothing."""
    pc.run = True
    pc.seconds(2)
    pc.stop()
    if mic == "quiet":
        pc.sound = False
    else:
        pc.w.engine.mic_stream = None
    pc.seconds(10)
    assert pc.opened == [] and pc.said == []


def test_an_idle_mic_moves_nobody_back_either(pc):
    pc.seconds(3)
    assert pc.opened == [CABLE_IN]
    pc.w.engine.mic_stream = None
    pc.seconds(10)
    assert pc.opened == [CABLE_IN]


def test_it_stops_later_and_runs_again(pc):
    pc.run = True
    pc.seconds(3)
    pc.stop()
    pc.seconds(3)
    assert pc.opened == [CABLE_IN]
    pc.run = True
    pc.seconds(3)
    assert pc.opened == [CABLE_IN, dm.DEVICE]


def test_still_starting_after_a_set_up_is_not_stopped(pc):
    """Windows gets its time to load it before the sounds go to the cable."""
    pc.w._settle_until = time.monotonic() + 60
    pc.seconds(4)
    assert pc.opened == []
    pc.w._settle_until = 0.0
    pc.seconds(3)
    assert pc.opened == [CABLE_IN]


def test_another_mic_is_tried_afresh(pc):
    pc.seconds(3)
    assert pc.w.routectl._main_name() == CABLE_IN
    pc.w.cfg.mic_device = "Another mic"
    assert pc.w.routectl._main_name() == dm.DEVICE


def test_the_cable_instead_is_counted_once(pc, monkeypatch):
    from soundboard.core.reports import usage
    used = []
    monkeypatch.setattr(usage, "used", used.append)
    pc.seconds(6)
    assert used.count("mic-effect-cable-instead") == 1


def test_on_the_cable_only_the_picked_mics_effect_counts(pc):
    """The effect can be on several mics: the ring names the picked one, so another one's
    effect running doesn't look like this one's (the sounds went back and forth)."""
    pc.seconds(3)
    raw = pc.ring.read_bytes()
    assert struct.unpack_from("<I", raw, 112)[0] == micring.mic_hash("{aa}")


def test_watching_leaves_a_sending_board_alone(tmp_path):
    ring = tmp_path / "ring2.bin"
    micring.watch_mic("{aa}", ring)   # not made yet: nothing happens
    assert not ring.exists()
    ring.write_bytes(micring.new_ring_bytes())

    def only():
        return struct.unpack_from("<I", ring.read_bytes(), 112)[0]

    def board(ago_ms):
        with open(ring, "r+b") as f:
            f.seek(24)
            f.write(struct.pack("<QI", micring._tick() - ago_ms, 1))
    board(0)   # another copy sends into a mic right now
    micring.watch_mic("{aa}", ring)
    assert only() == 0
    board(60_000)   # one that ended without a word
    micring.watch_mic("{aa}", ring)
    assert only() == micring.mic_hash("{aa}")
    assert len(ring.read_bytes()) == micring.FILE_BYTES
