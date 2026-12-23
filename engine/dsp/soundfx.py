"""Per-sound effects: speed, pitch, EQ, boost, reverse and any voice effect, baked
into the sound's audio once (off the audio thread) and kept in the decoded cache.

A sound's settings are a plain dict stored on its SoundMeta (`fx`), so the config
stays readable and new keys can be added without a migration:

    {"speed": 1.0,        0.25..4   playback speed (length changes, pitch doesn't)
     "pitch": 0.0,        -24..24   semitones (pitch changes, length doesn't)
     "tape": False,       speed also moves the pitch, like a record player
     "eq": [0.0] * 7,     dB per eq.BANDS band
     "gain_db": 0.0,      -24..36   boost; above 0 dBFS the sound clips (that's the point)
     "reverse": False,
     "start": 0.0,        seconds into the original where the sound starts (trim)
     "end": 0.0,          seconds into the original where it ends; 0 = the very end
     "splices": [[s, e]], parts of the original marked in Edit sound (seconds), in
                          the order they were made; [] = none
     "joined": False,     True: the sound is its splices back to back, and start /
                          end only span them (what older versions play instead)
     "parts": [{...}],    each splice's own settings, in the splices' order: any of
                          speed, pitch, tape, eq, gain_db, reverse, effects, live,
                          "volume" (0..2), "fade_in" / "fade_out" (seconds) and the
                          level each fade starts from / ends at ("fade_in_from" /
                          "fade_out_to", 0..1 of its volume, 0 = silence) and the
                          level at each fade's top corner ("fade_in_to" /
                          "fade_out_from", 0..1 of its volume, 1 = full; the
                          middle slopes from one to the other), or its volume
                          "line" (volumeline: it plays instead of those, which
                          then follow it for older versions); {} =
                          as it is. Used when they're joined (join), before the rest
                          of the sound's settings; older versions leave them out
     "names": ["Drop"],   what the splices are called, in their order ("" = just its
                          number); [] = none has a name. Changes nothing that plays
     "effects": {type: {"on": bool, param: value, ...}},   any voicefx effect,
                                                            modules' included
     "voice": {"name": str,                     a voice laid over the sound, before
               "fx": str, "effects": {...},      its own effects (a copy: editing the
               "ai": {"id", "name", "pitch"}},  saved voice later doesn't change the
                                                 sound); {} = none. The AI voice part
                                                 needs the AI voices add-on
                                                 (speech.soundvoice); without it the
                                                 sound plays without that part
     "live": [{"bass": 8.0, ...}]}              Live controls' effects (liveknobs) after
                                                 the rest: a stage each time a pad was
                                                 saved from them (with_live)

The trim (or the joined splices) is applied first, to the original, so the file
itself is never cut and the trim can be moved or undone at any time.

Speed and pitch are independent: pitch is a high-quality resample (which also
changes length), then a phase vocoder stretches the result to the length the
speed asks for. With `tape` on and no extra pitch the stretch is skipped
entirely, so nightcore / slowed versions are a pure resample.

Every sample goes through C++: the resample is soxr's, the EQ dsp.SosRun's, the voice
effects their C++ twins (voicefx.native; an add-on's own effect stays as it's written),
and the stretch and the steps around it bakenative's (engine/native/dsp/obdsp.cpp). This module
only plans the work and hands the audio from one step to the next.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import math

import numpy as np
import soxr

from engine.dsp import bakenative, dsp, eq, liveknobs, nativefx, volumeline
from engine.dsp import voicefx
from engine.playback.engine import SR

log = logging.getLogger(__name__)

F32 = np.float32
SPEED_RANGE = (0.25, 4.0)
PITCH_RANGE = (-24.0, 24.0)
GAIN_RANGE = (-24.0, 36.0)
MAX_TRIM_S = 24 * 3600.0
MIN_TRIM_S = 0.05     # the shortest trimmed sound
MAX_SPLICES = 20      # parts marked on one sound
JOIN_S = 0.004        # each joined splice ramps in and out over this long (no click)
TAIL_S = 3.0          # room left for echo / reverb tails (trimmed back to the sound)
BLOCK = 2048          # effects run in blocks like they do on the mic


def neutral() -> dict:
    return {"speed": 1.0, "pitch": 0.0, "tape": False, "eq": [0.0] * len(eq.BANDS),
            "gain_db": 0.0, "reverse": False, "start": 0.0, "end": 0.0, "splices": [],
            "joined": False, "parts": [], "names": [], "effects": {}, "voice": {}, "live": []}


MAX_LIVE = 4   # Live controls stages on one sound (a copy of a copy of a copy…)


MAX_VOICE_NAME = 60
AI_PITCH = (-12.0, 12.0)


def _line(text, limit: int = MAX_VOICE_NAME) -> str:
    return " ".join(str(text or "").split())[:limit]


def clean_voice(raw) -> dict:
    """{"name", "effects", "ai"} of a voice laid over a sound: only its effects that are
    on (and known), the AI voice if one is picked; {} if there's nothing left."""
    if not isinstance(raw, dict):
        return {}
    spec = voicefx.clean_spec({"effects": raw.get("effects")})["effects"]
    effects = {t: cfg for t, cfg in spec.items()
               if cfg.get("on") and t in voicefx.REGISTRY}
    got = raw.get("ai")
    ai: dict = got if isinstance(got, dict) else {}
    ai_id = _line(ai.get("id"), 80)
    out: dict = {}
    if ai_id:
        try:
            pitch = float(ai.get("pitch", 0.0))
        except (TypeError, ValueError):
            pitch = 0.0
        pitch = min(max(pitch, AI_PITCH[0]), AI_PITCH[1]) if math.isfinite(pitch) else 0.0
        out["ai"] = {"id": ai_id, "name": _line(ai.get("name")) or ai_id, "pitch": pitch}
    if effects:
        out["effects"] = effects
        if _line(raw.get("fx")):   # the voice changer voice they came from (its card)
            out["fx"] = _line(raw.get("fx"))
    if not out:
        return {}
    return {"name": _line(raw.get("name")), "effects": effects, **out}


