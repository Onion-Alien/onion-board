"""A line the computer voice can't speak (soundboard.speech.voices): one that only met a voice
still starting, or a reader that died, is read after all, and one that's lost says why in the
log's count, in fixed words only."""
import json
import logging
import sys
import textwrap
import threading
import urllib.error

import pytest

from soundboard.core.reports import usagelog
from soundboard.speech.voices import customvoices, piper, tts

TEXT, NAME = "a secret line", "My private voice"
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows' voices")


@pytest.fixture
def vdir(tmp_path, monkeypatch):
    d = tmp_path / "voices"
    d.mkdir()
    monkeypatch.setattr(customvoices, "folder", lambda: d)
    return d


def program_voice(d, code: str):
    (d / "mine.json").write_text(json.dumps(
        {"name": NAME, "command": [sys.executable, "-c", code, "{out}"]}), encoding="utf-8")


WRITES_A_WAV = ("import sys, wave; w = wave.open(sys.argv[1], 'wb'); w.setparams((1, 2, 22050, "
                "0, 'NONE', '')); w.writeframes(b'\\1\\1' * 220); w.close()")


def lost(voices, voice: str, caplog, text: str = TEXT) -> dict:
    """What the count says of a line `voices` can't speak."""
    failed = threading.Event()
    sp = tts.Speaker(voices, lambda *a: None, lambda m: failed.set())
    with caplog.at_level(logging.INFO, logger=tts.log.name):
        sp.say(text, voice)
        assert failed.wait(30)
    sp.close()
    (rec,) = [r for r in caplog.records if r.levelno == logging.WARNING
              and r.funcName == "_run"]
    attrs, _covered = usagelog._read(rec)
    said = json.dumps(attrs)
    assert TEXT not in said and NAME not in said and "127.0.0.1" not in said
    return {k: attrs[k] for k in ("why", "reader", "code") if k in attrs}


# ------------------------------------------------------------------ lines that are read now

def test_a_custom_voice_said_before_the_list_is_made(vdir):
    """The list is made on a thread as the Voice tab is built: a line before it's done said
    the voice "isn't in the voices folder any more"."""
    program_voice(vdir, WRITES_A_WAV)
    assert len(customvoices.VoiceSet().synth("hello", customvoices.PREFIX + NAME)[0]) == 220


def reader(tmp_path, first: str) -> piper.PiperReader:
    """A real reader process that does `first` on its first line of all, and reads the rest."""
    script = tmp_path / "reader.py"
    script.write_text(textwrap.dedent("""\
        import json, pathlib, sys, time, wave
        once = pathlib.Path(__file__).with_name("once")
        print(json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            if not once.exists():
                once.write_text("x")
                FIRST
            ask = json.loads(line)
            with wave.open(ask["out"], "wb") as w:
                w.setparams((1, 2, 22050, 0, "NONE", ""))
                w.writeframes(b"\\1\\1" * 220)
            print(json.dumps({"ok": True}), flush=True)
        """).replace("FIRST", first), encoding="utf-8")
    return piper.PiperReader(lambda: ([sys.executable, str(script)], tmp_path))


@pytest.mark.parametrize("first", ["sys.exit(3)", "time.sleep(60)"], ids=["died", "hung"])
def test_a_line_its_reader_was_lost_on_is_read_by_a_new_one(tmp_path, monkeypatch, first):
    if "sleep" in first:
        monkeypatch.setattr(piper, "LINE_TIMEOUT_S", 5.0)
    r = reader(tmp_path, first)
    try:
        assert len(r.synth("hello", tmp_path / "v.onnx")[0]) == 220
    finally:
        r.close()


def test_a_reader_that_keeps_dying_is_tried_twice(tmp_path):
    starts = []

    def command():
        starts.append(1)
        return [sys.executable, "-c", "print('{\"ready\": true}', flush=True); input()"], tmp_path
    r = piper.PiperReader(command)
    with pytest.raises(RuntimeError, match="reader stopped"):
        r.synth("hello", tmp_path / "v.onnx")
    assert len(starts) == 2


def test_a_line_stopped_before_it_was_read_is_no_failure(caplog):
    """Stop, or the app closing, ends the helper under the line: it was reported as lost."""
    asked, go = threading.Event(), threading.Event()

    class Voices(tts.SapiTTS):
        def synth(self, *a):
            asked.set()
            go.wait(10)
            raise RuntimeError("speech engine stopped")
    told = []
    sp = tts.Speaker(Voices(), lambda *a: None, told.append)
    with caplog.at_level(logging.INFO, logger=tts.log.name):
        sp.say("hello")
        assert asked.wait(10)
        sp.stop()
        go.set()
        sp.close(10)
    assert not sp._thread.is_alive()
    assert told == [] and [r for r in caplog.records if r.levelno >= logging.WARNING] == []


