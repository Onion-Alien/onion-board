"""The voice changer's effects in C++ (engine/native/engine/obvoice.cpp, in the native engine's
DLL): Compressor, Tone, Radio, Distortion, Echo, Reverb, Chorus, Pitch (with Autotune),
Pitch wave, Pitch slide, Pitch hop, Loudness pitch,
Parametric equalizer, Voice blend & output, Wobble, Flanger, Wah-wah, Helmet, Shout
blowout, Bit crusher, Glitch, Ring modulator, Monster growl, Studio polish, Robot, Singing
monk, Harmony, the animals (Cat, Dog, Goat, Sheep, Cow, Duck, Pig, Farm), Fart, Critter
chatter, Drum kit, Whistle, Kazoo, Nasal hum, Arcade melody and Background, the Effects
pop-up's copies of Radio, Echo, Reverb, Autotune, Robot and Bit crusher, and the mixed-in
voices (voicefx.layers) made of any of these.

Two ways in:

- A twin per effect (`attach`): VoiceChain gives each of these effects a C++ twin and runs
  the block through it instead of the Python `run()`. The twin is that `run()` step for step
  (tests/engine/test_nativevoice.py holds each to its Python on the same input), keeps its own state
  and reads the effect's settings (`p`) every block, so a moved slider is heard the same way.
  Its call lets go of Python's lock while it works.
- The mic pump's own chain (`PumpVoice`): when every effect of your voice has a twin, the
  native mic pump (obengine.cpp) runs your voice through a chain of its own on its own
  thread, so a late Python block no longer means a block of silence in what's sent.

What some of them play is made in Python: the animals' and Fart's recorded calls, the Drum
kit's drums and the Background's loops. Those arrays are handed to C++ as pointers (a bank:
`_hand_over`), and every set handed over is kept alive by its twin or chain until that has
run KEEP_S seconds of audio past the set that replaced it (`_Keeps`), so a call C++ is still
playing never reads freed memory, however long the voice was off in between.

Clean mic and the AI voice stay Python (the mic pump's late-tolerant insert); a voice that
uses either, or an add-on's effect, runs all in Python, as before. Some effects roll their
own random numbers (the radio's hiss and squelch, the robot's breath, when a glitch strikes,
which call an animal makes, a blip's note, the breath in a made-up call): those match
Python's by level and odds, not sample for sample. Without the DLL your voice's effects
run in Python (and no sound plays: engine.playback.nativeengine).
"""
from __future__ import annotations

import ctypes
import logging
import threading
from typing import Any

import numpy as np

from engine.playback import nativeengine

log = logging.getLogger(__name__)

# the C++ chain's slots (obvoice.cpp SLOTS / SLOT_KIND): Python's effect type -> its kind
SLOTS = ("compressor", "tone", "radio", "distortion", "echo", "reverb", "chorus", "pitch",
         "voice_eq", "voice_output", "extra_radio", "extra_echo", "extra_reverb",
         "extra_autotune", "wobble", "flanger", "wah", "helmet", "shout", "bitcrush", "glitch",
         "ringmod", "growl", "polish", "robot", "monk", "harmony", "extra_robot",
         "extra_bitcrush", "cat", "dog", "goat", "sheep", "cow", "duck", "pig", "farm", "fart",
         "chatter", "drums", "whistle", "kazoo", "nasal_hum", "arcade_melody", "backdrop",
         "pitch_wave", "pitch_slide", "pitch_hop", "pitch_loud")
_KIND = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2, 4, 5, 7, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
         21, 22, 20, 15, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
         41, 42)
SLOT = {t: k for k, t in enumerate(SLOTS)}
K_OUTPUT = 9
# the kinds whose C++ effect delays the voice (obvoice.cpp's latency() overrides: Dist,
# Pitch and its four pitch voices, Polish, Harmony); every other kind's latency is 0
_DELAY_KINDS = frozenset((3, 7, 19, 22, 39, 40, 41, 42))
DELAYS = frozenset(t for t, k in zip(SLOTS, _KIND) if k in _DELAY_KINDS)
MAXP = 12      # settings of one effect (obvoice.cpp MAXP)
MAX_LAYERS = 8   # mixed-in voices the pump's chain runs (obvoice.cpp MAXL)
MAXCALLS = 256   # arrays in one bank (obvoice.cpp MAXCALLS)
ABI = 7

