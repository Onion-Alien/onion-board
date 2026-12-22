"""Voice changer: a chain of real-time effects applied to the mic.

The engine calls `VoiceChain.process()` from the mic callback, before the audio is
resampled and handed to the outputs, so everyone (and you, in mic check) hears the
changed voice. The chain runs on the mono mic signal and returns stereo.

Effects are classes registered by type id. The built-in ones live in
`voicefx.builtin`; downloadable modules add more through the same `register()`
(see `soundboard.addons.modules`). Each effect declares its parameters so the UI can
draw sliders for effects it has never heard of.

Thread safety follows the engine's rule: the audio thread never takes a lock. The
thread that changes the settings builds the new effects (and Clean mic's noise
remover) for the mic's rate and posts them; the mic callback only swaps them in, so a
change never makes one mic block late (heard as a click). Parameter changes replace
an effect's whole `p` dict (one atomic attribute write).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from collections.abc import Callable

import numpy as np

from soundboard.core.diagnostics import errors

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    lo: float
    hi: float
    default: float
    unit: str = ""
    step: float = 0.0     # 0 = continuous (the UI picks ~200 steps)
    ends: tuple[str, str] = ("", "")   # words under the slider's two ends, if any

    def clamp(self, v) -> float:
        try:
            v = float(v)
        except (TypeError, ValueError):
            return self.default
        if not math.isfinite(v):
            return self.default
        return min(max(v, self.lo), self.hi)


class Effect:
    """Base class. Subclasses set `type`, `name`, `params` and implement `run`.

    `run(x, rate)` gets a 1-D float32 block at the mic's rate and returns a block of
    the same length. It is called on the audio thread: no I/O, no locks, no
    unbounded work. State (filter memory, delay lines) lives on the instance; the
    chain makes a fresh instance whenever the mic's rate changes."""

    type: str = ""
    name: str = ""
    description: str = ""
    params: tuple[Param, ...] = ()
    # one of the Effects pop-up's copies, on top of the voice (no card in Edit voice)
    extra: bool = False
    # works only with something downloaded (the animals' recordings): a voice with it
    # isn't offered while the app can't download voices (needs_download below)
    needs_download: bool = False
    # its C++ twin (voicefx.native.Twin), which VoiceChain runs in its place; None: Python
    twin = None

    def __init__(self, rate: int, values: dict | None = None):
        self.rate = rate
        self.p = self._values(values or {})

    def _values(self, values: dict) -> dict:
        return {q.key: q.clamp(values.get(q.key, q.default)) for q in self.params}

    def set_values(self, values: dict):
        self.p = self._values(values)      # one atomic swap, read once per block

    # Use less CPU (the Voice tab, on by itself in lite mode): an effect that has a
    # cheaper way (fewer bands, a smaller reverb, no hiss removal) takes it. Set by the
    # chain on the audio thread after the effect is made, and again when it flips.
    light = False

    def set_light(self, on: bool):
        self.light = bool(on)

    def run(self, x: np.ndarray, rate: int) -> np.ndarray:
        """A built-in effect runs in C++ (its twin, voicefx.native, made on first use, for
        the rate it was made for); an add-on's effect overrides this."""
        return native.twin_of(self).run(self, x)

    def latency(self) -> float:
        """Seconds this effect delays the voice with its current settings (shown in
        the Voice tab): a built-in effect's C++ twin says. Most effects work sample by
        sample: 0."""
        if native.ported(self) and native.libs() is not None:
            return native.twin_of(self).latency(self)
        return 0.0

    def rung_out(self, floor: float) -> bool:
        """Its memory is under `floor`: silence in gives silence out and changes
        nothing that can be heard, so it may be skipped (nativefx.BusFx rests on this).
        An effect that doesn't say is never skipped."""
        return False

    @classmethod
    def prepare(cls, cfg: dict):
        """(The thread that configures the chain, never the audio one.) The effect is
        about to be switched on with `cfg`: start anything slow it needs (a download)
        in the background. Most effects need nothing."""

    @classmethod
    def downloads(cls, cfg: dict) -> tuple[str, ...]:
        """The voicefx.critters kinds it plays (what `prepare` fetches): the voice goes
        on only once they're in. Most effects need none."""
        return ()

    @classmethod
    def clean_extra(cls, cfg: dict) -> dict:
        """Settings of this effect that aren't numbers (lists, names), cleaned from a
        saved one (`clean_spec`). Most effects have none: {}."""
        return {}


REGISTRY: dict[str, type[Effect]] = {}

_light = False   # Use less CPU: read by every chain on its next mic block


