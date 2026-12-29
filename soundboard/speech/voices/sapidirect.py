"""Windows' voices without PowerShell: the second way SapiTTS (tts.py) can speak.

The PowerShell helper can't work on every PC: a rule on the PC can lock PowerShell down
so it can't load the speech engine, .NET's speech part can be broken, or it just never
answers. This is a helper process of our own that asks Windows' speech engine (SAPI)
directly and talks to the app in the same way, a line at a time:

    app ── "<voice> <rate> <file> <text> <hz>" (base64) ──> helper: a .wav in <file>
        <── "READY name<TAB>language|…", then "OK" or "ERR <number> <why>" per line

It finds the classic desktop voices and the newer ones, by the names the PowerShell
helper gives them. In a process of its own, as a voice that hangs can then be ended. It
quits when the app closes its input.
"""
from __future__ import annotations

import base64
import ctypes
import os
import sys
from ctypes import POINTER, byref, c_int, c_long, c_ulong, c_ulonglong, c_void_p, c_wchar_p

from engine.capture.appcom import (CLSCTX_ALL, GUID, WAVEFORMATEX, Com, ComError)

ARG = "--speech-helper"

CLSID_SpVoice = GUID.of("96749377-3391-11D2-9EE3-00C04F797396")
IID_ISpVoice = GUID.of("6C44DF74-72B9-4992-A1EC-EF996E0422D4")
CLSID_SpStream = GUID.of("715D9C59-4442-11D2-9605-00C04F8EE628")
IID_ISpStream = GUID.of("12E3CCA9-7518-44C5-A5E7-BA5A79CB929E")
CLSID_SpObjectTokenCategory = GUID.of("A910187F-0C7A-45AC-92CC-59EDAFB77B53")
IID_ISpObjectTokenCategory = GUID.of("2D3D3845-39AF-4850-BBF9-40B49780011D")
SPDFID_WaveFormatEx = GUID.of("C31ADBAE-527F-4FF5-A230-F62BB61FF70C")
SPFM_CREATE_ALWAYS = 3
SPF_IS_NOT_XML = 16
COINIT_APARTMENTTHREADED = 2

# where the voices are listed: the classic desktop ones, then the newer ones
CATEGORIES = (r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices",
              r"HKEY_CURRENT_USER\SOFTWARE\Microsoft\Speech\Voices",
              r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices")


def _create(clsid: GUID, iid: GUID, what: str) -> Com:
    out = c_void_p()
    hr = ctypes.windll.ole32.CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid),
                                              byref(out))
    if hr < 0:
        raise ComError(hr, what)
    return Com(out.value)


def _string(key: Com, name: str) -> str:
    """A text value of a voice's registry key ("" when it has none)."""
    out = c_void_p()
    try:
        key.call(6, (c_wchar_p, POINTER(c_void_p)), name, byref(out))   # GetStringValue
        return ctypes.wstring_at(out.value) if out.value else ""
    except ComError:
        return ""
    finally:
        if out.value:
            ctypes.windll.ole32.CoTaskMemFree(out)


def language(codes: str) -> str:
    """A voice's language ("409;9", hexadecimal) as its name ("en-US"); "" if unknown."""
    try:
        lcid = int(codes.split(";")[0], 16)
    except ValueError:
        return ""
    buf = ctypes.create_unicode_buffer(85)
    n = ctypes.windll.kernel32.LCIDToLocaleName(lcid, buf, len(buf), 0)
    return buf.value if n else ""