# What's handed over, by effect type: the recorded calls (animals, Fart), the drums (Drum
# kit: tags 0-3 recorded kick/snare/hat/crash, 4-7 made-up ones), the loops (Background:
# tags 0-6 its layers, 16 + n a board sound)
_CALLS = frozenset(("cat", "dog", "goat", "sheep", "cow", "duck", "pig", "farm", "fart"))
BANKED = _CALLS | {"drums", "backdrop"}
KEEP_S = 120.0   # a replaced set stays alive until this much audio has run past it
_sids: dict[str, int] = {}   # a background board sound's id -> its tag (16 + n)

_libs: Any = None     # (lib, hold), False once looked for and not there, None not looked yet


def libs():
    """(the DLL with Python's lock let go, the one holding it), or None."""
    global _libs
    if _libs is None:
        eng = nativeengine.get()
        if eng is not None:
            pair = (eng.lib, eng.hold)
        elif nativeengine.failed():
            pair = None
        else:
            pair = nativeengine.load()
        got = None
        if pair is not None:
            try:
                if int(pair[1].ob_vfx_abi()) == ABI:
                    got = _declare(pair)
                else:
                    log.error("native voice effects are another version: none run")
            except (AttributeError, OSError) as ex:   # (an older DLL: none run)
                log.error("native voice effects not there: %s", ex)
        _libs = got or False
    return _libs or None


def _declare(pair):
    """(lib, hold) with the voice changer's own calls declared (nativeengine declares the
    rest)."""
    for lib in pair:
        lib.ob_vc_render.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int64,
                                     ctypes.c_int)
        lib.ob_vc_render.restype = ctypes.c_int
    return pair


def use(got) -> None:
    """Twins from these (lib, hold) from now on; None: none (tests)."""
    global _libs
    _libs = _declare(got) if got else False


def ported(e) -> bool:
    """A built-in effect with a C++ twin (not an add-on's that took one of their names)."""
    cls = type(e)
    return cls.type in SLOT and cls.__module__.startswith("engine.dsp.voicefx.builtin")


def _fill(vals: np.ndarray, keys: tuple[str, ...], p: dict) -> None:
    for i, k in enumerate(keys):
        vals[i] = float(p[k])


class _Keeps:
    """What a twin or chain handed over and has replaced since: kept until it has run
    KEEP_S seconds of audio past it (nothing it started can still be playing then), or
    until it's freed itself."""

    __slots__ = ()
    _kept: list   # [(frames run when it was replaced, the set)]
    _rate: int

    def _ran(self) -> int:   # frames run, all told
        raise NotImplementedError

    def _retire(self, held) -> None:
        if held is not None:
            self._kept.append((self._ran(), held))
        self._trim()

    def _trim(self) -> None:
        kept = self._kept
        if kept:
            now, span = self._ran(), KEEP_S * self._rate
            while kept and now - kept[0][0] >= span:
                kept.pop(0)


def _entries(e) -> tuple[Any, list, Any]:
    """(key, [(samples, tag, level)], what to keep alive) of what effect `e` plays that
    Python made. The key changes when that does."""
    t = type(e).type
    if t == "backdrop":
        beds = getattr(e, "beds", None)
        if beds is None:
            return None, [], None
        from engine.dsp.voicefx.builtin.background import Background
        out = [(loop, i, 0.0) for i, k in enumerate(Background.LAYERS)
               if (loop := beds.layers.get(k)) is not None and len(loop)]
        for sid, loop, want in beds.sounds:
            if len(loop):
                tag = _sids.setdefault(sid, 16 + len(_sids))
                out.append((loop, tag, float(want)))
        return beds, out, beds
    from engine.dsp.voicefx import critters
    if t == "drums":
        recs = tuple(critters.calls("drum-" + d) for d in e.KINDS)
        kit = e._kit(e.rate)
        out = [(r, i, 0.0) for i, rs in enumerate(recs) for r in rs or ()]
        out += [(take, 4 + i, 0.0) for i, d in enumerate(e.KINDS) for take in kit[d]]
        return (tuple(map(id, recs)), id(kit)), out, (recs, kit)
    recs = e._recordings()
    if not recs:
        return (), [], None
    if t == "farm":
        kinds = [*(a.type for a in e.ANIMALS), *e.EXTRAS]
        out = [(r, kinds.index(k), 0.0) for r, k in zip(recs, e._kinds)]
    else:
        out = [(r, 0, 0.0) for r in recs]
    return tuple(map(id, recs)), out, tuple(recs)


def _same(a, b) -> bool:
    return a is b or (type(a) is tuple and type(b) is tuple and a == b)


