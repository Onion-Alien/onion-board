"""What a voice combo (soundboard.voices.voicesetups) looks like: its picture and what's in
it, in words. The Voice tab gives its own lists (voicecombos.py). Live controls
(livesetups.py) has `lists_for` read what its combos need, so opening them never makes
the Voice tab or starts the speech helper."""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtGui import QIcon

from engine.dsp import voicefx
from soundboard.addons import modules as mods
from soundboard.core import langnames
from soundboard.i18n import _
from soundboard.speech.ai import aivoice
from soundboard.ui.kit.visuals import art, icons


def lists_for(setups: Iterable[dict]) -> tuple[list[dict], list[mods.ModuleInfo]]:
    """(the AI voices, the translation add-ons) these combos name one of, read from the
    disk; nothing is read for combos with neither."""
    setups = list(setups)
    has_ai = any(s.get("ai") for s in setups)
    if not has_ai and not any(s.get("language") for s in setups):
        return [], []
    found = [m for m in mods.discover() if not m.error]
    voices: list[dict] = []
    if has_ai:
        from soundboard.features.voice.ai.aivoicelook import read_voices
        voices = read_voices(next((m for m in found if m.id == aivoice.MODULE_ID), None))
    return voices, [m for m in found if m.kind == "translation"]


def icon(setup: dict, ai_voices: list[dict]) -> QIcon:
    """A combo's picture: its AI voice's, else its voice changer voice's."""
    ai = setup.get("ai")
    vo = next((v for v in ai_voices if ai and v.get("id") == ai["id"]), None)
    if vo is not None:
        from soundboard.features.voice.ai.aivoicelook import voice_icon
        return voice_icon(vo)
    pic = art.icon(art.voice_key(setup["fx"])) if setup.get("fx") else None
    return pic or icons.icon("sliders" if setup.get("effects") else "browser", "muted")


def part_words(setup: dict, langs: list[mods.ModuleInfo]) -> dict[str, str]:
    """Words for each part a combo has: "effects", "ai", "language"."""
    out = {}
    if setup.get("effects"):
        fx = setup.get("fx") or ""
        out["effects"] = _("Voice changer: {voice}",
                           voice=voicefx.shown(fx) if fx else _("My own mix"))
    if setup.get("ai"):
        out["ai"] = _("AI voice: {voice}", voice=setup["ai"].get("name", ""))
    lang = setup.get("language")
    if lang:
        m = next((m for m in langs if m.language == lang), None)
        out["language"] = _("Speaks {language}", language=langnames.of(m) if m else lang)
    return out


def words(setup: dict, langs: list[mods.ModuleInfo]) -> str:
    """What's in a combo, in words."""
    return " · ".join(part_words(setup, langs).values())
