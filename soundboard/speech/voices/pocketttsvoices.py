"""Clip voices: computer voices made from a short clip with the Pocket TTS add-on.

A clip voice is two files in `%APPDATA%\\OnionBoard\\voices\\pocket-tts\\`:

    <slug>.npy    the voice: the clip run through the model's audio encoder (numbers,
                  not audio: the clip itself is never kept)
    <slug>.json   {"name": "...", "owned": true, "made": "2026-12-04"}

`owned` is the user's tick "I own this voice or have permission to use it": no voice
is made without it. A voice's id in the voice lists is `pockettts:<slug>`; VoiceSet
(customvoices.py) lists them next to the others and reads lines with `reader()`.

The add-on's engine.py runs in its own Python and stays running between lines, like
the language voices' reader (piper.PiperReader, whose pipe this reuses):

    synth(text, voice.npy) --stdin JSON--> engine.py --> a .wav
    encode(clip.wav, voice.npy)  -------->            --> the voice
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from soundboard.i18n import _
from soundboard.sounds import library
from soundboard.speech.voices import piper
from soundboard.speech.voices.tts import LineError, _remove, told

log = logging.getLogger(__name__)

PREFIX = "pockettts:"
MODULE_ID = "pocket-tts"
RATE = 24000
MIN_CLIP_S = 3.0
MAX_CLIP_S = 30.0
SILENCE = 0.01          # a clip's quiet ends (below this peak) are cut off
LANGUAGE = "en"         # the model speaks English only
ENCODE_TIMEOUT_S = 60.0   # the first clip also loads the model's audio encoder


@dataclass
class ClipVoice:
    slug: str
    name: str
    path: Path          # its .npy

    @property
    def id(self) -> str:
        return PREFIX + self.slug


def folder() -> Path:
    return library.APP_DIR / "voices" / "pocket-tts"


def voices(d: Path | None = None) -> list[ClipVoice]:
    """The clip voices made so far, by name. Reads the disk: off the UI thread."""
    d = d or folder()
    found = []
    for meta in sorted(d.glob("*.json")) if d.is_dir() else ():
        npy = meta.with_suffix(".npy")
        try:
            raw = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.info("clip voice %s unreadable, skipped: %s", meta.name, e)
            continue
        if not isinstance(raw, dict) or not npy.is_file() or raw.get("owned") is not True:
            continue
        found.append(ClipVoice(meta.stem, str(raw.get("name") or meta.stem).strip(), npy))
    return sorted(found, key=lambda v: (v.name.casefold(), v.slug))


def by_id(d: Path | None = None) -> dict[str, ClipVoice]:
    return {v.id: v for v in voices(d)}


def label(voice_id: str, d: Path | None = None) -> str:
    v = by_id(d).get(voice_id)
    name = v.name if v is not None else voice_id[len(PREFIX):]
    return _("{name} (clip voice)", name=name)


def _slug(name: str, d: Path) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:40] or "voice"
    slug, n = base, 2
    while (d / f"{slug}.json").exists() or (d / f"{slug}.npy").exists():
        slug, n = f"{base}-{n}", n + 1
    return slug


class ClipError(ValueError):
    """A clip that can't be made into a voice: its words are for the user."""


def read_clip(path: Path) -> np.ndarray:
    """The clip as 24 kHz mono float32: its quiet ends cut off, at most MAX_CLIP_S long.
    Raises ClipError."""
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except (sf.LibsndfileError, RuntimeError, TypeError, OSError):
        raise ClipError(_("Couldn't read that clip. Use a WAV, MP3, FLAC or OGG file.")) from None
    mono = np.ascontiguousarray(data.mean(axis=1), np.float32)
    if sr != RATE and len(mono):
        mono = np.ascontiguousarray(soxr.resample(mono, sr, RATE), np.float32)
    loud = np.flatnonzero(np.abs(mono) > SILENCE)
    mono = mono[loud[0]:loud[-1] + 1] if len(loud) else mono[:0]
    if len(mono) < MIN_CLIP_S * RATE:
        raise ClipError(_("That clip has less than 3 seconds of talking. Use a clip of 5 to "
                          "30 seconds."))
    mono = mono[: int(MAX_CLIP_S * RATE)]
    peak = float(np.abs(mono).max())
    return (mono * (0.9 / peak)).astype(np.float32) if peak > 0 else mono


def write_wav(path: str, mono: np.ndarray) -> None:
    sf.write(path, mono, RATE, subtype="PCM_16")