def clean_splices(raw) -> list[list[float]]:
    """[[start, end], ...] in range, each at least MIN_TRIM_S long, at most MAX_SPLICES;
    anything else in the list is dropped."""
    out: list[list[float]] = []
    for part in raw if isinstance(raw, list) else []:
        try:
            a, b = (float(v) for v in part)
        except (TypeError, ValueError, OverflowError):
            continue
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        a, b = sorted((min(max(a, 0.0), MAX_TRIM_S), min(max(b, 0.0), MAX_TRIM_S)))
        if b - a >= MIN_TRIM_S:
            out.append([round(a, 3), round(b, 3)])
        if len(out) == MAX_SPLICES:
            break
    return out


# a splice's own settings (parts): the sound's that work on one part, and these
PART_FX = ("speed", "pitch", "tape", "eq", "gain_db", "reverse", "effects", "live")
MAX_FADE_S = 10.0     # a sound's fade (config.MAX_FADE_S)
PART_FADE_S = 3600.0  # a splice's: as long as the splice (this only keeps it a number)
VOLUME_RANGE = (0.0, 2.0)


def clean_part(raw) -> dict:
    """One splice's own settings, in range, only the ones that change something
    ({} = it plays as it is)."""
    raw = raw if isinstance(raw, dict) else {}
    base, f = neutral(), clean({k: raw[k] for k in PART_FX if k in raw})
    out = {k: f[k] for k in PART_FX if f[k] != base[k]}
    if eq.design(f["eq"], SR) is None:
        out.pop("eq", None)
    if not _active_effects(f):
        out.pop("effects", None)
    for k, lo, hi, none in (("volume", *VOLUME_RANGE, 1.0), ("fade_in", 0.0, PART_FADE_S, 0.0),
                            ("fade_out", 0.0, PART_FADE_S, 0.0), ("fade_in_from", 0.0, 1.0, 0.0),
                            ("fade_out_to", 0.0, 1.0, 0.0), ("fade_in_to", 0.0, 1.0, 1.0),
                            ("fade_out_from", 0.0, 1.0, 1.0)):
        try:
            v = float(raw.get(k, none))
        except (TypeError, ValueError, OverflowError):
            continue
        v = round(min(max(v, lo), hi), 3) if math.isfinite(v) else none
        if abs(v - none) >= 1e-3:
            out[k] = v
    line = volumeline.clean(raw.get("line"))
    if line:
        out["line"] = line
    return out


def clean_parts(raw, n: int) -> list[dict]:
    """`n` splices' own settings (one each, {} where there's none); [] when none has any."""
    got = raw if isinstance(raw, list) else []
    out = [clean_part(got[i]) if i < len(got) else {} for i in range(n)]
    return out if any(out) else []


MAX_SPLICE_NAME = 40


def clean_names(raw, n: int) -> list[str]:
    """`n` splices' names (one each, "" where there's none); [] when none has one."""
    got = raw if isinstance(raw, list) else []
    out = [_line(got[i], MAX_SPLICE_NAME) if i < len(got) else "" for i in range(n)]
    return out if any(out) else []


def splice_alone(fx: dict | None, i: int) -> dict:
    """The sound's settings for just splice `i`, with its own settings and fades: how it
    plays on its own (and as a pad of its own)."""
    f = clean(fx)
    if not 0 <= i < len(f["splices"]):
        return f
    a, b = f["splices"][i]
    part = f["parts"][i] if i < len(f["parts"]) else {}
    return clean(dict(f, start=a, end=b, splices=[[a, b]], parts=[part], joined=True,
                      names=f["names"][i:i + 1]))


def clean(fx: dict | None) -> dict:
    """Settings with every key present, in range, and unknown keys dropped."""
    out = neutral()
    fx = fx if isinstance(fx, dict) else {}

    def num(key, lo, hi):
        try:
            v = float(fx.get(key, out[key]))
        except (TypeError, ValueError, OverflowError):
            return out[key]
        # NaN would slip through min/max: a hand-edited config gets the default
        return float(min(max(v, lo), hi)) if math.isfinite(v) else out[key]

    out["speed"] = num("speed", *SPEED_RANGE)
    out["pitch"] = num("pitch", *PITCH_RANGE)
    out["gain_db"] = num("gain_db", *GAIN_RANGE)
    out["start"] = num("start", 0.0, MAX_TRIM_S)
    out["end"] = num("end", 0.0, MAX_TRIM_S)
    if out["end"] and out["end"] <= out["start"] + MIN_TRIM_S:
        out["end"] = 0.0   # nothing (or next to nothing) left: keep the whole sound
    out["splices"] = clean_splices(fx.get("splices"))
    out["joined"] = bool(fx.get("joined", False)) and bool(out["splices"])
    if out["splices"] and fx.get("parts"):
        out["parts"] = clean_parts(fx.get("parts"), len(out["splices"]))
    if out["splices"] and fx.get("names"):
        out["names"] = clean_names(fx.get("names"), len(out["splices"]))
    out["tape"] = bool(fx.get("tape", False))
    out["reverse"] = bool(fx.get("reverse", False))
    g = fx.get("eq")
    if isinstance(g, list) and len(g) == len(eq.BANDS):
        try:
            out["eq"] = [float(min(max(float(v), -eq.MAX_DB), eq.MAX_DB))
                         if math.isfinite(float(v)) else 0.0 for v in g]
        except (TypeError, ValueError, OverflowError):
            pass
    effs = fx.get("effects")
    if isinstance(effs, dict):
        out["effects"] = {str(k): dict(v) for k, v in effs.items() if isinstance(v, dict)}
    out["voice"] = clean_voice(fx.get("voice"))
    live = fx.get("live")
    if isinstance(live, list):
        out["live"] = [st for st in map(liveknobs.clean, live[:MAX_LIVE]) if st]
    return out


def with_live(fx: dict | None, speed: float, pitch: float, keep: bool,
              live: dict) -> tuple[dict, bool]:
    """A sound's settings with Live controls' speed, pitch and effects on top, the way
    they sound together while it plays: (settings, True if a value had to be pulled
    into this sound's narrower range, Redline's 10x or ±36 st)."""
    f = clean(fx)
    ratio = 2.0 ** (f["pitch"] / 12.0) * (f["speed"] if f["tape"] else 1.0)
    ratio *= 2.0 ** (pitch / 12.0) * (1.0 if keep else speed)
    total = f["speed"] * speed
    if f["tape"] and not keep and abs(f["pitch"]) < 1e-3 and abs(pitch) < 1e-3:
        semis = 0.0   # tape on tape: still a pure resample
    else:
        f["tape"] = False
        semis = 12.0 * math.log2(max(ratio, 1e-6))
    f["speed"] = round(min(max(total, SPEED_RANGE[0]), SPEED_RANGE[1]), 3)
    f["pitch"] = round(min(max(semis, PITCH_RANGE[0]), PITCH_RANGE[1]), 2)
    capped = abs(f["speed"] - total) > 1e-3 or abs(f["pitch"] - semis) > 0.01
    stage = liveknobs.clean(live)
    if stage:
        f["live"] = (f["live"] + [stage])[-MAX_LIVE:]
    return clean(f), capped


