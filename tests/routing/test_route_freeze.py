"""Every click that changes where the sounds go opens its devices on the device thread.
Some still did it in the window: another thread holding the devices (a recovery on a
hung driver) froze it for as long, on one first run until it was killed. Each test
holds them, makes the call and checks it comes straight back, then lets go and checks
the sounds went where they were sent."""
import threading
import time
import weakref

import pytest
from PySide6.QtCore import QEvent

from conftest import devices_done, process_events
from engine.mic import directmic
from engine.playback import engine as eng
from engine.playback import openwhy
from soundboard.features.routing import devicecontrol
from soundboard.features.setup.wizard import cablestep, setupwizard, wizardkit
from test_setupwizard import devices, main, resume, wizard  # noqa: F401  (fake devices)

CABLE = "CABLE Input (VB-Audio Virtual Cable)"
OTHER = "Voicemeeter In 1 (VB-Audio Voicemeeter VAIO)"
QUICK_S = 0.5   # what the UI thread may spend on it
START_HOLD_S = 20   # longer than a busy PC takes to build the window


class Held:
    """The devices, held by another thread until let go (or, on code that waits for
    them, long enough to fail the test)."""

    def __init__(self, most_s: float = 2):
        self.most_s = most_s
        self.go, self.held = threading.Event(), threading.Event()
        self.t = threading.Thread(target=self._hold, daemon=True)
        self.t.start()
        assert self.held.wait(5)

    def _hold(self):
        with eng.DEVICES:
            self.held.set()
            self.go.wait(self.most_s)

    def let_go(self):
        self.go.set()
        self.t.join(5)


def openers(monkeypatch):
    """(what was opened, the devices that don't open), by engine methods that, like the
    real ones, hold the devices."""
    log = []
    fails = set()

    def opener(key):
        def set_device(self, name):
            with eng.DEVICES:
                log.append((key, name))
                if key == "copies":
                    self.copy_names = tuple(name)
                    return
                self.names[key] = name
                self.errors.pop(key, None)
                if name in fails:
                    self.errors[key] = "can't open it"
        return set_device
    for key, method in (("main", "set_main_device"), ("mic", "set_mic_device"),
                        ("mon", "set_mon_device"), ("obs", "set_obs_device"),
                        ("copies", "set_copy_devices")):
        monkeypatch.setattr(eng.Engine, method, opener(key))
    return log, fails


@pytest.fixture
def opened(wizard, monkeypatch):  # noqa: F811
    w, _wiz = wizard
    devices_done(w)
    log, fails = openers(monkeypatch)
    monkeypatch.setattr(w, "toast", lambda *a, **k: None)
    w.opened, w.fails = log, fails
    return log


@pytest.fixture
def held(opened):
    h = Held()
    yield h
    h.let_go()


def quick(fn, *a, **k):
    t0 = time.monotonic()
    fn(*a, **k)
    took = time.monotonic() - t0
    assert took < QUICK_S, f"the window waited {took:.1f}s for the devices"


def sent_to(w, held):
    """Nothing opened while they're held; then the last device others are sent into."""
    assert w.opened == []
    held.let_go()
    devices_done(w)
    assert w.engine.devices.claim()   # nothing kept the device thread
    w.engine.devices.release()
    return [name for key, name in w.opened if key == "main"][-1:]


@pytest.mark.parametrize("choice, into", [(OTHER, OTHER), (wizardkit.NOWHERE, None),
                                          ("cable", CABLE)])
def test_the_guide_s_pick_never_waits_for_the_devices(wizard, held, choice, into):  # noqa: F811
    w, wiz = wizard
    w.cfg.route = "cable" if choice != "cable" else "off"
    quick(wiz._pick_route, choice)
    assert sent_to(w, held) == [into]


def on_the_mic(monkeypatch):
    monkeypatch.setattr(directmic, "status", lambda name=None: "ready")


def test_the_guide_going_to_a_mic_that_s_set_up_never_waits(wizard, held, monkeypatch):  # noqa: F811
    w, wiz = wizard
    on_the_mic(monkeypatch)
    w.cfg.route = "cable"
    quick(wiz.recheck_cable, rescan=False)          # opened on the step: it uses the mic
    assert w.cfg.route == "mic" and sent_to(w, held) == [directmic.DEVICE]


def test_the_guide_s_use_my_mic_never_waits(wizard, held, monkeypatch):  # noqa: F811
    w, wiz = wizard
    on_the_mic(monkeypatch)
    w.cfg.route = "cable"
    quick(wiz.attach_mic)
    assert w.cfg.route == "mic" and sent_to(w, held) == [directmic.DEVICE]


