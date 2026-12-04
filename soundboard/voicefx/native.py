"""The voice changer's effects in C++ (native/engine/obvoice.cpp, in the native engine's
DLL): Compressor, Tone, Radio, Distortion, Echo, Reverb, Chorus, Pitch (with Autotune),
Parametric equalizer, Voice blend & output, Wobble, Flanger, Wah-wah, Helmet, Shout
blowout, Bit crusher, Glitch, Ring modulator, Monster growl, Studio polish, Robot, Singing
monk and Harmony, and the Effects pop-up's copies of Radio, Echo, Reverb, Autotune, Robot
and Bit crusher.

Two ways in:

- A twin per effect (`attach`): VoiceChain gives each of these effects a C++ twin and runs
  the block through it instead of the Python `run()`. The twin is that `run()` step for step
  (tests/test_nativevoice.py holds each to its Python on the same input), keeps its own state
  and reads the effect's settings (`p`) every block, so a moved slider is heard the same way.
  Its call lets go of Python's lock while it works.
- The mic pump's own chain (`PumpVoice`): when every effect of your voice has a twin, the
  native mic pump (obengine.cpp) runs your voice through a chain of its own on its own
  thread, so a late Python block no longer means a block of silence in what's sent.

The rest of the voice changer (the animals, syllables and tunes, the Background, Clean mic,
the mixed-in voices, the AI voice) stays Python; a voice that uses any of them runs all in
Python, as before. A few effects roll their own random numbers (the radio's hiss and
squelch, the robot's breath, when a glitch strikes): those match Python's by level and
odds, not sample for sample. Without
the DLL (or with ONIONBOARD_NATIVE_ENGINE=0) everything runs in Python.
"""
from __future__ import annotations

import ctypes
import logging
from typing import Any

import numpy as np

from soundboard.audio import nativeengine

log = logging.getLogger(__name__)

# the C++ chain's slots (obvoice.cpp SLOTS / SLOT_KIND): Python's effect type -> its kind
SLOTS = ("compressor", "tone", "radio", "distortion", "echo", "reverb", "chorus", "pitch",
         "voice_eq", "voice_output", "extra_radio", "extra_echo", "extra_reverb",
         "extra_autotune", "wobble", "flanger", "wah", "helmet", "shout", "bitcrush", "glitch",
         "ringmod", "growl", "polish", "robot", "monk", "harmony", "extra_robot",
         "extra_bitcrush")
_KIND = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2, 4, 5, 7, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
         21, 22, 20, 15)
SLOT = {t: k for k, t in enumerate(SLOTS)}
K_OUTPUT = 9
MAXP = 12      # settings of one effect (obvoice.cpp MAXP)
ABI = 2

_libs: Any = None     # (lib, hold), False once looked for and not there, None not looked yet


def libs():
    """(the DLL with Python's lock let go, the one holding it), or None."""
    global _libs
    if _libs is None:
        eng = nativeengine.get()
        got = None
        if eng is not None:
            try:
                if int(eng.hold.ob_vfx_abi()) == ABI:
                    got = (eng.lib, eng.hold)
            except (AttributeError, OSError) as ex:   # (an older DLL: Python plays it)
                log.warning("native voice effects not there: %s", ex)
        _libs = got or False
    return _libs or None


def use(got) -> None:
    """Twins from these (lib, hold) from now on; None: none (tests)."""
    global _libs
    _libs = got or False


def ported(e) -> bool:
    """A built-in effect with a C++ twin (not an add-on's that took one of their names)."""
    cls = type(e)
    return cls.type in SLOT and cls.__module__.startswith("soundboard.voicefx.builtin")


def _fill(vals: np.ndarray, keys: tuple[str, ...], p: dict) -> None:
    for i, k in enumerate(keys):
        vals[i] = float(p[k])


class Twin:
    """One effect's C++ twin. Runs on the mic's thread, like the effect."""

    __slots__ = ("h", "keys", "vals", "at", "_p", "lib", "hold", "kind", "__weakref__")

    def __init__(self, e, got):
        cls = type(e)
        self.lib, self.hold = got
        self.kind = _KIND[SLOT[cls.type]]
        self.keys = tuple(q.key for q in cls.params)
        self.vals = np.zeros(MAXP)
        self.at = self.vals.ctypes.data
        self._p = e.p
        _fill(self.vals, self.keys, e.p)
        self.h = self.hold.ob_vfx_new(self.kind, int(e.rate), self.at, len(self.keys))
        if not self.h:
            raise MemoryError(f"no C++ {cls.type} at {e.rate} Hz")

    def __del__(self):
        h, self.h = getattr(self, "h", None), None
        if h:
            self.hold.ob_vfx_free(h)

    def _sync(self, p: dict) -> None:
        if p is not self._p:            # (set_values swaps the whole dict)
            _fill(self.vals, self.keys, p)
            self._p = p

    def run(self, e, x: np.ndarray) -> np.ndarray:
        """e.run(x, rate) in C++."""
        if not len(x):
            return x
        self._sync(e.p)
        x = np.ascontiguousarray(x, np.float32)
        y = np.empty_like(x)
        if self.lib.ob_vfx_run(self.h, self.at, len(self.keys), int(bool(e.light)),
                               x.ctypes.data, y.ctypes.data, len(x)):
            raise ValueError(f"the C++ {type(e).type} refused a block")
        return y

    def finish(self, e, dry: np.ndarray, wet: np.ndarray, latency: float) -> np.ndarray:
        """VoiceOutput.finish in C++."""
        if not len(wet):
            return wet
        self._sync(e.p)
        dry = np.ascontiguousarray(dry, np.float32)
        wet = np.ascontiguousarray(wet, np.float32)
        y = np.empty_like(wet)
        if self.lib.ob_vfx_finish(self.h, self.at, len(self.keys), dry.ctypes.data,
                                  wet.ctypes.data, y.ctypes.data, len(wet), float(latency)):
            raise ValueError("the C++ voice output refused a block")
        return y

    def latency(self, e) -> float:
        self._sync(e.p)
        return float(self.hold.ob_vfx_latency(self.h, self.at, len(self.keys)))

    def stats(self) -> tuple[int, int]:
        """(the pitch shifter's waits for input, its slowed reads)."""
        a = (ctypes.c_int64 * 2)()
        self.hold.ob_vfx_stats(self.h, ctypes.addressof(a))
        return int(a[0]), int(a[1])