def live_merged(stages: list) -> dict:
    """A sound's Live controls stages as one set of knobs: the dB ones added up, the
    others the strongest (each kept in its knob's range)."""
    out: dict[str, float] = {}
    for q in liveknobs.PARAMS:
        vals = [float(st[q.key]) for st in stages or [] if q.key in st]
        if vals:
            v = sum(vals) if q.unit.strip() == "dB" else max(vals)
            out[q.key] = min(max(v, q.lo), q.hi)
    return liveknobs.clean(out)


# Edit sound's effects that Live controls have a knob for: (effect, knob, its amount,
# that amount at the knob's top)
LIVE_LIKE = (("reverb", "reverb", "mix", 1.0), ("echo", "echo", "mix", 1.0),
             ("distortion", "crunch", "drive", 36.0))
NO_LIVE_VIEW: tuple = (1.0, 0.0, {})


def live_view(fx: dict | None) -> tuple[float, float, dict]:
    """What a sound's own effects put on Live controls' knobs: (speed, pitch, knobs),
    the knobs from its Live controls stages and its Reverb, Echo and Distortion."""
    f = clean(fx)
    amounts = live_merged(f["live"])
    for etype, knob, key, top in LIVE_LIKE:
        cfg = f["effects"].get(etype)
        if not cfg or not cfg.get("on") or etype not in voicefx.REGISTRY:
            continue
        default = next((q.default for q in voicefx.REGISTRY[etype].params if q.key == key), 0)
        amount = float(cfg.get(key, default)) / top
        amounts[knob] = min(1.0, amounts.get(knob, 0.0) + amount)
    return round(f["speed"], 3), round(f["pitch"], 2), liveknobs.clean(amounts)


def live_split(fx: dict | None) -> tuple[dict, tuple | None]:
    """A sound's settings as (what has to be baked in, what can run live on the
    playing sound: a liveknobs.Stage, None when there's nothing). Live: the speed and
    pitch (read faster and shifted, as Live controls do), its Live controls stages,
    the boost; baked: the rest, the trim, reverse, EQ, voice effects and voice."""
    f = clean(fx)
    speed = f["speed"]
    semis = f["pitch"] if f["tape"] else f["pitch"] - 12.0 * math.log2(speed)
    stage = (speed, round(semis, 4), tuple(f["live"]), 10 ** (f["gain_db"] / 20))
    base = dict(f, speed=1.0, pitch=0.0, tape=False, live=[], gain_db=0.0)
    if (abs(speed - 1) < 1e-3 and abs(semis) < 1e-3 and not f["live"]
            and abs(f["gain_db"]) < 1e-3):
        return base, None
    return base, stage


def live_delta(saved: dict | None, fx: dict | None) -> tuple | None:
    """The live stage that turns a sound baked with `saved` into one that sounds like
    `fx`, when they differ only in speed, pitch and boost (a Nightcore pad sped up a
    bit more); else None. Bakes like `fx` would for those."""
    a, b = clean(saved), clean(fx)
    (ab, sa), (bb, sb) = live_split(a), live_split(b)
    if key(ab) != key(bb) or a["live"] != b["live"]:
        return None
    sa, sb = sa or liveknobs.NO_STAGE, sb or liveknobs.NO_STAGE
    return (sb[0] / sa[0], round(sb[1] - sa[1], 4), (), sb[3] / sa[3])


def _active_effects(fx: dict) -> list[str]:
    return [t for t, cfg in fx["effects"].items() if cfg.get("on") and t in voicefx.REGISTRY]


def _chain(fx: dict) -> list[tuple[str, str, dict]]:
    """(id, effect type, settings) of every effect to run, in order: the voice's (in the
    voice changer's order, as on the mic), then the sound's own."""
    out = []
    voice = fx.get("voice") or {}
    for t in voicefx.REGISTRY:
        cfg = voice.get("effects", {}).get(t)
        if cfg and cfg.get("on"):
            out.append(("voice:" + t, t, cfg))
    return out + [(t, t, fx["effects"][t]) for t in _active_effects(fx)]


def _say(x: np.ndarray, voice: dict, cancel=None, progress=None) -> np.ndarray:
    """(n, 2) audio in the voice's AI voice (as float32, both channels the same: a
    voice is mono). Unchanged if the AI voice can't be used here (logged), or when
    `cancel()` stopped it (the caller sees cancel() too and gives up)."""
    ai = voice.get("ai")
    if not ai or not len(x):
        return x
    from soundboard.speech.ai import soundvoice
    f = bakenative.to_float(x)
    try:
        y = soundvoice.render(bakenative.mono(f), SR, ai["id"], ai.get("pitch", 0.0),
                              cancel=cancel or (lambda: False), progress=progress)
    except soundvoice.Unavailable as e:
        if cancel is None or not cancel():
            log.warning("AI voice %r left out of a sound: %s", ai.get("id"), e)
        return x
    return np.repeat(y[:, None], 2, axis=1)


def is_trimmed(fx: dict | None) -> bool:
    f = clean(fx)
    return f["start"] >= 1e-3 or f["end"] >= 1e-3 or f["joined"]


def is_neutral(fx: dict | None) -> bool:
    """True if these settings leave the sound exactly as it is."""
    f = clean(fx)
    return (not is_trimmed(f) and abs(f["speed"] - 1) < 1e-3 and abs(f["pitch"]) < 1e-3
            and abs(f["gain_db"]) < 1e-3 and not f["reverse"]
            and eq.design(f["eq"], SR) is None and not _chain(f) and not f["voice"]
            and not f["live"] and not any(f["parts"]))


