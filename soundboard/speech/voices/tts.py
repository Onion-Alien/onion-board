"""Text-to-speech with the voices built into Windows (no download, works in the exe).

Two kinds of Windows voice: the classic desktop ones (System.Speech: David, Zira,
Hazel…) and the newer ones Windows adds with a language's speech pack (WinRT
Windows.Media.SpeechSynthesis: Katja for German, Helena for Spanish…). Both are
.NET / WinRT APIs, so a single hidden PowerShell process is kept running
and handed one line per sentence. It writes a WAV file and answers "OK", and
`SapiTTS.synth` reads that file back. Starting PowerShell takes about a second, so
it is started once, on first use (or ahead of time with `warm_up`), and kept while
it's used: after IDLE_CLOSE_S without a line it is closed (it holds ~85 MB), and the
next line starts it again. The voice list it gives is remembered in the settings
(remember_voices), so a launch with the same Windows voices needn't start it at all.

PowerShell can't do it on every PC (locked down, .NET's speech part broken, no answer):
the app's own helper then reads the lines (sapidirect.py), the line that found out too.

`Speaker` queues sentences and plays them one after another through a callback,
so a second line never talks over the first.
"""
from __future__ import annotations

import base64
import errno
import logging
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from collections.abc import Callable

import numpy as np
import soundfile as sf

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.core.runtime import helperexe, quitclock
from soundboard.i18n import _, keep_english
from soundboard.speech.voices import sapidirect
from soundboard.win import systools

log = logging.getLogger(__name__)

TTS_RATE = 22050
START_TIMEOUT_S = 30.0      # one step of a helper's start; a cold start is slow
START_MAX_S = 60.0          # ...and the whole start, while its steps keep coming
LINE_TIMEOUT_S = 30.0       # one sentence to a WAV file takes well under a second
IDLE_CLOSE_S = 300.0        # the helper unused this long is closed until the next line
IDLE_CHECK_S = 30.0         # how often that's looked at

