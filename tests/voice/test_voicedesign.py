"""Voice → AI: a description goes to the AI service the user picked (each service's
reply mocked), and what comes back goes on as the voice changer's own mix."""
import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

from soundboard.core.reports import usage
from soundboard.online.services import aichat
from soundboard.features.voice.effects import describe
from engine.dsp.voicefx import layers
from soundboard.features.voice.effects.voicedesigndialog import VoiceDesignDialog
from tests.conftest import process_events
from test_voicepanel import panel as voice_panel_fixture  # noqa: F401

KEY = "k" * 24   # (a stand-in, not a real key)
KEYS = {"gemini": "AIza" + "k" * 35, "openai": "sk-proj-" + "k" * 40,
        "anthropic": "sk-ant-api03-" + "k" * 90, "openrouter": "sk-or-v1-" + "k" * 64}
NOT_A_KEY = "That doesn't look like an API key"
SUMMARY = "An old sea dog. Lower pitch and a little room."
ANSWER = {"summary": SUMMARY, "effects": [
    {"type": "pitch", "settings": [{"name": "semitones", "value": -5},
                                   {"name": "natural", "value": 1}]},
    {"type": "reverb", "settings": [{"name": "mix", "value": 0.2}]},
]}


def reply(service: str, answer) -> bytes:
    """`answer` (the JSON text) wrapped the way `service` sends it back."""
    text = answer if isinstance(answer, str) else json.dumps(answer)
    if service == "anthropic":
        body = {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": ""},
                                                       {"type": "text", "text": text}]}
    elif service == "gemini":
        body = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    else:
        body = {"choices": [{"message": {"content": text}}]}
    return json.dumps(body).encode()


def fake_service(monkeypatch, answer=ANSWER, fail=None, fail_body=b""):
    sent = []

    def urlopen(request, *, timeout, feature):
        assert feature == "voice_servers" and timeout > 0
        sent.append(request)
        if fail:
            raise HTTPError(request.full_url, fail, "", {}, io.BytesIO(fail_body))
        service = next(s.id for s in aichat.SERVICES if s.url == request.full_url)
        return io.BytesIO(reply(service, answer))

    monkeypatch.setattr(aichat.net, "urlopen", urlopen)
    return sent


KEY_HEADERS = {"openai": ("Authorization", f"Bearer {KEY}"),
               "anthropic": ("X-api-key", KEY),
               "gemini": ("X-goog-api-key", KEY),
               "openrouter": ("Authorization", f"Bearer {KEY}")}


@pytest.mark.parametrize("service", [s.id for s in aichat.SERVICES])
def test_each_service_makes_the_same_mix(service, monkeypatch):
    sent = fake_service(monkeypatch)
    mix, said = describe.make("  a  deep old\npirate ", service, KEY)
    assert said == SUMMARY
    assert mix == {"pitch": {"on": True, "semitones": -5.0, "natural": 1.0},
                   "reverb": {"on": True, "mix": 0.2},
                   layers.KEY: {"order": ["pitch", "reverb"]}}
    (req,) = sent
    assert req.full_url == aichat.BY_ID[service].url
    name, value = KEY_HEADERS[service]
    assert req.get_header(name) == value
    assert name not in req.headers   # never sent on to a redirect
    body = json.loads(req.data)
    text = json.dumps(body)
    assert "a deep old pirate" in text and KEY not in text
    assert "summary" in text and "English" in text   # asked for, in the app's language
    if service == "anthropic":
        assert body["output_config"]["format"]["type"] == "json_schema"
    if service in ("openai", "openrouter"):
        assert body["response_format"]["json_schema"]["strict"] is True


def test_a_reply_only_picks_effects_and_moves_sliders():
    effects = describe.usable()
    assert "backdrop" not in effects and "cat" not in effects   # on top / a download
    assert "voice_output" not in effects
    mix = describe.read({"effects": [
        {"type": "nope", "settings": []},                                  # not ours
        {"type": "pitch", "settings": [{"name": "semitones", "value": 99},  # kept in range
                                       {"name": "rm -rf", "value": 1},
                                       {"name": "mix", "value": True},
                                       {"name": "size", "value": "big"}]},
        {"type": "pitch", "settings": [{"name": "semitones", "value": 3}]},  # once only
        {"type": "compressor", "settings": [{"name": "boost", "value": 24}]},  # capped
        {"type": "backdrop", "settings": [{"name": "rain", "value": 1}]},
        "junk",
    ]}, effects)
    assert mix == {"pitch": {"on": True, "semitones": 24.0},
                   "compressor": {"on": True, "boost": 9},
                   layers.KEY: {"order": ["pitch", "compressor"]}}
    assert describe.read({"effects": "x"}, effects) == {}
    assert describe.read([], effects) == {}


def test_the_summary_is_one_short_plain_line():
    assert describe.summary({"summary": "  Deep\n\x1b[31mpirate.\t  Added pitch. "}) \
        == "Deep [31mpirate. Added pitch."
    long = describe.summary({"summary": "word " * 200})
    assert len(long) == describe.SUMMARY_LIMIT and long.endswith("\u2026")
    assert describe.summary({"summary": 5}) == describe.summary({}) == ""


@pytest.mark.parametrize("answer", ['```json\n{"effects": []}\n```', "[]",
                                    '{"effects": [{"type": "nope"}]}'])
def test_an_answer_it_cannot_use_says_so(answer, monkeypatch):
    fake_service(monkeypatch, answer)
    with pytest.raises(aichat.AskError):
        describe.make("pirate", "openai", KEY)


