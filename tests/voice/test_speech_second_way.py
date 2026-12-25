"""Windows speech on a PC where PowerShell can't do it (soundboard.speech.voices.tts): not on
PATH, locked down, broken, hung, or gone in the middle of a line. The app's own helper
(sapidirect) reads the line instead, and what went wrong is counted in fixed words."""
import base64
import os
import queue
import sys

import numpy as np
import pytest
import soundfile as sf

from soundboard.speech.voices import sapidirect, tts

WARM_UP = tts.SapiTTS.warm_up   # (conftest swaps it for every test)
WINDOWS = sys.platform == "win32"
SYSTEM_PS = os.path.join("System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def way_of(args) -> str:
    return tts.DIRECT if sapidirect.ARG in args else tts.POWERSHELL


class Helpers:
    """Stand-ins for the two helpers: what each says as it starts, and to a line."""

    def __init__(self, monkeypatch):
        self.starts: list[str] = []
        self.counted: list[tuple] = []
        self.opening = {w: ["READY Zira\ten-US"] for w in tts.WAYS}
        self.answer = {w: "OK" for w in tts.WAYS}   # None: no answer, "": it ends
        outer = self

        class Proc:
            def __init__(self, args, **kw):
                way = way_of(args)
                outer.starts.append(way)
                opening = outer.opening[way]
                if isinstance(opening, OSError):
                    raise opening
                self.lines, self.code = queue.Queue(), None
                for line in opening:
                    self.lines.put(line if line is None else line + "\n")
                    if line is None:
                        self.code = 1
                self.stdout = iter(self.lines.get, None)
                proc = self

                class Stdin:
                    def write(self, req):
                        words, ans = req.split(), outer.answer[way]
                        assert len(words) == (5 if way == tts.DIRECT else 4)
                        if ans == "OK":
                            sf.write(base64.b64decode(words[2]).decode(),
                                     np.full(220, 0.1, np.float32), tts.TTS_RATE)
                        if ans == "":
                            proc.code = 9
                            proc.lines.put(None)
                        elif ans is not None:
                            proc.lines.put(ans + "\n")

                    def flush(self):
                        pass

                    def close(self):
                        proc.lines.put(None)
                self.stdin = Stdin()

            def poll(self):
                return self.code

            @property
            def returncode(self):
                return self.code

            def kill(self):
                self.code = 1
                self.lines.put(None)

            def wait(self, timeout=None):
                self.code = 0 if self.code is None else self.code
                return self.code

        monkeypatch.setattr(tts.subprocess, "Popen", Proc)
        monkeypatch.setattr(tts.usage, "failed", lambda *a: self.counted.append(a))


@pytest.fixture
def helpers(monkeypatch):
    monkeypatch.setattr(tts, "IDLE_CHECK_S", 3600)
    monkeypatch.setattr(tts, "START_TIMEOUT_S", 0.3)
    monkeypatch.setattr(tts, "LINE_TIMEOUT_S", 0.3)
    monkeypatch.setattr(tts.SapiTTS, "_first", tts.POWERSHELL)
    monkeypatch.setattr(tts.SapiTTS, "warm_up", WARM_UP)
    return Helpers(monkeypatch)


GONE = FileNotFoundError(2, "not found")


@pytest.mark.parametrize("opening, why", [
    (GONE, ("errno-2",)),
    ([None], ("exit-1", "start")),
    (["FAIL locked-down", None], ("locked-down", "start")),
    (["AT classic", "AT new", "FAIL TypeLoadException", None], ("TypeLoadException", "new")),
    (["AT classic", "AT new"], ("no-answer", "new")),            # hung
], ids=["missing", "ended", "locked-down", "broken", "hung"])
def test_a_powershell_that_cant_start_leaves_the_lines_to_the_apps_helper(helpers, opening, why):
    helpers.opening[tts.POWERSHELL] = opening
    t = tts.SapiTTS()
    assert t.warm_up() == ["Zira"] and t.error == ""
    assert len(t.synth("hello")[0]) == 220
    assert helpers.starts == [tts.POWERSHELL, tts.DIRECT]
    assert helpers.counted == [("speech-start", tts.POWERSHELL, *why)]
    # the next one (a Hear it makes its own) goes straight to the way that works
    t2 = tts.SapiTTS()
    assert len(t2.synth("again")[0]) == 220
    assert helpers.starts[2:] == [tts.DIRECT] and len(helpers.counted) == 1
    t.close()
    t2.close()


def test_a_slow_start_that_moves_on_isnt_cut_short(helpers, monkeypatch):
    """The limit is per step: a slow PC was stopped at 30 s in all, and started over."""
    monkeypatch.setattr(tts, "START_TIMEOUT_S", 1.0)
    real = tts.SapiTTS._readline

    def slow(self, timeout):
        assert timeout > 0.9    # every step has the whole wait again
        return real(self, timeout)
    monkeypatch.setattr(tts.SapiTTS, "_readline", slow)
    helpers.opening[tts.POWERSHELL] = ["AT classic", "AT list", "AT new", "READY Zira\ten-US"]
    t = tts.SapiTTS()
    assert t.warm_up() == ["Zira"] and helpers.starts == [tts.POWERSHELL]
    t.close()


@pytest.mark.parametrize("answer, how", [(None, "no-answer"), ("", "ended")])
def test_a_line_the_helper_dies_on_is_read_the_other_way(helpers, answer, how):
    helpers.answer[tts.POWERSHELL] = answer
    t = tts.SapiTTS()
    assert len(t.synth("hello")[0]) == 220
    assert helpers.starts == [tts.POWERSHELL, tts.DIRECT]
    assert helpers.counted == [("speech-start", tts.POWERSHELL, "line", how)]
    t.close()


def test_an_error_about_the_line_itself_isnt_tried_again(helpers):
    helpers.answer[tts.POWERSHELL] = "ERR no such voice"
    t = tts.SapiTTS()
    with pytest.raises(RuntimeError, match="no such voice"):
        t.synth("hello")
    assert helpers.starts == [tts.POWERSHELL] and not helpers.counted
    t.close()


def test_neither_way_works_says_so_and_the_next_try_starts_over(helpers):
    helpers.opening = {w: [None] for w in tts.WAYS}
    t = tts.SapiTTS()
    assert t.warm_up() == [] and "didn't start" in t.error
    assert helpers.starts == list(tts.WAYS)
    helpers.opening[tts.POWERSHELL] = ["READY Zira\ten-US"]   # (Windows was put right)
    assert t.refresh() == ["Zira"] and t.error == ""
    assert helpers.starts == [*tts.WAYS, tts.POWERSHELL]
    t.close()


def test_letting_go_of_a_helper_as_it_starts_is_no_failure(helpers, caplog):
    """The Voice tab going away closes the helper from another thread."""
    t = tts.SapiTTS()
    real = t._readline

    def closed_meanwhile(timeout):
        t.close()
        return real(timeout)
    t._readline = closed_meanwhile
    helpers.opening[tts.POWERSHELL] = []
    caplog.set_level("WARNING")
    t.warm_up()
    assert helpers.starts == [tts.POWERSHELL] and not helpers.counted
    assert t.error == "" and not caplog.records


# ------------------------------------------------------------------ the real helpers

real = pytest.mark.skipif(not WINDOWS, reason="needs Windows")


@pytest.fixture
def speech(monkeypatch):
    monkeypatch.setattr(tts.SapiTTS, "_first", tts.POWERSHELL)
    monkeypatch.setattr(tts.SapiTTS, "warm_up", WARM_UP)
    counted: list[tuple] = []
    monkeypatch.setattr(tts.usage, "failed", lambda *a: counted.append(a))
    t = tts.SapiTTS()
    yield t, counted
    t.close()


def says_something(t):
    if not t.voices:
        pytest.skip("no Windows voices installed")
    audio, rate = t.synth("Testing, one two.")
    assert rate in (16000, 22050) and audio.dtype == np.float32   # (newer, classic)
    assert 0.3 < len(audio) / rate < 5 and np.abs(audio).max() > 0.05


@real
def test_powershell_missing_from_path_is_still_found(speech, monkeypatch):
    t, counted = speech
    monkeypatch.setenv("PATH", os.pathsep.join(
        p for p in os.environ["PATH"].split(os.pathsep) if "powershell" not in p.lower()))
    assert tts._ps_command()[0].lower().endswith(SYSTEM_PS.lower())
    t.warm_up()
    assert t.error == "" and not counted and t._way == tts.POWERSHELL
    says_something(t)


@real
def test_a_locked_down_powershell_still_speaks(speech, monkeypatch):
    t, counted = speech
    monkeypatch.setattr(tts, "_SCRIPT", "$ExecutionContext.SessionState.LanguageMode = "
                                        "'ConstrainedLanguage'\n" + tts._SCRIPT)
    t.warm_up()
    assert t.error == "" and t._way == tts.DIRECT
    assert counted == [("speech-start", tts.POWERSHELL, "locked-down", "start")]
    says_something(t)
    with pytest.raises(RuntimeError, match="no such voice"):
        t.synth("x", "No Such Voice")
    says_something(t)   # an error doesn't end it


@real
def test_broken_classic_speech_leaves_the_newer_voices(speech, monkeypatch):
    t, _counted = speech
    monkeypatch.setattr(tts, "_SCRIPT", tts._SCRIPT.replace(
        "Add-Type -AssemblyName System.Speech", "Add-Type -AssemblyName System.NotThere"))
    t.warm_up()
    assert t.error == ""
    says_something(t)   # (by PowerShell's newer voices, or the other helper without any)


@real
def test_both_helpers_name_the_same_voices(speech, monkeypatch):
    t, _counted = speech
    by_powershell = set(t.warm_up())
    if t._way != tts.POWERSHELL:
        pytest.skip("no PowerShell speech here")
    t.close()
    monkeypatch.setattr(tts.SapiTTS, "_first", tts.DIRECT)
    t.warm_up()
    # a voice saved in the settings must be found whichever way reads it
    assert t._way == tts.DIRECT and by_powershell <= set(t.voices)
