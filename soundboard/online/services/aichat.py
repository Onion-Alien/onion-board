"""Ask an AI chat service the user has a key for for one JSON answer.

Each service is one small adapter (`Service`): where to send the question, how to put
the key on it, and where the answer is in what comes back. The rest of the app only
calls `ask()` and stays the same whichever service is picked. Keys are kept in Windows
Credential Manager, one per service (`read_key` / `remember_key`), never in settings.
"""
from __future__ import annotations

import ctypes
import json
import random
import re
import sys
import threading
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
WAITS_S = (2, 4, 8)           # a busy service: asked again after each of these
PATIENCE_S = 30               # but no new wait past this long since the first try
MAX_RESPONSE = 1024 * 1024
KEY_RE = re.compile(r"[\x21-\x7e]{8,512}")   # printable, no spaces: never a header break


class AskError(RuntimeError):
    expected = True

    def __init__(self, message: str, *, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


class Stopped(AskError):
    """The user pressed Cancel: nobody waits for the answer, and nothing is counted."""

    def __init__(self):
        super().__init__("stopped", kind="stopped")


class _Refusal(Exception):
    """A model's final web error: its status and the reply's JSON (None without any)."""

    def __init__(self, code: int, reply: Any):
        super().__init__(code)
        self.code, self.reply = code, reply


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
    # the request in the service's older form, for when it refuses `body`'s
    older_body: Callable[[str, str, dict], dict] | None = None
    lighter_url: str = ""   # a lighter model that takes the same, for when `url`'s stays busy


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
            # (an enum: "application/json" here is a 400)
            "generationConfig": {"responseFormat": {"text": {
                "mimeType": "APPLICATION_JSON", "schema": schema}}}}