def _hand_over(e, cur, give, owner: _Keeps) -> tuple | None:
    """Hand `e`'s bank to C++ through give(ptrs, lens, tags, levels, count) when it changed
    since `cur` (the last one handed over); the new `cur`, or None when C++ refused it.
    `owner` keeps the one it replaces."""
    key, entries, keep = _entries(e)
    if cur is not None and _same(cur[0], key):
        return cur
    arrs = [np.ascontiguousarray(a, np.float32) for a, _, _ in entries[:MAXCALLS]]
    ptrs = np.array([a.ctypes.data for a in arrs], np.int64)
    lens = np.array([len(a) for a in arrs], np.int64)
    tags = np.array([tag for _, tag, _ in entries[:MAXCALLS]], np.int32)
    lvls = np.array([lvl for _, _, lvl in entries[:MAXCALLS]], np.float64)
    if not give(ptrs.ctypes.data, lens.ctypes.data, tags.ctypes.data, lvls.ctypes.data,
                len(arrs)):
        return None
    owner._retire(cur)
    return (key, keep, arrs, ptrs, lens, tags, lvls)


class Twin(_Keeps):
    """One effect's C++ twin. Runs on the mic's thread, like the effect. `lazy`: its C++
    effect is made the first time it's needed (a chain only read for its settings never
    makes one)."""

    __slots__ = ("h", "keys", "vals", "at", "_p", "lib", "hold", "kind", "banked", "_bank",
                 "_kept", "_rate", "_frames", "_type", "__weakref__")

    def __init__(self, e, got, lazy: bool = False):
        cls = type(e)
        self.lib, self.hold = got
        self.kind = _KIND[SLOT[cls.type]]
        self._type = cls.type
        self.keys = tuple(q.key for q in cls.params)
        self.vals = np.zeros(MAXP)
        self.at = self.vals.ctypes.data
        self._p = e.p
        _fill(self.vals, self.keys, e.p)
        self._rate, self._frames = int(e.rate), 0
        self.h = None
        if not lazy:
            self._handle()
        self.banked = cls.type in BANKED
        self._bank: tuple | None = None
        self._kept: list = []

    def _handle(self):
        """Its C++ effect, made now if it isn't yet (with the settings last synced)."""
        h = self.h
        if not h:
            h = self.hold.ob_vfx_new(self.kind, self._rate, self.at, len(self.keys))
            if not h:
                raise MemoryError(f"no C++ {self._type} at {self._rate} Hz")
            self.h = h
        return h

    def _ran(self) -> int:
        return self._frames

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
        h = self._handle()
        if self.banked:
            got = _hand_over(e, self._bank,
                             lambda *a: self.hold.ob_vfx_bank(h, *a), self)
            if got is None:
                raise ValueError(f"the C++ {type(e).type} refused what it plays")
            self._bank = got
            self._frames += len(x)
            self._trim()
        x = np.ascontiguousarray(x, np.float32)
        y = np.empty_like(x)
        if self.lib.ob_vfx_run(h, self.at, len(self.keys), int(bool(e.light)),
                               x.ctypes.data, y.ctypes.data, len(x)):
            raise ValueError(f"the C++ {type(e).type} refused a block")
        return y

    def finish(self, e, dry: np.ndarray, wet: np.ndarray, latency: float) -> np.ndarray:
        """VoiceOutput.finish in C++."""
        if not len(wet):
            return wet
        self._sync(e.p)
        h = self._handle()
        dry = np.ascontiguousarray(dry, np.float32)
        wet = np.ascontiguousarray(wet, np.float32)
        y = np.empty_like(wet)
        if self.lib.ob_vfx_finish(h, self.at, len(self.keys), dry.ctypes.data,
                                  wet.ctypes.data, y.ctypes.data, len(wet), float(latency)):
            raise ValueError("the C++ voice output refused a block")
        return y

    def latency(self, e) -> float:
        self._sync(e.p)
        return float(self.hold.ob_vfx_latency(self._handle(), self.at, len(self.keys)))

    def stats(self) -> tuple[int, int]:
        """(the pitch shifter's waits for input, its slowed reads)."""
        a = (ctypes.c_int64 * 2)()
        self.hold.ob_vfx_stats(self._handle(), ctypes.addressof(a))
        return int(a[0]), int(a[1])