def key(fx: dict | None) -> str:
    """Short stable id of the settings ('' for none): the cache file suffix."""
    if is_neutral(fx):
        return ""
    f = clean(fx)
    if not f["joined"] and not any(f["parts"]):   # only marked, they change nothing that plays
        f["splices"], f["parts"] = [], []
    del f["names"]   # (a name changes nothing that plays)
    for k in ("start", "end", "splices", "joined", "parts", "voice", "live"):   # sounds without
        if not f[k]:                         # these keep the keys (and caches) they had
            del f[k]
    text = json.dumps(f, sort_keys=True)
    return hashlib.blake2b(text.encode(), digest_size=6).hexdigest()


def summary(fx: dict | None) -> str:
    """A few words for a tooltip: '0.8x, -3 st, EQ, +12 dB'."""
    if is_neutral(fx):
        return ""
    f = clean(fx)
    bits = []
    if f["joined"]:
        bits.append(f"{len(f['splices'])} splices joined")
    elif any(f["parts"]):
        bits.append("splice effects")
    elif is_trimmed(f):
        bits.append(f"trimmed {fmt_s(f['start'])}–{fmt_s(f['end']) if f['end'] else 'end'}")
    if abs(f["speed"] - 1) >= 1e-3:
        bits.append(f"{round(f['speed'], 3):g}x" + (" tape" if f["tape"] else ""))
    if abs(f["pitch"]) >= 1e-3:
        bits.append(f"{f['pitch']:+g} st")
    if eq.design(f["eq"], SR) is not None:
        bits.append("EQ")
    if abs(f["gain_db"]) >= 1e-3:
        bits.append(f"{f['gain_db']:+g} dB")
    bits += [voicefx.REGISTRY[t].name for t in _active_effects(f)]
    if f["voice"]:
        bits.append(f"voice: {f['voice']['name'] or 'custom'}")
    if f["live"]:
        bits.append("live effects")
    if f["reverse"]:
        bits.append("reversed")
    return ", ".join(bits)


def fmt_s(s: float) -> str:
    """0:03.2 style: minutes, seconds and a tenth (trim points need the tenth)."""
    s = max(0.0, s)
    m, sec = divmod(s, 60)
    return f"{int(m)}:{sec:04.1f}"


def trim(x: np.ndarray, fx: dict | None) -> np.ndarray:
    """The part of (n, 2) audio at SR that the trim keeps (all of it if untrimmed), or
    its joined splices back to back. Splices with settings of their own that aren't
    joined play where they are, in the trim, the rest of it as it is (in_place)."""
    f = clean(fx)
    if f["joined"]:
        return join(x, f["splices"], f["parts"])
    if any(f["parts"]):
        spans, parts = in_place(f, len(x) / SR)
        return join(x, spans, parts)
    a = min(int(round(f["start"] * SR)), len(x))
    b = int(round(f["end"] * SR)) if f["end"] else len(x)
    b = min(max(b, a), len(x))
    if b - a < int(MIN_TRIM_S * SR):   # a trim past the end of this sound: ignore it
        return x
    return x[a:b]


def own(y: np.ndarray, part: dict, scale: float) -> np.ndarray:
    """A splice's float32 audio (`scale` = full volume) with its own settings: its
    effects (no longer than its speed makes it: a tail would move what comes after),
    volume and fades."""
    f = clean({k: part[k] for k in PART_FX if k in part})
    if not is_neutral(f):
        n = max(1, int(round(len(y) / f["speed"])))
        y = bakenative.scale(render(bakenative.scale(y, div=scale), f)[:n], mul=scale)
    vol = float(part.get("volume", 1.0))
    if abs(vol - 1.0) >= 1e-3:
        y = bakenative.scale(y, mul=vol)
    # its volume line (or the one its fades and their levels make)
    line = part_line(part)
    if line:
        y = bakenative.scale(y)   # (writable float32: the line goes on in place)
        bakenative.line(y, volumeline.points(line, len(y) / SR), SR)
    return y


def part_line(part: dict) -> list[list[float]]:
    """A splice's volume line ([]: flat at full): its own, or its fades' (older
    settings: fade_in / fade_out and the four levels)."""
    if part.get("line"):
        return volumeline.clean(part["line"])
    return volumeline.clean(volumeline.from_fades(
        float(part.get("fade_in", 0.0)), float(part.get("fade_out", 0.0)),
        (float(part.get("fade_in_from", 0.0)), float(part.get("fade_in_to", 1.0)),
         float(part.get("fade_out_from", 1.0)), float(part.get("fade_out_to", 0.0)))))


def in_place(f: dict, length: float) -> tuple[list[list[float]], list[dict]]:
    """Cleaned settings `f` of a `length`-second sound whose splices aren't joined, as the
    parts that play, in file order, with each one's own settings: what the trim keeps,
    cut where the splices are, so a splice's effects are heard when the sound plays
    through it and nowhere else. Splices that overlap: the earlier one keeps the overlap."""
    end = f["end"] if 0 < f["end"] <= length else length
    at = min(max(f["start"], 0.0), end)
    spans: list[list[float]] = []
    parts: list[dict] = []
    own_fx = f["parts"]
    for a, b, i in sorted((a, b, i) for i, (a, b) in enumerate(f["splices"])):
        a, b = max(a, at), min(b, end)
        if b - a < MIN_TRIM_S:
            continue
        if a - at >= MIN_TRIM_S:
            spans.append([at, a])
            parts.append({})
        else:   # (too little before it to play on its own: it goes with this one)
            a = at
        spans.append([a, b])
        parts.append(own_fx[i] if i < len(own_fx) else {})
        at = b
    if end - at >= MIN_TRIM_S or not spans:
        spans.append([at, end])
        parts.append({})
    else:
        spans[-1][1] = end
    return spans, parts


def _shift_point(t: float, a: float, b: float) -> float:
    """Where source time `t` sits once `[a, b]` is deleted from the file."""
    if t >= b:
        return round(t - (b - a), 3)
    if t > a:
        return round(a, 3)
    return round(t, 3)


