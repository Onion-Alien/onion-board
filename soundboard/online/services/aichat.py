"""Ask an AI chat service the user has a key for for one JSON answer.

Each service is one small adapter (`Service`): where to send the question, how to put
the key on it, and where the answer is in what comes back. The rest of the app only
calls `ask()` and stays the same whichever service is picked. Keys are kept in Windows
Credential Manager, one per service (`read_key` / `remember_key`), never in settings.
"""
from __future__ import annotations

import ctypes
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.network import net

FEATURE = "voice_servers"     # the switch in Settings → Privacy that turns it off
TIMEOUT_S = 60
AGAIN_S = 2                   # a busy service or a dropped connection: asked once more
MAX_RESPONSE = 1024 * 1024
KEY_RE = re.compile(r"[\x21-\x7e]{8,512}")   # printable, no spaces: never a header break


class AskError(RuntimeError):
    expected = True

    def __init__(self, message: str, *, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Service:
    id: str
    name: str                          # shown in the dropdown, never translated
    url: str
    headers: Callable[[str], dict]     # the key -> the headers that carry it
    body: Callable[[str, str, dict], dict]   # (system, question, schema) -> request
    answer: Callable[[Any], str]       # the reply's JSON -> the answer's text
    keys: str                          # the service's page where you make a key
    starts: tuple[str, ...]            # what its keys begin with


def _chat_body(model: str) -> Callable[[str, str, dict], dict]:
    def body(system: str, question: str, schema: dict) -> dict:
        return {"model": model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": question}],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "answer", "strict": True, "schema": schema}}}
    return body


def _chat_answer(reply) -> str:
    return reply["choices"][0]["message"]["content"]


def _claude_body(system: str, question: str, schema: dict) -> dict:
    return {"model": "claude-opus-5-5", "max_tokens": 8000, "system": system,
            "messages": [{"role": "user", "content": question}],
            "output_config": {"effort": "low",
                              "format": {"type": "json_schema", "schema": schema}}}


def _claude_answer(reply) -> str:
    if reply.get("stop_reason") == "refusal":
        raise ValueError("refused")
    return "".join(b["text"] for b in reply["content"] if b.get("type") == "text")


def _gemini_body(system: str, question: str, schema: dict) -> dict:
    return {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": question}]}],
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": _no_extras(schema)}}


def _gemini_answer(reply) -> str:
    return "".join(p.get("text", "") for p in reply["candidates"][0]["content"]["parts"])


def _no_extras(schema):
    """Gemini's schemas have no `additionalProperties`: the same schema without it."""
    if isinstance(schema, dict):
        return {k: _no_extras(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_no_extras(v) for v in schema]
    return schema


# Gemini first: the one with free keys, so it's what somebody without any key starts on
SERVICES: tuple[Service, ...] = (
    Service("gemini", "Google Gemini",
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.8-flash:generateContent",
            lambda key: {"x-goog-api-key": key}, _gemini_body, _gemini_answer,
            "https://aistudio.google.com/apikey", ("AIza", "AQ.")),
    Service("openai", "OpenAI", "https://api.openai.com/v1/chat/completions",
            lambda key: {"Authorization": f"Bearer {key}"},
            _chat_body("gpt-6.1-terra"), _chat_answer,
            "https://platform.openai.com/api-keys", ("sk-",)),
    Service("anthropic", "Anthropic (Claude)", "https://api.anthropic.com/v1/messages",
            lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
            _claude_body, _claude_answer,
            "https://platform.claude.com/keys/api-keys", ("sk-ant-",)),
    Service("openrouter", "OpenRouter", "https://openrouter.ai/api/v1/chat/completions",
            lambda key: {"Authorization": f"Bearer {key}"},
            _chat_body("openrouter/auto"), _chat_answer,
            "https://openrouter.ai/settings/keys", ("sk-or-",)),
)
BY_ID = {s.id: s for s in SERVICES}
WHOLE_KEY = 20   # characters: shorter is one still being typed ("sk-" may become "sk-ant-")


def clean_key(text: str) -> str:
    """A pasted key without what gets copied along with it: spaces, quotes, "Bearer"."""
    text = "".join(c for c in text if c.isprintable()).strip(" \t\"'`“”‘’,;")
    return re.sub(r"^bearer\s+", "", text, flags=re.IGNORECASE)


def service_of(key: str) -> str:
    """The id of the service `key` is for, by how it starts ("" when that doesn't say)."""
    if len(key) < WHOLE_KEY:
        return ""
    fits = [(len(start), s.id) for s in SERVICES for start in s.starts if key.startswith(start)]
    return max(fits)[1] if fits else ""   # the longest: "sk-ant-…" is also an "sk-…"


MAX_REASON = 300   # characters of the service's own error text shown to the user


def _service_reason(exc: urllib.error.HTTPError, key: str) -> str:
    """The service's own words for why it refused ("You have no credits remaining..."),
    one tidy line, or "" when the reply has none. All four services put it in
    {"error": {"message": ...}} (Gemini sometimes inside a list)."""
    try:
        data = json.loads(exc.read(64 * 1024) or b"null")
        reply: Any = data[0] if isinstance(data, list) and data else data
        message = reply["error"]["message"]
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return ""
    if not isinstance(message, str):
        return ""
    message = " ".join(message.replace(key, "…").split())   # never echo the key back
    if len(message) > MAX_REASON:
        message = message[:MAX_REASON - 1].rstrip() + "…"
    return message


def _timed_out(exc: OSError) -> bool:
    return isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None),
                                                       TimeoutError)


def _send(req: urllib.request.Request) -> bytes:
    """The service's reply. One that's overloaded for a moment (a 5xx: the free Gemini
    often is) or a connection that dropped is asked once more; a question that already
    waited TIMEOUT_S isn't. Raises what net.urlopen does."""
    for again in (True, False):
        try:
            with net.urlopen(req, timeout=TIMEOUT_S, feature=FEATURE) as response:
                return response.read(MAX_RESPONSE + 1)
        except net.FeatureOff:
            raise
        except urllib.error.HTTPError as exc:
            if not again or not 500 <= exc.code < 600:
                raise
            exc.close()
        except OSError as exc:
            if not again or _timed_out(exc):
                raise
        time.sleep(AGAIN_S)
    raise AssertionError("unreachable")


def ask(service: str, key: str, system: str, question: str, schema: dict) -> dict:
    """One question to `service` with the user's `key`; the answer, which must be one
    JSON object (nothing around it). Raises AskError with a message for the user."""
    s = BY_ID.get(service)
    if s is None:
        raise AskError(_("Couldn't connect to {name}.", name=service), kind="error")
    if not KEY_RE.fullmatch(key):
        raise AskError(_("Check your API key."), kind="auth")
    req = urllib.request.Request(s.url, json.dumps(s.body(system, question, schema)).encode(),
                                 {"Content-Type": "application/json"})
    for name, value in s.headers(key).items():
        # never forwarded on a redirect, even to another HTTPS host
        req.add_unredirected_header(name, value)
    try:
        raw = _send(req)
    except net.FeatureOff as exc:
        raise AskError(str(exc), kind="offline") from None
    except urllib.error.HTTPError as exc:
        reason = _service_reason(exc, key)
        # (Gemini answers a key it doesn't know with a 400)
        if exc.code in (401, 403) or (exc.code == 400 and "api key" in reason.lower()):
            text = _("Check your API key.")
            raise AskError(f"{text} {s.name}: {reason}" if reason else text,
                           kind="auth") from None
        kind = "429" if exc.code == 429 else "5xx" if 500 <= exc.code < 600 else "http"
        usage.failed("voice-describe", s.id, f"http-{exc.code}")
        raise AskError(f"{s.name} · HTTP {exc.code}" + (f": {reason}" if reason else ""),
                       kind=kind) from None
    except OSError as exc:
        usage.failed("voice-describe", s.id, *usage.error_detail(exc))
        raise AskError(_("The connection timed out. Check your internet and try again.")
                       if _timed_out(exc) else
                       _("Couldn't connect to {name}.", name=s.name),
                       kind="network") from None
    try:
        if len(raw) > MAX_RESPONSE:
            raise ValueError("too big")
        answer = json.loads(s.answer(json.loads(raw)))
        if isinstance(answer, dict):
            return answer
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        pass
    raise AskError(_("{name} sent an answer the app can't read. Try again.", name=s.name),
                   kind="bad-reply")


# ------------------------------------------------------------------ keys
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


def _target(service: str) -> str:
    if service not in BY_ID:
        raise ValueError("unknown service")
    return f"OnionBoard/AI/{service}"


def read_key(service: str) -> str:
    """The key saved for `service` ("" if none). OSError off Windows."""
    vault = _vault()
    cred = ctypes.POINTER(_Credential)()
    if not vault.CredReadW(_target(service), 1, 0, ctypes.byref(cred)):
        if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
            return ""
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(cred.contents.blob, cred.contents.size).decode()
    finally:
        vault.CredFree(cred)


def remember_key(service: str, key: str):
    """Keep `key` for `service` (replacing the one before)."""
    vault = _vault()
    data = key.encode()
    blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    cred = _Credential(type=1, target=_target(service), size=len(data), blob=blob,
                       persist=2)   # generic, this PC's user only
    if not vault.CredWriteW(ctypes.byref(cred), 0):
        raise ctypes.WinError(ctypes.get_last_error())
