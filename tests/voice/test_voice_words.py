"""What a person reads when the computer voice can't do something is in their language, whole;
the log and the count keep the same English words in every language."""
import json
import logging
import sys
import urllib.error

import pytest

from soundboard import i18n
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.speech.realtime import live
from soundboard.speech.voices import (customvoices, piper, pocketttsvoices, tts, voicecatalog,
                                      winvoices)
from tests.voice.test_speech_line_lost import NAME, TEXT, WRITES_A_WAV, Voice, program_voice

CUSTOM = customvoices.PREFIX + NAME
# English that must not be left in a translated reason
ENGLISH = ("voice", "didn't", "couldn't", "the program", "the server", "stopped", "isn't",
           "timed out", "refused")


@pytest.fixture(params=["de", "fr"])
def lang(request):
    i18n.set_language(request.param)
    yield request.param
    i18n.set_language("en")


@pytest.fixture
def vdir(tmp_path, monkeypatch):
    d = tmp_path / "voices"
    d.mkdir()
    monkeypatch.setattr(customvoices, "folder", lambda: d)
    monkeypatch.setattr(usage, "failed", lambda *a: None)
    return d


def in_english(text: str) -> list[str]:
    return [w for w in ENGLISH if w in text.replace(NAME, "")]


def said(voices, voice: str, caplog, play=lambda *a: None) -> tuple[str, str]:
    """(what the user is told, what the log says) of a line `voices` can't speak."""
    told = []
    sp = tts.Speaker(voices, play, told.append)
    try:
        with caplog.at_level(logging.INFO, logger=tts.log.name):
            sp.say(TEXT, voice)
            for _i in range(3000):
                if told:
                    break
                sp._thread.join(0.01)
    finally:
        sp.close()
    recs = [r for r in caplog.records if r.levelno == logging.WARNING and r.funcName == "_run"]
    return told[0], recs[-1].args[0].args[0] if recs else ""


@pytest.mark.parametrize("voice, log", [
    (CUSTOM, f"the custom voice {NAME} isn't in the voices folder any more"),
    ("piper:xx", "that language's voice isn't downloaded"),
    ("piper:voice/xx", "that voice isn't downloaded"),
    ("pockettts:xx", "that clip voice was removed")])
def test_a_voice_that_is_gone(vdir, lang, caplog, voice, log):
    user, logged = said(customvoices.VoiceSet(), voice, caplog)
    assert logged == log
    assert user != log and not in_english(user)


@pytest.mark.parametrize("answer, log", [
    ("ERR 80045001 it is broken", "it is broken"),
    ("ERR 80131577 no such voice on this PC", "no such voice on this PC"),
    ("what?", "speech engine stopped")])
def test_windows_voice_says_no(vdir, lang, caplog, answer, log):
    user, logged = said(Voice(answer), "", caplog)
    assert logged == log and log not in user and not in_english(user)


def test_a_voice_that_reads_nothing(vdir, lang, caplog):
    class Silent(tts.SapiTTS):
        def synth(self, *a):
            return tts.np.zeros(0, tts.np.float32), 22050
    user, __ = said(Silent(), "", caplog)
    assert user == i18n._("this voice can't read that text") and not in_english(user)


@pytest.mark.parametrize("code, log", [
    ("import sys; sys.exit(7)", f"{NAME}: the program failed (code 7)"),
    ("import sys; sys.exit('no model')", f"{NAME}: the program failed: no model"),
    ("import sys; open(sys.argv[1], 'w').write('not a sound')",
     "the voice didn't send audio (not a sound)")])
def test_a_program(vdir, lang, caplog, code, log):
    program_voice(vdir, code)
    user, logged = said(customvoices.VoiceSet(), CUSTOM, caplog)
    assert logged == log and user != log and not in_english(user)


def test_text_in_a_script(vdir, lang, caplog):
    (vdir / "mine.json").write_text(json.dumps(
        {"name": NAME, "command": ["x.bat", "{text}"]}), encoding="utf-8")
    user, logged = said(customvoices.VoiceSet(), CUSTOM, caplog)
    assert logged == (f"{NAME}: {{text}} can't go to a script or a shell. Put {{text_file}} in "
                      "the command instead (or read the line from the input).")
    assert user != logged and "{text}" in user and "{text_file}" in user


