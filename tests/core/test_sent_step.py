"""The usage count's "sent-to-others" first step goes only when something carries the
sound to others. A new user's route is the mic before anything is set up on it, so the
route alone counted people nobody could hear. Offscreen, fake devices."""
import numpy as np
import pytest

from engine.mic import directmic
from soundboard.core.reports import usage

import test_mainwindow

window = test_mainwindow.window   # the real MainWindow fixture


@pytest.mark.parametrize("route, mic, cable, sent", [
    ("mic", "missing", None, False),       # the driver was never installed
    ("mic", "wiped", None, False),         # Windows took it off
    ("mic", "ready", None, True),
    ("mic", "missing", "CABLE Input", True),   # the cable stands in meanwhile
    ("off", "ready", None, False),
])
def test_sent_step_needs_a_way_to_others(window, monkeypatch, route, mic, cable, sent):
    steps = []
    monkeypatch.setattr(usage, "step", lambda cfg, name, *a: steps.append(name))
    monkeypatch.setattr(directmic, "status", lambda name=None: mic)
    monkeypatch.setattr(window.routectl, "_spare_cable_out", lambda: cable)
    monkeypatch.setattr(window.engine, "play", lambda *a, **k: object())
    window.cfg.route = route
    window.audio["s0"] = np.zeros((100, 2), np.float32)
    window.playctl.play("s0")
    assert "played-sound" in steps
    assert ("sent-to-others" in steps) is sent