# ------------------------------------------------------------------ why a line was lost

class Voice(customvoices.VoiceSet):
    """The app's voices, Windows' own answering with `answer` (or raising it)."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer

    def _ask(self, path, *a):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer, why", [
    ("ERR 80045001 the voice is broken", {"why": "voice-error", "code": 0x80045001}),
    ("ERR 80131577 no such voice on this PC", {"why": "no-voice"}),
    ("ERR an old helper's words", {"why": "voice-error"}),
    ("what?", {"why": "stopped"}),
    ("OK", {"why": "damaged"}),     # done, it says, and the file is empty
    (tts._NoStart("didn't start", "no-answer", "start"), {"why": "no-start"}),
    (tts._NoStart("stopped answering", "line", "no-answer"), {"why": "no-answer"}),
    (tts._NoStart("stopped", "line", "ended"), {"why": "stopped"}),
    (OSError(28, "No space left"), {"why": "disk-full", "code": 28}),
    (PermissionError(13, TEXT), {"why": "no-access", "code": 13}),
    (MemoryError(), {"why": "memory"}),
    (ValueError(TEXT), {"why": "other"}),
], ids=str)
def test_the_count_says_why_windows_voice_lost_a_line(caplog, monkeypatch, answer, why):
    monkeypatch.setattr(tts.usage, "failed", lambda *a: None)
    assert lost(Voice(answer), "", caplog) == {"reader": "powershell", **why}


@pytest.mark.parametrize("code, why", [
    ("import sys; sys.exit(7)", {"why": "voice-error", "code": 7}),
    ("import sys; open(sys.argv[1], 'w').write('not a sound')", {"why": "not-sound"}),
])
def test_the_count_says_why_a_program_lost_a_line(vdir, caplog, code, why):
    program_voice(vdir, code)
    v = customvoices.VoiceSet()
    v._load_custom()
    assert lost(v, customvoices.PREFIX + NAME, caplog) == {"reader": "program", **why}


@pytest.mark.parametrize("error, why", [
    (urllib.error.URLError(ConnectionRefusedError(10061, "refused")), {"why": "server-off"}),
    (urllib.error.URLError(TimeoutError("timed out")), {"why": "timeout"}),
    (urllib.error.HTTPError("http://127.0.0.1/", 500, "no", {}, None),
     {"why": "server-error", "code": 500}),
])
def test_the_count_says_why_a_server_lost_a_line(vdir, caplog, monkeypatch, error, why):
    customvoices.save_server(NAME, "http://127.0.0.1:9/v1/audio/speech")

    def urlopen(*a, **k):
        raise error
    monkeypatch.setattr(customvoices.net, "urlopen", urlopen)
    v = customvoices.VoiceSet()
    v._load_custom()
    assert lost(v, customvoices.PREFIX + NAME, caplog) == {"reader": "server", **why}


@pytest.mark.parametrize("voice, reader_", [
    (customvoices.PREFIX + NAME, "custom"), ("piper:xx", "language"),
    ("piper:voice/xx", "computer"), ("pockettts:xx", "clip")])
def test_the_count_says_a_voice_is_gone(vdir, caplog, voice, reader_):
    assert lost(customvoices.VoiceSet(), voice, caplog) == {"why": "no-voice", "reader": reader_}


def test_every_word_is_one_the_count_may_send():
    for prefix in ("", customvoices.PREFIX, "piper:", "piper:voice/", "pockettts:"):
        assert customvoices.VoiceSet().reader_of(prefix) in usagelog.EXTRA["reader"]


@WINDOWS
@pytest.mark.parametrize("way", tts.WAYS)
def test_windows_own_helpers_say_the_number(way, monkeypatch):
    """The real helpers, asked for a voice this PC doesn't have."""
    if way == tts.DIRECT:
        monkeypatch.setattr(tts.helperexe, "command", lambda arg: [
            sys.executable, "-c", "from soundboard.speech.voices import sapidirect; "
                                  "raise SystemExit(sapidirect.child_main())"])
    monkeypatch.setattr(tts.SapiTTS, "_first", way)
    monkeypatch.setattr(tts, "WAYS", (way,))
    t = tts.SapiTTS()
    try:
        with pytest.raises(tts.LineError) as e:
            t.synth("hello", "No Such Voice")
        assert e.value.word == "no-voice" or (e.value.word, e.value.code) == (
            "voice-error", 0x80070057)
        assert "80" not in str(e.value)      # the number isn't in what the user reads
        assert len(t.synth("hello")[0]) > 1000      # and the next line is read
    finally:
        t.close()