def _gemini_older_body(system: str, question: str, schema: dict) -> dict:
    """The same with the fields `responseFormat` took over from: deprecated, still taken."""
    return {**_gemini_body(system, question, schema),
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseSchema": _no_extras(schema)}}


def _no_extras(schema):
    """`responseSchema` has no `additionalProperties`: the same schema without it."""
    if isinstance(schema, dict):
        return {k: _no_extras(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_no_extras(v) for v in schema]
    return schema


def _gemini_answer(reply) -> str:
    return "".join(p.get("text", "") for p in reply["candidates"][0]["content"]["parts"])


# Gemini first: the one with free keys, so it's what somebody without any key starts on
SERVICES: tuple[Service, ...] = (
    Service("gemini", "Google Gemini",
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.8-flash:generateContent",
            lambda key: {"x-goog-api-key": key}, _gemini_body, _gemini_answer,
            "https://aistudio.google.com/apikey", ("AIza", "AQ."), _gemini_older_body,
            # (also free, and less asked for)
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.5-flash-lite:generateContent"),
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


# a whole key inside other text: `OPENAI_API_KEY=sk-…`, "my key: AIza…"
# (up to a space, a quote or the like: one with characters we don't know is left alone)
_KEY_IN_TEXT = re.compile(r"""(?<![\w-])(?:AIza|AQ\.|sk-)[\w.-]{17,}(?=[\s"'`”’,;)}\]]|$)""",
                          re.ASCII)


def clean_key(text: str) -> str:
    """A pasted key without what gets copied along with it: spaces, quotes, "Bearer",
    its name in a settings file, words around it."""
    text = "".join(c for c in text if c.isprintable()).strip(" \t\"'`“”‘’,;")
    text = re.sub(r"^bearer\s+", "", text, flags=re.IGNORECASE)
    found = _KEY_IN_TEXT.findall(text)
    return found[0] if len(found) == 1 else text


def service_of(key: str) -> str:
    """The id of the service `key` is for, by how it starts ("" when that doesn't say)."""
    if len(key) < WHOLE_KEY:
        return ""
    fits = [(len(start), s.id) for s in SERVICES for start in s.starts if key.startswith(start)]
    return max(fits)[1] if fits else ""   # the longest: "sk-ant-…" is also an "sk-…"


MAX_REASON = 300   # characters of the service's own error text shown to the user


def _service_reason(reply: Any, key: str) -> str:
    """The service's own words for why it refused ("You have no credits remaining..."),
    one tidy line, or "" when the reply has none. All four services put it in
    {"error": {"message": ...}} (Gemini sometimes inside a list)."""
    try:
        reply = reply[0] if isinstance(reply, list) and reply else reply
        message = reply["error"]["message"]
    except (KeyError, IndexError, TypeError):
        return ""
    if not isinstance(message, str):
        return ""
    message = " ".join(message.replace(key, "…").split())   # never echo the key back
    if len(message) > MAX_REASON:
        message = message[:MAX_REASON - 1].rstrip() + "…"
    return message


def _about_the_key(code: int, reason: str) -> bool:
    """Whether the service refused the key itself. Gemini answers a key it doesn't know
    with a 400. A 403 is about something else (the country, billing, a service that isn't
    switched on), except Gemini's for a key somebody found online ("reported as leaked")."""
    reason = reason.lower()
    return (code == 401 or (code == 400 and "api key" in reason)
            or (code == 403 and "leaked" in reason))


# the services' own words for "no credit left" and "your spending limit is reached"
_NO_CREDIT_CODES = frozenset({
    "insufficient_quota", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded",                            # OpenAI, with a 429
    "billing_error", "enforced_spend_limit_reached"})               # Anthropic
# Anthropic says both with the 400 of a wrong request and no code: only its text tells
_NO_CREDIT_TEXT = ("credit balance is too low", "reached your specified")


def _no_credit(code: int, reason: str, reply: Any) -> bool:
    """Whether the service refused because the account has nothing left to pay with."""
    if code == 402:   # (OpenRouter, Gemini's prepaid credit, Anthropic's billing trouble)
        return True
    reply = reply[0] if isinstance(reply, list) and reply else reply
    error = reply.get("error") if isinstance(reply, dict) else None
    if code not in (400, 429) or not isinstance(error, dict):
        return False
    details = error.get("details")
    said = (error.get("code"), error.get("type"),
            details.get("error_code") if isinstance(details, dict) else None)
    return (any(isinstance(w, str) and w in _NO_CREDIT_CODES for w in said)
            or (code == 400 and any(w in reason.lower() for w in _NO_CREDIT_TEXT)))


def _wrong_request(key: str, code: int, reply: Any) -> bool:
    """Whether a refusal can be about the request's form: a 400 that isn't about the key
    or the credit."""
    reason = _service_reason(reply, key)
    return (code == 400 and not _about_the_key(code, reason)
            and not _no_credit(code, reason, reply))


def _refused(s: Service, key: str, code: int, reply: Any) -> AskError:
    """The error for the user when `s` answered with the web status `code`, counted by
    service, status and `no-credit` for an account without any or, for a refused key,
    whether it starts like that service's keys (`key`) or not (`not-a-key`): never the key
    or the service's words."""
    reason = _service_reason(reply, key)
    if _no_credit(code, reason, reply):
        usage.failed("voice-describe", s.id, f"http-{code}", "no-credit")
        text = _("Your {name} account is out of credit or has reached its spending limit. "
                 "Check the billing page on its website, then try again.", name=s.name)
        return AskError(f"{text} {s.name}: {reason}" if reason else text, kind="no-credit")
    if _about_the_key(code, reason):
        ours = key.startswith(s.starts)
        usage.failed("voice-describe", s.id, f"http-{code}", "key" if ours else "not-a-key")
        text = _not_a_key() if not ours else _("Check your API key.")
        if ours and s.id == "gemini" and code == 401:   # (Google's own docs say so)
            text = _("Check your API key. One you just made can take a minute to start "
                     "working.")
        return AskError(f"{text} {s.name}: {reason}" if reason else text, kind="auth")
    usage.failed("voice-describe", s.id, f"http-{code}")
    if code == 403:
        text = _("{name} doesn't allow this. It may not work in your country, or your "
                 "account there may need billing.", name=s.name)
        return AskError(f"{text} {s.name}: {reason}" if reason else text, kind="403")
    if code in (503, 529):   # (529: Anthropic's)
        return AskError(_("{name} is busy right now. Try again in a few minutes, or pick "
                          "another AI service above.", name=s.name), kind="5xx")
    kind = "429" if code == 429 else "5xx" if 500 <= code < 600 else "http"
    return AskError(f"{s.name} · HTTP {code}" + (f": {reason}" if reason else ""), kind=kind)


def _not_a_key() -> str:
    return _("That doesn't look like an API key. Your password or chat login won't work "
             "here: press “Get a key” to make one.")


def _timed_out(exc: OSError) -> bool:
    return isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None),
                                                       TimeoutError)


def _check(stop: threading.Event | None):
    if stop is not None and stop.is_set():
        raise Stopped()


def _send(req: urllib.request.Request, waits: tuple[float, ...] = (),
          trying: Callable[[], None] | None = None,
          stop: threading.Event | None = None) -> bytes:
    """The service's reply. One that's overloaded for a moment (a 5xx: the free Gemini
    often is) is asked again after each of `waits`, within PATIENCE_S, telling `trying`;
    a connection that dropped is asked once more; a question that already waited TIMEOUT_S
    isn't. An answer that came after a busy one is counted (`voice-describe-waited`).
    Raises what net.urlopen does, or Stopped once `stop` is set."""
    give_up = time.monotonic() + PATIENCE_S
    left, busy, dropped = list(waits), False, False
    while True:
        _check(stop)
        try:
            with net.urlopen(req, timeout=TIMEOUT_S, feature=FEATURE) as response:
                raw = response.read(MAX_RESPONSE + 1)
            _check(stop)
            if busy:
                usage.used("voice-describe-waited")
            return raw
        except net.FeatureOff:
            raise
        except urllib.error.HTTPError as exc:
            _check(stop)
            if (not left or not 500 <= exc.code < 600
                    or time.monotonic() + left[0] > give_up):
                raise
            exc.close()
            busy, wait = True, left.pop(0)
            if trying is not None:
                trying()
        except OSError as exc:
            _check(stop)
            if dropped or not waits or _timed_out(exc):
                raise
            dropped, wait = True, waits[0]
        # (a little more or less each time, so everybody turned away isn't back at once)
        wait *= random.uniform(0.8, 1.2)
        if stop is None:
            time.sleep(wait)
        else:
            stop.wait(wait)


def _request(s: Service, url: str, key: str, body: dict) -> urllib.request.Request:
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    for name, value in s.headers(key).items():
        # never forwarded on a redirect, even to another HTTPS host
        req.add_unredirected_header(name, value)
    return req


def _error_reply(exc: urllib.error.HTTPError) -> Any:
    try:
        return json.loads(exc.read(64 * 1024) or b"null")
    except (OSError, ValueError, AttributeError):   # (a web page, or nothing at all)
        return None


def _send_either(s: Service, url: str, key: str, bodies: tuple[dict, ...],
                 waits: tuple[float, ...], trying: Callable[[], None] | None,
                 stop: threading.Event | None) -> bytes:
    """The reply of the model at `url`. One that refuses the request itself is asked once
    more in the service's older form, if it has one (`bodies`); that one being taken is
    counted (`voice-describe-older`). Raises _Refusal."""
    for i, body in enumerate(bodies):
        try:
            raw = _send(_request(s, url, key, body), waits, trying, stop)
        except urllib.error.HTTPError as exc:
            reply = _error_reply(exc)
            if i + 1 < len(bodies) and _wrong_request(key, exc.code, reply):
                continue
            raise _Refusal(exc.code, reply) from None
        if i:
            usage.used("voice-describe-older")
        return raw
    raise AssertionError("unreachable")


def _send_any(s: Service, key: str, system: str, question: str, schema: dict,
              trying: Callable[[], None] | None, stop: threading.Event | None) -> bytes:
    """The service's reply. When its model stays busy, its lighter one is asked once, if
    it has one, and answering is counted (`voice-describe-lighter`): the same service and
    key, never another company's."""
    bodies = tuple(form(system, question, schema)
                   for form in (s.body, s.older_body) if form is not None)
    try:
        return _send_either(s, s.url, key, bodies, WAITS_S, trying, stop)
    except _Refusal as exc:
        busy = exc
    if s.lighter_url and 500 <= busy.code < 600:
        try:
            raw = _send_either(s, s.lighter_url, key, bodies, (), trying, stop)
            usage.used("voice-describe-lighter")
            return raw
        except _Refusal as exc:
            # what's wrong with the key or the account is worth more than "busy"
            reason = _service_reason(exc.reply, key)
            if (exc.code == 403 or _about_the_key(exc.code, reason)
                    or _no_credit(exc.code, reason, exc.reply)):
                busy = exc
        except OSError as exc:
            if not _timed_out(exc):
                raise
    raise _refused(s, key, busy.code, busy.reply)


def ask(service: str, key: str, system: str, question: str, schema: dict,
        trying: Callable[[], None] | None = None,
        stop: threading.Event | None = None) -> dict:
    """One question to `service` with the user's `key`; the answer, which must be one
    JSON object (nothing around it). Raises AskError with a message for the user.
    `trying` is called each time the service says it's busy and will be asked again;
    setting `stop` ends it (Stopped)."""
    s = BY_ID.get(service)
    if s is None:
        raise AskError(_("Couldn't connect to {name}.", name=service), kind="error")
    if not KEY_RE.fullmatch(key):
        usage.failed("voice-describe", s.id, "key-not-sent")
        raise AskError(_not_a_key(), kind="key-not-sent")
    try:
        raw = _send_any(s, key, system, question, schema, trying, stop)
    except net.FeatureOff as exc:
        raise AskError(str(exc), kind="offline") from None
    except OSError as exc:
        usage.failed("voice-describe", s.id, *(["timed-out"] if _timed_out(exc) else
                                               usage.error_detail(exc)))
        raise AskError(_("The connection timed out. Check your internet and try again.")
                       if _timed_out(exc) else
                       _("Couldn't connect to {name}.", name=s.name),
                       kind="network") from None
    try:
        if len(raw) > MAX_RESPONSE:
            raise ValueError("too big")
        reply = json.loads(raw)
        # (OpenRouter can put an error of the model it picked in a 200)
        error = reply.get("error") if isinstance(reply, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, int) and 400 <= code < 600:
            raise _refused(s, key, code, reply)
        answer = json.loads(s.answer(reply))
        if isinstance(answer, dict):
            return answer
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        pass
    usage.failed("voice-describe", s.id, "bad-reply")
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