@pytest.mark.parametrize("error, log", [
    (urllib.error.URLError(ConnectionRefusedError(10061, "refused")),
     ": couldn't reach http://127.0.0.1:9/v1/audio/speech ([Errno 10061] refused). "
     "Is the server running?"),
    (urllib.error.URLError(TimeoutError("timed out")),
     ": couldn't reach http://127.0.0.1:9/v1/audio/speech (timed out). Is the server running?"),
    (urllib.error.HTTPError("http://127.0.0.1/", 500, "no", {}, None), ": the server said 500"),
])
def test_a_server(vdir, lang, caplog, monkeypatch, error, log):
    customvoices.save_server(NAME, "http://127.0.0.1:9/v1/audio/speech")

    def urlopen(*a, **k):
        raise error
    monkeypatch.setattr(customvoices.net, "urlopen", urlopen)
    user, logged = said(customvoices.VoiceSet(), CUSTOM, caplog)
    assert logged == NAME + log
    assert user != logged and not in_english(user)


def test_nothing_to_play_it_on(vdir, lang, caplog):
    program_voice(vdir, WRITES_A_WAV)

    class Closed:
        def play(self, *a, **k):
            return None
    ctl = live.SpeechController(Closed(), live.VoiceChain(), lambda ev: None)
    try:
        user, logged = said(customvoices.VoiceSet(), CUSTOM, caplog, ctl._play)
    finally:
        ctl.shutdown()
    assert logged == live.NO_OUTPUT
    assert user == i18n._("No audio device is open, pick one in Setup.") != logged


def why(run) -> tuple[str, str]:
    """(what the user is told, the English) of what `run` raises."""
    with pytest.raises(Exception) as e:  # noqa: PT011 - each kind of its own
        run()
    return errors.plain(e.value), str(e.value)


def test_a_reader_that_does_not_start_or_ends(lang, tmp_path, monkeypatch):
    def reader(kind, code):
        return kind(lambda: ([sys.executable, "-c", code], tmp_path))
    ends = "print('{\"ready\": true}', flush=True); input()"
    no_piper = "the language voices aren't installed: press Update under AI voices' More options"
    v = tmp_path / "v.onnx"
    for kind, code, log in (
            (piper.PiperReader, ends, piper.STOPPED),
            (piper.PiperReader, f"print({json.dumps({'error': no_piper})!r})", no_piper),
            (piper.PiperReader, "print('{\"error\": \"broken\"}')", "broken"),
            (pocketttsvoices.ClipReader, "print('{\"error\": \"broken\"}')", "broken"),
            (pocketttsvoices.ClipReader, ends,
             "Pocket TTS stopped. It starts again on its own; try again.")):
        r = reader(kind, code)
        user, english = why(lambda r=r: r.synth("hi", v))
        r.close()
        assert english == log and user != log and not in_english(user), code
        if kind is pocketttsvoices.ClipReader:
            assert "Pocket TTS" in user
    user, english = why(lambda: piper.PiperReader(lambda: None).synth("hi", v))
    assert "install AI voices" in english and not in_english(user)
    monkeypatch.setattr(piper, "_away", 1)
    user, english = why(lambda: piper.PiperReader(lambda: None).synth("hi", v))
    assert "being updated" in english and not in_english(user)


def test_windows_speech_that_does_not_start(lang, monkeypatch):
    monkeypatch.setattr(usage, "failed", lambda *a: None)

    def popen(*a, **k):
        raise FileNotFoundError(2, "no such file")
    monkeypatch.setattr(tts.subprocess, "Popen", popen)
    user, english = why(tts.SapiTTS()._start)
    assert english == "Windows speech didn't start: The file isn't there any more."
    assert not in_english(user)


def test_files_in_the_voices_folder(vdir, lang):
    for i, raw in enumerate(([], {}, {"command": [1]}, {"url": "ftp://x"})):
        (vdir / f"{i}.json").write_text(json.dumps(raw), encoding="utf-8")
    (vdir / "p.onnx").write_bytes(b"")
    customvoices._piper_exe, was = lambda d: "", customvoices._piper_exe
    try:
        problems = customvoices.load()[1]
    finally:
        customvoices._piper_exe = was
    assert len(problems) == 5
    left = [p for p in problems if "must" in p or "needs" in p or "found" in p or "not a" in p]
    assert left == []
    assert "{...}" in problems[0]


def test_downloads_and_installs(lang, tmp_path):
    bad = tmp_path / "x.zip"
    bad.write_bytes(b"no")
    for run, log in (
            (lambda: voicecatalog._take_out(bad, tmp_path, ("a",), ""),
             "the download isn't a voice"),
            (lambda: winvoices.outcome(5, "", ""),
             "the installer stopped without saying why (code 5)"),
            (lambda: winvoices.outcome(2, "", "ERR Windows offers no xx-XX voice for this PC"),
             "Windows offers no xx-XX voice for this PC"),
            (lambda: winvoices.outcome(1, "", "ERR"), "the install failed")):
        user, english = why(run)
        assert english == log and user != log and not in_english(user)