def test_bad_keys_and_errors(monkeypatch):
    fake_service(monkeypatch, fail=401)
    with pytest.raises(aichat.AskError, match="Check your API key"):
        describe.make("pirate", "gemini", KEYS["gemini"])
    fake_service(monkeypatch, fail=500)
    with pytest.raises(aichat.AskError, match="HTTP 500"):
        describe.make("pirate", "gemini", KEY)
    sent = fake_service(monkeypatch)
    for bad in ("short", f"{KEY}\r\nX-Evil: 1", "has space key value"):
        with pytest.raises(aichat.AskError, match=NOT_A_KEY) as err:
            describe.make("pirate", "openai", bad)
        assert err.value.kind == "key-not-sent"
    assert not sent


def test_gemini_says_a_wrong_key_with_a_400(monkeypatch):
    said = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}
    fake_service(monkeypatch, fail=400, fail_body=json.dumps(said).encode())
    with pytest.raises(aichat.AskError, match="Check your API key") as err:
        describe.make("pirate", "gemini", KEYS["gemini"])
    assert err.value.kind == "auth"


def refusal(monkeypatch, service, code, body, key=None):
    """(what the user reads, its kind, what was counted) when `service` answers so."""
    counted = []
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    fake_service(monkeypatch, fail=code, fail_body=json.dumps(body).encode())
    with pytest.raises(aichat.AskError) as err:
        describe.make("pirate", service, key or KEYS[service])
    return str(err.value), err.value.kind, counted


# what each service really answers to a made-up key (asked 2026-12-26)
WRONG_KEY = [
    ("gemini", 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message":
                               "API key not valid. Please pass a valid API key."}}),
    ("gemini", 401, {"error": {"code": 401, "status": "UNAUTHENTICATED", "message":
                               "API key not valid. Please pass a valid API key."}}),
    ("openai", 401, {"error": {"code": "invalid_api_key", "message":
                               "Incorrect API key provided: sk-proj-****0000."}}),
    ("anthropic", 401, {"type": "error", "error": {"type": "authentication_error",
                                                   "message": "invalid x-api-key"}}),
    ("openrouter", 401, {"error": {"message": "User not found.", "code": 401}})]


@pytest.mark.parametrize("service, code, body", WRONG_KEY)
def test_a_refused_key_is_counted_by_service_status_and_shape(monkeypatch, service, code, body):
    text, kind, counted = refusal(monkeypatch, service, code, body)
    assert text.startswith("Check your API key.") and kind == "auth"
    assert counted == [("voice-describe", service, f"http-{code}", "key")]
    text, kind, counted = refusal(monkeypatch, service, code, body, key="hunter2hunter2")
    assert text.startswith(NOT_A_KEY) and "password" in text and kind == "auth"
    assert counted == [("voice-describe", service, f"http-{code}", "not-a-key")]


def test_a_new_gemini_key_is_told_to_wait_a_minute(monkeypatch):
    """Google's docs: a key made a moment ago answers 401 for up to a minute."""
    new = "AQ." + "k" * 50
    assert "take a minute" in refusal(monkeypatch, "gemini", 401, WRONG_KEY[1][2], new)[0]
    assert "minute" not in refusal(monkeypatch, "gemini", 400, WRONG_KEY[0][2])[0]
    assert "minute" not in refusal(monkeypatch, "openai", 401, WRONG_KEY[2][2])[0]


@pytest.mark.parametrize("service, said", [
    ("openai", "Country, region, or territory not supported"),
    ("gemini", "Your project has been denied access"),
    ("gemini", "Generative Language API has not been used in project 1 or it is disabled."),
    ("anthropic", "Your API key does not have permission to use the specified resource."),
    ("openrouter", "Key limit exceeded")])
def test_a_403_that_isnt_about_the_key_doesnt_blame_it(monkeypatch, service, said):
    text, kind, counted = refusal(monkeypatch, service, 403, {"error": {"message": said}})
    assert "Check your API key" not in text and NOT_A_KEY not in text
    assert "country" in text and said in text and kind == "403"
    assert counted == [("voice-describe", service, "http-403")]


def test_a_403_about_a_leaked_key_does(monkeypatch):
    said = "Your API key was reported as leaked. Please use another API key."
    text, kind, counted = refusal(monkeypatch, "gemini", 403, {"error": {"message": said}})
    assert text.startswith("Check your API key.") and kind == "auth"
    assert counted == [("voice-describe", "gemini", "http-403", "key")]


NO_CREDIT = [
    ("anthropic", 400, {"type": "error", "error": {"type": "invalid_request_error", "message":
     "Your credit balance is too low to access the Anthropic API. Please go to Plans & "
     "Billing to upgrade or purchase credits."}}),
    ("anthropic", 400, {"type": "error", "error": {"type": "invalid_request_error", "message":
     "You have reached your specified API usage limits."}}),
    ("anthropic", 402, {"type": "error", "error": {"type": "billing_error", "message": "x"}}),
    ("anthropic", 429, {"type": "error", "error": {
        "type": "rate_limit_error", "message": "You have reached your API usage limits: ...",
        "details": {"error_code": "enforced_spend_limit_reached"}}}),
    ("openai", 429, {"error": {"type": "insufficient_quota", "code": "credit_balance_exhausted",
                               "message": "x"}}),
    ("openai", 429, {"error": {"code": "project_spend_limit_exceeded", "message": "x"}}),
    ("openrouter", 402, {"error": {"code": 402, "message": "Insufficient credits"}}),
    ("gemini", 402, {"error": {"code": 402, "message":
                               "Your Prepay credit balance is depleted."}})]


@pytest.mark.parametrize("service, code, body", NO_CREDIT)
def test_no_credit_says_so_and_is_counted_apart(monkeypatch, service, code, body):
    text, kind, counted = refusal(monkeypatch, service, code, body)
    name = aichat.BY_ID[service].name
    assert text.startswith(f"Your {name} account is out of credit") and "HTTP" not in text
    assert text.endswith(body["error"]["message"]) and kind == "no-credit"
    assert counted == [("voice-describe", service, f"http-{code}", "no-credit")]