def drop_span(fx: dict | None, length: float, a: float, b: float) -> dict:
    """Settings `fx` of a `length`-second sound once `[a, b]` is permanently deleted
    from its file: timestamps past `b` shift left by `b - a`, plain joined parts that
    now touch at the cut merge back together, and one plain part covering the whole
    new file returns to an untrimmed sound."""
    f = clean(fx)
    a = min(max(float(a), 0.0), max(float(length), 0.0))
    b = min(max(float(b), a), max(float(length), 0.0))
    removed = b - a
    if removed <= 0.0:
        return f
    new_len = max(float(length) - removed, 0.0)
    if f["joined"] and f["splices"]:
        spans: list[list[float]] = []
        parts: list[dict] = []
        names: list[str] = []
        own_fx = f["parts"]
        own_names = f["names"]
        for i, (s, e) in enumerate(f["splices"]):
            part = dict(own_fx[i]) if i < len(own_fx) else {}
            name = own_names[i] if i < len(own_names) else ""
            pieces = ([(s, e)] if e <= a else
                      [(s - removed, e - removed)] if s >= b else
                      [(s, min(e, a)), (max(s, b) - removed, e - removed)])
            for lo, hi in pieces:
                lo = max(0.0, round(lo, 3))
                hi = min(round(new_len, 3), round(hi, 3))
                if hi - lo < MIN_TRIM_S:
                    continue
                if (spans and not parts[-1] and not part and not names[-1] and not name
                        and abs(spans[-1][1] - lo) < 0.005):
                    spans[-1][1] = hi
                else:
                    spans.append([lo, hi])
                    parts.append(dict(part))
                    names.append(name)
        if (len(spans) == 1 and not parts[0] and not names[0]
                and spans[0][0] <= 0.005 and spans[0][1] >= new_len - 0.005):
            f["start"], f["end"] = 0.0, 0.0
            f["splices"], f["parts"], f["names"], f["joined"] = [], [], [], False
        elif spans:
            f["start"] = spans[0][0] if spans[0][0] >= 0.005 else 0.0
            end = spans[-1][1]
            f["end"] = 0.0 if end >= new_len - 0.005 else end
            f["splices"], f["parts"], f["names"], f["joined"] = spans, parts, names, True
        else:
            f["start"], f["end"] = 0.0, 0.0
            f["splices"], f["parts"], f["names"], f["joined"] = [], [], [], False
        return clean(f)
    start = _shift_point(f["start"], a, b)
    end = 0.0 if f["end"] == 0.0 else _shift_point(f["end"], a, b)
    if start < 0.005:
        start = 0.0
    if end >= new_len - 0.005 or (end and end <= start + MIN_TRIM_S):
        end = 0.0
    f["start"], f["end"] = start, end
    if f["splices"]:
        spans = []
        parts = []
        names = []
        own_fx = f["parts"]
        own_names = f["names"]
        for i, (s, e) in enumerate(f["splices"]):
            lo = _shift_point(s, a, b)
            hi = _shift_point(e, a, b)
            if hi - lo >= MIN_TRIM_S:
                spans.append([lo, hi])
                parts.append(dict(own_fx[i]) if i < len(own_fx) else {})
                names.append(own_names[i] if i < len(own_names) else "")
        f["splices"], f["parts"], f["names"] = spans, parts, names
    return clean(f)


def join(x: np.ndarray, splices: list[list[float]],
         own_fx: list[dict] | None = None) -> np.ndarray:
    """The parts of (n, 2) audio at SR, back to back in the order given, each with its
    own settings (`own_fx`: soundfx's "parts", see own) and ramped in and out over
    JOIN_S where it meets another (a cut mid-wave clicks). The ends of the whole stay
    as cut, like a trim's. All of it if no part falls in the sound."""
    parts = []
    scale = 32767.0 if x.dtype == np.int16 else 1.0
    for i, (a, b) in enumerate(splices):
        a, b = min(int(round(a * SR)), len(x)), min(int(round(b * SR)), len(x))
        if b - a >= int(MIN_TRIM_S * SR):
            part = own_fx[i] if own_fx and i < len(own_fx) else {}
            parts.append(own(bakenative.to_float(x[a:b], scale=False), part, scale)
                         if part else x[a:b])
    if not parts:
        return x
    if len(parts) == 1:
        y = parts[0]
        if x.dtype == np.int16 and y.dtype != np.int16:
            return bakenative.to_i16(y)
        return y
    n = int(JOIN_S * SR)
    out = []
    for i, part in enumerate(parts):
        y = bakenative.to_float(part, scale=False)   # (a copy: the ramps go on in place)
        if i:
            bakenative.ramp(y[:n], n)
        if i < len(parts) - 1:
            m = min(n, len(y))
            bakenative.ramp(y[len(y) - m:], n, n - m, down=True)
        out.append(y)
    y = np.concatenate(out)
    if x.dtype == np.int16:   # (a splice's own boost can go past full scale)
        return bakenative.to_i16(y)
    return y


def kept_parts(fx: dict | None, length: float) -> list[tuple[float, float]]:
    """The parts of a `length`-second sound that play (seconds into the file), in the
    order they play before Play backwards: the joined splices, or the trim (cut where
    splices with settings of their own are: in_place)."""
    f = clean(fx)
    if f["joined"]:
        parts = [(min(a, length), min(b, length)) for a, b in f["splices"]]
        parts = [(a, b) for a, b in parts if b > a]
        if parts:
            return parts
    elif any(f["parts"]):
        return [(a, b) for a, b in in_place(f, length)[0]]
    end = f["end"] if 0 < f["end"] <= length else length
    return [(min(max(f["start"], 0.0), end), end)]


def time_at(fx: dict | None, length: float, frac: float) -> float:
    """Where in the file (seconds) a sound with effects `fx` is when it has played
    `frac` (0..1) of itself (speed stretches it evenly; effect tails aren't counted)."""
    parts = kept_parts(fx, length)
    rates = _rates(fx, len(parts), length)
    heard = [(b - a) / r for (a, b), (r, _back) in zip(parts, rates)]
    frac = min(max(frac, 0.0), 1.0)
    left = (1.0 - frac if clean(fx)["reverse"] else frac) * sum(heard)
    for i, ((a, b), (r, back)) in enumerate(zip(parts, rates)):
        if left < heard[i] or i == len(parts) - 1:   # (where two meet: the next's start)
            into = min(left * r, b - a)
            return b - into if back else a + into
        left -= heard[i]
    return parts[-1][1]


def _rates(fx: dict | None, n: int, length: float) -> list[tuple[float, bool]]:
    """(speed, backwards) of each of the `n` parts that play (kept_parts): a splice's own."""
    f = clean(fx)
    own_fx = f["parts"] if f["joined"] else []
    if not f["joined"] and any(f["parts"]):
        own_fx = in_place(f, length)[1]
    out = []
    for i in range(n):
        p = own_fx[i] if i < len(own_fx) else {}
        out.append((float(p.get("speed", 1.0)), bool(p.get("reverse", False))))
    return out


