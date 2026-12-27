"""The AI voices add-on's voices without the AI voices card: the list of them
(`read_voices`) and each one's picture (`voice_icon`). The card (aivoicepanel.py,
aivoicecards.py) shows them with these; Live controls' voice combos use them without
loading the card."""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon, QPainter, QPixmap

from soundboard.addons import aiaddon
from soundboard.addons import modules as mods
from soundboard.features.voice.ai.aivoicebrowser import mine_icon
from soundboard.features.voice.presets.voicetiles import TILE_ART
from soundboard.speech.ai import aivoicelist as avl
from soundboard.ui.kit.visuals import art


def read_voices(module: mods.ModuleInfo | None,
                mine: list[dict] | None = None) -> list[dict]:
    """The add-on's voices.json "voices" (id, name, description, emoji…), first brought
    up to date with the app's built-in voices and your own (`mine`, else read from
    your file) when it's the installed copy (aivoicelist.sync); [] if unreadable."""
    if module is None:
        return []
    try:
        voices = avl.sync(module.path, avl.Store().voices if mine is None else mine,
                          aiaddon.removable(module))
        if voices:
            return voices + imported_voices(module)
        data = json.loads((module.path / "voices.json").read_text(encoding="utf-8"))
        return [v for v in data.get("voices", [])
                if isinstance(v, dict) and isinstance(v.get("id"), str) and v.get("name")]
    except (OSError, ValueError, AttributeError):
        return []


def imported_voices(module: mods.ModuleInfo) -> list[dict]:
    """Your imported voices, when this add-on can run them (aivoiceimport)."""
    from soundboard.speech.ai import aivoiceimport
    return aivoiceimport.Store().panel_voices() if aivoiceimport.version_ok(module) else []


def emoji_icon(emoji: str, size: int = TILE_ART) -> QIcon:
    """A voice's emoji as a card picture (the AI voices have emoji, not drawings)."""
    pm = QPixmap(size * 2, size * 2)   # drawn at 2x: sharp on a high-DPI screen too
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont("Segoe UI Emoji")
    f.setPixelSize(int(size * 0.8))
    p.setFont(f)
    p.drawText(0, 0, size, size, Qt.AlignmentFlag.AlignCenter, emoji or "🎙️")
    p.end()
    return QIcon(pm)


def art_key(voice: dict) -> str:
    """A built-in AI voice's picture in assets/art: "ai-voice-bear" (yours have none)."""
    return "" if avl.is_mine(voice) else "ai-voice-" + art.slug(str(voice.get("id", "")))


def voice_icon(voice: dict, size: int = TILE_ART) -> QIcon:
    """A voice's card picture: its drawing (ui/kit/visuals/art.py) when there is one, else its
    emoji; one of yours, the picture you picked or My own mix's."""
    if avl.is_mine(voice):
        return mine_icon(voice) or emoji_icon(str(voice.get("emoji") or ""), size)
    key = art_key(voice)
    pic = art.icon(key) if key else None
    return pic or emoji_icon(str(voice.get("emoji") or ""), size)
