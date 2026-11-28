"""ElevenLabs Voice Design and speech for the voices it creates."""
from __future__ import annotations

import base64
import ctypes
import json
import re
import sys
import urllib.error
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from soundboard.i18n import _
from soundboard.online import net

BASE = "https://api.elevenlabs.io"
PROVIDER = "ElevenLabs"
CONTEXT = "An original character voice for dialogue. Vocal direction: "
DESCRIPTION_LIMIT = 1000 - len(CONTEXT)
MAX_RESPONSE = 16 * 1024 * 1024


class DesignError(RuntimeError):
    expected = True


class _Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("type", wintypes.DWORD),
        ("target", wintypes.LPWSTR), ("comment", wintypes.LPWSTR),
        ("written", wintypes.FILETIME), ("size", wintypes.DWORD),
        ("blob", ctypes.POINTER(ctypes.c_ubyte)), ("persist", wintypes.DWORD),
        ("count", wintypes.DWORD), ("attributes", ctypes.c_void_p),
        ("alias", wintypes.LPWSTR), ("username", wintypes.LPWSTR),
    ]


def _vault() -> Any:
    if sys.platform != "win32":
        raise OSError("Windows Credential Manager is unavailable")
    dll = ctypes.WinDLL("Advapi32", use_last_error=True)
    pointer = ctypes.POINTER(_Credential)
    dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(pointer)]
    dll.CredWriteW.argtypes = [pointer, wintypes.DWORD]
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return dll


def _target(profile, alias: str) -> str:
    scope = sha256(str(profile.resolve()).casefold().encode()).hexdigest()
    return f"OnionBoard/ElevenLabs/{scope}/{alias}"


def key_alias(key: str) -> str:
    return sha256(key.encode()).hexdigest()


def read_key(profile, alias: str = "last") -> str:
    vault = _vault()
    cred = ctypes.POINTER(_Credential)()
    if not vault.CredReadW(_target(profile, alias), 1, 0, ctypes.byref(cred)):
        if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
            return ""
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(cred.contents.blob, cred.contents.size).decode()
    finally:
        vault.CredFree(cred)


def remember_key(profile, key: str) -> str:
    vault = _vault()
    alias = key_alias(key)
    blob = (ctypes.c_ubyte * len(key.encode())).from_buffer_copy(key.encode())
    for name in (alias, "last"):
        cred = _Credential(type=1, target=_target(profile, name), size=len(blob),
                           blob=blob, persist=2)   # generic, local machine
        if not vault.CredWriteW(ctypes.byref(cred), 0):
            raise ctypes.WinError(ctypes.get_last_error())
    return alias


def valid_id(value: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value))


def _post(path: str, payload: dict, key: str) -> bytes:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", key):
        raise DesignError(_("Check your API key."))
    req = urllib.request.Request(BASE + path, json.dumps(payload).encode(),
                                 {"Content-Type": "application/json"})
    # urllib never forwards an unredirected header, even to another HTTPS host.
    req.add_unredirected_header("xi-api-key", key)
    try:
        with net.urlopen(req, timeout=30, feature="voice_servers") as response:
            raw = response.read(MAX_RESPONSE + 1)
    except net.FeatureOff as exc:
        raise DesignError(str(exc)) from None
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise DesignError(_("Check your API key.")) from None
        raise DesignError(f"{PROVIDER} · HTTP {exc.code}") from None
    except OSError:
        raise DesignError(_("Couldn't connect to {name}.", name=PROVIDER)) from None
    if not raw or len(raw) > MAX_RESPONSE:
        raise DesignError(_("Couldn't load the voice."))
    return raw


@dataclass(frozen=True)
class Preview:
    id: str
    audio: tuple


def previews(description: str, key: str) -> list[Preview]:
    from soundboard.speech.customvoices import decode

    raw = _post("/v1/text-to-voice/design", {
        "voice_description": CONTEXT + description,
        "auto_generate_text": True,
        "should_enhance": True,
    }, key)
    try:
        result = []
        for item in json.loads(raw)["previews"][:3]:
            voice_id = item["generated_voice_id"]
            if not valid_id(voice_id):
                raise ValueError("invalid preview ID")
            audio = decode(base64.b64decode(item["audio_base_64"], validate=True))
            if not len(audio[0]):
                raise ValueError("empty preview")
            result.append(Preview(voice_id, audio))
        if result:
            return result
    except (KeyError, TypeError, ValueError, RuntimeError):
        pass
    raise DesignError(_("Couldn't load the voice."))


def create(name: str, description: str, preview: Preview, key: str) -> str:
    raw = _post("/v1/text-to-voice", {
        "voice_name": name, "voice_description": CONTEXT + description,
        "generated_voice_id": preview.id,
    }, key)
    try:
        voice_id = json.loads(raw)["voice_id"]
        if valid_id(voice_id):
            return voice_id
    except (KeyError, TypeError, ValueError):
        pass
    raise DesignError(_("Couldn't load the voice."))


def speak(voice_id: str, text: str, speed: float, key: str) -> bytes:
    if not valid_id(voice_id):
        raise DesignError(_("Couldn't load the voice."))
    return _post(f"/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128", {
        "text": text, "model_id": "eleven_multilingual_v2",
        "voice_settings": {"speed": round(max(0.7, min(1.2, speed)), 3)},
    }, key)