def test_the_guide_s_cable_install_never_waits(wizard, held, devices, monkeypatch):  # noqa: F811
    w, wiz = wizard
    devices["cable"] = False
    w.cfg.route = "mic"
    monkeypatch.setattr(cablestep, "_installer", None)   # (put back: no install left going)
    monkeypatch.setattr(setupwizard.subprocess, "Popen",
                        lambda a, **k: type("P", (), {"poll": lambda self: None})())
    quick(wiz.install_cable)
    wiz._proc = None
    assert w.cfg.route == "cable" and sent_to(w, held) == [None]


@pytest.mark.parametrize("gone", [False, True])
def test_use_the_cable_instead_never_waits(wizard, held, gone):  # noqa: F811
    w, _wiz = wizard
    w.cfg.route, w._cable_gone = "mic", gone
    quick(w.micctl.use_cable_instead)
    assert w.cfg.route == "cable" and sent_to(w, held) == [None if gone else CABLE]


def test_a_mic_set_up_that_worked_never_waits(wizard, held, monkeypatch):  # noqa: F811
    w, _wiz = wizard
    on_the_mic(monkeypatch)
    quick(w.micctl._mic_attached, w.cfg.mic_device, "")
    assert w.cfg.route == "mic" and sent_to(w, held) == [directmic.DEVICE]


def test_picking_your_real_mic_never_waits(wizard, held, monkeypatch):  # noqa: F811
    w, _wiz = wizard
    on_the_mic(monkeypatch)
    w.cfg.route = "cable"
    quick(w.routectl.use_real_mic, "Desk Mic")
    assert w.cfg.route == "mic" and sent_to(w, held) == [directmic.DEVICE]


def test_also_play_on_never_waits(wizard, held):  # noqa: F811
    w, _wiz = wizard
    w.cfg.route = "cable"
    quick(w.routectl.set_also_send_at, 0, "Speakers")
    assert w.cfg.also_send == ["Speakers"] and w.opened == []
    sent_to(w, held)
    assert ("copies", ["Speakers"]) in w.opened


def test_removing_the_cable_never_waits(wizard, held):  # noqa: F811
    w, _wiz = wizard
    w.cfg.route = "mic"                             # (the cable carries the sounds meanwhile)
    w.engine.names["main"] = CABLE
    w.micctl._rmcable_release = lambda *a: None
    quick(w.micctl._cable_removed, "")
    assert sent_to(w, held) == [None]               # nothing goes into it any more


def test_of_two_quick_picks_the_last_wins(wizard, held):  # noqa: F811
    w, wiz = wizard
    quick(wiz._pick_route, OTHER)
    quick(wiz._pick_route, "Speakers")
    assert sent_to(w, held) == ["Speakers"]
    assert w.engine.names["main"] == "Speakers" and wiz.route_ok()


def test_the_guide_says_it_s_checking_until_the_device_opened(wizard, held):  # noqa: F811
    w, wiz = wizard
    wiz.go(wiz.send_index)
    w.fails.add(OTHER)
    wiz._pick_route(OTHER)
    assert not wiz.route_ok() and wiz.cable_status.text() == "Checking…"
    assert wiz.next_why.isHidden()                  # no reason to skip it: it isn't known yet
    assert sent_to(w, held) == [OTHER]
    assert not wiz.route_ok() and "Couldn't open" in wiz.cable_status.text()
    assert not wiz.next_why.isHidden()
    wiz._pick_route("Speakers")                     # another one: works
    devices_done(w)
    assert wiz.route_ok() and "Speakers" in wiz.cable_status.text()
    assert wiz.next_why.isHidden()


def test_closing_the_guide_meanwhile_keeps_the_pick(wizard, held, monkeypatch):  # noqa: F811
    w, wiz = wizard
    wiz._pick_route(OTHER)
    wiz.reject()
    monkeypatch.setattr(wiz, "recheck_cable", lambda **k: pytest.fail("the guide is closed"))
    assert sent_to(w, held) == [OTHER]


def test_quitting_meanwhile_opens_nothing(wizard, held, qapp):  # noqa: F811
    w, wiz = wizard
    wiz._pick_route(OTHER)
    w._shut_down = True
    held.let_go()
    assert process_events(qapp, lambda: not w.engine.devices.busy, 8)
    assert w.opened == []
    w._shut_down = False                            # (the fixture closes it)


def test_a_device_list_that_fails_lets_go_of_the_devices(wizard, opened, monkeypatch):  # noqa: F811
    w, wiz = wizard

    def broken(force=False):
        raise RuntimeError("no list")
    with monkeypatch.context() as m:
        m.setattr(w.routectl, "_send_plan", broken)
        with pytest.raises(RuntimeError):
            wiz._pick_route(OTHER)
    assert wiz._opening is None                     # not left on "Checking…"
    wiz._pick_route("Speakers")
    devices_done(w)
    assert w.engine.names["main"] == "Speakers" and wiz.route_ok()


