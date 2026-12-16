"""A search picture whose reply Qt already deleted is ignored, and retry waits stay
capped however many times a device has failed in a row."""
import time
from types import SimpleNamespace

from soundboard.audio import enginedevices, replay
from soundboard.ui.sounds import ytsearch


class DeadReply:
    def __getattr__(self, name):
        raise RuntimeError("Internal C++ object (QNetworkReply) already deleted.")


def test_deleted_reply_is_ignored():
    ytsearch._cap_thumb(DeadReply(), 10**9, 10**9)
    fake = SimpleNamespace(_gen=0, _rows=[])
    ytsearch.SearchResults._on_thumb(fake, DeadReply(), object(), 0)


def test_device_retry_wait_capped_after_thousands_of_failures():
    class D(enginedevices.EngineDevices):
        pass
    d = D()
    d._retry_counts()["mic"] = 5000
    assert d._retry_wait("mic") == enginedevices.RETRY_MAX_S


def test_replay_backoff_capped_after_thousands_of_failures():
    fake = SimpleNamespace(_starting=True, _enabled=True, _cap=None, _fails=5000,
                           _next_try=0.0, error="x",
                           state_changed=SimpleNamespace(emit=lambda: None))
    replay.InstantReplay._on_started(fake, None, "x")
    assert fake._next_try <= time.monotonic() + replay.MAX_BACKOFF_S + 1
