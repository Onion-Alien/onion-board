"""Why a sound device didn't open, as one fixed word: for the log line's `why` (usagelog.py
sends it, never the device's name) and to tell a device that simply isn't there (unplugged:
nothing is wrong) from one that is there and won't open.

The native lanes give miniaudio's ma_result with Windows' own number (nativeengine.open), the
mic PortAudio's error with Windows' number in it."""
from __future__ import annotations

from typing import Any

UNPLUGGED = "unplugged"   # not in Windows' list: the usual case, never a warning
CHANGED = "changed"       # Windows took it away meanwhile (AUDCLNT_E_DEVICE_INVALIDATED)
IN_USE = "in-use"         # another app has it to itself
DENIED = "not-allowed"    # Windows says no (its microphone privacy switch)
FORMAT = "format"         # it can't play or record the way we ask
EXCLUSIVE = "exclusive"   # it only opens in the other share mode
SERVICE = "no-service"    # Windows' audio service isn't running
DRIVER = "driver"         # the driver failed to make the stream
LISTED = "listed"         # Windows lists it, and a re-scan didn't help (devicecontrol)
SAME_NAME = "same-name"   # two devices answer to that name
OTHER = "other"           # (its number says which)
WHYS = frozenset((UNPLUGGED, CHANGED, IN_USE, DENIED, FORMAT, EXCLUSIVE, SERVICE, DRIVER,
                  LISTED, SAME_NAME, OTHER))
# what the device was for: a line's `dev`
DEVS = frozenset(("send", "headphones", "stream", "copy", "mic"))
DEV_OF = {"main": "send", "mon": "headphones", "obs": "stream", "mic": "mic", "copy": "copy"}

# how a device that didn't open as asked plays after all (nativeengine.open_ways): a line's `way`
WAYS = {"a bigger buffer": "bigger-buffer", "DirectSound": "directsound", "WinMM": "winmm",
        "ALSA": "alsa", "exclusive mode": "exclusive", "the default device": "default"}
OWN_CHANNELS = "own-channels"   # ...and a mic: with every channel it has, not the usual two

# how a mic that didn't open in that format is listed (listed_as): fixed words, never its name
CHANNELS = ("0", "1", "2", "3-4", "5-8", "9-plus")
RATES = frozenset(("8000", "16000", "22050", "24000", "32000", "44100", "48000", "88200", "96000",
                   "176400", "192000", "other"))
APIS = {"WASAPI": "wasapi", "DirectSound": "directsound", "MME": "mme", "WDM-KS": "wdm-ks",
        "ALSA": "alsa"}

# miniaudio.h's ma_result
_NATIVE = {-6: DENIED, -19: IN_USE, -22: CHANGED, -47: SERVICE, -200: FORMAT, -201: FORMAT,
           -202: EXCLUSIVE, -203: SERVICE, -204: UNPLUGGED, -401: DRIVER, -402: DRIVER}
# portaudio.h's PaErrorCode
_PORTAUDIO = {-9998: FORMAT, -9997: FORMAT, -9996: CHANGED, -9994: FORMAT, -9985: IN_USE}
GONE = 0x88890004   # AUDCLNT_E_DEVICE_INVALIDATED
# Windows' (HRESULT), as PortAudio and the native engine hand it on
_WINDOWS = {GONE: CHANGED, 0x88890008: FORMAT, 0x8889000A: IN_USE, 0x8889000E: EXCLUSIVE,
            0x8889000F: DRIVER, 0x88890010: SERVICE, 0x80070005: DENIED, 0x800706BA: SERVICE}


class WontOpen(RuntimeError):
    """A device that didn't open: the words to show, and why (one of WHYS)."""

    def __init__(self, text: str, why: str = OTHER, code: int = 0):
        super().__init__(text)
        self.why, self.code = why, code


def native(result: int, err: int, hr: int = 0) -> str:
    """nativeengine.open's: ob_eng_open's answer, ob_eng_open_err's and ob_eng_open_hr's."""
    if result == -2:
        return UNPLUGGED
    if result == -4:
        return SAME_NAME
    return _WINDOWS.get(hr & 0xFFFFFFFF) or _NATIVE.get(err, OTHER)


def service_down() -> bool:
    """Windows' audio service isn't running, so no device opens at all. The error doesn't say
    so: PortAudio and miniaudio both give "invalid sample rate" / "format not supported" (seen
    with the service stopped), so it's asked of Windows, after an open that failed."""
    from engine.mic import micadmin
    return (micadmin._service_states() or {}).get("Audiosrv", "Running") != "Running"


def of(e: BaseException) -> tuple[str, int]:
    """(why, the error's number or 0) for a failed open."""
    if isinstance(e, WontOpen):
        return e.why, e.code
    args: Any = e.args   # (sounddevice.PortAudioError: text, PaErrorCode, (api, number, text))
    try:
        if len(args) > 2:
            code = int(args[2][1])
            return _WINDOWS.get(code & 0xFFFFFFFF, OTHER), code
        if len(args) > 1:
            return _PORTAUDIO.get(int(args[1]), OTHER), int(args[1])
    except (TypeError, ValueError, IndexError):
        pass
    return OTHER, 0


def is_gone(e: BaseException) -> bool:
    """Opening it failed because Windows doesn't have the device any more."""
    return of(e)[1] & 0xFFFFFFFF == GONE


def listed_as(channels: int, rate: float, api: str) -> dict:
    """For the log line's `extra`: how many channels the mic is listed with, its sample rate
    and the sound system that lists it."""
    n = next((w for w, top in zip(CHANNELS, (0, 1, 2, 4, 8)) if channels <= top), CHANNELS[-1])
    hz = str(int(rate))
    return {"channels": n, "rate": hz if hz in RATES else "other",
            "api": next((w for k, w in APIS.items() if k in api), "other")}


def extra(key: str, why: str, code: int = 0) -> dict:
    """The log line's `extra` for usagelog: what the device was for, why, the number."""
    return {"dev": DEV_OF.get(key, ""), "why": why, "code": code}
