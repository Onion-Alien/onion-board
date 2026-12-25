"""Audio hardening: the pump's leveler tuning without the DSP DLL, an Also play on
copy's grace before it counts as stopped, the device retry backoff, and Clean mic
Strong on a CPU without AVX2."""
from __future__ import annotations

import time
from unittest.mock import MagicMock


def test_voice_leveler_tune_array_does_not_require_native_dsp(monkeypatch):
    from engine.dsp import sendfx

    monkeypatch.setattr(sendfx, "_need_dsp", lambda: (_ for _ in ()).throw(RuntimeError("no dsp")))
    arr = sendfx.VoiceLeveler.tune_array()
    assert arr.shape == (9,)
    assert arr[0] == sendfx.VoiceLeveler.TARGET_DB


def test_native_copy_last_cb_grace_and_closed():
    from engine.playback.enginenative import NativeCopy

    nat = MagicMock()
    nat.is_open.side_effect = lambda lane: lane != 3
    nat.open.return_value = True
    nat.alive.return_value = True
    nat.since.return_value = 0.01

    copy = NativeCopy(nat, "Speakers")
    nat.is_open.side_effect = lambda lane: lane == copy.lane

    # Alive: returns ~now and clears _down_since
    t1 = copy.last_cb
    assert abs(time.monotonic() - t1) < 1.0
    assert copy._down_since is None

    # It says it plays, but has asked for no block for 5 s: stalled since then
    nat.since.return_value = 5.0
    assert 4.5 < time.monotonic() - copy.last_cb < 6.0
    nat.since.return_value = 0.01

    # Temporarily not alive while still open: records first down time instead of 0.0
    nat.alive.return_value = False
    t2 = copy.last_cb
    assert t2 > 0.0
    assert copy._down_since == t2

    # Closed: returns 0.0
    nat.is_open.side_effect = lambda _lane: False
    assert copy.last_cb == 0.0


def test_engine_retry_backoff_caps_and_resets():
    from engine.playback.enginedevices import RETRY_MAX_S, EngineDevices
    from engine.playback.engineparts import RETRY_S

    class _Dummy(EngineDevices):
        pass

    d = _Dummy()
    assert d._retry_wait("mon") == RETRY_S
    d._retry_bump("mon")
    assert d._retry_wait("mon") == RETRY_S
    d._retry_bump("mon")
    assert d._retry_wait("mon") == RETRY_S * 2
    for _ in range(10):
        d._retry_bump("mon")
    assert d._retry_wait("mon") == RETRY_MAX_S
    d._retry_clear("mon")
    assert d._retry_wait("mon") == RETRY_S


def test_strong_on_a_cpu_without_avx2_says_why_in_the_users_language(monkeypatch):
    import pytest

    from soundboard.i18n import _
    from engine.dsp.voicefx import deepfilter

    monkeypatch.setattr(deepfilter, "_lib", None)
    monkeypatch.setattr(deepfilter, "_cpu_supported", lambda: False)
    with pytest.raises(RuntimeError) as got:
        deepfilter._load_lib()
    assert str(got.value) == _("it didn't start")
    assert deepfilter._lib is None


def test_strong_stream_latency_takes_back_dropped_backlog():
    from engine.dsp.voicefx import deepfilter

    s = object.__new__(deepfilter.Stream)
    s._plugin = None
    s._late = 5 * deepfilter.FRAME
    s._dropped = 3 * deepfilter.FRAME
    want = (deepfilter.DELAY + deepfilter.PRIME + 2 * deepfilter.FRAME) / deepfilter.RATE
    assert s.latency() == want
    s._dropped = 9 * deepfilter.FRAME   # (never below no lateness at all)
    assert s.latency() == (deepfilter.DELAY + deepfilter.PRIME) / deepfilter.RATE
