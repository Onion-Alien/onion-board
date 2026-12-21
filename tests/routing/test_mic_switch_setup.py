"""Switching mics on the Driver route: picking a mic never sets the mic effect up by
itself (the card's button does, on a click), and while a set-up runs the mic box and
the route switch are locked, so spam-switching can't start a queue or a loop of
set-ups, and "Setting up…" always ends."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication
from conftest import devices_done
from test_route import opened, win  # noqa: F401  (fixtures)
from test_setupwizard import devices  # noqa: F401  (fake devices)

from engine.playback import engine
from engine.mic import directmic
from soundboard.ui.kit import busy
from soundboard.features.routing import miccontrol

MICS = ["Desk Mic", "Headset Mic", "USB Mic"]


@pytest.fixture
def world(win, monkeypatch):  # noqa: F811
    """A PC where the effect is on one mic at a time. A set-up doesn't end until
    finish() says so (Windows' prompt and its audio restart take seconds)."""
    real = engine.list_devices
    monkeypatch.setattr(engine, "list_devices", lambda kind: [
        {"name": n, "index": i} for i, n in enumerate(MICS)] if kind == "input"
        else real(kind))

    class World:
        on = "Desk Mic"

        def __init__(self):
            self.pending, self.installs = [], []

        def finish(self, err=""):
            mic = self.pending.pop(0)
            if not err:
                self.on = mic
            self.installs.append(mic)
            win.mic_attached.emit(mic, err)
            devices_done(win)
    w = World()
    monkeypatch.setattr(directmic, "status",
                        lambda name=None: "ready" if name == w.on else "other")
    monkeypatch.setattr(directmic, "forget_status", lambda: None)
    real_run = miccontrol.worker.run

    def run(fn, signal=None, name="", *, error=None, owner=None, args=()):
        if getattr(fn, "__name__", "") == "_attach_mic_work":
            w.pending.append(args[0])
            return None
        return real_run(fn, signal, name, error=error, owner=owner, args=args)
    monkeypatch.setattr(miccontrol.worker, "run", run)
    monkeypatch.setattr(win, "toast", lambda *a, **k: None)
    monkeypatch.setattr(win, "tell", lambda *a, **k: None)
    win.cfg.mic_device, win.cfg.route = "Desk Mic", "mic"
    win.devctl._pick_devices()
    return w


def pick(win, name):  # noqa: F811
    cb = win.cb_mic
    cb.setCurrentIndex(cb.findData(name))
    win.routectl.on_device(cb, "mic_device")
    devices_done(win)


def locked(win):  # noqa: F811
    return [busy.is_busy(x) for x in (win.seg_mic, win.seg_cable, win.seg_off, win.cb_mic)]


def test_picking_a_mic_never_sets_it_up_by_itself(win, world):  # noqa: F811
    for name in ["Headset Mic", "USB Mic", "Desk Mic", "Headset Mic", "USB Mic"] * 3:
        pick(win, name)
    assert not world.pending and not win._attaching
    assert win.cfg.route == "mic" and win.cfg.mic_device == "USB Mic"
    assert "another mic" in win.mic_line.text()   # the card says so, with its button
    assert not win.btn_install.isHidden() and not busy.is_busy(win.btn_install)
    assert locked(win) == [False] * 4


def test_spam_switching_during_a_set_up_is_locked_out(win, world):  # noqa: F811
    pick(win, "Headset Mic")
    win.btn_install.click()          # the click: set up on Headset Mic
    assert world.pending == ["Headset Mic"] and win._attaching
    assert locked(win) == [True] * 4
    for name in ["USB Mic", "Desk Mic", "USB Mic"] * 4:
        pick(win, name)              # (Settings' copy of the box gets here: it goes back)
    win.routectl.use_cable()
    win.routectl.use_nobody()
    win.btn_install.click()
    assert world.pending == ["Headset Mic"]   # one set-up, nothing queued
    assert win.cfg.mic_device == "Headset Mic" and win.cfg.route == "mic"
    assert win.cb_mic.currentData() == "Headset Mic"
    world.finish()
    assert not world.pending and not win._attaching and world.installs == ["Headset Mic"]
    assert win.cfg.mic_device == "Headset Mic" and locked(win) == [False] * 4


def test_the_locked_box_takes_no_click_wheel_or_key(win, world):  # noqa: F811
    pick(win, "Headset Mic")
    win.btn_install.click()
    cb = win.cb_mic
    i = cb.currentIndex()
    app = QApplication.instance()
    for ev in (QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier),
               QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120),
                           Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                           Qt.ScrollPhase.NoScrollPhase, False),
               QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 5), QPointF(5, 5),
                           Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)):
        app.sendEvent(cb, ev)
    assert cb.currentIndex() == i and not cb.view().isVisible()
    assert cb.isEnabled()   # (greyed, never disabled: the focus stays put)
    world.finish()


@pytest.mark.parametrize("err", ["", "Installing failed (code 1)."])
def test_setting_up_always_ends_and_unlocks(win, world, err):  # noqa: F811
    pick(win, "USB Mic")
    win.btn_install.click()
    assert "Setting up" in win.mic_line.text()
    world.finish(err)
    assert not win._attaching and "Setting up" not in win.mic_line.text()
    assert locked(win) == [False] * 4
    # and the next pick is a pick again
    pick(win, "Desk Mic" if not err else "Headset Mic")
    assert not world.pending and win.cfg.mic_device in ("Desk Mic", "Headset Mic")


def test_picking_the_mic_it_is_on_after_a_set_up_needs_nothing(win, world):  # noqa: F811
    pick(win, "Headset Mic")
    win.btn_install.click()
    world.finish()
    for _ in range(5):
        pick(win, "Desk Mic")
        pick(win, "Headset Mic")
    assert not world.pending and world.installs == ["Headset Mic"]
    assert "another mic" not in win.mic_line.text()

def test_a_new_pick_ends_the_wait_for_the_mic_before(win, world):  # noqa: F811
    pick(win, "Headset Mic")
    win.btn_install.click()
    world.finish()
    assert "Starting" in win.mic_line.text()   # Windows is loading it on Headset Mic
    pick(win, "USB Mic")
    assert "Starting" not in win.mic_line.text() and "another mic" in win.mic_line.text()
    assert not busy.is_busy(win.btn_install) and not world.pending
    assert not win.setup_show.on and not win.btn_install.isHidden()


def test_a_failed_set_up_offers_its_button_again_at_once(win, world):  # noqa: F811
    """A failed set-up said "Try again any time from the Setup tab", but the button was
    gone for ~8 s while Bun played his sad ending (nothing waits on it)."""
    win.show()
    win.tabs.setCurrentWidget(win.setup_page)
    QApplication.processEvents()
    pick(win, "USB Mic")
    win.btn_install.click()
    assert win.setup_show.on and win.btn_install.isHidden()   # Bun builds it meanwhile
    world.finish("Installing failed (code 1).")
    assert win.setup_show.on                    # his sad ending still plays...
    assert not win.btn_install.isHidden()       # ...with the button back already
    assert not busy.is_busy(win.btn_install) and win.btn_install.isEnabled()
    assert not win.btn_mic_cable.isHidden()     # and the way that needs no set-up
    win.btn_install.click()                     # trying again right away works
    assert world.pending == ["USB Mic"] and win._attaching
    assert win.setup_show.on and not win.setup_show.failing   # a fresh show
    world.finish()
    win.hide()
