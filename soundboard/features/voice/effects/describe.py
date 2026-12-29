"""Describe a voice in words; an AI service the user has a key for picks the voice
changer's effects for it (Voice tab → AI).

Only the words go out. The reply also says, in a sentence or two, what the service
thinks the voice is and what it added (`summary`), shown on Edit voice's Advanced tab.
 What comes back is read as a voice changer mix like any other
({type: {"on": True, param: number}}): effects the app doesn't have and settings it
doesn't know are dropped, every number is kept inside its slider, and the loud ones
stay below `CAPS`, so a reply can only ever pick effects and move sliders.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable

from engine.dsp import voicefx
from engine.dsp.voicefx import layers
from soundboard import i18n
from soundboard.i18n import _
from soundboard.online.services import aichat
from engine.dsp.voicefx.builtin.presets import PRESETS

LIMIT = 300          # the description's longest
SUMMARY_LIMIT = 240  # the summary's longest, cut there
MAX_EFFECTS = 8
# never ear-splitting: louder settings are capped below their slider's top
CAPS = {("compressor", "boost"): 9, ("distortion", "drive"): 20,
        ("echo", "feedback"): 0.6, ("radio", "drive"): 14,
        ("wobble", "vibrato"): 10}
# the whole voice's blend and its EQ stay the user's own
LEFT_OUT = frozenset({"voice_eq", "voice_output"})
EXAMPLES = ("Deep voice", "Demon", "Robot", "Masked caller", "Dark lord")


def usable() -> dict[str, type[voicefx.Effect]]:
    """The effects a reply may use: the app's own, part of the voice (not the
    Background or the Effects pop-up's extras), with nothing to download."""
    import engine.dsp.voicefx.builtin  # noqa: F401  (registers them)

    return {t: c for t, c in voicefx.REGISTRY.items()
            if c.__module__.startswith("engine.dsp.voicefx.builtin")
            and not voicefx.on_top(t) and not c.needs_download and t not in LEFT_OUT}


def schema(types) -> dict:
    setting = {"type": "object", "additionalProperties": False,
               "required": ["name", "value"],
               "properties": {"name": {"type": "string"}, "value": {"type": "number"}}}
    effect = {"type": "object", "additionalProperties": False,
              "required": ["type", "settings"],
              "properties": {"type": {"type": "string", "enum": sorted(types)},
                             "settings": {"type": "array", "items": setting}}}
    return {"type": "object", "additionalProperties": False,
            "required": ["summary", "effects"],
            "properties": {"summary": {"type": "string"},
                           "effects": {"type": "array", "items": effect}}}


def _number(v: float) -> str:
    return f"{v:g}"


def instructions(effects: dict[str, type[voicefx.Effect]], language: str = "") -> str:
    lines = []
    for t, c in effects.items():
        params = ", ".join(
            f"{q.key} {_number(q.lo)}..{_number(min(q.hi, CAPS.get((t, q.key), q.hi)))}"
            f"{' ' + q.unit if q.unit else ''} (default {_number(q.default)})"
            for q in c.params)
        about = f" - {c.description}" if c.description else ""
        lines.append(f"- {t} ({c.name}){about}. Settings: {params}")

    def example(name: str) -> str:
        mix = [{"type": t, "settings": [{"name": k, "value": v} for k, v in cfg.items()]}
               for t, cfg in PRESETS[name].items() if t in effects]
        return f'"{name}": ' + json.dumps({"effects": mix})

    return "\n".join([
        "You set up a real-time voice changer for a gamer's microphone.",
        "The user describes the voice they want. Answer with the effects that make it,",
        f"in the order they should run: 1 to {MAX_EFFECTS} effects, each at most once,",
        "with only the settings that differ from the default.",
        "Keep the speech easy to understand and never painfully loud.",
        "In summary, in at most two short sentences written for a gamer in "
        f"{language or 'English'}: what you think the voice is, then what you added "
        "(plain names, no setting numbers).",
        "Effects you can use:", *lines,
        "Examples of finished voices:", *(example(n) for n in EXAMPLES if n in PRESETS),
    ])


def read(answer: dict, effects: dict[str, type[voicefx.Effect]]) -> dict:
    """An answer cut down to a voice changer mix ({} if nothing usable is in it)."""
    mix: dict[str, dict] = {}
    items = answer.get("effects") if isinstance(answer, dict) else None
    for item in items if isinstance(items, list) else ():
        t = item.get("type") if isinstance(item, dict) else None
        if not isinstance(t, str) or t not in effects or t in mix:
            continue
        params = {q.key: q for q in effects[t].params}
        cfg: dict[str, bool | float] = {"on": True}
        settings = item.get("settings")
        for s in settings if isinstance(settings, list) else ():
            if not isinstance(s, dict) or s.get("name") not in params:
                continue
            q = params[s["name"]]
            value = s.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            cfg[q.key] = min(q.clamp(value), CAPS.get((t, q.key), q.hi))
        mix[t] = cfg
        if len(mix) == MAX_EFFECTS:
            break
    if mix:
        mix[layers.KEY] = {"order": list(mix)}
    return mix


def summary(answer: dict) -> str:
    """The answer's summary as one plain line, cut short ("" if there's none)."""
    text = answer.get("summary") if isinstance(answer, dict) else None
    if not isinstance(text, str):
        return ""
    text = "".join(c for c in " ".join(text.split()) if c.isprintable())   # one line
    return text if len(text) <= SUMMARY_LIMIT else text[:SUMMARY_LIMIT - 1].rstrip() + "…"


def language() -> str:
    code = i18n.current()
    return f"{i18n.name_of(code)} ({code})"


def make(description: str, service: str, key: str,
         trying: Callable[[], None] | None = None,
         stop: threading.Event | None = None) -> tuple[dict, str]:
    """The voice changer mix for `description` from `service`, and what the service says
    it made. AskError if it fails. `trying` and `stop`: aichat.ask's."""
    description = " ".join(description.split())[:LIMIT]
    effects = usable()
    answer = aichat.ask(service, key, instructions(effects, language()), description,
                        schema(effects), trying, stop)
    mix = read(answer, effects)
    if not mix:
        raise aichat.AskError(_("Couldn't make that voice. Try describing it "
                                "another way."), kind="bad-reply")
    return mix, summary(answer)