def set_light(on: bool):
    """(Any thread.) Use less CPU on or off for every voice chain (one write)."""
    global _light
    _light = bool(on)


def light() -> bool:
    return _light


def register[E: Effect](cls: type[E]) -> type[E]:
    """Make an effect type available (usable as a class decorator)."""
    if not cls.type or not cls.name:
        raise ValueError(f"{cls.__name__} needs a `type` and a `name`")
    for q in cls.params:
        # the UI divides by the range and the step: a slider with no room to move
        # would stop the Voice tab from opening
        if not (isinstance(q, Param) and all(math.isfinite(float(n))
                                             for n in (q.lo, q.hi, q.default, q.step))
                and q.lo < q.hi and 0 <= q.step <= q.hi - q.lo):
            raise ValueError(f"{cls.__name__}: parameter {getattr(q, 'key', q)!r} needs "
                             "lo < hi and a step between 0 and hi - lo")
    if cls.type in REGISTRY and REGISTRY[cls.type] is not cls:
        log.warning("effect type %r registered twice; keeping the newer one", cls.type)
    REGISTRY[cls.type] = cls
    return cls


def needs_download(spec: dict) -> bool:
    """Does a voice ({type: settings}, a preset's or a saved one's) use an effect that
    needs a download? A saved voice's effect switched off ({"on": False}) doesn't count."""
    return any(getattr(REGISTRY.get(t), "needs_download", False)
               and not (isinstance(cfg, dict) and cfg.get("on") is False)
               for t, cfg in layers.all_effects(spec or {}))


def downloads(effects: dict) -> list[str]:
    """Every voicefx.critters kind the effects switched on ({type: {"on", ...}}) play."""
    out: list[str] = []
    for t, cfg in layers.all_effects(effects or {}):
        cls = REGISTRY.get(t)
        if cls is not None and isinstance(cfg, dict) and cfg.get("on", True):
            out += [k for k in cls.downloads(cfg) if k not in out]
    return out


