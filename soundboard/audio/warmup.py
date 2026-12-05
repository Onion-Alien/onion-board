"""Run the audio maths that cost something the first time once, ahead of time, so the
first live change (Nightcore, an effect knob, a pitch or voice change) is instant.

The first block through a filter, the pitch shifter, a reverb or a resampler pays a
one-time cost the rest never do: the native library's first call paging its code in,
NumPy's BLAS starting its thread pool, soxr building its state. It adds up to tens of
milliseconds, and if it lands on the audio thread mid-song it's heard as a short gap.
Running it here moves that cost into the loading screen, where there's nothing to stutter.

It's pure NumPy / native / soxr work with no Qt and its own throwaway objects (it never
touches the running engine), so it's safe on a worker thread while the splash is up."""
from __future__ import annotations

import logging
import threading

import numpy as np

log = logging.getLogger(__name__)

_started = False
_lock = threading.Lock()


def _warm() -> None:
    import soxr

    from soundboard.audio import nativefx
    from soundboard.audio.engineparts import CH, SR

    block = np.ascontiguousarray(
        (np.random.default_rng(0).standard_normal((1024, CH)) * 0.1).astype(np.float32))

    # the same NumPy warnings a real toggle would raise (a filter design's divide), but
    # on this thread only, so warming up doesn't print them at every start
    with np.errstate(all="ignore"):
        # every live effect on one sound at once, in the engine's C++ (nativefx: the code
        # the sounds bus runs, paged in): the shelf (bass / treble / muffle), distortion,
        # echo, reverb and the over-100 % volume limiter. Two blocks: a few effects only
        # build their state once they're first asked for.
        fx = {"bass": 4.0, "treble": 3.0, "muffle": 0.2, "crunch": 0.5,
              "echo": 0.4, "reverb": 0.4, "volume": 150.0}
        try:
            lf = nativefx.LiveFx(SR)
        except nativefx.NativeMissing:
            lf = None   # (nothing plays without the engine: nothing to warm)
        if lf is not None:
            for _ in range(2):
                lf.process(block, fx)

        # a sample-rate change, as the engine resamples (tape speed, a device off 48 kHz)
        rs = soxr.ResampleStream(SR, 44100, CH, dtype="float32", quality="HQ")
        rs.resample_chunk(block)

        _warm_voices()


def _warm_voices() -> None:
    """Every built-in voice once through a throwaway voice chain (never the engine's),
    so the first voice someone picks doesn't stall the mic thread: the pitch shifter's
    natural / size paths, robot, chorus, growl, ring mod, tone, helmet, radio, wobble,
    polish and the rest each pay a first-call cost of a few ms, on a ~10 ms mic block.

    Effects with their own `prepare` (the animal calls, chatter, drums) are left out:
    switching one on starts threads that load its sound files, work that belongs to
    picking that voice, not to every start."""
    from soundboard import voicefx
    from soundboard.voicefx.builtin import presets

    base = voicefx.Effect.prepare.__func__

    def maths_only(etype: str) -> bool:
        cls = voicefx.REGISTRY.get(etype)
        return cls is not None and cls.prepare.__func__ is base

    mic = np.ascontiguousarray(
        (np.random.default_rng(1).standard_normal((480, 2)) * 0.1).astype(np.float32))
    chain = voicefx.VoiceChain()
    done: set[str] = set()
    for spec in presets.PRESETS.values():
        effects = {k: {"on": True, **v} for k, v in spec.items() if maths_only(k)}
        key = repr(sorted(effects.items()))
        if not effects or key in done:
            continue
        done.add(key)
        cfg = {"enabled": True, "effects": effects}
        if voicefx.needs_download(cfg):
            continue
        chain.configure(cfg)
        for _ in range(2):
            chain.process(mic.copy(), 48000)


def warm_up() -> None:
    """Warm the audio maths once, on a daemon thread. Safe to call more than once; later
    calls do nothing."""
    global _started
    with _lock:
        if _started:
            return
        _started = True

    def run() -> None:
        try:
            _warm()
        except Exception:   # noqa: BLE001 - a warm-up that fails just means the old cost
            log.debug("audio warm-up skipped", exc_info=True)

    threading.Thread(target=run, daemon=True, name="audio-warmup").start()
