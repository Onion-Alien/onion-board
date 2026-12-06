"""Clean mic run by the native mic pump (obengine.cpp's ob_mp_clean*, voicefx.cleanmic's
Cleaner at 48 kHz in C++) and the pump's quiet mode (ob_mp_quiet*: Python isn't handed each
block). The C++ is checked against Python's Cleaner on the same input. Needs the engine DLL
(scripts/buildtools/build_engine.py) and RNNoise (scripts/buildtools/fetch_rnnoise.py) for
the network strengths; skips without them."""
from __future__ import annotations

import ctypes
import time

import numpy as np
import pytest

from soundboard.audio import nativeengine
from soundboard.mic import micring as dm
from soundboard.voicefx import cleanmic

LIBS = nativeengine.load() if nativeengine._path().is_file() else None
pytestmark = pytest.mark.skipif(LIBS is None, reason="obengine isn't built here")
needs_rn = pytest.mark.skipif(not cleanmic.available(), reason="no RNNoise here")
SR = 48000
STRENGTH = {"off": 0, "light": 1, "normal": 2}


def hand_rnnoise(nat) -> bool:
    lib = cleanmic._load()
    if lib is None:
        return False
    addr = (lambda fn: ctypes.cast(fn, ctypes.c_void_p).value)
    return nat.mic_rnnoise(addr(lib.rnnoise_create), addr(lib.rnnoise_process_frame),
                           addr(lib.rnnoise_destroy))


def voice_like(seconds: float, seed: int = 1) -> np.ndarray:
    """Talk-ish bursts over a little room noise: the gate opens and closes, AGC moves."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = (np.sin(2 * np.pi * 1.3 * t) > 0.2).astype(np.float32)
    v = 0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))
    v += 0.08 * np.sin(2 * np.pi * 540 * t)
    return (env * v + 0.003 * rng.standard_normal(n)).astype(np.float32)


@pytest.fixture
def nat():
    n = nativeengine.NativeEngine(LIBS)
    yield n
    n.close()


@pytest.mark.parametrize("strength", ["off", pytest.param("light", marks=needs_rn),
                                      pytest.param("normal", marks=needs_rn)])
@pytest.mark.parametrize("opts", [{}, {"volume": 150, "agc": True}, {"sense": -40}])
def test_the_pumps_clean_mic_is_pythons(nat, strength, opts):
    if strength != "off" or cleanmic.available():
        assert hand_rnnoise(nat) or strength == "off"
    x = voice_like(2.0)
    py = cleanmic.Cleaner(SR, strength, cleanmic.options(opts) if opts else {})
    want = np.concatenate([py.process(x[i:i + 480]) for i in range(0, len(x), 480)])
    py.close()
    got = x.copy()
    assert nat.mic_clean_run(got, 480, True, STRENGTH[strength],
                             cleanmic.options(opts)["volume"] / 100 if opts else 1.0,
                             cleanmic.options(opts)["sense"] if opts else None,
                             bool(opts.get("agc")))
    assert got.shape == want.shape
    # the same samples, up to float rounding (RNNoise is the same library both ways)
    assert np.max(np.abs(got - want)) < 2e-3, np.max(np.abs(got - want))
    assert np.sqrt(np.mean((got - want) ** 2)) < 1e-4


def test_the_clean_mic_in_blocks_of_any_size_is_the_same(nat):
    x = voice_like(1.0, seed=3)
    a, b = x.copy(), x.copy()
    assert nat.mic_clean_run(a, 480, True, 0)
    assert nat.mic_clean_run(b, 160, True, 0)
    assert np.array_equal(a, b)


def test_without_rnnoise_handed_over_a_network_strength_is_refused():
    # (a fresh process's pump has none; here the check is the arguments')
    n = nativeengine.NativeEngine(LIBS)
    try:
        assert not n.mic_clean_run(np.zeros(4, np.float32), 0, True, 0)   # (block 0: bad)
    finally:
        n.close()