def frac_at(fx: dict | None, length: float, t: float) -> float:
    """The share (0..1) of a sound with effects `fx` played when it's at `t` seconds into
    the file: the inverse of time_at. A time it doesn't play goes to the start of the
    next part that does (the first, past the last)."""
    parts = kept_parts(fx, length)
    rates = _rates(fx, len(parts), length)
    heard = [(b - a) / r for (a, b), (r, _back) in zip(parts, rates)]
    total = sum(heard) or 1.0
    before, at = 0.0, None
    for (a, b), (r, back), h in zip(parts, rates, heard):
        if a <= t <= b:
            at = before + ((b - t) if back else (t - a)) / r
            break
        before += h
    if at is None:   # not played: from where the next part starts
        later = [(a, i) for i, (a, _b) in enumerate(parts) if a > t]
        i = min(later)[1] if later else 0
        at = sum(heard[:i])
    frac = min(max(at / total, 0.0), 1.0)
    return 1.0 - frac if clean(fx)["reverse"] else frac


def moved_frac(old_fx: dict | None, new_fx: dict | None, length: float, frac: float) -> float:
    """A sound playing with `old_fx`, `frac` of the way through, goes on with `new_fx`:
    from the same spot in the file when that still plays, else from the start of the
    next part that does (Edit sound changed its trim or splices while it played)."""
    return frac_at(new_fx, length, time_at(old_fx, length, frac))


def preview_part(x: np.ndarray, fx: dict | None, seconds: float,
                 at: float = 0.0) -> tuple[np.ndarray, dict]:
    """(the part of `x` that plays first with these effects, about `seconds` of it as
    heard, the effects to render that part with): a long sound's preview renders just
    this, not the whole sound (a 2-hour song's pitch shift took minutes before the
    preview played). Reversed, the end plays first. `at`: from that share (0..1) of
    the way through instead of the start (the preview moved there)."""
    f = clean(fx)
    part = trim(x, f)
    if f["reverse"]:
        part = part[:max(1, int(round(len(part) * (1.0 - at))))]
    else:
        part = part[min(int(len(part) * at), max(len(part) - 1, 0)):]
    n = max(1, int(seconds * f["speed"] * SR))
    part = part[-n:] if f["reverse"] else part[:n]
    return part, dict(f, start=0.0, end=0.0, splices=[], parts=[], names=[],
                      joined=False)


# --------------------------------------------------------------------------- streaming
#
# A sound is rendered a piece at a time (CHUNK frames, ~2.7 s), every step carrying its
# state from one piece to the next: the int16 to float conversion, the resample, the
# stretch, the EQ, the effects, the boost and the clip. A two-hour sound used to be
# converted to float32 whole (2.8 GB) and copied by each step; now only a few pieces
# are in memory at once, and library.render_cached writes each one straight into the
# cache file. Two things wait for the end: the effects' tail (the last TAIL_S is held
# to be trimmed) and reverse, which needs the end first: library.render_cached
# reverses the finished file on disk, render() the array.
#
# The result is what rendering the whole array at once gave, with one exception: the
# EQ's filters keep their memory as float32 between pieces (as they do between the
# mic's blocks), where one call over the whole sound kept it as float64. That moves a
# sample by at most one int16 step (tests/engine/test_soundfx.py checks it).

CHUNK = 64 * BLOCK    # frames per piece; a whole number of BLOCKs (the effects' grid)


def _pieces(x: np.ndarray):
    """(n, 2) int16 or float audio as float32 pieces (int16 scaled to [-1, 1])."""
    chunk = CHUNK
    for i in range(0, len(x), chunk):
        yield bakenative.to_float(x[i:i + chunk])


def _exactly(pieces, n: int):
    """The pieces cut (or padded with silence) to n frames in all."""
    left = n
    for p in pieces:
        if left <= 0:
            return
        if len(p) > left:
            p = p[:left]
        left -= len(p)
        yield p
    if left > 0:
        yield np.zeros((left, 2), F32)


def _rechunk(pieces, size: int):
    """The same audio in pieces of exactly `size` frames (the last one shorter)."""
    held: list[np.ndarray] = []
    have = 0
    for p in pieces:
        held.append(p)
        have += len(p)
        if have < size:
            continue
        x = np.concatenate(held) if len(held) > 1 else held[0]
        cut = have - have % size
        for i in range(0, cut, size):
            yield x[i:i + size]
        held = [x[cut:]] if cut < have else []
        have -= cut
    if have:
        yield np.concatenate(held) if len(held) > 1 else held[0]


class _Window:
    """A stream of pieces read as [pad zeros, x, pad zeros] (n frames of x), one range
    at a time, never going back: what's before a range's start is dropped."""

    def __init__(self, pieces, n: int, pad: int):
        self._it = self._padded(pieces, n, np.zeros((pad, 2), F32))
        self._buf = np.zeros((0, 2), F32)
        self._at = 0           # padded position of _buf[0]

    @staticmethod
    def _padded(pieces, n, z):
        yield z
        yield from _exactly(pieces, n)
        yield z

    def get(self, a: int, b: int) -> np.ndarray:
        if a > self._at:
            self._buf = self._buf[a - self._at:]
            self._at = a
        held, end = [self._buf], self._at + len(self._buf)
        while end < b:
            p = next(self._it)
            held.append(p)
            end += len(p)
        if len(held) > 1:
            self._buf = np.concatenate(held)
        return self._buf[:b - self._at]


def _stretch(pieces, n: int, factor: float, n_fft: int = 2048, hop: int = 512,
             chunk: int = 64):
    """stretch() of the n frames the pieces hold, given out in pieces as they're done
    (the frames' maths in C++: bakenative.Stretch; this only cuts the input up)."""
    out_len = int(round(n * factor))
    ha = hop / factor                        # analysis hop (fractional)
    src = _Window(pieces, n, n_fft)
    n_frames = int(np.ceil((n + n_fft) / ha)) + 1
    starts = np.minimum(np.round(np.arange(n_frames) * ha).astype(np.int64), n + n_fft)
    lead = int(round(n_fft * factor))         # the zero padding, stretched
    run = bakenative.Stretch(n_fft, hop, chunk)
    sent = 0
    for c0 in range(0, n_frames, chunk):
        st = starts[c0:c0 + chunk]
        span = src.get(int(st[0]), int(st[-1]) + n_fft)
        y = run.run(span, st, c0, n_frames, lead, out_len)
        if len(y):
            yield y.copy()
            sent += len(y)
    if sent < out_len:
        yield np.zeros((out_len - sent, 2), F32)