_SCRIPT = r"""
# a PC whose rules lock PowerShell down can't load the speech engine here: say so (this
# is all it may still do)
if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
    'FAIL locked-down'; exit 1
}
# stdout as UTF-8 without a BOM (a pipe otherwise gets the OEM code page, e.g. IBM437)
$o = New-Object IO.StreamWriter([Console]::OpenStandardOutput(),
    (New-Object Text.UTF8Encoding $false))
$o.AutoFlush = $true
[Console]::SetOut($o)
$ErrorActionPreference = 'Stop'
# each AT line names the step that starts: where it stopped, when it does. The two kinds
# of voice don't need each other: one kind failing leaves the other
[Console]::Out.WriteLine('AT classic')
$s = $null; $def = ''; $list = @(); $desk = @{}; $why = ''
try {
    Add-Type -AssemblyName System.Speech
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    # the Windows default voice, put back for a line with no voice named (SelectVoice sticks)
    try { $def = $s.Voice.Name } catch {}
    [Console]::Out.WriteLine('AT list')
    $list = @($s.GetInstalledVoices() | Where-Object { $_.Enabled } |
        ForEach-Object { $_.VoiceInfo.Name + "`t" + $_.VoiceInfo.Culture.Name })
    foreach ($v in $s.GetInstalledVoices()) { $desk[$v.VoiceInfo.Name] = 1 }
} catch { $s = $null; $list = @(); $desk = @{}; $why = $_.Exception.GetType().Name }
# the newer voices, where Windows has them; one already listed as "<name> Desktop" is skipped
[Console]::Out.WriteLine('AT new')
$w = $null; $wv = @{}; $asTask = $null
try {
    $ns = 'Windows.Media.SpeechSynthesis'
    $null = [Type]::GetType("$ns.SpeechSynthesizer, $ns, ContentType=WindowsRuntime", $true)
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0].MakeGenericMethod(
        [Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $w = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
    foreach ($v in [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices) {
        $n = $v.DisplayName
        if ($desk.ContainsKey($n) -or $desk.ContainsKey($n + ' Desktop')) { continue }
        $wv[$n] = $v
        $list += $n + "`t" + $v.Language
    }
} catch { $w = $null; $wv = @{} }
if (-not $s -and -not $wv.Count) { [Console]::Out.WriteLine('FAIL ' + $why); exit 1 }
# no classic voice to be the default: the newer ones' own default is
$dw = ''
if (-not $desk.Count -and $wv.Count) {
    $dw = $w.Voice.DisplayName
    if (-not $wv.ContainsKey($dw)) { $dw = @($wv.Keys)[0] }
}
[Console]::Out.WriteLine('READY ' + ($list -join '|'))
[Console]::Out.Flush()
$utf8 = [Text.Encoding]::UTF8
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($line -eq $null) { break }
    try {
        $f = $line.Split(' ')
        $name = ''
        if ($f[0] -ne '-') { $name = $utf8.GetString([Convert]::FromBase64String($f[0])) }
        $out = $utf8.GetString([Convert]::FromBase64String($f[2]))
        $text = $utf8.GetString([Convert]::FromBase64String($f[3]))
        if (-not $name) { $name = $dw }
        if ($name -and $wv.ContainsKey($name)) {
            $w.Voice = $wv[$name]
            try { $w.Options.SpeakingRate = [Math]::Pow(2, [int]$f[1] / 10.0) } catch {}
            $t = $asTask.Invoke($null, @($w.SynthesizeTextToStreamAsync($text)))
            $t.Wait()
            $st = $t.Result
            $in = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($st)
            $fs = [System.IO.File]::Create($out)
            try { $in.CopyTo($fs) } finally { $fs.Close(); $in.Close(); $st.Dispose() }
        } elseif (-not $s) {
            throw (New-Object System.Collections.Generic.KeyNotFoundException(
                'no such voice on this PC'))
        } else {
            if ($name) { $s.SelectVoice($name) } elseif ($def) { $s.SelectVoice($def) }
            $s.Rate = [int]$f[1]
            $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(RATE,
                [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
                [System.Speech.AudioFormat.AudioChannel]::Mono)
            $s.SetOutputToWaveFile($out, $fmt)
            $s.Speak($text)
            $s.SetOutputToNull()
        }
        [Console]::Out.WriteLine('OK')
    } catch {
        if ($s) { $s.SetOutputToNull() }
        # Windows' number for it first: the app's log may say that, never the words
        $x = $_.Exception
        while ($x.InnerException) { $x = $x.InnerException }
        [Console]::Out.WriteLine(('ERR {0:X8} ' -f $x.HResult) +
            ($_.Exception.Message -replace "`r?`n", ' '))
    }
    [Console]::Out.Flush()
}
""".replace("RATE", str(TTS_RATE))


def parse_voices(listing: str) -> tuple[list[str], dict[str, str]]:
    """The READY line's "name<TAB>language|…" into (names, {name: language})."""
    names, langs = [], {}
    for entry in listing.strip().split("|"):
        name, _, lang = entry.partition("	")
        name = name.strip()
        if name and name not in langs:
            names.append(name)
            langs[name] = lang.strip()
    return names, langs


VOICE_CACHE = "win_voices"   # the speech settings' key for remember_voices' entry


def remember_voices(names: list[str], langs: dict[str, str], fp) -> dict:
    """The helper's voice list, to keep in the speech settings under VOICE_CACHE, for
    the Windows voices fingerprint `fp` (winvoices.fingerprint) it was listed with."""
    return {"fp": sorted(fp), "voices": [[n, langs.get(n, "")] for n in names]}


def remembered_voices(entry, fp) -> tuple[list[str], dict[str, str]] | None:
    """(names, {name: language}) from a remember_voices entry, if it was listed with
    these same Windows voices (`fp`); None if it wasn't, or the entry is bad. Listing
    them meant starting the helper (~2 s and 85 MB, kept for 5 min) at every launch."""
    if not fp or not isinstance(entry, dict) or entry.get("fp") != sorted(fp):
        return None
    rows = entry.get("voices")
    if not isinstance(rows, list) or not all(
            isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) for x in r)
            for r in rows):
        return None
    names, langs = [], {}
    for name, lang in rows:
        if name and name not in langs:
            names.append(name)
            langs[name] = lang
    return names, langs


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


POWERSHELL, DIRECT = "powershell", "direct"
WAYS = (POWERSHELL, DIRECT)     # the helpers that can read, in the order they're tried


def told[E: Exception](kind: Callable[..., E], say: Callable[[], str], *args,
                       english: str = "") -> E:
    """kind(text, *args), its text for the log and the count: always the English of `say`
    (a lambda around `_()`), or `english` for more than the user needs. What the user reads
    (errors.plain) is `say` in their language."""
    said = keep_english(say)
    e = kind(english or said.english, *args)
    e.problem = errors.Problem(errors.clean(said))   # type: ignore[attr-defined]
    return e