def twin_of(e) -> Twin:
    """Built-in effect `e`'s C++ twin, made now if it has none yet. Raises when `e` isn't
    a built-in (an add-on's effect runs its own run()) or the DLL isn't there (then
    nothing plays at all: engine.playback.nativeengine)."""
    tw = getattr(e, "twin", None)
    if tw is None:
        if not ported(e):
            raise NotImplementedError(f"{type(e).__name__} has no run()")
        got = libs()
        if got is None:
            raise RuntimeError("the voice changer needs Onion Board's audio engine "
                               "(reinstall Onion Board)")
        tw = e.twin = Twin(e, got)
    return tw


def attach(e, lazy: bool = False) -> None:
    """Give effect `e` its C++ twin (made for its rate), when it has one and the DLL is
    there; its existing twin is kept (it carries the effect's state). `lazy`: the twin's
    C++ effect waits until it's first needed (Twin)."""
    if getattr(e, "twin", None) is not None or not ported(e):
        return
    got = libs()
    if got is None:
        return
    try:
        e.twin = Twin(e, got, lazy)
    except Exception as ex:  # noqa: BLE001 - tried again when it first runs (twin_of)
        log.warning("voice effect %r has no C++ twin yet: %s", type(e).type, ex)


def _is_layer(e) -> bool:
    from engine.dsp.voicefx import layers
    return isinstance(e, layers.Layer)


def native_layer(e) -> bool:
    """A mixed-in voice the pump's chain can run: its effects all have twins (and none is
    Voice blend & output)."""
    return (_is_layer(e) and 0 <= e.index < MAX_LAYERS and bool(e.effects)
            and all(getattr(f, "twin", None) is not None and type(f).type != "voice_output"
                    for f in e.effects))


def all_native(effects) -> bool:
    """Every one of these effects runs in C++ (and there's at least one)."""
    return bool(effects) and all(getattr(e, "twin", None) is not None or native_layer(e)
                                 for e in effects)


def _spec_key(effects, light) -> tuple:
    """What the pump's chain was last given: the effects, their settings dicts, the mixed-in
    voices' amounts and effects (compared by identity, the amounts by value)."""
    key: list = [light]
    for e in effects:
        key += (e, e.p)
        if _is_layer(e):
            key.append(float(e.amount))
            for f in e.effects:
                key += (f, f.p)
            key.append(len(e.effects))
    return tuple(key)


def _same_key(a, b) -> bool:
    return a is not None and len(a) == len(b) and all(
        x is y or (type(x) is float and x == y) for x, y in zip(a, b))