def stretch(x: np.ndarray, factor: float, n_fft: int = 2048, hop: int = 512,
            chunk: int = 64) -> np.ndarray:
    """Make (n, 2) float32 audio `factor` times longer without changing its pitch.

    Phase vocoder with identity phase locking (each bin keeps its phase relation
    to the nearest spectral peak), which keeps it from sounding washed out. The
    phase is taken from the mid (L+R) signal and shared by both channels, so the
    stereo image doesn't smear. Frames are processed `chunk` at a time, and each
    stretch of the overlap-add is given out as soon as no later frame can reach it
    (_stretch), so memory beyond the output itself stays bounded on long sounds."""
    n = len(x)
    if n == 0 or abs(factor - 1.0) < 1e-3:
        return np.ascontiguousarray(x, dtype=F32)
    return np.concatenate(list(_stretch(_pieces(x), n, factor, n_fft, hop, chunk)))


def _resampled(pieces, dst: int):
    """engine.resample(x, SR, dst) of the pieces' audio, in pieces (the same samples:
    soxr's stream gives exactly what its one-call resample does)."""
    rs = soxr.ResampleStream(SR, dst, 2, dtype="float32", quality="VHQ")
    for p in pieces:
        y = rs.resample_chunk(np.ascontiguousarray(p), last=False)
        if len(y):
            yield y
    y = rs.resample_chunk(np.zeros((0, 2), F32), last=True)
    if len(y):
        yield y


def resampled_len(n: int, dst: int) -> int:
    """How many frames soxr makes of n at SR resampled to dst (its own rounding)."""
    return int(n * dst / SR + 0.5)


def _speed_pitch(pieces, n: int, speed: float, semitones: float, tape: bool):
    """(pieces, frames) of change_speed_pitch."""
    ratio = 2.0 ** (semitones / 12.0) * (speed if tape else 1.0)   # pitch ratio
    if abs(ratio - 1) >= 1e-4:
        dst = int(round(SR / ratio))
        if dst != SR and n:
            pieces, n = _resampled(pieces, dst), resampled_len(n, dst)
    # after the resample the sound is len/ratio long; it must end up len/speed long
    factor = ratio / speed
    if abs(factor - 1) >= 1e-3 and n:
        pieces, n = _stretch(pieces, n, factor), int(round(n * factor))
    return pieces, n


def change_speed_pitch(x: np.ndarray, speed: float, semitones: float,
                       tape: bool = False) -> np.ndarray:
    """Speed and pitch at SR. With `tape`, speed also shifts the pitch (and
    `semitones` adds to that)."""
    pieces, _n = _speed_pitch(_pieces(x), len(x), speed, semitones, tape)
    parts = list(pieces)
    return np.concatenate(parts) if parts else np.zeros((0, 2), F32)


# --------------------------------------------------------------------------- render

class _Broken(Exception):
    """A voice effect failed on one channel: render again without it there."""

    def __init__(self, kind: str, chan: int):
        super().__init__(kind, chan)
        self.kind, self.chan = kind, chan


def _make_effect(cls, cfg: dict):
    """A voice effect for a sound's render, with its C++ twin (voicefx.native): the twin
    runs it. An add-on's own effect has none and runs as it's written; the Voice blend &
    output passes a sound through as it is (its twin only blends a mic chain's end)."""
    from engine.dsp.voicefx import native
    e = cls(SR, cfg)
    if getattr(cls, "type", "") != "voice_output":
        native.attach(e)
    return e


def _run_block(e, x: np.ndarray) -> np.ndarray:
    """One block of mono audio through effect `e`, as the voice changer runs it."""
    tw = getattr(e, "twin", None)   # (an add-on may skip Effect.__init__)
    return tw.run(e, x) if tw is not None else e.run(x, SR)


def _effects(pieces, fx: dict, skip: set):
    """The active voice effects over the pieces, then TAIL_S more for their tails,
    trimmed back to where it falls silent. Raises _Broken when one fails (the caller
    starts over with it in `skip`): what was already given out can't be taken back."""
    spec = _chain(fx)
    if not spec and not fx["live"]:
        yield from pieces
        return
    stages = [(nativefx.BusFx(SR, st), st) for st in fx["live"]]
    chain = []
    for kind, t, cfg in spec:
        cls = voicefx.REGISTRY[t]
        inst = []
        for c in range(2):          # voice effects are mono: one instance per channel
            e = None
            if (kind, c) not in skip:
                try:
                    e = _make_effect(cls, cfg)
                except Exception:  # noqa: BLE001 - a module effect that can't even start
                    log.exception("sound effect %r failed to start; skipped", kind)
            inst.append(e)
        chain.append((kind, inst))
    length = [0, None]               # frames of the sound so far, its length once known

    def counted():
        for p in pieces:
            length[0] += len(p)
            yield p
        length[1] = length[0]

    tail_n = int(TAIL_S * SR)
    at = 0
    tail = []
    for x in _rechunk(itertools.chain(counted(), [np.zeros((tail_n, 2), F32)]), CHUNK):
        for t, inst in chain:
            chans = []
            for c, e in enumerate(inst):
                col = np.ascontiguousarray(x[:, c])
                if e is None:
                    chans.append(col)
                    continue
                parts = []
                for i in range(0, len(col), BLOCK):
                    blk = col[i:i + BLOCK]
                    try:
                        yb = np.asarray(_run_block(e, blk), dtype=F32)
                        if yb.shape != blk.shape or not bakenative.finite(yb):
                            raise ValueError(f"returned {yb.shape} / non-finite audio")
                    except Exception:  # noqa: BLE001 - a broken module effect is skipped
                        log.exception("sound effect %r failed; skipped", t)
                        raise _Broken(t, c) from None
                    parts.append(yb)
                chans.append(np.concatenate(parts))
            x = np.stack(chans, 1)
        for lf, st in stages:   # Live controls' effects, in blocks as on the sounds bus
            x = np.concatenate([lf.process(np.ascontiguousarray(x[i:i + BLOCK]), st)
                                for i in range(0, len(x), BLOCK)]) if len(x) else x
        # the sound itself goes on; what's past its end is the tail, held to be trimmed
        end = length[1]
        main = len(x) if end is None else max(0, min(len(x), end - at))
        if main:
            yield x[:main]
        if main < len(x):
            tail.append(x[main:])
        at += len(x)
    x = np.ascontiguousarray(np.concatenate(tail) if tail else np.zeros((0, 2), F32), F32)
    # trim the tail back to where it falls silent: below 1e-3, or to the level the
    # effects settle at once the sound is over (the Radio's static never stops, and
    # would otherwise keep the whole TAIL_S pad; cut into, it fades out, no click).
    # Decaying tails end well below 1e-3 inside the pad, so for them the threshold
    # stays at 1e-3.
    end = bakenative.tail(x, SR)
    if end:
        yield x[:end]