def attach(e) -> None:
    """Give effect `e` its C++ twin (made for its rate), when it has one and the DLL is
    there; its existing twin is kept (it carries the effect's state)."""
    if getattr(e, "twin", None) is not None or not ported(e):
        return
    got = libs()
    if got is None:
        return
    try:
        e.twin = Twin(e, got)
    except Exception as ex:  # noqa: BLE001 - the Python effect runs instead
        log.warning("voice effect %r stays in Python: %s", type(e).type, ex)


def all_native(effects) -> bool:
    """Every one of these effects runs in C++ (and there's at least one)."""
    return bool(effects) and all(getattr(e, "twin", None) is not None for e in effects)


class PumpVoice:
    """The native mic pump's own chain (at nativeengine.RATE): your voice's effects, run
    in C++ on the pump's thread. One per process, never freed (the pump may hold it)."""

    def __init__(self, got):
        self.lib, self.hold = got
        self.h = self.hold.ob_vc_new(nativeengine.RATE)
        if not self.h:
            raise MemoryError("no C++ voice chain")
        self._last: tuple | None = None
        self._slots = np.zeros(len(SLOTS), np.int32)
        self._vals = np.zeros((len(SLOTS), MAXP))

    def runs(self, chain) -> bool:
        """Can the pump make this chain's voice itself? (Its effects all have twins, at the
        pump's rate, and nothing else of the voice changer is on.)"""
        if chain.source is not None or chain.replace or chain.cleaner \
                is not None or chain.clean_on or chain._rate != nativeengine.RATE:
            return False
        return all_native(chain._effects if chain.enabled else ())

    def sync(self, chain) -> bool:
        """The chain's effects and settings handed to the pump's chain (when they changed);
        False when the pump can't make this voice (Python's insert does)."""
        if not self.runs(chain):
            return False
        from soundboard import voicefx
        effects = chain._effects
        light = voicefx.light()
        key = (tuple(effects), tuple(e.p for e in effects), light)
        last = self._last
        if last is not None and len(last[0]) == len(key[0]) and last[2] == light and all(
                a is b for a, b in zip(last[0], key[0])) and all(
                a is b for a, b in zip(last[1], key[1])):
            return True
        for i, e in enumerate(effects):
            self._slots[i] = SLOT[type(e).type]
            keys = e.twin.keys
            _fill(self._vals[i], keys, e.p)
        if not self.hold.ob_vc_set(self.h, self._slots.ctypes.data, self._vals.ctypes.data,
                                   len(effects), int(light)):
            return False
        self._last = key   # (holds the dicts: their identities stay theirs)
        return True

    def reset(self) -> None:
        """Every effect fresh from the next block."""
        self.hold.ob_vc_reset(self.h)

    def run(self, x: np.ndarray) -> np.ndarray:
        """A mono block through it here (tests)."""
        y = np.ascontiguousarray(x, np.float32).copy()
        self.lib.ob_vc_run(self.h, y.ctypes.data, len(y))
        return y


_pump: PumpVoice | None = None
_pump_failed = False


def pump_voice(eng) -> PumpVoice | None:
    """The pump's chain, made in nativeengine.NativeEngine `eng`'s DLL, or None (it has no
    voice effects)."""
    global _pump, _pump_failed
    if _pump is None and not _pump_failed:
        got = (eng.lib, eng.hold)
        try:
            if int(eng.hold.ob_vfx_abi()) != ABI:
                raise OSError("its voice effects are another version")
            _pump = PumpVoice(got)
        except Exception as ex:  # noqa: BLE001 - Python's insert makes the voice
            log.warning("native voice chain not made: %s", ex)
        _pump_failed = _pump is None
    return _pump


__all__ = ["SLOTS", "Twin", "attach", "all_native", "PumpVoice", "pump_voice", "libs", "use",
           "ported"]
