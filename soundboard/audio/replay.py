"""Thread-safe instant replay storage and the retry policy for failed captures."""
from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from soundboard.audio.recorder import Recorder
from soundboard.sounds.library import trim_silence

RETRY_MS = 3000
MAX_BACKOFF_S = 60.0


def retry_delay(failures: int) -> float:
    """Seconds until the next attempt after consecutive failed starts."""
    return min(MAX_BACKOFF_S, RETRY_MS / 1000 * 2 ** min(failures - 1, 30))


class ReplayBuffer:
    """Give each capture its own sink so late audio cannot cross a restart."""

    def __init__(self, seconds: int):
        self._lock = threading.Lock()
        self._rec = Recorder(seconds=seconds)
        self._generation = 0

    def resize(self, seconds: int):
        with self._lock:
            self._rec = Recorder(seconds=seconds)

    def new_sink(self) -> Callable[[np.ndarray], None]:
        with self._lock:
            self._generation += 1
            generation = self._generation

        def push(data: np.ndarray):
            with self._lock:
                if generation == self._generation:
                    self._rec.push(data)

        return push

    def clear(self):
        with self._lock:
            self._generation += 1
            self._rec.release_replay()

    def clip(self) -> np.ndarray:
        with self._lock:
            data = self._rec.last()
        return trim_silence(data)