# how long each part takes, per second of sound, to split one progress bar between
# them: the AI voice ~0.3 s (a song's took 68 s for 240 s), the rest ~0.025 s
AI_COST, FX_COST = 12.0, 1.0


def _render_pieces(data: np.ndarray, f: dict, skip: set, cancel=None, progress=None):
    """The rendered sound in float32 pieces, clipped, not reversed (f: cleaned).
    progress(frac) now and then, 0..1 over the whole render."""
    ai = AI_COST if (f["voice"] or {}).get("ai") else 0.0
    share = ai / (ai + FX_COST)
    said = None   # the AI voice's part of the bar
    if progress is not None and ai:
        said = lambda k, progress=progress: progress(share * k)  # noqa: E731
    x = _say(trim(data, f), f["voice"], cancel, said)
    pieces, n = _speed_pitch(_pieces(x), len(x), f["speed"], f["pitch"], f["tape"])
    sos = eq.design(f["eq"], SR)
    if sos is not None:
        e = dsp.SosRun(sos)
        pieces = (e.run(p) for p in pieces)
    pieces = _effects(pieces, f, skip)
    g = float(F32(10 ** (f["gain_db"] / 20))) if abs(f["gain_db"]) >= 1e-3 else None
    done = 0
    for p in pieces:
        if progress is not None:
            done += len(p)
            progress(share + (1 - share) * min(1.0, done / max(1, n)))
        yield bakenative.scale(p, mul=g, clip=True)


def render_into(data: np.ndarray, fx: dict | None, start, put, cancel=None,
                progress=None) -> None:
    """Render a sound piece by piece: start() before the first piece (and again, to
    begin from scratch, if a voice effect fails partway and is left out), then
    put(piece) for each (m, 2) float32 piece, clipped to [-1, 1]. Reverse is left to
    the caller: it needs the end first. cancel(): asked by the AI voice, which is one
    long step (put() is where the caller gives up); progress(frac): see _render_pieces."""
    f = clean(fx)
    skip: set = set()
    while True:
        start()
        try:
            for p in _render_pieces(data, f, skip, cancel, progress):
                put(p)
            return
        except _Broken as b:
            skip.add((b.kind, b.chan))


def render(data: np.ndarray, fx: dict | None) -> np.ndarray:
    """The sound with its effects applied: (n, 2) int16 or float32 at SR in,
    (m, 2) float32 at SR out, clipped to [-1, 1]. Slow for long sounds (the
    stretch): call it off the UI thread. All of it is in memory: a long sound's
    render goes straight into its cache file instead (library.render_cached)."""
    f = clean(fx)
    if is_neutral(f):
        return bakenative.to_float(trim(data, f))
    parts: list[np.ndarray] = []
    render_into(data, f, parts.clear, parts.append)
    x = np.concatenate(parts) if parts else np.zeros((0, 2), F32)
    if f["reverse"]:
        x = x[::-1]
    return np.ascontiguousarray(x, dtype=F32)


# --------------------------------------------------------------------------- presets

def _preset(**kw) -> dict:
    f = neutral()
    f.update(kw)
    return f


def from_live(p: dict) -> dict:
    """A Live controls preset (liveknobs.PRESETS or one of yours) as a sound's settings, the
    way a pad saved from Live controls with it on plays: its speed and pitch (record-style
    as tape), its knobs as the sound's Live controls stage."""
    t = liveknobs.tuning(p)
    speed, pitch, keep = t if t is not None else (1.0, 0.0, True)
    stage = liveknobs.clean(p)
    return clean(_preset(speed=speed, pitch=pitch, tape=not keep and abs(speed - 1) > 1e-3,
                         live=[stage] if stage else []))


def to_live(fx: dict | None) -> dict | None:
    """A sound's settings as a Live controls preset ({speed, pitch, keep, knobs}), or None
    when they hold what Live controls can't play (the trim, the equalizer, a boost,
    backwards, an effect card, a voice, more than one stage)."""
    f = clean(fx)
    if (is_trimmed(f) or eq.design(f["eq"], SR) is not None or abs(f["gain_db"]) >= 1e-3
            or f["reverse"] or _active_effects(f) or f["voice"] or len(f["live"]) > 1):
        return None
    return {"speed": round(f["speed"], 3), "pitch": round(f["pitch"], 2),
            "keep": 0 if f["tape"] else 1, **(f["live"][0] if f["live"] else {})}


# name -> full settings (applied over everything in the Edit dialog). Live controls'
# presets first, the same settings as theirs (from_live): one Nightcore, not two
PRESETS: dict[str, dict] = {
    "None (original)": neutral(),
    **{name: from_live(p) for name, p in liveknobs.PRESETS.items()},
    "Deep fried 🔊":     _preset(gain_db=24, eq=[12, 12, 8, 6, 10, 10, 6],
                                effects={"distortion": {"on": True, "drive": 30,
                                                        "tone": 9000, "level": 1}}),
    "Demon":             _preset(pitch=-8, effects={"reverb": {"on": True, "size": 0.6,
                                                               "tone": 3000, "mix": 0.25}}),
    "Fast (same pitch)": _preset(speed=1.5),
    "Slow-mo (same pitch)": _preset(speed=0.5),
    "Old radio":         _preset(effects={"radio": {"on": True, "low": 400, "high": 3000,
                                                    "drive": 8, "noise": 0.004}}),
    "Reversed":          _preset(reverse=True),
}
