"""The lanes keep each sound's place, the meters, a play take and what the headphones hear
of what's sent themselves (obengine.cpp: ob_eng_where, ob_eng_meter, Params.hear_sent):
Python reads them when it needs them, never each block."""
import numpy as np
import pytest

from soundboard.audio import nativeengine
from test_nativeengine import B, HEAR, SEND, heard, nat, needs_dll, tone  # noqa: F401

pytestmark = pytest.mark.usefixtures("reference_mixers")

QUEUED, ENDED = nativeengine.WHERE_QUEUED, nativeengine.WHERE_ENDED


@needs_dll
def test_a_voice_is_queued_then_moves_on_then_ends(nat):  # noqa: F811
    x = tone(0.1)   # 4800 frames
    h = nat.play(HEAR, x, 1.0)
    assert nat.where(HEAR, [h])[0] == QUEUED   # (no block since: the lane hasn't taken it)
    nat.render(HEAR, B)
    assert nat.where(HEAR, [h])[0] == pytest.approx(B / len(x), abs=1e-6)
    nat.render(HEAR, 4 * B)
    assert nat.where(HEAR, [h])[0] == pytest.approx(5 * B / len(x), abs=1e-6)
    nat.render(HEAR, 10 * B)
    assert nat.where(HEAR, [h])[0] == ENDED


@needs_dll
def test_several_at_once_and_ones_it_never_had(nat):  # noqa: F811
    a = nat.play(HEAR, tone(0.2), 1.0)
    b = nat.play(HEAR, tone(0.4), 1.0, start=4800)
    nat.render(HEAR, B)
    got = nat.where(HEAR, [b, a, 1])
    assert got[0] == pytest.approx((4800 + B) / 19200, abs=1e-6)
    assert got[1] == pytest.approx(B / 9600, abs=1e-6)
    assert got[2] == ENDED   # (an old handle this lane never plays now)
    assert len(nat.where(HEAR, [])) == 0


@needs_dll
def test_a_loop_wraps_and_never_ends(nat):  # noqa: F811
    x = tone(0.1)
    h = nat.play(HEAR, x, 1.0, loop=True)
    for _ in range(30):
        nat.render(HEAR, B)
        at = nat.where(HEAR, [h])[0]
        assert 0.0 <= at < 1.0


@needs_dll
def test_stopped_and_seeked(nat):  # noqa: F811
    x = tone(1.0)
    h = nat.play(HEAR, x, 1.0)
    nat.render(HEAR, B)
    nat.seek(HEAR, h, 0.5)
    nat.render(HEAR, B)
    assert nat.where(HEAR, [h])[0] == pytest.approx(0.5 + B / len(x), abs=1e-4)
    nat.stop(HEAR, h, 0.0)
    nat.render(HEAR, 4 * B)   # (its 10 ms fade-out, then let go of)
    assert nat.where(HEAR, [h])[0] == ENDED


@needs_dll
def test_a_closed_lane_has_nothing_playing(nat):  # noqa: F811
    h = nat.play(HEAR, tone(), 1.0)
    nat.render(HEAR, B)
    nat.close()
    assert nat.where(HEAR, [h])[0] == ENDED


@needs_dll
def test_the_meters_hold_the_loudest_since_they_were_read(nat):  # noqa: F811
    nat.params(HEAR, nativeengine.Params(limiter=0))
    nat.meter(HEAR)
    nat.play(HEAR, tone(0.05, amp=0.5), 1.0)
    for _ in range(20):   # (it ends after 5 blocks: the meter still has it)
        nat.render(HEAR, B)
    pk, play = nat.meter(HEAR)
    assert 0.3 < pk <= 0.5 + 1e-3 and play > 0.3
    assert nat.meter(HEAR) == (0.0, 0.0)   # read: from nothing again


@needs_dll
def test_the_headphones_hear_what_the_send_lane_plays(nat):  # noqa: F811
    """Hear what they hear: the send lane hands its blocks to the headphones' lane in C++
    (as Also play on's copies), not through Python."""
    heard(nat, SEND)
    nat.params(HEAR, nativeengine.Params(sent=1.0, limiter=0))
    nat.params(SEND, nativeengine.Params(hear_sent=1, limiter=0))
    nat.play(SEND, tone(0.3, amp=0.3), 1.0)
    sent, got = [], []
    for _ in range(25):
        sent.append(nat.render(SEND, B))
        got.append(nat.render(HEAR, B))
    sent, got = np.concatenate(sent), np.concatenate(got)
    lag = min(range(0, 2400), key=lambda k: float(np.abs(got[k + 2400:k + 4800, 0]
                                                          - sent[2400:4800, 0]).max()))
    np.testing.assert_allclose(got[lag + 2400:lag + 9600], sent[2400:9600], atol=1e-6)
    nat.params(SEND, nativeengine.Params(hear_sent=0, limiter=0))
    for _ in range(40):
        nat.render(SEND, B)
        y = nat.render(HEAR, B)
    assert np.abs(y).max() < 1e-6


@needs_dll
def test_a_take_holds_seconds_between_reads(nat):  # noqa: F811
    """Python reads a play take when the UI draws (4 times a second behind a game): the lane
    keeps seconds of it, so a slow tick loses nothing."""
    nat.params(HEAR, nativeengine.Params(take=1, limiter=0))
    nat.take(HEAR)
    nat.play(HEAR, tone(3.0, amp=0.3), 1.0)
    for _ in range(300):   # 3 s, not read once meanwhile
        nat.render(HEAR, B)
    y = nat.take(HEAR)
    assert len(y) == 300 * B
    assert len(nat.take(HEAR)) == 0
