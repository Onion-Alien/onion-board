"""Putting the cable on 48 kHz re-scans every sound device: with a slow or stuck driver
that takes seconds. The Setup tab's button and the setup guide's cable step did it on the
UI thread, and the window froze with them. Here the driver hangs until `gate` is set."""
import sys
import threading
import time

import pytest

from conftest import devices_done, process_events
from engine.mic import cableformat
from engine.playback import engine as eng
from soundboard.ui.kit import busy
from tests.setup import test_setupwizard as _sw
from tests.setup.test_setupwizard import _DoneProc

devices, wizard = _sw.devices, _sw.wizard   # the guide's fixtures, shared
QUICK_S = 0.5   # what the UI thread may spend on it
CABLE = "CABLE Input (VB-Audio Virtual Cable)"
FIX = "Fix the cable: both ends to 48 kHz"


class Cable:
    """A cable with one end on 44.1 kHz and a driver that hangs until `gate` is set."""

    def __init__(self):
        self.gate = threading.Event()
        self.rates = {"render": 48000, "capture": 44100}
        self.sets = self.scans = 0
        self.works = True      # Windows takes the new format
        self.threads = set()   # who waited on the driver

    def ends(self, names_hint=None):
        return [cableformat.CableEnd(CABLE if f == "render" else CABLE.replace(
            "Input", "Output"), f, f, r, 16, 2) for f, r in self.rates.items()]

    def set_rate(self, end, rate=cableformat.RATE):
        self.threads.add(threading.current_thread())
        self.gate.wait(3)
        self.sets += 1
        if self.works:
            self.rates[end.flow] = rate
        return self.works

    def rescan(self):
        self.threads.add(threading.current_thread())
        self.gate.wait(3)
        self.scans += 1
        return True


@pytest.fixture
def cable(wizard, monkeypatch):  # noqa: F811
    c = Cable()
    w, _wiz = wizard
    devices_done(w)
    monkeypatch.setattr(cableformat, "cable_ends", c.ends)
    monkeypatch.setattr(cableformat, "set_rate", c.set_rate)
    monkeypatch.setattr(eng, "rescan", c.rescan)
    c.toasts = []
    monkeypatch.setattr(w, "toast", lambda text, kind="", *a, **k: c.toasts.append((kind, text)))
    w.cfg.route, w.cfg.main_device = "cable", CABLE
    w.micctl._set_cable_bad([e for e in c.ends() if not e.ok])
    yield c
    c.gate.set()   # never leave the device thread stuck behind a failed test
    devices_done(w)


def longest_wait(app, until, timeout=6.0):
    """The longest the window went without handling events, until `until()`."""
    worst, end = 0.0, time.monotonic() + timeout
    while not until() and time.monotonic() < end:
        t0 = time.monotonic()
        app.processEvents()
        worst = max(worst, time.monotonic() - t0)
        time.sleep(0.005)
    assert until()
    return worst


def test_the_setup_tab_s_cable_fix_never_freezes_the_window(wizard, cable, qapp):  # noqa: F811
    w, _wiz = wizard
    btn = w.btn_cablefix
    t0 = time.monotonic()
    btn.click()
    clicked = time.monotonic() - t0
    threading.Timer(1.0, cable.gate.set).start()   # the driver answers after a second
    held = max(clicked, longest_wait(qapp, lambda: cable.scans and not busy.is_busy(btn)))
    assert held < QUICK_S, f"the window froze for {held:.1f}s"
    assert threading.main_thread() not in cable.threads
    assert w.micctl.cable_bad == [] and btn.text() == "✓ Done"


def test_the_guide_s_cable_step_never_freezes_the_window(wizard, cable, qapp):  # noqa: F811
    w, wiz = wizard
    t0 = time.monotonic()
    wiz._open_cable()
    opened = time.monotonic() - t0
    threading.Timer(1.0, cable.gate.set).start()
    held = max(opened, longest_wait(qapp, lambda: cable.scans and not w.micctl.cable_bad))
    assert held < QUICK_S, f"the window froze for {held:.1f}s"
    assert threading.main_thread() not in cable.threads
    assert cable.toasts == []                      # nobody asked: said nothing


