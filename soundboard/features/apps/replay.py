"""Instant replay: keeps the last N seconds of everything this PC plays (your friends
in Discord, the game, a video) and saves them as a new pad on a hotkey, for the
"clip that!" moment after someone says something funny.

It's Windows' process loopback (soundboard.audio.appaudio) in "everything except this
process" mode, so Onion Board's own sounds and radio aren't in the clip. The audio is
only held in memory (a ring buffer, soundboard.audio.recorder.Recorder) and nothing is
kept until the hotkey is pressed. It only runs while the hotkey is set.
"""
from __future__ import annotations

import logging
import os
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

from soundboard.audio import appaudio
from soundboard.audio.replay import RETRY_MS, ReplayBuffer, retry_delay

log = logging.getLogger(__name__)


class InstantReplay(QObject):
    """`set_enabled(True)` starts listening (on a thread: Windows can take a moment);
    `clip()` returns the last `seconds`, silence at the ends trimmed. `error` says
    why it isn't running, `state_changed` fires when that changes."""
    state_changed = Signal()
    _started = Signal(object, object, str)   # (sink, capture or None, error), from the start thread

    def __init__(self, seconds: int = 30, capture_cls=None):
        super().__init__()
        self.seconds = int(seconds)
        self.error = ""
        self._capture_cls = capture_cls or appaudio.AppCapture
        self._buffer = ReplayBuffer(self.seconds)
        self._cap = None
        self._enabled = False
        self._starting = False
        # failed starts in a row, and when the next try may go: each failed try can
        # leave Windows' late answer object behind (appaudio._Handler), so they back off
        self._fails = 0
        self._next_try = 0.0
        self._sink = None
        self._timer = QTimer(self)
        self._timer.setInterval(RETRY_MS)
        self._timer.timeout.connect(self._check)
        self._started.connect(self._on_started)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def running(self) -> bool:
        return self._cap is not None and self._cap.running

    def set_enabled(self, on: bool, seconds: int | None = None):
        if seconds is not None and int(seconds) != self.seconds:
            self.seconds = int(seconds)
            self._buffer.resize(self.seconds)
        if on == self._enabled:
            return
        self._enabled = on
        if on:
            ok, why = appaudio.supported()
            if not ok:
                self.error = why
                self.state_changed.emit()
                return
            self._fails, self._next_try = 0, 0.0
            self._start()
            self._timer.start()
        else:
            self._timer.stop()
            self._stop()
            self.error = ""
            self._buffer.clear()
            self.state_changed.emit()

    def clip(self) -> np.ndarray:
        return self._buffer.clip()

    def stop(self):
        """App exit."""
        self._enabled = False
        self._timer.stop()
        self._stop()
        self._buffer.clear()

    # -- capture
    def _start(self):
        if self._starting:
            return
        self._starting = True

        sink = self._sink = self._buffer.new_sink()

        def run():
            try:
                cap = self._capture_cls(os.getpid(), sink, include_tree=False,
                                        name="instant replay")
                ok = cap.start()
                error = "" if ok else (cap.error or "failed")
            except Exception:  # noqa: BLE001 - retry a device failure like a refused start
                log.exception("instant replay start failed")
                self._started.emit(sink, None, "failed")
                return
            self._started.emit(sink, cap if ok else None, error)

        threading.Thread(target=run, name="replay-start", daemon=True).start()

    def _on_started(self, sink, cap, error: str):
        if sink is not self._sink:   # disabled or restarted while starting
            if cap is not None:
                threading.Thread(target=cap.stop, name="replay-stop", daemon=True).start()
            return
        self._starting = False
        self._cap = cap
        if cap is None:
            self._fails += 1
            self._next_try = time.monotonic() + retry_delay(self._fails)
        else:
            self._fails, self._next_try = 0, 0.0
        if error != self.error:
            if error:
                log.warning("instant replay: %s", error)
            self.error = error
        self.state_changed.emit()

    def _stop(self):
        self._sink = None
        self._starting = False
        cap, self._cap = self._cap, None
        if cap is not None:
            threading.Thread(target=cap.stop, name="replay-stop", daemon=True).start()

    def _check(self):
        if time.monotonic() < self._next_try:
            return
        if self._enabled and not self._starting and not self.running:
            self._stop()
            self._start()