@pytest.mark.parametrize("service, code, error", [
    ("anthropic", 400, {"type": "invalid_request_error", "message": "max_tokens: Field required"}),
    ("anthropic", 429, {"type": "rate_limit_error", "message": "Too many requests"}),
    ("openai", 429, {"type": "rate_limit_error", "code": "slow_down", "message": "Slow down"}),
    ("gemini", 429, {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"})])
def test_a_wrong_request_or_a_rate_limit_isnt_called_no_credit(monkeypatch, service, code, error):
    text, kind, counted = refusal(monkeypatch, service, code, {"error": error})
    assert "credit" not in text and f"HTTP {code}" in text and kind != "no-credit"
    assert counted == [("voice-describe", service, f"http-{code}")]


def plain_schema(schema):   # only words every service's strict schemas take
    assert set(schema) <= {"type", "properties", "required", "additionalProperties",
                           "items", "enum"}
    if schema["type"] == "object":
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for part in schema["properties"].values():
            plain_schema(part)
    elif schema["type"] == "array":
        plain_schema(schema["items"])


def test_the_anthropic_request_is_the_documented_one(monkeypatch):
    """Their structured outputs, effort and versioning pages: anything else is a 400."""
    sent = fake_service(monkeypatch)
    describe.make("pirate", "anthropic", KEYS["anthropic"])
    request, = sent
    assert request.get_header("Anthropic-version") == "2023-06-01"
    assert request.get_header("Content-type") == "application/json"
    body = json.loads(request.data)
    # nothing that model refuses: temperature, thinking switched off, a last assistant message
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert set(body["output_config"]) == {"effort", "format"}
    assert body["output_config"]["effort"] in ("low", "medium", "high", "xhigh", "max")
    assert set(body["output_config"]["format"]) == {"type", "schema"}
    plain_schema(body["output_config"]["format"]["schema"])


def test_the_gemini_request_is_the_documented_one(monkeypatch):
    """Their generateContent reference: `responseFormat` took over from `responseSchema`
    and `responseMimeType`, and its `mimeType` is an enum. Anything else is a 400."""
    sent = fake_service(monkeypatch)
    describe.make("pirate", "gemini", KEYS["gemini"])
    request, = sent
    assert "/v1beta/models/" in request.full_url
    assert request.full_url.endswith(":generateContent")
    assert request.get_header("Content-type") == "application/json"
    body = json.loads(request.data)
    assert set(body) == {"systemInstruction", "contents", "generationConfig"}
    assert [c["role"] for c in body["contents"]] == ["user"]
    assert set(body["generationConfig"]) == {"responseFormat"}
    assert set(body["generationConfig"]["responseFormat"]) == {"text"}
    text = body["generationConfig"]["responseFormat"]["text"]
    assert set(text) == {"mimeType", "schema"} and text["mimeType"] == "APPLICATION_JSON"
    plain_schema(text["schema"])


WRONG_FORM = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message":
              'Invalid JSON payload received. Unknown name "responseFormat"'}}


@pytest.fixture
def picky(monkeypatch):
    """A service that answers each question with the next of `replies`: (status, JSON) for
    a refusal, None for the right answer."""
    counted = []
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    monkeypatch.setattr(usage, "used", counted.append)

    def start(service, *replies):
        left, configs = list(replies), []

        def urlopen(request, *, timeout, feature):
            assert request.full_url == aichat.BY_ID[service].url
            name, _value = KEY_HEADERS[service]
            assert request.get_header(name).endswith(KEYS[service])
            configs.append(json.loads(request.data).get("generationConfig"))
            said = left.pop(0)
            if said:
                raise HTTPError(request.full_url, said[0], "", {},
                                io.BytesIO(json.dumps(said[1]).encode()))
            return io.BytesIO(reply(service, ANSWER))
        monkeypatch.setattr(aichat.net, "urlopen", urlopen)
        return configs, counted
    return start


def test_gemini_taking_the_request_is_asked_once(picky):
    configs, counted = picky("gemini", None)
    assert describe.make("pirate", "gemini", KEYS["gemini"])[1] == SUMMARY
    assert [set(c) for c in configs] == [{"responseFormat"}] and not counted


def test_gemini_refusing_the_request_is_asked_in_the_older_form(picky):
    configs, counted = picky("gemini", (400, WRONG_FORM), None)
    mix, said = describe.make("pirate", "gemini", KEYS["gemini"])
    assert said == SUMMARY and mix["pitch"]["semitones"] == -5.0
    new, old = configs
    assert set(new) == {"responseFormat"}
    assert set(old) == {"responseMimeType", "responseSchema"}
    assert old["responseMimeType"] == "application/json"
    assert "additionalProperties" not in json.dumps(old)
    assert old["responseSchema"]["properties"].keys() == \
        new["responseFormat"]["text"]["schema"]["properties"].keys()
    assert counted == ["voice-describe-older"] and counted[0] in usage.FEATURES


@pytest.mark.parametrize("code, body, kind, count", [
    (400, WRONG_FORM, "http", ("http-400",)),
    (429, {"error": {"code": 429, "message": "Quota exceeded"}}, "429", ("http-429",))])
def test_gemini_refusing_both_forms_says_why(picky, code, body, kind, count):
    configs, counted = picky("gemini", (400, WRONG_FORM), (code, body))
    with pytest.raises(aichat.AskError, match=f"HTTP {code}") as err:
        describe.make("pirate", "gemini", KEYS["gemini"])
    assert err.value.kind == kind and len(configs) == 2
    assert counted == [("voice-describe", "gemini", *count)]


@pytest.mark.parametrize("service, code, body, kind", [
    ("gemini", 400, {"error": {"message": "API key not valid. Please pass a valid API key."}},
     "auth"),
    ("gemini", 400, {"error": {"message": "Your credit balance is too low"}}, "no-credit"),
    ("gemini", 402, {"error": {"message": "Your Prepay credit balance is depleted."}},
     "no-credit"),
    ("gemini", 403, {"error": {"message": "Your project has been denied access"}}, "403"),
    ("gemini", 429, {"error": {"message": "Quota exceeded"}}, "429"),
    ("openai", 400, WRONG_FORM, "http"), ("anthropic", 400, WRONG_FORM, "http"),
    ("openrouter", 400, WRONG_FORM, "http")])
def test_any_other_refusal_isnt_asked_again(picky, service, code, body, kind):
    configs, counted = picky(service, (code, body))
    with pytest.raises(aichat.AskError) as err:
        describe.make("pirate", service, KEYS[service])
    assert err.value.kind == kind and len(configs) == 1
    assert "voice-describe-older" not in counted


def test_a_key_that_isnt_sent_and_a_timeout_are_counted_apart(monkeypatch):
    counted = []
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    sent = fake_service(monkeypatch)
    with pytest.raises(aichat.AskError):
        describe.make("pirate", "anthropic", "short")
    assert not sent and counted == [("voice-describe", "anthropic", "key-not-sent")]

    def slow(*a, **k):
        raise URLError(TimeoutError("timed out"))
    monkeypatch.setattr(aichat.net, "urlopen", slow)
    with pytest.raises(aichat.AskError):
        describe.make("pirate", "gemini", KEYS["gemini"])
    assert counted[1:] == [("voice-describe", "gemini", "timed-out")]


def test_the_counts_are_fixed_words_without_the_key(monkeypatch):
    """What really leaves the PC, through usage.failed() itself."""
    notes = []
    monkeypatch.setattr(usage, "_failed", set())
    monkeypatch.setattr(usage, "note", notes.append)
    typed = "hunter2hunter2"
    fake_service(monkeypatch, fail=401, fail_body=json.dumps(
        {"error": {"message": f"Incorrect API key provided: {typed}"}}).encode())
    for key in (typed, "tiny"):
        with pytest.raises(aichat.AskError):
            describe.make("my secret pirate", "openai", key)
    assert [n["attrs"]["detail"] for n in notes] == [
        ["openai", "http-401", "not-a-key"], ["openai", "key-not-sent"]]
    assert not any(w in str(notes) for w in (typed, "tiny", "pirate", "Incorrect"))


def test_an_error_inside_a_200_says_what_it_was(monkeypatch):
    body = {"error": {"code": 502, "message": "Provider returned error"}}
    monkeypatch.setattr(aichat.net, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(body).encode()))
    with pytest.raises(aichat.AskError, match="HTTP 502: Provider returned error") as err:
        describe.make("pirate", "openrouter", KEYS["openrouter"])
    assert err.value.kind == "5xx"


REST = "a" * 40


@pytest.mark.parametrize("key, service", [
    ("AIza" + REST, "gemini"), ("AQ." + REST, "gemini"), ("sk-proj-" + REST, "openai"),
    ("sk-ant-api03-" + REST, "anthropic"), ("sk-or-v1-" + REST, "openrouter"),
    ("sk-", ""), ("sk-ant", ""), (REST, "")])   # still typed, or no telling
def test_a_key_says_which_service_it_is_for(key, service):
    assert aichat.service_of(key) == service


@pytest.mark.parametrize("pasted", ['"{}"', " {}\n", "Bearer {}", "\u200b{}", "'{}',"])
def test_a_pasted_key_loses_what_came_with_it(pasted):
    key = "sk-proj-" + REST
    assert aichat.clean_key(pasted.format(key)) == key


@pytest.mark.parametrize("pasted", [
    "OPENAI_API_KEY={}", 'export ANTHROPIC_API_KEY="{}"', "$env:GEMINI_API_KEY = '{}'",
    '"api_key": "{}",', "my key: {}", "Authorization: Bearer {}", "{} (work)"])
@pytest.mark.parametrize("service", list(KEYS))
def test_a_key_pasted_with_its_name_is_found(pasted, service):
    assert aichat.clean_key(pasted.format(KEYS[service])) == KEYS[service]


def test_text_without_one_clear_key_stays_as_it_is():
    for text in (REST, "sk-", "my-task-sk-is-a-long-word-here", "hunter2", "a b c",
                 KEYS["openai"] + "+/=x", f"x={KEYS['openai']}~more",   # never half a key
                 f"{KEYS['openai']} {KEYS['gemini']}"):   # two: no telling which
        assert aichat.clean_key(text) == text


def test_pasting_a_key_picks_its_service(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """A key only works on its own service: one pasted while another is picked used to be
    refused with nothing but "Check your API key."."""
    from soundboard.ui.kit import busy
    voice_panel, _engine = voice_panel_fixture
    monkeypatch.setattr(aichat, "read_key", lambda s: "")
    opened = []
    monkeypatch.setattr(busy, "open_url", lambda url, *a, **k: opened.append(url))
    dialog = VoiceDesignDialog(voice_panel)
    assert dialog.service.currentData() == "gemini"   # nobody's key saved: the free one
    for start, service in (("sk-ant-", "anthropic"), ("sk-or-", "openrouter"),
                           ("sk-", "openai"), ("AIza", "gemini")):
        dialog.key.setText(f' "{start}{REST}" ')
        assert dialog.service.currentData() == service
        assert dialog.key.text() == start + REST   # kept, tidied
        dialog.get_key.click()
        assert opened[-1] == aichat.BY_ID[service].keys
    dialog.key.setText("my-own-kind-of-key-123456")   # no telling: the picked one stays
    assert dialog.service.currentData() == "gemini"
    dialog.reject()


def test_errors_show_the_services_own_reason(monkeypatch):
    no_credit = {"error": {"message": "You have no credits remaining.\n Add credits.",
                           "type": "insufficient_quota"}}
    fake_service(monkeypatch, fail=429, fail_body=json.dumps(no_credit).encode())
    with pytest.raises(aichat.AskError) as err:
        describe.make("pirate", "openai", KEY)
    assert str(err.value).startswith("Your OpenAI account is out of credit")
    assert str(err.value).endswith("OpenAI: You have no credits remaining. Add credits.")
    # a refused key says so in our words, then theirs, without ever echoing the key
    key = KEYS["openai"]
    wrong = {"error": {"message": f"Incorrect API key provided: {key}"}}
    fake_service(monkeypatch, fail=401, fail_body=json.dumps(wrong).encode())
    with pytest.raises(aichat.AskError, match="Check your API key") as err:
        describe.make("pirate", "openai", key)
    assert key not in str(err.value) and "Incorrect API key" in str(err.value)
    # Gemini's list form, a long reason cut short, and a reply that isn't JSON
    long = [{"error": {"message": "x" * 1000}}]
    fake_service(monkeypatch, fail=400, fail_body=json.dumps(long).encode())
    with pytest.raises(aichat.AskError) as err:
        describe.make("pirate", "gemini", KEY)
    assert len(str(err.value)) < aichat.MAX_REASON + 40 and str(err.value).endswith("…")
    fake_service(monkeypatch, fail=502, fail_body=b"<html>Bad gateway</html>")
    with pytest.raises(aichat.AskError) as err:
        describe.make("pirate", "anthropic", KEY)
    assert str(err.value) == "Anthropic (Claude) · HTTP 502"


def test_dialog_puts_the_voice_on(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    voice_panel, _engine = voice_panel_fixture
    keys = {"gemini": "old-gemini-key"}
    monkeypatch.setattr(aichat, "read_key", lambda s: keys.get(s, ""))
    monkeypatch.setattr(aichat, "remember_key", lambda s, k: keys.__setitem__(s, k))
    fail = [True]

    def urlopen(request, *, timeout, feature):
        if fail.pop() if fail else False:
            raise HTTPError(request.full_url, 401, "", {}, None)
        return io.BytesIO(reply("openai", ANSWER))

    monkeypatch.setattr(aichat.net, "urlopen", urlopen)
    voice_panel.resize(1040, 680)
    voice_panel.show()
    qapp.processEvents()
    voice_panel.fx.design_tile.click()
    dialog = voice_panel.findChild(VoiceDesignDialog)
    assert dialog.isVisible()
    # starts on the service with a key saved, filled in
    assert dialog.service.currentData() == "gemini" and dialog.key.text() == "old-gemini-key"
    assert not dialog.make.isEnabled()
    dialog.service.setCurrentIndex(dialog.service.findData("openai"))
    assert dialog.key.text() == ""
    dialog.key.setText(KEYS["openai"])
    dialog.description.setText("A raspy old pirate")
    dialog.make.click()
    assert process_events(qapp, dialog.make.isEnabled)
    assert dialog.status.text() == "Check your API key."
    assert "openai" not in keys   # only a key that worked is kept
    dialog.make.click()
    fx = voice_panel.fx
    assert process_events(qapp, fx.btn_power.isChecked)   # (the dialog closed itself)
    assert keys["openai"] == KEYS["openai"]
    assert fx.preset == "Custom"
    assert fx.dlg.isVisible()   # Edit voice open on it, on Advanced, saying what it made
    assert fx.editor_modes.currentIndex() == 1
    assert fx.advanced_editor.ai_card.isVisible()
    assert fx.advanced_editor.ai_note.text() == SUMMARY
    fx.dlg.reject()   # closing Edit voice drops it: it was about that one voice
    assert process_events(qapp, lambda: not fx.advanced_editor.ai_card.isVisible())
    assert fx.rows["pitch"].state()["on"] and fx.rows["reverb"].state()["on"]
    assert fx.rows["pitch"].state()["semitones"] == -5
    assert not fx.rows["robot"].state().get("on")


def _filled_dialog(voice_panel, monkeypatch, qapp, urlopen):
    monkeypatch.setattr(aichat, "read_key", lambda s: "")
    monkeypatch.setattr(aichat, "remember_key", lambda s, k: None)
    monkeypatch.setattr(aichat.net, "urlopen", urlopen)
    voice_panel.show()
    voice_panel.fx.design_tile.click()
    dialog = voice_panel.findChild(VoiceDesignDialog)
    dialog.service.setCurrentIndex(dialog.service.findData("openai"))
    dialog.key.setText(KEY)
    dialog.description.setText("A raspy old pirate")
    dialog.activateWindow()
    dialog.description.setFocus()
    qapp.processEvents()
    return dialog


def test_enter_in_the_description_makes_the_voice_and_keeps_the_dialog_open(
        voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """Enter in the description starts it. The controls switched off while it works
    used to hand the focus to Close, which then took that same Enter: the dialog shut
    at once and the answer was thrown away. Now it stays, and says why it failed."""
    import threading
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    voice_panel, _engine = voice_panel_fixture
    gate = threading.Event()

    def urlopen(request, *, timeout, feature):
        gate.wait(10)
        raise OSError("offline")

    dialog = _filled_dialog(voice_panel, monkeypatch, qapp, urlopen)
    closed = []
    dialog.finished.connect(closed.append)
    QTest.keyClick(dialog.description, Qt.Key.Key_Return)
    assert dialog._busy and not closed
    QTest.keyClick(qapp.focusWidget(), Qt.Key.Key_Return)   # pressed again while it works
    qapp.processEvents()
    assert not closed and dialog.description.hasFocus()
    gate.set()
    assert process_events(qapp, lambda: not dialog._busy)
    assert not closed and dialog.isVisible()
    assert dialog.status.text() == "Couldn't connect to OpenAI."
    assert dialog.description.hasFocus() and not dialog.description.isReadOnly()


def test_make_clicked_keeps_the_focus_off_close(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    import threading
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    voice_panel, _engine = voice_panel_fixture
    gate = threading.Event()
    dialog = _filled_dialog(voice_panel, monkeypatch, qapp,
                            lambda *a, **k: (gate.wait(10), io.BytesIO(reply("openai", ANSWER)))[1])
    closed = []
    dialog.finished.connect(closed.append)
    dialog.make.setFocus()
    dialog.make.click()
    assert dialog._busy and not dialog.cancel.hasFocus()
    QTest.keyClick(qapp.focusWidget(), Qt.Key.Key_Return)
    assert not closed
    gate.set()
    assert process_events(qapp, lambda: closed == [1])   # made: it closes itself


def test_the_ai_note_goes_when_another_voice_is_picked(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """"What the AI made" is about that voice only: picking another one in Edit voice
    (or by hotkey) takes it away."""
    voice_panel, _engine = voice_panel_fixture
    fake_service(monkeypatch)
    fx = voice_panel.fx
    voice_panel.show()
    fx.use_made(describe.make("pirate", "openai", KEY)[0], SUMMARY)
    assert fx.advanced_editor.ai_card.isVisibleTo(fx.dlg)
    fx._tile["Robot"].click()
    assert fx.preset == "Robot"
    assert not fx.advanced_editor.ai_card.isVisibleTo(fx.dlg)
    fx.use_made(describe.make("pirate", "openai", KEY)[0], SUMMARY)
    assert fx.advanced_editor.ai_note.text() == SUMMARY   # a new one shows again
    fx.use_mix({"robot": {"on": True}})   # a combo's own mix
    assert not fx.advanced_editor.ai_card.isVisibleTo(fx.dlg)


def test_create_a_voice_over_your_own_mix_can_be_undone(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """A voice made over a mix you built yourself replaces it; the card it shows in
    Edit voice's corner puts that mix back, exactly as it was. Nothing of yours there
    (an empty own mix): no card."""
    from soundboard.ui.kit import toast
    voice_panel, _engine = voice_panel_fixture
    fake_service(monkeypatch)
    fx = voice_panel.fx
    voice_panel.show()
    made = describe.make("pirate", "openai", KEY)[0]

    fx.use_made(made, SUMMARY)   # nothing of yours to lose
    assert not fx.made_undo.active()
    fx.dlg.reject()
    qapp.processEvents()

    fx.use_mix({"robot": {"on": True, "freq": 140.0}})   # your own mix, by hand
    fx.pick("Deep voice")   # ...kept aside while a voice is on
    fx.use_made(made, SUMMARY)
    assert fx.preset == "Custom" and fx.rows["pitch"].state()["on"]
    assert fx.made_undo.active()
    cards = toast.shown(fx.dlg)
    assert any("Replaced “My own mix” with the new voice" in c.text() for c in cards)
    fx.made_undo.undo()
    assert fx.preset == "Deep voice" and fx.btn_power.isChecked()
    assert not fx.advanced_editor.ai_card.isVisibleTo(fx.dlg)
    custom = fx.spec()["custom"]
    assert custom["robot"]["on"] and custom["robot"]["freq"] == 140.0
    assert not custom["pitch"]["on"]
    fx.pick("Custom")   # "My own mix": the one you built
    assert fx.rows["robot"].state()["on"] and not fx.rows["pitch"].state()["on"]

    fx.use_made(made, SUMMARY)   # on your own mix itself, then Edit voice closed
    assert fx.made_undo.active()
    fx.dlg.reject()
    qapp.processEvents()
    assert not fx.made_undo.active()   # the card was on Edit voice: it goes with it
    assert fx.rows["pitch"].state()["on"]   # and the new voice stays


def test_describe_a_voice_is_a_card_after_make_your_own(  # noqa: F811
        voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """Describe a voice sits with Make your own voice on the voice changer's cards (it
    makes your own mix too), not on the Voice tab's top bar; offline, or with another
    group of cards picked, it's gone (it asks a service online)."""
    from PySide6.QtWidgets import QPushButton
    from soundboard.features.voice.presets.voicetiles import ALL, CUSTOM
    voice_panel, _engine = voice_panel_fixture
    fx = voice_panel.fx
    monkeypatch.setattr("soundboard.online.network.net.offline", lambda: False)
    bar = [voice_panel._tab_flow.itemAt(i).widget()
           for i in range(voice_panel._tab_flow.count())]
    assert not any(isinstance(b, QPushButton) and b.text() == "AI" for b in bar)
    fx.show_group(ALL)
    g = fx._tile_grid
    t, mine = fx.design_tile, fx._tile[CUSTOM]
    assert t.isVisibleTo(fx) and t.title == "Describe a voice" and t.star.isHidden()
    row = lambda w: g.getItemPosition(g.indexOf(w))[0]   # noqa: E731
    assert row(t) in (row(mine), row(mine) + 1)
    positions = {g.getItemPosition(g.indexOf(w))[:2] for w in (t, fx.random_tile, mine)}
    assert len(positions) == 3   # no two cards in one cell
    monkeypatch.setattr("soundboard.online.network.net.offline", lambda: True)
    fx._place_tiles()
    assert not t.isVisibleTo(fx)


def test_usage_counts_open_success_and_failures(  # noqa: F811
        voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """Describe a voice counts opens, successes (with service id) and failures (with kind),
    using only fixed names from usage.FEATURES."""
    from soundboard.core.reports import usage
    from soundboard.online.network import net
    from soundboard.ui.kit import worker

    assert set(usage.AI_SERVICES) == {s.id for s in aichat.SERVICES}
    seen = []
    monkeypatch.setattr(usage, "used", lambda name: (assert_known(name), seen.append(name)))
    monkeypatch.setattr(aichat, "read_key", lambda _s: "")
    monkeypatch.setattr(aichat, "remember_key", lambda _s, _k: None)
    monkeypatch.setattr(worker, "_spawn",
                        lambda target, args, kwargs, name: target(*args, **kwargs))

    def assert_known(name):
        assert name in usage.FEATURES, f"{name!r} is not in usage.FEATURES"

    voice_panel, _engine = voice_panel_fixture
    voice_panel._create_voice()
    qapp.processEvents()
    assert "voice-describe-opened" in seen
    for d in voice_panel.findChildren(VoiceDesignDialog):
        d.reject()
    qapp.processEvents()

    # Success logs voice-describe-made and the service name
    seen.clear()
    fake_service(monkeypatch)
    d = VoiceDesignDialog(voice_panel)
    d.service.setCurrentIndex(d.service.findData("gemini"))
    d.key.setText(KEY)
    d.description.setText("a pirate")
    d._make()
    qapp.processEvents()
    assert seen == ["voice-describe-made", "voice-describe-made-gemini"]

    # Failures log voice-describe-failed and the failure kind
    cases = [
        ("auth", lambda: fake_service(monkeypatch, fail=401)),
        ("no-credit", lambda: fake_service(monkeypatch, fail=402)),
        ("403", lambda: fake_service(monkeypatch, fail=403)),
        ("429", lambda: fake_service(monkeypatch, fail=429)),
        ("5xx", lambda: fake_service(monkeypatch, fail=503)),
        ("http", lambda: fake_service(monkeypatch, fail=400)),
        ("bad-reply", lambda: fake_service(monkeypatch, answer='{"effects": []}')),
        ("network", lambda: monkeypatch.setattr(
            aichat.net, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))),
        ("offline", lambda: monkeypatch.setattr(
            aichat.net, "urlopen",
            lambda *a, **k: (_ for _ in ()).throw(net.FeatureOff("offline")))),
        ("error", lambda: monkeypatch.setattr(
            describe, "make", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))),
    ]
    for expected_kind, setup in cases:
        seen.clear()
        setup()
        d = VoiceDesignDialog(voice_panel)
        d.key.setText(KEY)
        d.description.setText("a pirate")
        d._make()
        qapp.processEvents()
        assert seen == ["voice-describe-failed", f"voice-describe-failed-{expected_kind}"], \
            f"case {expected_kind}: got {seen}"
        d.reject()
        qapp.processEvents()


@pytest.fixture(autouse=True)
def no_wait_between_tries(monkeypatch):
    monkeypatch.setattr(aichat, "WAITS_S", (0, 0, 0), raising=False)


@pytest.fixture
def flaky(monkeypatch):
    """A service that fails with each of `errors` first, then answers. The models asked,
    the waits between and the counts."""
    waits, counted = [], []
    monkeypatch.setattr(aichat, "WAITS_S", (2, 4, 8), raising=False)
    monkeypatch.setattr(aichat, "time", SimpleNamespace(sleep=waits.append,
                                                        monotonic=lambda: sum(waits)))
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    monkeypatch.setattr(usage, "used", counted.append)

    def start(*errors):
        left, asked = list(errors), []

        def urlopen(request, *, timeout, feature):
            asked.append(request.full_url.partition("/models/")[2].partition(":")[0])
            if left:
                e = left.pop(0)
                body = b""
                if isinstance(e, tuple):
                    e, body = e[0], json.dumps(e[1]).encode()
                raise (HTTPError(request.full_url, e, "", {}, io.BytesIO(body))
                       if isinstance(e, int) else e)
            return io.BytesIO(reply("gemini", ANSWER))
        monkeypatch.setattr(aichat.net, "urlopen", urlopen)
        return asked, waits, counted
    return start


FLASH, LITE = "gemini-3.8-flash", "gemini-3.5-flash-lite"


@pytest.mark.parametrize("busy", [(503,), (500,), (503, 503), (503, 502, 503)])
def test_a_busy_service_is_asked_again_with_growing_waits(flaky, busy):
    asked, waits, counted = flaky(*busy)
    told = []
    assert describe.make("a pirate", "gemini", KEY, lambda: told.append(1))[1] == SUMMARY
    assert asked == [FLASH] * (len(busy) + 1) and len(told) == len(waits) == len(busy)
    assert all(abs(w - s) <= s * 0.2 for w, s in zip(waits, (2, 4, 8)))
    assert counted == ["voice-describe-waited"] and counted[0] in usage.FEATURES


@pytest.mark.parametrize("error", [ConnectionResetError(10054, "reset"),
                                   URLError(OSError(11001, "getaddrinfo failed"))])
def test_a_dropped_connection_is_asked_once_more(flaky, error):
    asked, waits, counted = flaky(error)
    assert describe.make("a pirate", "gemini", KEY)[1] == SUMMARY
    assert len(asked) == 2 and len(waits) == 1 and not counted
    asked, _waits, _counted = flaky(error, error)
    with pytest.raises(aichat.AskError, match="Couldn't connect") as e:
        describe.make("a pirate", "gemini", KEY)
    assert e.value.kind == "network" and len(asked) == 2


def test_when_geminis_model_stays_busy_its_lighter_one_answers(flaky):
    asked, _waits, counted = flaky(503, 503, 503, 503)
    assert describe.make("a pirate", "gemini", KEY)[1] == SUMMARY
    assert asked == [FLASH] * 4 + [LITE]
    assert counted == ["voice-describe-lighter"] and counted[0] in usage.FEATURES


def test_the_lighter_model_is_asked_in_the_older_form_too(flaky):
    asked, _waits, counted = flaky(503, 503, 503, 503, (400, WRONG_FORM))
    assert describe.make("a pirate", "gemini", KEY)[1] == SUMMARY
    assert asked == [FLASH] * 4 + [LITE] * 2
    assert counted == ["voice-describe-older", "voice-describe-lighter"]


@pytest.mark.parametrize("last", [503, 404, 429, TimeoutError("timed out")])
def test_gemini_busy_everywhere_says_so_plainly(flaky, last):
    asked, waits, counted = flaky(503, 503, 503, 503, last)
    with pytest.raises(aichat.AskError) as e:
        describe.make("a pirate", "gemini", KEY)
    assert str(e.value) == ("Google Gemini is busy right now. Try again in a few minutes, "
                            "or pick another AI service above.")
    assert e.value.kind == "5xx" and asked == [FLASH] * 4 + [LITE]
    assert sum(waits) < aichat.PATIENCE_S
    assert counted == [("voice-describe", "gemini", "http-503")]


def test_the_lighter_model_refusing_the_key_says_that(flaky):
    flaky(503, 503, 503, 503, (400, {"error": {"message": "API key not valid."}}))
    with pytest.raises(aichat.AskError, match="API key") as e:
        describe.make("a pirate", "gemini", KEYS["gemini"])
    assert e.value.kind == "auth"


def test_slow_busy_answers_dont_keep_you_waiting(flaky, monkeypatch):
    asked, waits, _counted = flaky(503, 503)
    monkeypatch.setattr(aichat.time, "monotonic", lambda: 14 * len(asked))   # 14 s each
    assert describe.make("a pirate", "gemini", KEY)[1] == SUMMARY
    assert asked == [FLASH, FLASH, LITE] and len(waits) == 1


@pytest.mark.parametrize("service", ["openai", "anthropic", "openrouter"])
def test_other_services_are_asked_again_but_never_swapped(service, monkeypatch):
    sent = fake_service(monkeypatch, fail=503)
    with pytest.raises(aichat.AskError, match="is busy right now"):
        describe.make("a pirate", service, KEYS[service])
    assert [r.full_url for r in sent] == [aichat.BY_ID[service].url] * 4


@pytest.mark.parametrize("error, kind, said", [
    (429, "429", "HTTP 429"), (401, "auth", "API key"),
    (TimeoutError("timed out"), "network", "timed out"),      # it waited a minute already
    (URLError(TimeoutError("timed out")), "network", "timed out")])
def test_what_another_try_cant_help_is_said_at_once(flaky, error, kind, said):
    asked, waits, _counted = flaky(error)
    with pytest.raises(aichat.AskError, match=said) as e:
        describe.make("a pirate", "gemini", KEY)
    assert e.value.kind == kind and len(asked) == 1 and not waits


@pytest.mark.parametrize("how", ["cancel", "escape"])
def test_cancelled_while_waiting_stops_asking(  # noqa: F811
        voice_panel_fixture, monkeypatch, qapp, how):  # noqa: F811
    """The window says it's busy and still trying. Cancel stops that at once and keeps
    what was typed; Esc closes. Neither asks again or counts a failure."""
    import threading
    voice_panel, _engine = voice_panel_fixture
    monkeypatch.setattr(aichat, "WAITS_S", (60,), raising=False)
    monkeypatch.setattr(aichat, "PATIENCE_S", 100, raising=False)
    counted, asked, ended = [], [], threading.Event()
    monkeypatch.setattr(usage, "failed", lambda *a: counted.append(a))
    monkeypatch.setattr(usage, "used", counted.append)
    real = describe.make

    def make(*a, **k):
        try:
            return real(*a, **k)
        finally:
            ended.set()
    monkeypatch.setattr(describe, "make", make)

    def urlopen(request, *, timeout, feature):
        asked.append(request)
        raise HTTPError(request.full_url, 503, "", {}, io.BytesIO(b""))

    dialog = _filled_dialog(voice_panel, monkeypatch, qapp, urlopen)
    closed = []
    dialog.finished.connect(closed.append)
    assert dialog.cancel.text() == "Close"
    counted.clear()
    dialog.make.click()
    assert dialog.cancel.text() == "Cancel"
    assert process_events(qapp, lambda: "OpenAI is busy" in dialog.status.text())
    assert not ended.is_set()
    if how == "escape":
        dialog.reject()
        assert closed == [0]
    else:
        dialog.cancel.click()
        assert not closed and not dialog._busy and dialog.status.isHidden()
        assert dialog.cancel.text() == "Close" and dialog.make.isEnabled()
        assert dialog.description.text() == "A raspy old pirate"
        assert dialog.description.hasFocus() and not dialog.description.isReadOnly()
    assert ended.wait(5)
    qapp.processEvents()
    assert len(asked) == 1 and not counted
    if how == "cancel":
        assert dialog.status.isHidden()
        dialog.cancel.click()
        assert closed == [0]


def test_cancel_leaves_no_gap_where_the_status_was(monkeypatch, qapp):
    monkeypatch.setattr(aichat, "read_key", lambda s: "")
    dialog = VoiceDesignDialog(None)
    dialog.show()
    process_events(qapp, lambda: False, 0.1)
    height = dialog.height()
    dialog._busy = True
    dialog._status("Still trying " * 60)
    assert process_events(qapp, lambda: dialog.height() > height + 20)
    dialog.cancel.click()
    process_events(qapp, lambda: False, 0.1)
    assert dialog.height() == height
    dialog.reject()


def test_an_answer_after_cancel_is_dropped(voice_panel_fixture, monkeypatch, qapp):  # noqa: F811
    """Cancelled while the service is thinking: its answer neither closes the window nor
    puts a voice on, even with a new try already running."""
    import threading
    voice_panel, _engine = voice_panel_fixture
    gates = [threading.Event(), threading.Event()]
    left = list(gates)

    def urlopen(request, *, timeout, feature):
        left.pop(0).wait(10)
        return io.BytesIO(reply("openai", ANSWER))

    dialog = _filled_dialog(voice_panel, monkeypatch, qapp, urlopen)
    closed = []
    dialog.finished.connect(closed.append)
    dialog.make.click()
    assert process_events(qapp, lambda: len(left) == 1)
    dialog.cancel.click()
    dialog.make.click()
    assert process_events(qapp, lambda: not left)
    gates[0].set()
    process_events(qapp, lambda: bool(closed), 0.3)
    assert not closed and dialog._busy
    gates[1].set()
    assert process_events(qapp, lambda: closed == [1])