def test_the_device_thread_never_keeps_what_the_answer_holds(wizard, opened):  # noqa: F811
    """It kept its last job until the next one: a guide closed meanwhile was then freed
    there, and freeing Qt objects off the UI thread crashes."""
    w, _wiz = wizard

    class Guide:
        pass
    guide = Guide()
    ref, got = weakref.ref(guide), []
    w.devctl._device_job(lambda: lambda: "done", lambda r, g=guide: got.append((r, type(g))))
    del guide
    devices_done(w)
    assert got == [("done", Guide)] and ref() is None


@pytest.fixture
def start(qapp, app_dir, devices, monkeypatch):  # noqa: F811
    """start(): the app's window, built and closed again."""
    windows = []

    def start():
        windows.append(main.MainWindow())
        return windows[-1]
    yield start
    for w in windows:
        w.soundctl._load_thread.join(15)
        w.close()
        w.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_a_start_never_waits_for_a_driver_that_holds_the_devices(start, monkeypatch):
    """PortAudio's list, read on its own thread, holds them for as long as a slow driver
    takes: the window came up only after that."""
    monkeypatch.setattr(devicecontrol, "START_WAIT_S", 0.1, raising=False)
    log, _fails = openers(monkeypatch)
    h = Held(START_HOLD_S)
    try:
        w = start()
        assert w.devctl.start_s < QUICK_S, f"the start waited {w.devctl.start_s:.1f}s"
        assert log == []
    finally:
        h.let_go()
    devices_done(w)
    assert {"mic", "main", "mon"} <= {key for key, _name in log}   # opened once it let go
    assert w.engine.names["mic"] == w.cfg.mic_device and w.cfg.mic_device
    assert w.engine.devices.claim()   # nothing kept the device thread
    w.engine.devices.release()


def test_a_start_never_waits_for_a_driver_that_s_slow_to_open(start, monkeypatch):
    """The driver answered nobody while it opened the first device, on the window's thread."""
    monkeypatch.setattr(devicecontrol, "START_WAIT_S", 0.1, raising=False)
    openers(monkeypatch)
    go, real = threading.Event(), eng.Engine.set_mic_device

    def slow(self, name):
        with eng.DEVICES:
            go.wait(START_HOLD_S)
            real(self, name)
    monkeypatch.setattr(eng.Engine, "set_mic_device", slow)
    try:
        w = start()
        assert w.devctl.start_s < QUICK_S, f"the start waited {w.devctl.start_s:.1f}s"
        assert not w.engine.names["mic"]
    finally:
        go.set()
    devices_done(w)
    assert w.engine.names["mic"] == w.cfg.mic_device and w.cfg.mic_device


def test_a_start_with_the_devices_free_opens_them_once(start, monkeypatch):
    log, _fails = openers(monkeypatch)
    w = start()
    assert [key for key, _name in log].count("mic") == 1   # before the window shows
    devices_done(w)
    assert [key for key, _name in log].count("mic") == 1


def test_a_quit_before_the_devices_let_go_opens_nothing(start, monkeypatch, qapp):
    monkeypatch.setattr(devicecontrol, "START_WAIT_S", 0.1, raising=False)
    log, _fails = openers(monkeypatch)
    h = Held(START_HOLD_S)
    try:
        w = start()
        w._shut_down = True
    finally:
        h.let_go()
    assert process_events(qapp, lambda: not w.engine.devices.busy, 8)
    assert log == []
    w._shut_down = False              # (the fixture closes it)


def test_a_pick_never_waits_while_the_cable_s_other_end_is_tried(wizard, opened, monkeypatch):  # noqa: F811
    """A cable another program keeps us out of is tried by its other end too, all of it
    holding the devices: with a slow driver that's twice as long, off the window's thread."""
    w, wiz = wizard
    other_end, tried = "CABLE In 16ch (VB-Audio Virtual Cable)", []
    trying, go = threading.Event(), threading.Event()

    def open_out(self, key, name):
        tried.append(name)
        if name == CABLE:
            raise openwhy.WontOpen("in use", openwhy.IN_USE)
        trying.set()
        go.wait(START_HOLD_S)
        raise openwhy.WontOpen("in use", openwhy.IN_USE)

    def set_main(self, name):
        with eng.DEVICES:
            if name != CABLE:
                w.opened.append(("main", name))
                self.names["main"] = name
                return
            with pytest.raises(openwhy.WontOpen):
                self._open_end("main", name)
    monkeypatch.setattr(eng.Engine, "_open_out", open_out)
    monkeypatch.setattr(eng.Engine, "set_main_device", set_main)
    monkeypatch.setattr(eng, "other_ends", lambda name: [other_end])
    w.cfg.route = "off"
    try:
        quick(wiz._pick_route, "cable")
        assert trying.wait(5) and tried == [CABLE, other_end]
        quick(wiz._pick_route, OTHER)          # ...and the next pick, while it still tries
        quick(w.routectl.set_also_send_at, 0, "Speakers")
    finally:
        go.set()
    devices_done(w)
    assert w.engine.names["main"] == OTHER
