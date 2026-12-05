"""The engine while nothing plays, and the mic callback's one-pass level: quiet outputs
come out silent, and the merged pass gives the level the separate ones did."""
import numpy as np
import pytest

from soundboard.audio.engine import Engine
from enginemix import mix

N = 480   # one 10 ms block


class FakeStream:
    latency = 0.01

    def stop(self):
        pass

    def close(self):
        pass


@pytest.mark.parametrize("rate", [44100, 48000])
def test_quiet_headphones_at_any_rate_write_silence(rate):
    e = Engine()
    e.mon_stream = FakeStream()
    e.rates["mon"] = rate
    buf = np.full((441, 2), 7.0, np.float32)
    for _ in range(100):
        mix(e, "mon", buf, 441)
    assert not buf.any() and e.level_mon < 1e-6


def test_merged_peak_pass_matches_the_separate_ones():
    """finite_peak (one pass over |x|) gives the same samples and level as finite + peak,
    NaNs and infinities included."""
    from soundboard.audio.engineparts import finite, finite_peak, peak
    rng = np.random.default_rng(2)
    for i in range(400):
        x = (rng.standard_normal((N, 2)) * (0.05, 0.5, 1.5)[i % 3]).astype(np.float32)
        if i % 7 == 0:
            x[rng.integers(N), rng.integers(2)] = (np.nan, np.inf, -np.inf)[i % 3]
        a, b = x.copy(), x.copy()
        pa = peak(finite(a))
        assert finite_peak(b) == pa and np.array_equal(a, b)
    assert finite_peak(np.zeros((0, 2), np.float32)) == 0.0


def test_mono_and_stereo_mics_read_the_same_level_as_before(monkeypatch):
    """The mic's way in (C++: nativeengine.mic_in): a mono mic, and a stereo one with a
    dead channel, with a NaN now and then, give the level Python's passes did
    (reference.enginelegacy), and what goes out stays finite."""
    from soundboard.audio.engineparts import finite, finite_peak, peak
    from soundboard.audio.reference.enginelegacy import LegacyFeeds

    def blocks(ch):
        rng = np.random.default_rng(ch)
        for b in range(120):
            x = (rng.standard_normal((N, ch)) * 0.1).astype(np.float32)
            if ch == 2:
                x[:, 1] *= 0.001   # (a dead channel: the live one is copied over it)
            if b % 13 == 5:
                x[3, 0] = np.nan
            yield x

    def run(ch):
        e = Engine()
        e.main_stream, e.mon_stream = FakeStream(), FakeStream()
        sent, levels = [], []
        for x in blocks(ch):
            e._mic(x)
            buf = np.zeros((N, 2), np.float32)
            mix(e, "main", buf, N)
            sent.append(buf)
            levels.append(e.level_mic)
        return np.concatenate(sent), levels

    class Py:   # Python's old passes
        MIC_DEAD, MIC_ALIVE = LegacyFeeds.MIC_DEAD, LegacyFeeds.MIC_ALIVE
        _mic_channels = LegacyFeeds._mic_channels

        def __init__(self):
            self._mic_pow, self._mic_dead = [0.0, 0.0], None

    for ch in (1, 2):
        a, la = run(ch)
        py, lvl, lb = Py(), 0.0, []
        for x in blocks(ch):
            y = np.empty((N, 2), np.float32)
            y[:] = x[:, :2] if ch == 2 else x[:, :1]
            pk = peak(py._mic_channels(finite(y))) if ch == 2 else finite_peak(y)
            lvl = max(pk, lvl * 0.85)
            lb.append(lvl)
        np.testing.assert_allclose(la, lb, rtol=1e-6)
        assert np.isfinite(a).all() and np.abs(a).max() > 0.05
