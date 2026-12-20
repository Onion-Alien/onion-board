"""A search picture whose reply Qt already deleted is ignored, and retry waits stay
capped however many times a device has failed in a row."""
from types import SimpleNamespace

from engine.playback import enginedevices
from engine.capture import replay
from soundboard.features.sounds.youtube import ytsearch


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
    assert replay.retry_delay(5000) == replay.MAX_BACKOFF_S