def make(name: str, clip: Path, owned: bool, d: Path | None = None,
         encode=None) -> ClipVoice:
    """A new clip voice called `name` from the clip at `clip`. Only with `owned` (the
    user ticked that it's their voice or they have permission). The clip is read, a
    24 kHz copy goes to the engine in the temp folder and is deleted straight after;
    only the voice is kept. Raises ClipError, RuntimeError (the engine). Blocks: call it
    off the UI thread."""
    if not owned:
        raise ClipError(_("Tick that you own this voice or have permission to use it."))
    name = " ".join(name.split())[:60]
    if not name:
        raise ClipError(_("Give the voice a name."))
    d = d or folder()
    mono = read_clip(clip)
    d.mkdir(parents=True, exist_ok=True)
    slug = _slug(name, d)
    npy = d / f"{slug}.npy"
    fd, tmp = tempfile.mkstemp(prefix="sb-clip-", suffix=".wav")
    os.close(fd)
    log.info("Pocket TTS: making clip voice %s from a %.1f s clip", slug, len(mono) / RATE)
    try:
        write_wav(tmp, mono)
        (encode or reader().encode)(Path(tmp), npy)
    except RuntimeError as e:
        log.warning("Pocket TTS couldn't make clip voice %s: %s", slug, e)
        raise
    finally:
        _remove(tmp)
    if not npy.is_file():
        log.warning("Pocket TTS made no voice file for %s", slug)
        raise told(RuntimeError, lambda: _("Pocket TTS didn't make the voice. Try again."))
    meta = {"name": name, "owned": True, "made": datetime.date.today().isoformat()}
    (d / f"{slug}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    log.info("Pocket TTS: clip voice %s made", slug)
    return ClipVoice(slug, name, npy)


def remove(voice: ClipVoice) -> dict[Path, bytes]:
    """Delete a clip voice; returns its files' bytes for `restore` (Undo)."""
    kept = {}
    for p in (voice.path.with_suffix(".json"), voice.path):
        try:
            kept[p] = p.read_bytes()
            p.unlink()
        except FileNotFoundError:
            pass
    log.info("Pocket TTS: clip voice %s removed", voice.slug)
    return kept


def restore(kept: dict[Path, bytes]) -> None:
    log.info("Pocket TTS: %d clip voice file(s) put back (undo)", len(kept))
    for p, data in kept.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


# ------------------------------------------------------------------ the engine
def engine_command() -> tuple[list[str], Path] | None:
    """The add-on's engine (argv, its folder), or None when it isn't installed."""
    from soundboard.addons import pockettts
    m = pockettts.installed()
    if m is None or not m.installed or not (m.path / "engine.py").is_file():
        return None
    return m.resolved_command(), m.path


class ClipReader(piper.PiperReader):
    """Reads lines in the clip voices, and makes new ones, with the add-on's engine.py
    (one process, kept running; closed after a while unused, as the language voices')."""

    def __init__(self, command=engine_command):
        super().__init__(command)

    def _start(self):
        if self._command() is None:
            raise told(LineError, lambda: _("Clip voices need Pocket TTS: get it under AI "
                                            "voices → Computer voices."), "not-installed")
        super()._start()

    @staticmethod
    def _plain(e: RuntimeError) -> RuntimeError:
        """The pipe's own words are about language voices: say Pocket TTS instead."""
        text = str(e)
        if text == piper.STOPPED or "stopped answering" in text:
            return told(LineError, lambda: _("Pocket TTS stopped. It starts again on its own; "
                                             "try again."), getattr(e, "word", "stopped"))
        if getattr(e, "word", "") == "no-start":
            return told(LineError, lambda: _("Pocket TTS didn't start"), "no-start",
                        english=text)
        return e

    def synth(self, text: str, model: Path, rate: int = 0) -> tuple[np.ndarray, int]:
        """`text` read in the clip voice `model` (.npy). Pocket TTS has no speed of its
        own: `rate` changes nothing."""
        try:
            return super().synth(text, model, rate)
        except RuntimeError as e:
            raise self._plain(e) from None

    def encode(self, clip: Path, out: Path) -> None:
        """Make the voice `out` (.npy) from a 24 kHz mono WAV clip. Blocks."""
        with self._lock:
            try:
                self._start()
                p = self._proc
                if p is None or p.stdin is None:
                    raise RuntimeError(piper.STOPPED)
                try:
                    p.stdin.write(json.dumps({"encode": str(clip), "out": str(out)}) + "\n")
                    p.stdin.flush()
                except (OSError, ValueError):
                    self._end(kill=True)
                    raise RuntimeError(piper.STOPPED) from None
                ans = self._answer(ENCODE_TIMEOUT_S)
            except RuntimeError as e:
                log.warning("Pocket TTS engine failed while making a voice: %s", e)
                raise self._plain(e) from None
            self._used = time.monotonic()
        if not ans.get("ok"):
            log.warning("Pocket TTS engine said no to a new voice: %s", ans.get("error"))
            raise told(RuntimeError, lambda: _("Pocket TTS couldn't make the voice."),
                       english=str(ans.get("error") or ""))


_reader: ClipReader | None = None
_reader_lock = threading.Lock()


def reader() -> ClipReader:
    """The one engine process, shared by the voice list and the clip voices' card."""
    global _reader
    with _reader_lock:
        if _reader is None:
            _reader = ClipReader()
        return _reader