class PumpVoice(_Keeps):
    """The native mic pump's own chain (at nativeengine.RATE): your voice's effects, run
    in C++ on the pump's thread. One per process, never freed (the pump may hold it)."""

    def __init__(self, got, rate: int = 0):
        self.lib, self.hold = got
        rate = rate or nativeengine.RATE
        self.h = self.hold.ob_vc_new(rate)
        if not self.h:
            raise MemoryError(f"no C++ voice chain at {rate} Hz")
        self._last: tuple | None = None
        self._slots = np.zeros(len(SLOTS) + MAX_LAYERS, np.int32)
        self._vals = np.zeros((len(SLOTS) + MAX_LAYERS, MAXP))
        self._lslots = np.zeros(len(SLOTS), np.int32)
        self._lvals = np.zeros((len(SLOTS), MAXP))
        self._banks: dict[tuple[int, int], tuple] = {}   # (layer or -1, slot) -> handed over
        self._kept: list = []
        self._rate = rate

    def _ran(self) -> int:
        return int(self.hold.ob_vc_ran(self.h))

    def runs(self, chain) -> bool:
        """Can the pump make this chain's voice itself? (Its effects all have twins, at the
        pump's rate, Clean mic is off or at a strength the pump runs (pump_clean), and
        nothing else of the voice changer is on.)"""
        if chain.source is not None or chain.replace or chain._rate != nativeengine.RATE:
            return False
        if chain.pending:   # its effects are the voice from before: Python swaps the new in
            return False
        if chain.clean_on and not clean_here(chain):
            return False
        effects = chain._effects if chain.enabled else ()
        return all_native(effects) if effects else chain.clean_on

    def sync(self, chain) -> bool:
        """The chain's effects and settings handed to the pump's chain (when they changed);
        False when the pump can't make this voice (Python's insert does)."""
        if not self.runs(chain):
            self._last = None   # (lets go of the effects it last held)
            return False
        from engine.dsp import voicefx
        # (the voice switched off keeps its effects made, for when it's back on: off, the
        # pump runs none of them, only Clean mic)
        return self.take(chain._effects if chain.enabled else (), voicefx.light())

    def take(self, effects, light: bool) -> bool:
        """These effects (each with its twin, or a mixed-in voice native_layer can run) and
        their settings handed to the chain, when they changed; False when it refused."""
        key = _spec_key(effects, light)
        if _same_key(self._last, key):
            return self._feed(effects)
        for e in effects:   # the mixed-in voices' effects first: the spec names them
            if _is_layer(e):
                for j, f in enumerate(e.effects):
                    self._lslots[j] = SLOT[type(f).type]
                    _fill(self._lvals[j], f.twin.keys, f.p)
                if not self.hold.ob_vc_layer(self.h, e.index, self._lslots.ctypes.data,
                                             self._lvals.ctypes.data, len(e.effects),
                                             int(light)):
                    return False
        if not self._feed(effects):   # (before the spec: a new effect plays its own at once)
            return False
        for i, e in enumerate(effects):
            if _is_layer(e):
                self._slots[i] = len(SLOTS) + e.index
                self._vals[i, 0] = float(e.amount)
            else:
                self._slots[i] = SLOT[type(e).type]
                _fill(self._vals[i], e.twin.keys, e.p)
        if not self.hold.ob_vc_set(self.h, self._slots.ctypes.data, self._vals.ctypes.data,
                                   len(effects), int(light)):
            return False
        self._last = key   # (holds the effects and dicts: their identities stay theirs)
        self._prune(effects)
        return True

    def _prune(self, effects) -> None:
        """(After a spec was taken.) The sets of effects no longer in the chain kept like a
        replaced one (C++ may still be playing them), then let go."""
        now = {(e.index, SLOT[type(f).type]) for e in effects if _is_layer(e)
               for f in e.effects if type(f).type in BANKED}
        now |= {(-1, SLOT[type(e).type]) for e in effects
                if not _is_layer(e) and type(e).type in BANKED}
        for at in [at for at in self._banks if at not in now]:
            self._retire(self._banks.pop(at))

    def _feed(self, effects) -> bool:
        """What the effects play that Python made, handed over when it changed."""
        self._trim()
        for e in effects:
            inner = ((e.index, f) for f in e.effects) if _is_layer(e) else ((-1, e),)
            for layer, f in inner:
                t = type(f).type
                if t not in BANKED:
                    continue
                at = (layer, SLOT[t])
                got = _hand_over(f, self._banks.get(at),
                                 lambda *a, la=layer, s=at[1]: self.hold.ob_vc_bank(
                                     self.h, la, s, *a), self)
                if got is None:
                    return False
                self._banks[at] = got
        return True

    def reset(self) -> None:
        """Every effect fresh from the next block."""
        self.hold.ob_vc_reset(self.h)

    def run(self, x: np.ndarray) -> np.ndarray:
        """A mono block through it here (tests)."""
        y = np.ascontiguousarray(x, np.float32).copy()
        self.lib.ob_vc_run(self.h, y.ctypes.data, len(y))
        return y


class OwnChain(PumpVoice):
    """A C++ chain of its own at any rate, freed with it: a whole voice run in one C++ call
    (render)."""

    def __del__(self):
        h, self.h = getattr(self, "h", None), None
        if h:
            self.hold.ob_vc_free(h)


def render(effects, x: np.ndarray, rate: int, light: bool = False,
           block: int = 1024) -> np.ndarray | None:
    """Mono `x` through `effects` (fresh ones, made for `rate`: what VoiceChain.render makes)
    as one C++ chain, `block` frames at a time, the whole clip in one call (Python's lock
    let go: ob_vc_render); None when one of
    them can't run in it (an add-on's effect, a mixed-in voice with its own Voice blend &
    output: the caller runs those one by one) or the DLL isn't there."""
    got = libs()
    if got is None or not effects:
        return None
    for e in effects:
        if _is_layer(e):
            for f in e.effects:
                attach(f, lazy=True)
        else:
            attach(e, lazy=True)
    if not all_native(effects):
        return None
    try:
        chain = OwnChain(got, rate)
    except MemoryError as ex:
        log.warning("voice not rendered in C++: %s", ex)
        return None
    if not chain.take(effects, light):
        return None
    y = np.ascontiguousarray(x, np.float32).copy()
    if chain.lib.ob_vc_render(chain.h, y.ctypes.data, len(y), int(block)):
        return None
    return y


# Clean mic's strengths the pump runs itself (ob_mp_clean): Strong is DeepFilterNet in C++
PUMP_CLEAN = {"off": 0, "light": 1, "normal": 2, "strong": 3}
_rn_handed: bool | None = None   # RNNoise handed to the pump (None: not tried yet)
_df_handed = False               # DeepFilterNet handed to the pump (retried after download)