def no_answer() -> str:
    """The words for a voice's helper that ended or hung under a line."""
    return _("the voice stopped answering. It starts again on its own; try the line again.")


def cant_read() -> str:
    """The words for a voice that said no to a line (its own reason is for the log)."""
    return _("the voice couldn't read that line")


class LineError(RuntimeError):
    """A line that couldn't be spoken (made by `told`: str() is English); `word`: why, for the log's
    count (one of usagelog.EXTRA["why"]), with an error's number (`code`) when it has one."""

    def __init__(self, text: str, word: str, code: int = 0):
        super().__init__(text)
        self.word, self.code = word, code


NO_VOICE = 0x80131577       # a helper's number for a voice that isn't on this PC
_ERR = re.compile(r"ERR (?:([0-9A-F]{8}) )?(.*)", re.DOTALL)


def _said_no(ans: str) -> LineError:
    """A helper's answer to a line it couldn't read, as an error."""
    m = _ERR.fullmatch(ans)
    if m is None:
        return told(LineError, no_answer, "stopped", english="speech engine stopped")
    code = int(m[1] or "0", 16)
    if code == NO_VOICE:
        return told(LineError, lambda: _("that voice isn't on this PC"), "no-voice",
                    english=m[2])
    return told(LineError, cant_read, "voice-error", code, english=m[2])


def why_failed(e: BaseException) -> dict:
    """Why a line wasn't spoken, for the log's count (usagelog.EXTRA): fixed words and
    an error's number, never the text, the voice's name or a path."""
    code = 0
    if isinstance(e, LineError):
        word, code = e.word, e.code
    elif isinstance(e, _NoStart):
        word = "no-start"
        if e.why[:1] == ("line",):
            word = "no-answer" if e.why[1] == "no-answer" else "stopped"
    elif isinstance(e, MemoryError):
        word = "memory"
    elif isinstance(e, sf.LibsndfileError):   # it said it was done, with no sound in the file
        word = "damaged"
    elif isinstance(e, OSError):
        code = getattr(e, "winerror", None) or e.errno or 0
        word = ("disk-full" if e.errno == errno.ENOSPC else
                "no-access" if isinstance(e, PermissionError) else "system")
    else:
        word = "other"
    return {"why": word, "code": code} if code else {"why": word}


class _NoStart(RuntimeError):
    """A helper didn't start, or stopped answering (made by `told`: str() is English); `why`: up
    to two fixed words for the count (usage.failed "speech-start")."""

    def __init__(self, text: str, *why: str):
        super().__init__(text)
        self.why = why


