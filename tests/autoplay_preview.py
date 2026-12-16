"""The Autoplay tab on a pretend board in a real window, until it's closed:
    pytest tests/autoplay_preview.py -n0 -s   (with QT_QPA_PLATFORM=windows)
Runs inside the tests' guards (tests/conftest.py):
no sound devices, hotkeys, network, saved settings or usage counts."""
import os
import time

from PySide6.QtTest import QTest

from autoplay_board import board  # noqa: F401


def test_preview(board):  # noqa: F811
    w = board
    w.setWindowTitle("Onion Board - Autoplay preview (60x clock, silent, nothing saved)")
    w.resize(1180, 800)
    w.show()
    w.autoplay.run.speed = 60.0
    w.rail.set_open(True)
    w.tabs.setCurrentIndex(w.tabs.indexOf(w.autoplay))
    end = time.monotonic() + float(os.environ.get("PREVIEW_SECONDS", 4 * 3600))
    while w.isVisible() and time.monotonic() < end:
        QTest.qWait(100)
    if os.environ.get("PREVIEW_GRAB"):   # (a check of this script: what it looked like)
        w.grab().save(os.environ["PREVIEW_GRAB"])