def clean_here(chain) -> bool:
    """The pump can run Clean mic as `chain` wants it: a strength it has, and RNNoise."""
    from engine.dsp.voicefx import cleanmic
    return chain._clean_want in PUMP_CLEAN and cleanmic.available()


def _hand_deepfilter(eng) -> bool | None:
    """DeepFilterNet (the deep_filter.dll Python loaded) handed to the pump, once a process.
    None while the DLL loads on a thread of its own (deepfilter.load_ahead): this runs on
    the mic feed's thread, which must never wait for it."""
    global _df_handed
    if _df_handed:
        return True
    from engine.dsp.voicefx import deepfilter
    if not deepfilter.load_ahead():
        return None if deepfilter.downloaded() and not deepfilter.load_failed() else False
    addr = deepfilter.descriptor_addr()
    if not addr:
        return False
    try:
        _df_handed = eng.mic_deepfilter(addr)
    except Exception as ex:  # noqa: BLE001 - pump falls back to Normal
        log.warning("Clean mic Strong not handed to the mic pump: %s", ex)
    return _df_handed


def _hand_rnnoise(eng) -> bool:
    """RNNoise (the rnnoise.dll Python loaded) handed to the pump, once a process."""
    global _rn_handed
    if _rn_handed is None:
        from engine.dsp.voicefx import cleanmic
        lib = cleanmic._load()
        ok = False
        if lib is not None:
            def addr(fn):
                return ctypes.cast(fn, ctypes.c_void_p).value
            try:
                ok = eng.mic_rnnoise(addr(lib.rnnoise_create), addr(lib.rnnoise_process_frame),
                                     addr(lib.rnnoise_destroy))
            except Exception as ex:  # noqa: BLE001 - Python cleans, as before
                log.warning("Clean mic not handed to the mic pump: %s", ex)
        _rn_handed = ok
    return _rn_handed


def pump_clean(eng, chain, *, muted: bool = False) -> bool:
    """Clean mic as `chain` wants it, run by the pump of nativeengine.NativeEngine `eng`
    (or switched off there: chain None, Clean mic off, or a strength it can't run). True
    while the pump cleans: Python's Cleaner then isn't run."""
    if chain is None or not chain.clean_on or not clean_here(chain) or not _hand_rnnoise(eng):
        eng.mic_clean(False)
        return False
    want = chain._clean_want
    if want == "strong" and _hand_deepfilter(eng) is None:
        want = "normal"   # Strong's DLL is still loading: Normal cleans till it's there
    o = chain._clean_opts
    # The pump can sleep RNNoise on zeros even if the muted device still captures sound.
    vol = 0.0 if muted else min(max(float(o.get("volume", 100)), 0.0), 200.0) / 100
    sense = o.get("sense")
    eng.mic_clean(True, PUMP_CLEAN[want], vol,
                  None if sense is None else float(sense), bool(o.get("agc")))
    return True


_pump: PumpVoice | None = None
_pump_failed = False
_pump_lock = threading.Lock()


_sound: dict[int, PumpVoice] = {}


def sound_voice(eng, lane: int) -> PumpVoice | None:
    """The chain a lane of nativeengine.NativeEngine `eng` runs its sounds through (a voice
    on your sounds), made the first time and never freed (the lane may hold it), or None."""
    pv = _sound.get(lane)
    if pv is None and pump_voice(eng) is not None:   # (the same checks: its voice effects)
        try:
            pv = _sound[lane] = PumpVoice((eng.lib, eng.hold))
        except Exception as ex:  # noqa: BLE001 - the sounds play without their voice
            log.warning("native voice chain not made: %s", ex)
    return pv


def sound_voice_off(lane: int) -> None:
    """The lane's chain was taken off: it lets go of the effects it was last given (what
    they play stays kept until it has run well past it)."""
    pv = _sound.get(lane)
    if pv is not None:
        pv._last = None


def pump_voice(eng) -> PumpVoice | None:
    """The pump's chain, made in nativeengine.NativeEngine `eng`'s DLL, or None (it has no
    voice effects)."""
    global _pump, _pump_failed
    with _pump_lock:   # (two threads at once made two chains, one never freed)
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


__all__ = ["SLOTS", "Twin", "twin_of", "render", "OwnChain", "attach", "all_native",
           "native_layer", "PumpVoice", "pump_voice", "libs", "use", "ported", "BANKED"]