def _ps_command() -> list[str]:
    enc = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    # by its full path: a PC whose PATH has lost PowerShell's folder still has it there
    return [systools.tool("powershell"), "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]


class SapiTTS:
    # the way that works on this PC, for the whole run: one that failed isn't waited for
    # again by every line and every Hear it (each makes a SapiTTS of its own)
    _first = POWERSHELL

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._out: queue.Queue[str | None] = queue.Queue()   # the process's stdout lines
        self._lock = threading.Lock()
        self.voices: list[str] = []
        self.voice_langs: dict[str, str] = {}   # voice name -> its language, like "de-DE"
        self.listed: tuple[list[str], dict[str, str]] | None = None   # the helper's own last list
        self.error = ""
        self._clock = time.monotonic
        self._used = 0.0                    # when the helper last started or spoke
        self._idle_thread: threading.Thread | None = None
        self._way = POWERSHELL              # the helper running (or last run): WAYS
        self._closes = 0                    # close() calls: one ends a start on its way

    def _start(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        closes = self._closes
        first = SapiTTS._first
        said: _NoStart | None = None
        for way in (first, *(w for w in WAYS if w != first)):
            try:
                line = self._start_way(way)
            except _NoStart as e:
                if self._closes != closes:   # the app closed it: nothing's wrong
                    raise
                said = said or e
                log.info("Windows speech (%s) didn't start: %s", way, " ".join(e.why))
                usage.failed("speech-start", way, *e.why)
                continue
            SapiTTS._first = way
            break
        else:
            SapiTTS._first = POWERSHELL
            assert said is not None
            raise said
        self.voices, self.voice_langs = parse_voices(line[5:])
        self.listed = (list(self.voices), dict(self.voice_langs))
        log.info("Windows speech ready: %s", ", ".join(self.voices) or "no voices")
        self._used = self._clock()
        self._way = way
        if self._idle_thread is None:   # (the lock is held: see close_if_idle)
            self._idle_thread = threading.Thread(target=self._idle_loop, name="tts-idle",
                                                 daemon=True)
            self._idle_thread.start()

    def _start_way(self, way: str) -> str:
        """Start the helper `way` and wait for its READY line. Raises _NoStart."""
        try:
            self._proc = p = subprocess.Popen(
                _ps_command() if way == POWERSHELL else helperexe.command(sapidirect.ARG),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                # errors="replace": one odd byte must never kill the reader thread
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self._proc = None
            code = getattr(e, "winerror", None)
            raise told(_NoStart, lambda e=e: _("Windows speech didn't start: {error}",
                                               error=errors.plain(e)),
                       f"err-{code}" if code else f"errno-{e.errno or 0}") from None
        # read on a thread so a hung helper can't hold the lock (and every line) forever
        self._out = queue.Queue()
        threading.Thread(target=_pump, args=(p.stdout, self._out),
                         name="tts-stdout", daemon=True).start()
        step, end = "start", time.monotonic() + START_MAX_S
        while True:
            try:
                line = self._readline(max(0.0, min(START_TIMEOUT_S, end - time.monotonic())))
            except RuntimeError as e:
                raise told(_NoStart, no_answer, "no-answer", step, english=str(e)) from None
            if not line.startswith("AT "):
                break
            step = line[3:]
        if line.startswith("READY"):
            return line
        code = getattr(p, "returncode", None) if p.poll() is not None else None
        self._drop()
        said = line[5:].strip() if line.startswith("FAIL ") else ""
        if said:
            raise told(_NoStart, lambda: _("Windows speech didn't start: it isn't working on "
                                           "this PC"), said, step)
        if code is None:
            code = getattr(p, "returncode", None)
        raise told(_NoStart, lambda: _("Windows speech didn't start: it stopped right away"),
                   f"exit-{(code or 0) & 0xFFFFFFFF}", step)

    def _idle_loop(self):
        while True:
            time.sleep(IDLE_CHECK_S)
            if self.close_if_idle():
                return

    def close_if_idle(self) -> bool:
        """Close the helper if it hasn't spoken for IDLE_CLOSE_S (the voice list is
        kept; the next line starts it again). True once no helper is running: the
        watcher then ends, and the next start begins a new one."""
        with self._lock:
            if self._proc is not None and self._clock() - self._used >= IDLE_CLOSE_S:
                log.info("Windows speech unused for %.0f min: closed until the next line",
                         IDLE_CLOSE_S / 60)
                self.close()
            if self._proc is None:
                self._idle_thread = None
                return True
            return False

    def voice_for(self, lang: str, prefer: str = "", among: list[str] | None = None) -> str:
        """A voice that speaks `lang` ("de", "zh", "pt-BR"…): `prefer` if it does,
        else the first one installed; "" when Windows has none. For a language with
        a country, a voice from that country comes first, then any of the language
        (a zh-CN voice reads Traditional Chinese too). `among`: only these voices."""
        voices = self.voices if among is None else among
        if among is not None and prefer not in among:
            prefer = ""
        want = lang.lower()
        base = want.split("-")[0]

        def tag(name: str) -> str:
            return self.voice_langs.get(name, "").lower()

        def exact(name: str) -> bool:
            return "-" in want and tag(name) == want

        def speaks(name: str) -> bool:
            return tag(name).split("-")[0] == base
        for ok in (exact, speaks):
            if prefer and ok(prefer):
                return prefer
            if v := next((v for v in voices if ok(v)), ""):
                return v
        return ""

    @property
    def running(self) -> bool:
        """The helper is up (a line now won't wait for it to start)."""
        p = self._proc
        return p is not None and p.poll() is None

    def use_listing(self, names: list[str], langs: dict[str, str]) -> list[str]:
        """Take the voice list remembered from an earlier run (remembered_voices)
        instead of starting the helper to list them: it starts on the first line."""
        with self._lock:
            if self._proc is None:
                self.voices, self.voice_langs = list(names), dict(langs)
                self.error = ""
            return self.voices

    def warm_up(self) -> list[str]:
        with self._lock:
            closes = self._closes
            try:
                self._start()
                self.error = ""
            except (OSError, RuntimeError) as e:
                if self._closes != closes:   # let go while it started: nothing's wrong
                    log.info("Windows speech was closed while it started")
                    return self.voices
                self.error = errors.plain(e)
                log.warning("text-to-speech unavailable: %s", e)
            return self.voices

    def refresh(self) -> list[str]:
        """Look for voices again (one was just installed in Windows settings)."""
        with self._lock:
            self.close()
        return self.warm_up()

    def reader_of(self, voice: str) -> str:
        """What reads `voice`'s lines, as one of usagelog.EXTRA["reader"]."""
        return self._way

    def synth(self, text: str, voice: str = "", rate: int = 0) -> tuple[np.ndarray, int]:
        """Speak `text` into memory: (float32 mono samples, sample rate)."""
        text = " ".join(text.split())
        if not text:
            return np.zeros(0, np.float32), TTS_RATE
        fd, path = tempfile.mkstemp(prefix="sb-tts-", suffix=".wav")
        os.close(fd)
        try:
            with self._lock:
                try:
                    ans = self._ask(path, text, voice, rate)
                except _NoStart as e:
                    # it stopped or hung on this line: read by the other way, once
                    closes = self._closes
                    way = self._way
                    if not e.why or e.why[0] != "line":
                        raise
                    log.warning("Windows speech (%s) lost a line: %s", way, " ".join(e.why))
                    usage.failed("speech-start", way, *e.why)
                    SapiTTS._first = next(w for w in WAYS if w != way)
                    try:
                        ans = self._ask(path, text, voice, rate)
                    except _NoStart:
                        if self._closes == closes:
                            SapiTTS._first = POWERSHELL
                        raise e from None
            if ans != "OK":
                raise _said_no(ans)
            data, sr = sf.read(path, dtype="float32", always_2d=False)
            return np.ascontiguousarray(data, np.float32), int(sr)
        finally:
            _remove(path)

    def _ask(self, path: str, text: str, voice: str, rate: int) -> str:
        """The helper's answer to one line. Raises _NoStart ("line", …) when it stopped or
        hung on it, unless the app closed it. (The lock is held.)"""
        self._start()
        closes = self._closes
        words = [_b64(voice) if voice else "-", str(int(max(-10, min(10, rate)))),
                 _b64(path), _b64(text)]
        if self._way == DIRECT:
            words.append(str(TTS_RATE))
        p = self._proc
        if p is None or p.stdin is None:   # closed under us
            raise told(_NoStart, no_answer, english="speech engine stopped")
        try:
            p.stdin.write(" ".join(words) + "\n")
            p.stdin.flush()
            ans = self._readline(LINE_TIMEOUT_S)
        except (OSError, ValueError):   # its pipe is gone
            ans = ""
        except RuntimeError as e:
            raise told(_NoStart, no_answer, "line", "no-answer", english=str(e)) from None
        self._used = self._clock()
        if not ans:
            self._drop()
            raise told(_NoStart, no_answer,
                       *(("line", "ended") if self._closes == closes else ()),
                       english="speech engine stopped")
        return ans

    def _readline(self, timeout: float) -> str:
        """The process's next line; "" if it ended. A process that doesn't answer in
        time is killed (the next line starts a fresh one)."""
        try:
            line = self._out.get(timeout=timeout)
        except queue.Empty:
            log.warning("Windows speech didn't answer in %.0f s; restarting it", timeout)
            p, self._proc = self._proc, None
            _stop_proc(p, gentle=False)
            raise RuntimeError("Windows speech stopped answering. It restarts on its own; "
                               "try the line again.") from None
        return (line or "").strip()

    def release_idle(self):
        """Close the Windows speech helper between requests."""
        if self._lock.acquire(blocking=False):
            try:
                SapiTTS.close(self)
            finally:
                self._lock.release()

    def _drop(self):
        p, self._proc = self._proc, None
        _stop_proc(p, gentle=True)

    def close(self):
        self._closes += 1
        self._drop()


def _stop_proc(p, *, gentle: bool = False):
    """Shut down a helper process, close its pipes, and reap it so Popen.__del__
    never runs on a half-closed handle during garbage collection."""
    if p is None:
        return
    try:
        close = getattr(getattr(p, "stdin", None), "close", None)
        if close is not None:
            close()
    except OSError:
        pass
    wait = getattr(p, "wait", None)
    if gentle:
        try:
            if wait is None:
                gentle = False
            else:
                wait(timeout=quitclock.left(2))
        except Exception:  # noqa: BLE001 - TimeoutExpired, OSError
            gentle = False
    if not gentle:
        try:
            p.kill()
        except OSError:
            pass
        if wait is not None:
            try:   # let go of its .wav and reap its handle
                wait(timeout=quitclock.left(2))
            except (subprocess.TimeoutExpired, OSError):
                pass
    try:
        close = getattr(getattr(p, "stdout", None), "close", None)
        if close is not None:
            close()
    except OSError:
        pass


def _remove(path: str):
    """Delete a line's temporary .wav. One a stuck speech process still holds (it was
    just killed, and Windows lets go a moment later) is left for the temp folder's
    clean-up: it once failed the next line with WinError 32."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        log.debug("couldn't delete %s", path, exc_info=True)


def _pump(stream, out: queue.Queue):
    """Hand a process's output lines to `out`, then None when it ends."""
    try:
        for line in stream:
            out.put(line)
    except (OSError, ValueError):
        pass
    out.put(None)


class Speaker:
    """Say lines one at a time, in order, on a background thread.

    `play(stereo_float32, rate)` is called for each synthesized line; the speaker
    then waits for the line's length before starting the next. `on_error(msg)`
    reports a line that couldn't be spoken."""

    def __init__(self, tts: SapiTTS, play: Callable[[np.ndarray, int], None],
                 on_error: Callable[[str], None] = lambda m: None):
        self.tts, self.play, self.on_error = tts, play, on_error
        self.voice = ""
        self.rate = 0
        self._q: deque[tuple[str, str | None]] = deque(maxlen=20)
        self._wake = threading.Event()
        self._cancel = threading.Event()
        self._gen = 0           # bumped by stop(); a line from an older gen is dropped
        self._busy_until = 0.0
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="tts-speaker", daemon=True)
        self._thread.start()

    def say(self, text: str, voice: str | None = None):
        """Queue a line; `voice` overrides `self.voice` for this line only."""
        if text.strip():
            self._q.append((text, voice))
            self._wake.set()

    def stop(self):
        """Drop anything queued and cut the current line's wait short."""
        self._gen += 1
        self._q.clear()
        self._cancel.set()
        self._busy_until = 0.0

    def close(self, timeout: float = 2.0):
        """Stop for good: drop the queue and end the background thread (a line being
        synthesized right now finishes first, at most `timeout` is waited for it)."""
        self._closed = True
        self.stop()
        self._wake.set()
        if self._thread is not threading.current_thread():
            self._thread.join(quitclock.left(timeout))

    @property
    def busy(self) -> bool:
        return bool(self._q) or time.monotonic() < self._busy_until

    def _run(self):
        while not self._closed:
            self._wake.wait()
            self._wake.clear()
            while not self._closed:
                gen = self._gen     # read before popping, so a stop() in between is seen
                try:
                    text, voice = self._q.popleft()
                except IndexError:
                    break
                self._cancel.clear()
                voice = self.voice if voice is None else voice
                try:
                    mono, sr = self.tts.synth(text, voice, self.rate)
                except Exception as e:  # noqa: BLE001
                    if gen != self._gen:   # stopped, or the app closing: nobody waits for it
                        log.info("a line that was stopped didn't get spoken: %s", e)
                        continue
                    log.warning("text-to-speech failed: %s", e, extra={
                        **why_failed(e), "reader": self.tts.reader_of(voice)})
                    self.on_error(errors.plain(e))
                    continue
                if gen != self._gen:
                    continue
                if not len(mono):
                    # nothing came out: the voice can't read this language or script
                    self.on_error(_("this voice can't read that text"))
                    continue
                try:
                    self.play(np.repeat(mono[:, None], 2, axis=1), sr)
                except Exception as e:  # noqa: BLE001 - keep speaking the next lines
                    log.warning("couldn't play a spoken line: %s", e)
                    self.on_error(errors.plain(e))
                    continue
                dur = len(mono) / sr
                self._busy_until = time.monotonic() + dur
                self._cancel.wait(dur + 0.08)