@pytest.mark.parametrize("how", ["check again", "installed"])
def test_the_guide_s_rescan_never_freezes_the_window(wizard, cable, devices, qapp, how):  # noqa: F811
    """The guide's Check again, and its look for the cable once the installer ended."""
    devices["cable"] = False
    w, wiz = wizard
    wiz.go(wiz.send_index)
    wiz._cable_tries = 1
    t0 = time.monotonic()
    if how == "installed":
        wiz._proc = _DoneProc(0)
        wiz._tick()
    else:
        wiz.btn_recheck.click()
    asked = time.monotonic() - t0
    threading.Timer(1.0, cable.gate.set).start()
    held = max(asked, longest_wait(qapp, lambda: "didn't work" in wiz.cable_status.text()))
    assert held < QUICK_S, f"the window froze for {held:.1f}s"
    assert cable.scans == 1 and threading.main_thread() not in cable.threads


def test_a_double_click_fixes_the_cable_once(wizard, cable, qapp):  # noqa: F811
    w, _wiz = wizard
    btn = w.btn_cablefix
    btn.click()
    btn.click()
    assert busy.is_busy(btn) and btn.text() == "Switching the cable to 48 kHz…"
    w.engine.main_stream = None            # closed for the re-scan: the button stays
    w.statusctl._update_status()
    assert not btn.isHidden()
    cable.gate.set()
    devices_done(w)
    assert (cable.sets, cable.scans) == (1, 1)
    assert [k for k, _t in cable.toasts] == ["ok"] and btn.text() == "✓ Done"


def test_a_cable_that_won_t_change_says_so_on_the_button(wizard, cable, qapp):  # noqa: F811
    w, _wiz = wizard
    cable.works = False
    cable.gate.set()
    w.btn_cablefix.click()
    devices_done(w)
    assert w.btn_cablefix.text() == "Couldn't, see below"
    assert [k for k, _t in cable.toasts] == ["warn"] and "Set it by hand" in cable.toasts[0][1]
    assert [e.rate for e in w.micctl.cable_bad] == [44100]


@pytest.mark.parametrize("where", ["windows", "window", "asking"])
def test_a_cable_fix_that_breaks_gives_the_button_and_the_devices_back(
        wizard, cable, qapp, monkeypatch, where):  # noqa: F811
    w, _wiz = wizard
    cable.gate.set()

    def boom(*a, **k):
        raise RuntimeError("driver")
    obj, name = {"windows": (cableformat, "set_rate"), "window": (w.devctl, "_pick_devices"),
                 "asking": (w.routectl, "_main_name")}[where]
    with monkeypatch.context() as m:
        m.setattr(sys, "excepthook", lambda *a: None)   # (raised in a slot: logged there)
        m.setattr(obj, name, boom)
        w.btn_cablefix.click()
        devices_done(w)
    assert not busy.is_busy(w.btn_cablefix)
    assert w.btn_cablefix.text() == ("Couldn't, see below" if where == "windows"
                                     else "Didn't work, try again")


def test_closing_the_guide_while_it_waits_on_the_driver(wizard, cable, devices, qapp):  # noqa: F811
    w, wiz = wizard
    wiz._open_cable()                      # the fix it starts...
    process_events(qapp, lambda: cable.threads, 5)
    wiz.recheck_cable()                    # ...and a re-scan behind it
    wiz.done(0)
    shown = wiz.cable_status.text()
    cable.gate.set()
    devices_done(w)
    assert w.micctl.cable_bad == [] and wiz.cable_status.text() == shown
    assert w.engine.devices.claim()        # nothing kept it
    w.engine.devices.release()


def test_quitting_while_the_cable_is_being_fixed(wizard, cable, qapp):  # noqa: F811
    w, _wiz = wizard
    w.btn_cablefix.click()
    process_events(qapp, lambda: cable.threads, 5)
    w._shut_down = True
    try:
        cable.gate.set()
        assert process_events(qapp, lambda: not w.engine.devices.busy, 5)
        assert cable.scans == 0 and cable.toasts == []   # the devices aren't opened again
    finally:
        w._shut_down = False