# built-in voices that were renamed: old saved name -> new name (an older version
# reading the new name shows Custom with the same effects, so nothing is lost)
RENAMED = {"Female voice": "High voice"}
# effects that were taken out, still found in older settings, saved voices and codes:
# dropped quietly ("cleanup", Clean up my mic: Clean mic does it now)
RETIRED = frozenset({"cleanup"})


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clean_spec(raw) -> dict:
    """Saved voice changer settings (config or an imported backup) cut down to the
    shape the voice panel and `VoiceChain` expect: {"enabled": bool, "preset": str,
    "effects": {type: {"on": bool, param: number, ...}}, "custom": {like effects}}.
    Anything of the wrong type is dropped, so it falls back to its default instead of
    stopping the app."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    if isinstance(raw.get("preset"), str):
        out["preset"] = RENAMED.get(raw["preset"], raw["preset"])
    def effects(v):
        out = {t: {k: x for k, x in cfg.items()
                   if isinstance(k, str) and (isinstance(x, bool) if k == "on" else _number(x))}
               for t, cfg in (v.items() if isinstance(v, dict) else ())
               if isinstance(t, str) and isinstance(cfg, dict) and t not in RETIRED
               and t != layers.KEY}
        for t, cfg in out.items():
            cls = REGISTRY.get(t)
            if cls is not None:
                try:
                    cfg.update(cls.clean_extra(v[t]))
                except Exception as ex:  # noqa: BLE001 - an add-on's: its extras are dropped
                    log.warning("effect %r: its other settings couldn't be read: %s", t, ex)
        if isinstance(v, dict) and (mix := layers.clean(v.get(layers.KEY), effects)):
            out[layers.KEY] = mix   # mixed-in voices and the effects' order
        return out
    out["effects"] = effects(raw.get("effects"))
    if isinstance(raw.get("custom"), dict):   # "My own mix", kept while a preset is on
        out["custom"] = effects(raw["custom"])
    favs = raw.get("favorites")   # the starred voices, in the order they were starred
    if isinstance(favs, list):
        out["favorites"] = list(dict.fromkeys(n for n in favs
                                               if isinstance(n, str) and n))[:200]
    size = raw.get("panel_size")   # the Edit voice window's [width, height]
    if isinstance(size, list) and len(size) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) for n in size):
        out["panel_size"] = [min(max(size[0], 360), 4000), min(max(size[1], 300), 4000)]
    return out


# the Background's sounds: not the voice's, so a voice never loads or changes them
KEEP = frozenset({"backdrop"})


def on_top(etype: str) -> bool:
    """On top of the voice, not part of it: the Background and the Effects pop-up's
    extras. They also play on the AI voice with the voice changer off."""
    cls = REGISTRY.get(etype)
    return etype in KEEP or bool(getattr(cls, "extra", False))


def defaults(etype: str) -> dict:
    return {q.key: q.default for q in REGISTRY[etype].params}


class _Made:
    """What the settings thread made for the mic callback, for `rate` and settings
    generation `gen`. Taken at most once, by whichever thread asks first: the mic
    callback (it swaps it in) or the settings thread (newer settings came first: it
    closes what was made). list.pop is atomic, so no lock is needed."""

    __slots__ = ("rate", "gen", "_box")

    def __init__(self, rate: int, gen: int, made):
        self.rate, self.gen = rate, gen
        self._box = [made]

    def take(self):
        try:
            return self._box.pop()
        except IndexError:
            return None


class VoiceChain:
    """The effects currently applied to the mic, in order.

    `configure(spec)` (UI thread) takes the saved settings:
        {"enabled": bool, "effects": {type: {"on": bool, param: value, ...}, ...}}
    and effects run in registry order (built-ins first, then modules' in load order),
    with the optional voice blend/output control last.

    `tap` (optional) receives every raw mono block before the effects run; the live
    voice-to-speech feature uses it to listen. With `replace` set the chain outputs
    silence, so only the synthetic voice is heard.

    `source` (optional, the AI voice: soundboard.speech.ai.aivoice.VoiceSource) has
    `process(mono, rate) -> mono` and `latency()`: its output replaces your voice,
    then the AI voice's own Edit voice effects run on it (`source_fx`, a chain of their
    own: each AI voice keeps its own), then the effects that are on here. With the voice
    changer off, the ones on top of the voice (`on_top`: rain, an echo) still do.

    Clean mic (`set_clean`, voicefx.cleanmic) runs before all of it, whether or not a
    voice is on: noise out of your mic, the voices and the tap get the cleaned one."""

    def __init__(self):
        self.enabled = False
        self._spec: dict = {}
        self._effects: tuple[Effect, ...] = ()
        self._top: tuple[Effect, ...] = ()   # those of _effects on top of the voice
        self._rate = 0
        # The settings thread (configure) builds the effects for the mic's last rate and
        # posts them in _ready, then bumps _gen; process() swaps them in when _gen moved
        # past _built. Only what was made for the rate the mic runs at now and for the
        # latest settings is taken: anything else (the first block, a new mic rate,
        # which means the mic stream just started) is built by process() itself.
        self._gen = 0
        self._built = 0
        self._ready: tuple[int, int, tuple[Effect, ...]] | None = None
        self._light = False   # Use less CPU as the effects were last told
        self._lazy = False    # (settings_only) its twins make their C++ effect when first run
        self.tap: Callable[[np.ndarray, int], None] | None = None
        self.replace = False
        self.source = None
        self.source_fx: VoiceChain | None = None   # the AI voice's own effects (run_mono)
        self.errors: dict[str, str] = {}      # effect type -> message (effect bypassed)
        self.beds = None    # voicefx.backdrop.Beds: the Background's loops, made ahead
        # Clean mic: the strength wanted (None: off), posted like the spec; the audio
        # thread makes the Cleaner. Its failure goes in clean_error, not errors (which
        # the voice changer lists as its effects')
        self._clean_want: str | None = None
        self._clean_opts: dict = {}   # cleanmic.options(): volume, sensitivity, AGC
        self._clean_gen = 0
        self._clean_built = 0
        self._clean_ready: _Made | None = None   # made by set_clean, like _ready
        self.cleaner = None   # voicefx.cleanmic.Cleaner, the audio thread's
        self.clean_error = ""
        # while the native mic pump cleans instead: () -> (level, peak_db, open_db)
        self.pump_meter: Callable[[], tuple[float, float, float]] | None = None
        # ...and why Strong stopped there (deepfilter.error_text's code, 0: it hasn't)
        self.pump_strong_err: Callable[[], int] | None = None
        critters.use_chain(self)   # (its voice's calls stay in memory before the mic starts)

    # ------------------------------------------------------------ UI thread
    def configure(self, spec: dict):
        """Post new settings: the effects for them are built here, for the mic's rate,
        and the next mic block (process) swaps them in."""
        spec = spec or {}
        self._spec = spec   # first the spec, then the bump: process() never misses it
        self.enabled = bool(spec.get("enabled"))
        for etype, cfg in layers.all_effects(spec.get("effects") or {}) if self.enabled else ():
            cls = REGISTRY.get(etype)
            if cls is not None and isinstance(cfg, dict) and cfg.get("on"):
                try:
                    cls.prepare(cfg)
                except Exception as ex:  # noqa: BLE001 - it runs without what it fetches
                    log.warning("voice effect %r couldn't get ready: %s", etype, ex)
        self._bump()

    def calls_wanted(self) -> list[str]:
        """The voicefx.critters kinds the voice it's set to plays (none while it's off)."""
        return downloads(self._spec.get("effects") or {}) if self.enabled else []

    def _bump(self):
        """(Settings thread.) The effects for the current spec made ahead, then the
        generation moved on: the mic callback finds them ready."""
        gen = self._gen + 1
        rate = self._rate
        self._ready = (rate, gen, self._made_ahead(rate)) if rate else None
        self._gen = gen

    def _made_ahead(self, rate: int) -> tuple[Effect, ...]:
        """(Settings thread.) The effects for `rate`, the new ones told Use less CPU
        (ones already running keep theirs: the mic callback tells them)."""
        running = {id(e) for e in self._effects}
        effects = self._make(rate)
        return self._told(tuple(e for e in effects if id(e) not in running), _light,
                          keep=effects)

    def voices_off(self):
        """(UI thread.) The Voice tab went: every voice off (effects, the AI voice, the
        listening tap, a replacement) and its loops let go. Clean mic stays as it is."""
        self.tap = None
        self.replace = False
        self.source = None
        self.source_fx = None
        self.beds = None
        self.errors.clear()
        self.configure({})

    def set_clean(self, on: bool, strength: str = "normal", opts: dict | None = None):
        """(UI thread.) Clean mic on (at that strength, with cleanmic.options() `opts`)
        or off, from the next mic block. What that needs is made here."""
        self._clean_opts = dict(opts or {})   # first the options, then the strength
        self._clean_want = strength if on else None
        self.clean_error = ""
        self._clean_bump()

    def _clean_bump(self):
        """(Settings thread.) Clean mic's noise remover for the wanted strength made
        ahead (a new one, or Strong's stream for the one running), then the generation
        moved on. Made ahead but never taken (newer settings came first): closed."""
        gen = self._clean_gen + 1
        want, opts, old = self._clean_want, self._clean_opts, self.cleaner
        rate = old.rate if old is not None else self._rate
        # (cleaner, Strong's stream for it, made here, strength, options)
        made: tuple = (None, None, False, None, opts)
        if want is None or not rate:
            pass
        elif old is not None:   # the running one keeps its state: no click
            deep = None
            # (the mic pump cleans: it runs Strong itself, and a second model loading here
            # at the same time only took a full CPU core and ~130 MB for nothing. Should
            # Python clean again for more than a moment, the Cleaner starts its own.)
            if old.wants_deep(want) and self.pump_meter is None:
                from engine.dsp.voicefx import deepfilter
                deep = deepfilter.Stream()
            made = (old, deep, False, want, opts)
        else:
            from engine.dsp.voicefx import cleanmic
            try:
                made = (cleanmic.Cleaner(rate, want, opts), None, True, want, opts)
            except Exception as ex:  # noqa: BLE001 - the mic goes on uncleaned
                self.clean_error = errors.plain(ex)
                log.error("Clean mic failed to start", exc_info=ex)
        prev, self._clean_ready = self._clean_ready, _Made(rate, gen, made)
        self._clean_gen = gen
        if prev is not None:
            self._close_made(prev.take())

    @staticmethod
    def _close_made(made):
        """What _clean_bump made, never swapped in: closed (a running Cleaner it only
        added to is left alone)."""
        if made is None:
            return
        cleaner, deep, new = made[:3]
        if deep is not None:
            deep.close()
        if new:
            cleaner.close()

    @property
    def clean_on(self) -> bool:
        """Clean mic is switched on (it may still be starting, or have failed)."""
        return self._clean_want is not None

    def clean_level(self) -> float:
        """The cleaned mic's last peak (0 while Clean mic is off), for its meter."""
        meter = self.pump_meter
        if meter is not None:
            return meter()[0]
        c = self.cleaner
        return c.level if c is not None else 0.0

    def clean_note(self) -> str:
        """Why Strong stopped (Normal cleans instead), for the card, or ""."""
        fn = self.pump_strong_err
        if fn is not None:
            from engine.dsp.voicefx import deepfilter
            return deepfilter.error_text(fn())
        return getattr(self.cleaner, "note", "")

    def clean_gate_db(self) -> tuple[float, float] | None:
        """Clean mic's (loudest moment of the last block, where the gate opens) in dB, or
        None while nothing cleans (the sensitivity bar's)."""
        meter = self.pump_meter
        if meter is not None:
            return meter()[1:]
        c = self.cleaner
        return c.gate_db if c is not None and hasattr(c, "gate_db") else None

    def _swap_clean(self, rate: int, made: _Made | None):
        """(Audio thread, in process.) What set_clean made swapped in; built here only
        when nothing fits (Clean mic's first block, or a new mic rate)."""
        got = made.take() if made is not None and made.rate == rate else None
        if got is None:
            self._rebuild_clean(rate)
            return
        cleaner, deep, new, want, opts = got
        old = self.cleaner
        if not new and cleaner is not None:   # more of the running one
            if cleaner is not old:   # (it failed meanwhile and was dropped)
                if deep is not None:
                    deep.close()
                self._rebuild_clean(rate)
                return
            cleaner.set_options(opts)
            cleaner.set_strength(want, deep)
            return
        self.cleaner = cleaner
        if old is not None and old is not cleaner:
            old.close()

    def _rebuild_clean(self, rate: int):
        """(Audio thread, in process.) The Cleaner for the wanted strength and `rate`."""
        want, opts, old = self._clean_want, self._clean_opts, self.cleaner
        if want is not None and old is not None and old.rate == rate:
            old.set_options(opts)
            old.set_strength(want)
            return
        self.cleaner = None
        if old is not None:
            old.close()
        if want is None or not rate:
            return
        from engine.dsp.voicefx import cleanmic
        try:
            self.cleaner = cleanmic.Cleaner(rate, want, opts)
        except Exception as ex:  # noqa: BLE001 - the mic goes on uncleaned
            self.clean_error = errors.plain(ex)
            log.error("Clean mic failed to start", exc_info=ex)

    def settings_only(self, rate: int):
        """(The settings thread, after configure.) Its effects made for `rate` as the first
        mic block would make them, without running them and without their C++ twins'
        effects (each made only if it's ever run or asked for its latency): a chain whose
        settings are handed to another one (voicefx.native.PumpVoice.sync)."""
        self._lazy = True
        self._rate, self._built = rate, self._gen
        self._rebuild(rate)

    def _rebuild(self, rate: int):
        """(Audio thread, in process.) The effects the spec asks for, made for `rate`:
        those configure made ahead if they fit, else made here."""
        ready = self._ready
        if ready is not None and ready[0] == rate and ready[1] == self._built:
            self._set_effects(ready[2])
        else:
            self._set_effects(self._make(rate))
        self._light = _light
        self._tell_light()

    def _make(self, rate: int) -> tuple[Effect, ...]:
        """The effects the spec asks for, made for `rate` (ones already running at
        that rate are kept, with the new settings: no click when a slider moves)."""
        if not rate:
            return ()
        wanted = self._spec.get("effects", {})
        old = {e.type: e for e in self._effects}
        new = []
        for etype in layers.ordered(REGISTRY, layers.of(wanted).get("order")):
            cls = REGISTRY[etype]
            if etype == "voice_output":
                new += self._layers(rate, wanted, old)
            cfg = wanted.get(etype)
            if not cfg or not cfg.get("on") or etype in self.errors:
                continue
            e = old.get(etype)
            try:
                if e is None or e.rate != rate or type(e) is not cls:
                    e = cls(rate, cfg)
                else:
                    e.set_values(cfg)    # keep its state: no click when a slider moves
            except Exception as ex:  # noqa: BLE001
                # like a failing run(): the effect is left out and the voice panel
                # shows why (runs on the mic thread too, when the mic's rate changes)
                self.errors[etype] = errors.plain(ex)
                log.error("voice effect %r failed to start; bypassed", etype, exc_info=ex)
                continue
            if hasattr(e, "beds"):
                e.beds = self.beds  # pyright: ignore[reportAttributeAccessIssue] - the Background's
            native.attach(e, self._lazy)   # (its C++ twin, if it has one: it keeps e's state)
            new.append(e)
        if "voice_output" not in REGISTRY:
            new += self._layers(rate, wanted, old)
        return tuple(new)

    def _layers(self, rate: int, wanted: dict, old: dict) -> list[Effect]:
        """(In _make.) The mixed-in voices that play, one step each,
        made for `rate` (ones already running keep their state)."""
        out: list[Effect] = []
        mix = layers.of(wanted)
        playing = layers.playing(wanted)
        for i, entry in enumerate(mix.get("stack", ())):
            if not any(entry is d for d in playing):
                continue
            lay = old.get(f"layer{i + 1}")
            if not isinstance(lay, layers.Layer) or lay.rate != rate:
                lay = layers.Layer(rate, i)

            def failed(etype, ex, n=i + 1):
                self.errors[f"layer{n}:{etype}"] = errors.plain(ex)
                log.error("voice effect %r of layer %d failed to start; bypassed", etype, n,
                          exc_info=ex)
            lay.update(entry, mix.get("order"), failed, self._lazy)
            if lay.effects:
                out.append(lay)
        return out

    def _tell_light(self):
        """(Audio thread.) Each effect told whether to use less CPU; one that fails
        is bypassed, like a failing run()."""
        effects = self._effects
        kept = self._told(effects, self._light)
        if len(kept) != len(effects):
            self._set_effects(kept)

    def _told(self, tell: tuple[Effect, ...], on: bool,
              keep: tuple[Effect, ...] | None = None) -> tuple[Effect, ...]:
        """The effects of `tell` told Use less CPU `on`: `keep` (default `tell`) without
        any that failed to switch."""
        failed = []
        for e in tell:
            set_light = getattr(e, "set_light", None)   # (an add-on's class may lack it)
            if set_light is None or getattr(e, "light", False) == on:
                continue
            try:
                set_light(on)
            except Exception as ex:  # noqa: BLE001
                self.errors[e.type] = errors.plain(ex)
                failed.append(e)
                log.error("voice effect %r failed to switch Use less CPU; bypassed", e.type,
                          exc_info=ex)
        keep = tell if keep is None else keep
        return tuple(e for e in keep if not any(e is f for f in failed)) if failed else keep

    def _set_effects(self, effects: tuple[Effect, ...]):
        """(Audio thread.) The effects to run, and which of them are on top."""
        self._effects = effects
        self._top = tuple(e for e in effects if on_top(e.type))

    def _drop(self, e: Effect):
        """(Audio thread.) A broken effect left out."""
        self._set_effects(tuple(f for f in self._effects if f is not e))

    def _running(self) -> tuple[Effect, ...]:
        """The effects that run now: all of them while the voice changer is on, only
        the ones on top of the voice for the AI voice alone."""
        return self._effects if self.enabled else self._top if self.source is not None else ()

    def set_beds(self, beds):
        """(Any thread.) The Background's loops, made by voicefx.backdrop.Maker: handed
        to the effect now and to any it's rebuilt as later (one attribute write each)."""
        self.beds = beds
        for e in self._effects:
            if hasattr(e, "beds"):
                e.beds = beds  # pyright: ignore[reportAttributeAccessIssue] - the Background's
        if self.source_fx is not None:
            self.source_fx.set_beds(beds)

    @property
    def pending(self) -> bool:
        """New settings posted (configure) that no block has swapped in yet: only process()
        does, so whoever runs the mic without Python (the native pump) has to hand it a
        block first, or the new voice is never heard."""
        return self._gen != self._built

    @property
    def active(self) -> bool:
        return ((self.enabled and bool(self._effects)) or self.tap is not None or self.replace
                or self.source is not None or self._clean_want is not None)

    @property
    def changes_voice(self) -> bool:
        """Others hear another voice than yours (an effect, the AI voice, a replacement)."""
        return (self.enabled and bool(self._effects)) or self.replace or self.source is not None

    def latency(self) -> float:
        """Seconds the effects that are on (and the AI voice) add to your voice right now."""
        total = 0.0
        c = self.cleaner
        if c is not None:
            total += c.latency()
        src = self.source
        if src is not None:
            try:
                total += max(0.0, float(src.latency()))
            except Exception:  # noqa: BLE001
                pass
            if self.source_fx is not None:
                total += self.source_fx.latency()
        for e in self._running():
            try:
                total += max(0.0, float(e.latency()))
            except Exception:  # noqa: BLE001 - an add-on's: just not counted
                pass
        return total

    def clear_errors(self):
        self.errors.clear()
        self._bump()   # the next mic block gives the bypassed effects another go
        if self.clean_error:
            self.clean_error = ""
            self._clean_bump()

    def render_effects(self, top_only: bool = False) -> dict[str, dict]:
        """The effects render() would run, {type: settings}, in the order it runs them."""
        if not self.enabled and not top_only:
            return {}
        spec = self._spec.get("effects", {})
        out = {etype: cfg for etype in layers.ordered(REGISTRY, layers.of(spec).get("order"))
               if (cfg := spec.get(etype)) and cfg.get("on") and etype not in self.errors
               and (on_top(etype) or not top_only)}
        if not top_only and layers.playing(spec):
            out[layers.KEY] = layers.of(spec)
        return out

    def render(self, mono: np.ndarray, rate: int, block: int = 1024,
               top_only: bool = False) -> np.ndarray:
        """A whole clip (the computer voice's line) through the voice changer, with its
        own fresh effects so the mic's running ones keep their state, all in one C++ call
        (voicefx.native.render; with an add-on's effect among them, effect by effect).
        Off, or no effect on: the clip as it is. A failing effect is left out, as on the mic.
        `top_only`: just the effects on top of the voice (`on_top`), whether or not
        the voice changer is on."""
        effects = []
        wanted = self.render_effects(top_only)
        for etype, cfg in wanted.items():
            if etype == layers.KEY:
                continue
            if etype == "voice_output":
                effects += self._render_layers(rate, wanted)
            try:
                effect = REGISTRY[etype](rate, cfg)
                if hasattr(effect, "beds"):
                    effect.beds = self.beds  # pyright: ignore[reportAttributeAccessIssue] - Background loops
                effects.append(effect)
            except Exception:  # noqa: BLE001
                log.warning("voice effect %r couldn't start for the computer voice",
                            etype, exc_info=True)
        if "voice_output" not in wanted:
            effects += self._render_layers(rate, wanted)
        if not effects:
            return mono
        # the effects that delay the voice (pitch, formants, hiss removal) still hold
        # the line's last ~60-80 ms when the clip runs out: run that much silence
        # through after it, then drop the same amount from the start, so the whole
        # line comes out, lined up and the same length as it went in
        lag = 0
        for e in effects:
            try:
                lag += max(0, int(round(float(e.latency()) * rate)))
            except Exception:  # noqa: BLE001 - an add-on's: not counted
                pass
        m = np.ascontiguousarray(mono, dtype=np.float32)
        n = len(m)
        if lag:
            m = np.concatenate([m, np.zeros(lag, np.float32)])
        out = native.render(effects, m, rate, block=block)   # the whole voice in C++ at once
        if out is not None:
            return out[lag:lag + n] if lag else out
        # one of them is an add-on's effect: one effect after another, block by block
        out = np.empty_like(m)
        blend = isinstance(effects[-1], builtin.VoiceOutput)
        for i in range(0, len(m), block):
            y = m[i:i + block]
            dry, latency = y, 0.0
            for e in list(effects):
                try:
                    z = (e.finish(dry, y, rate, latency) if isinstance(e, builtin.VoiceOutput)
                         else e.run(y, rate))
                    if z.shape != y.shape or not np.all(np.isfinite(z)):
                        raise ValueError("bad output")
                    y = z.astype(np.float32, copy=False)
                    if blend:
                        try:
                            latency += max(0.0, float(e.latency()))
                        except Exception:  # noqa: BLE001 - an add-on's optional latency
                            pass
                except Exception:  # noqa: BLE001
                    effects.remove(e)
                    log.warning("voice effect %r failed on the computer voice", e.type,
                                exc_info=True)
            out[i:i + len(y)] = y
        return out[lag:lag + n] if lag else out

    @staticmethod
    def _render_layers(rate: int, wanted: dict) -> list[Effect]:
        """Fresh layers for render() (the mic's keep their own state)."""
        out: list[Effect] = []
        order = layers.of(wanted).get("order")
        for i, entry in enumerate(layers.playing(wanted)):
            lay = layers.Layer(rate, i)
            lay.update(entry, order, lambda etype, _ex: log.warning(
                "voice effect %r couldn't start for the computer voice", etype), True)
            if lay.effects:
                out.append(lay)
        return out

    # ------------------------------------------------------------ audio thread
    def process(self, x: np.ndarray, rate: int) -> np.ndarray:
        """(n, 2) float32 mic block -> (n, 2) float32. Called by the mic callback."""
        if not len(x):
            # an empty block (a device can hand one over): many effects measure the
            # block's level or last sample and would fail on it, which bypasses them
            # for good (a changed voice would turn back into yours mid-call)
            return np.zeros((0, 2), np.float32)
        gen = self._gen
        if rate != self._rate or gen != self._built:   # first block, new rate or settings
            # (the bump is read before the spec: a configure meanwhile rebuilds next block)
            self._rate, self._built = rate, gen
            self._rebuild(rate)
        if self._light != _light:
            self._light = _light
            self._tell_light()
        cgen = self._clean_gen
        if cgen != self._clean_built or (self.cleaner is not None and self.cleaner.rate != rate):
            self._clean_built = cgen
            made = self._clean_ready
            self._swap_clean(rate, made if made is not None and made.gen == cgen else None)
        tap, replace, src, cleaner = self.tap, self.replace, self.source, self.cleaner
        effects = self._effects if self.enabled else self._top if src is not None else ()
        if not effects and tap is None and not replace and src is None and cleaner is None:
            return x
        m = x[:, 0] if x.shape[1] == 1 else (x[:, 0] + x[:, 1]) * np.float32(0.5)
        m = np.ascontiguousarray(m, dtype=np.float32)
        if cleaner is not None:
            try:
                y = cleaner.process(m)
                if y.shape != m.shape or not np.isfinite(y).all():
                    raise ValueError(f"returned {y.shape} / non-finite audio")
                m = y
            except Exception as ex:  # noqa: BLE001 - never kills the mic: it goes on uncleaned
                self.cleaner = None
                self.clean_error = errors.plain(ex)
                log.error("Clean mic failed; off", exc_info=ex)
        if tap is not None:
            try:
                tap(m, rate)
            except Exception as ex:  # noqa: BLE001
                self.tap = None
                log.error("voice tap failed; detached", exc_info=ex)
        if replace:
            return np.zeros_like(x)
        if src is not None:
            try:
                y = src.process(m, rate)
                if y.shape != m.shape:
                    raise ValueError(f"returned {y.shape}")
                m = y.astype(np.float32, copy=False)
            except Exception as ex:  # noqa: BLE001
                # never your real voice by accident: silence for this block, and the
                # source is dropped (the AI voice panel shows it stopped)
                self.source = None
                self.errors["ai-voice"] = errors.plain(ex)
                log.error("AI voice failed; detached", exc_info=ex)
                return np.zeros_like(x)
            fx = self.source_fx
            if fx is not None:
                m = fx.run_mono(m, rate)
        m = self._run_effects(m, rate, effects)
        out = np.empty((len(m), 2), np.float32)
        out[:, 0] = m
        out[:, 1] = m
        return out

    def run_mono(self, m: np.ndarray, rate: int) -> np.ndarray:
        """(Audio thread.) A mono block through this chain's effects alone (no Clean
        mic, tap or source): the AI voice's own effects, on its voice (`source_fx`)."""
        gen = self._gen
        if rate != self._rate or gen != self._built:
            self._rate, self._built = rate, gen
            self._rebuild(rate)
        if self._light != _light:
            self._light = _light
            self._tell_light()
        return self._run_effects(m, rate, self._effects if self.enabled else ())

    def _run_effects(self, m: np.ndarray, rate: int,
                     effects: tuple[Effect, ...]) -> np.ndarray:
        dry, latency = m, 0.0
        blend = bool(effects) and isinstance(effects[-1], builtin.VoiceOutput)
        for e in effects:
            try:
                y = (e.finish(dry, m, rate, latency) if isinstance(e, builtin.VoiceOutput)
                     else e.run(m, rate))
                if y.shape != m.shape or not np.isfinite(y).all():
                    raise ValueError(f"returned {y.shape} / non-finite audio")
                m = y.astype(np.float32, copy=False)
                if blend:
                    try:
                        latency += max(0.0, float(e.latency()))
                    except Exception:  # noqa: BLE001 - an add-on's optional latency
                        pass
            except Exception as ex:  # noqa: BLE001
                # a broken effect is bypassed, never allowed to kill the mic stream
                self.errors[e.type] = errors.plain(ex)
                self._drop(e)
                log.error("voice effect %r failed; bypassed", e.type, exc_info=ex)
        return m


from engine.dsp.voicefx import critters  # noqa: E402
from engine.dsp.voicefx import native  # noqa: E402  (before the built-ins: they use it)
from engine.dsp.voicefx import builtin  # noqa: E402,F401  (registers the built-ins)
from engine.dsp.voicefx import layers  # noqa: E402
from engine.dsp.voicefx.builtin import PRESET_ICONS, PRESETS  # noqa: E402

_shown: tuple[str, dict[str, str]] = ("", {})   # (language, shown_texts()) last built


def shown(text: str) -> str:
    """How an effect's name, description, setting or slider-end word, or a built-in
    voice's name, reads in the app's language. `text` is the English the code and the
    saved settings use (it stays the key); an add-on's own text comes back as it is."""
    global _shown
    from soundboard import i18n
    lang = i18n.current()
    if _shown[0] != lang or not _shown[1]:
        _shown = (lang, builtin.shown_texts())
    return _shown[1].get(text, text)


__all__ = ["Param", "Effect", "REGISTRY", "register", "defaults", "clean_spec", "on_top",
           "VoiceChain", "PRESETS", "PRESET_ICONS", "shown",
           "needs_download", "downloads"]