class Voices:
    """Windows' speech engine, on the thread that made it."""

    def __init__(self):
        ctypes.windll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        self._voice = _create(CLSID_SpVoice, IID_ISpVoice, "SpVoice")
        self._tokens: dict[str, Com] = {}
        self.names: list[tuple[str, str]] = []   # (name, language)
        for cat in CATEGORIES:
            try:
                self._list(cat)
            except ComError:   # (this PC has no such list)
                continue

    def _list(self, category: str):
        cat = _create(CLSID_SpObjectTokenCategory, IID_ISpObjectTokenCategory, "voice list")
        with cat:
            cat.call(15, (c_wchar_p, c_int), category, 0)                      # SetId
            found = c_void_p()
            cat.call(18, (c_wchar_p, c_wchar_p, POINTER(c_void_p)), None, None,
                     byref(found))                                             # EnumTokens
            with Com(found.value) as tokens:
                while True:
                    out, n = c_void_p(), c_ulong()
                    hr = tokens.call(3, (c_ulong, POINTER(c_void_p), POINTER(c_ulong)),
                                     1, byref(out), byref(n))                  # Next
                    if hr != 0 or not out.value:
                        return
                    self._add(Com(out.value))

    def _add(self, token: Com):
        attrs = c_void_p()
        try:
            token.call(9, (c_wchar_p, POINTER(c_void_p)), "Attributes", byref(attrs))  # OpenKey
        except ComError:   # half an uninstalled voice
            token.release()
            return
        with Com(attrs.value) as key:
            name, lang = _string(key, "Name"), language(_string(key, "Language"))
        # a newer voice whose classic one is listed already is the same person
        if not name or name in self._tokens or f"{name} Desktop" in self._tokens:
            token.release()
            return
        self._tokens[name] = token
        self.names.append((name, lang))

    def say(self, text: str, voice: str, rate: int, path: str, hz: int):
        """`text` into the .wav `path`: 16-bit mono at `hz`. Raises OSError, or KeyError
        for a voice that isn't there."""
        token = self._tokens[voice] if voice else None
        self._voice.call(18, (c_void_p,), token.ptr if token else None, what="that voice")
        self._voice.call(28, (c_long,), max(-10, min(10, rate)))               # SetRate
        fmt = WAVEFORMATEX(1, 1, hz, hz * 2, 2, 16, 0)
        with _create(CLSID_SpStream, IID_ISpStream, "SpStream") as out:
            out.call(17, (c_wchar_p, c_int, POINTER(GUID), POINTER(WAVEFORMATEX), c_ulonglong),
                     path, SPFM_CREATE_ALWAYS, byref(SPDFID_WaveFormatEx), byref(fmt), 0,
                     what="the sound file")                                    # BindToFile
            try:
                self._voice.call(13, (c_void_p, c_int), out.ptr, 1)            # SetOutput
                self._voice.call(20, (c_wchar_p, c_ulong, c_void_p), text, SPF_IS_NOT_XML,
                                 None, what="the voice")                       # Speak
            finally:   # (not SetOutput(None): that asks for the PC's sound device, and one
                # without any then failed every line)
                out.call(18, ())                                               # Close


def _text(word: str) -> str:
    return base64.b64decode(word).decode("utf-8")


def serve(voices: Voices, lines, answer) -> None:
    """Answer the app's `lines` until they end."""
    for line in lines:
        try:
            voice, rate, path, text, hz = line.split()
            voices.say(_text(text), "" if voice == "-" else _text(voice), int(rate),
                       _text(path), int(hz))
        except KeyError:
            answer("ERR 80131577 no such voice on this PC")   # (tts.NO_VOICE)
        except (OSError, ValueError) as e:
            code = getattr(e, "hr", 0) or getattr(e, "winerror", 0) or 0
            answer(f"ERR {code & 0xFFFFFFFF:08X} " + " ".join(str(e).split()))
        else:
            answer("OK")


def _pipe(number: int, mode: str):
    """The app's pipe: a windowed build has no sys.stdin / sys.stdout to use."""
    import msvcrt
    k32 = ctypes.WinDLL("kernel32")
    k32.GetStdHandle.restype = c_void_p
    k32.GetStdHandle.argtypes = [c_ulong]
    flag = os.O_RDONLY if mode == "r" else 0
    fd = msvcrt.open_osfhandle(k32.GetStdHandle(number & 0xFFFFFFFF) or 0, flag)
    return open(fd, mode, encoding="utf-8", newline="\n", closefd=False)


def child_main() -> int:
    """The helper process (main.py ARG)."""
    if sys.platform != "win32":
        return 2
    lines, out = _pipe(-10, "r"), _pipe(-11, "w")

    def answer(text: str):
        out.write(text + "\n")
        out.flush()
    try:
        voices = Voices()
    except OSError as e:
        answer(f"FAIL {type(e).__name__}-{getattr(e, 'hr', 0):08X}")
        return 1
    answer("READY " + "|".join(f"{n}\t{lang}" for n, lang in voices.names))
    serve(voices, lines, answer)
    return 0
