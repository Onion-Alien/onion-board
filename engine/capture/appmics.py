"""Windows' recording and playback endpoints asked now (not PortAudio's list from
start-up): whether a mic opens and is silent, a short recording of one, the
active devices' names and a watch that says when they may have changed. The mic
helper runs mic_is_silent (without numpy).
Part of engine.capture.appaudio, which re-exports all of it.
"""
from __future__ import annotations

import ctypes
import logging
import struct
import threading
import time
import typing
from ctypes import (POINTER, byref, c_float, c_int, c_int64, c_uint, c_ulong, c_void_p,
                    c_wchar_p, cast)

if typing.TYPE_CHECKING:
    import numpy as np
else:
    try:
        import numpy as np
    except ImportError:   # the mic helper (engine/mic/michelper.py) ships without numpy:
        np = None         # it only uses mic_is_silent(), which never needs it

from engine.capture.appcom import (AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, CLSCTX_ALL,
                                   Com, ComError, DEVICE_STATE_ACTIVE, E_CAPTURE, E_RENDER, GUID,
                                   IID_IAudioCaptureClient, IID_IAudioClient,
                                   KSDATAFORMAT_SUBTYPE_IEEE_FLOAT, WAVEFORMATEX,
                                   WAVEFORMATEXTENSIBLE, WAVE_FORMAT_EXTENSIBLE,
                                   WAVE_FORMAT_IEEE_FLOAT, _co_init, _cotaskmem_str, _device_name,
                                   _enumerator, _render_devices, _win, to_stereo_f32)
if _win:
    from engine.capture.appcom import _ole32

log = logging.getLogger("engine.capture.appaudio")


IID_IAudioEndpointVolume = GUID.of("5CDF2C82-841E-4546-9722-0CF74078229A")
CAPTURE_ID = "{0.0.1.00000000}."   # a recording endpoint's id: this + its GUID
RENDER_ID = "{0.0.0.00000000}."    # ...a playback one's
DEVICE_IN_USE = 0x8889000A   # AUDCLNT_E_DEVICE_IN_USE: an app has it to itself


def mic_is_silent(guid: str, seconds: float = 1.0, wait: float = 8.0) -> bool | None:
    """Open the recording endpoint `guid` (as in MMDevices\\Audio\\Capture) for up to
    `seconds` and say whether it delivers nothing but exact zeros: True for digital
    silence (a quiet room still has noise, so a working mic never does), False at the
    first real sample. None when it can't tell: the mic isn't back within `wait`
    seconds, it's muted or at 0%, Windows refused, or too little audio came."""
    if not _win:
        return None
    own = _co_init()
    try:
        return _mic_is_silent(guid if guid.startswith("{") else "{" + guid + "}",
                              seconds, wait)
    except ComError:
        log.info("couldn't listen to mic %s", guid, exc_info=True)
        return None
    finally:
        if own:
            _ole32.CoUninitialize()


def mic_opens(guid: str, wait: float = 8.0) -> bool | None:
    """Whether an app can record the recording endpoint `guid` now: opened in shared mode
    and started for a moment, as a voice chat opens it (muted or not). False when Windows
    refuses (a mic left broken refuses every app the same way); None when it can't tell
    (not Windows, or the mic not active within `wait` seconds: unplugged, switched off)."""
    if not _win:
        return None
    own = _co_init()
    try:
        dev = _active_capture(guid if guid.startswith("{") else "{" + guid + "}", wait,
                              muted_too=True)
        if dev is None:
            return None
        with dev:
            _open_briefly(dev)
        return True
    except ComError:
        log.info("mic %s doesn't open", guid, exc_info=True)
        return False
    finally:
        if own:
            _ole32.CoUninitialize()


def output_free(guid: str) -> bool | None:
    """Whether the playback endpoint `guid` opens in shared mode now: False while another app
    has it to itself, or it's gone; None when it can't be asked."""
    hr = output_opens(guid)
    return None if hr is None else hr == 0


def output_opens(guid: str) -> int | None:
    """What Windows says to opening the playback endpoint `guid` in shared mode now: 0 (it
    opens), its error (DEVICE_IN_USE: another app has it to itself), or None when it can't be
    asked. Nothing is played, and what plays anywhere goes on."""
    if not _win:
        return None
    own = False
    try:
        own = _co_init()
        d, out, pfmt = c_void_p(), c_void_p(), c_void_p()
        with _enumerator() as en:
            en.call(5, (c_wchar_p, POINTER(c_void_p)), RENDER_ID + guid.lower(), byref(d),
                    what="GetDevice")
        with Com(d.value) as dev:
            dev.call(3, (POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)),
                     byref(IID_IAudioClient), CLSCTX_ALL, None, byref(out),
                     what="Activate(IAudioClient)")
        with Com(out.value) as client:
            client.call(8, (POINTER(c_void_p),), byref(pfmt), what="GetMixFormat")
            try:
                client.call(3, (c_ulong, c_ulong, c_int64, c_int64, c_void_p, c_void_p),
                            AUDCLNT_SHAREMODE_SHARED, 0, 0, 0, pfmt, None, what="Initialize")
            finally:
                _ole32.CoTaskMemFree(pfmt)
        return 0
    except ComError as e:
        log.debug("output %s isn't free: %s", guid, e)
        return e.hr
    finally:
        if own:
            _ole32.CoUninitialize()


def mic_open_report(guid: str, during=None, wait: float = 8.0) -> dict:
    """mic_opens() with what Windows said: {"opens": True/False/None, "format": its stream
    format, "frames": how much sound came, "hr": Windows' error, "call": the call it came
    from, "why"}. `during()` runs while the mic is open (what the audio engine has loaded
    then). For the mic effect's start log (micdiag): never raises."""
    if not _win:
        return {"opens": None, "why": "not Windows"}
    seen: dict = {}
    own = False
    try:
        own = _co_init()
        dev = _active_capture(guid if guid.startswith("{") else "{" + guid + "}", wait,
                              muted_too=True)
        if dev is None:
            return {"opens": None, "why": f"not active within {wait:.0f} s"}
        with dev:
            _open_briefly(dev, seen, during)
        return {"opens": True, **seen}
    except ComError as e:
        return {"opens": False, "hr": e.hr, "call": str(e).partition(" failed")[0], **seen}
    except Exception as e:  # noqa: BLE001 - only a look
        return {"opens": None, "why": type(e).__name__, **seen}
    finally:
        if own:
            _ole32.CoUninitialize()


def _format_text(pfmt) -> str:
    """A WAVEFORMATEX(TENSIBLE) in words: 48000 Hz, 2 ch, 32 bit, tag 0xfffe."""
    tag, channels, rate, _bytes, _align, bits = struct.unpack(
        "<HHIIHH", ctypes.string_at(pfmt, 16))
    return f"{rate} Hz, {channels} ch, {bits} bit, tag {tag:#x}"


def _open_briefly(dev: Com, seen: dict | None = None, during=None) -> None:
    """Open `dev` in shared mode in its own format, start it for 0.1 s, stop it. `seen`
    gets its format and how much sound came (`frames`, 0: none at all), and `during()`
    runs while it's started."""
    out = c_void_p()
    dev.call(3, (POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)),
             byref(IID_IAudioClient), CLSCTX_ALL, None, byref(out),
             what="Activate(IAudioClient)")
    with Com(out.value) as client:
        pfmt = c_void_p()
        client.call(8, (POINTER(c_void_p),), byref(pfmt), what="GetMixFormat")
        try:
            if seen is not None:
                seen["format"] = _format_text(pfmt)
            client.call(3, (c_ulong, c_ulong, c_int64, c_int64, c_void_p, c_void_p),
                        AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, pfmt, None,
                        what="Initialize")
        finally:
            _ole32.CoTaskMemFree(pfmt)
        client.call(10, (), what="Start")
        try:
            time.sleep(0.1)
            if during is not None:
                during()
            if seen is not None:
                waiting = c_ulong()
                try:
                    client.call(6, (POINTER(c_ulong),), byref(waiting), what="GetCurrentPadding")
                    seen["frames"] = waiting.value
                except ComError:   # it did open: not said is all
                    pass
        finally:
            client.call(11, (), what="Stop")


def _active_capture(guid: str, wait: float, muted_too: bool = False) -> Com | None:
    """The recording endpoint `guid` once it's active (right after an audio restart it
    takes a moment to be back), or None after `wait` seconds or when it's muted or at
    0% (silent on purpose; `muted_too`: then too)."""
    dev = None
    give_up = time.monotonic() + wait
    with _enumerator() as en:
        while dev is None:
            d, state, got = c_void_p(), c_ulong(), None
            try:
                en.call(5, (c_wchar_p, POINTER(c_void_p)), CAPTURE_ID + guid.lower(),
                        byref(d), what="GetDevice")
                got = Com(d.value)
                got.call(6, (POINTER(c_ulong),), byref(state), what="GetState")
                if state.value == DEVICE_STATE_ACTIVE:
                    dev, got = got, None
                    break
            except ComError:
                pass
            finally:
                if got is not None:
                    got.release()
            if time.monotonic() > give_up:
                return None
            time.sleep(0.25)
    if muted_too:
        return dev
    try:
        out = c_void_p()
        dev.call(3, (POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)),
                 byref(IID_IAudioEndpointVolume), CLSCTX_ALL, None, byref(out),
                 what="Activate(IAudioEndpointVolume)")
        with Com(out.value) as vol:
            muted, level = c_int(), c_float()
            vol.call(15, (POINTER(c_int),), byref(muted), what="GetMute")
            vol.call(9, (POINTER(c_float),), byref(level), what="GetMasterVolumeLevelScalar")
            if muted.value or level.value <= 0:
                dev.release()
                return None   # silent on purpose
    except BaseException:
        dev.release()
        raise
    return dev


def _mic_is_silent(guid: str, seconds: float, wait: float) -> bool | None:
    dev = _active_capture(guid, wait)
    if dev is None:
        return None
    with dev:
        out = c_void_p()
        dev.call(3, (POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)),
                 byref(IID_IAudioClient), CLSCTX_ALL, None, byref(out),
                 what="Activate(IAudioClient)")
        with Com(out.value) as client:
            pfmt = c_void_p()
            client.call(8, (POINTER(c_void_p),), byref(pfmt), what="GetMixFormat")
            try:
                # its own format: exact zeros are zero bytes in every sample format
                align = cast(pfmt, POINTER(WAVEFORMATEX))[0].nBlockAlign
                rate = cast(pfmt, POINTER(WAVEFORMATEX))[0].nSamplesPerSec
                client.call(3, (c_ulong, c_ulong, c_int64, c_int64, c_void_p, c_void_p),
                            AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, pfmt, None,
                            what="Initialize")
            finally:
                _ole32.CoTaskMemFree(pfmt)
            out = c_void_p()
            client.call(14, (POINTER(GUID), POINTER(c_void_p)), byref(IID_IAudioCaptureClient),
                        byref(out), what="GetService(IAudioCaptureClient)")
            with Com(out.value) as cap:
                client.call(10, (), what="Start")
                try:
                    zeros = _all_zero(cap, align, seconds)
                finally:
                    client.call(11, (), what="Stop")
    if zeros is None:
        return False
    return True if zeros >= rate * seconds / 2 else None


def _all_zero(cap: Com, align: int, seconds: float) -> int | None:
    """How many frames came, all exact zeros; None at the first one that isn't."""
    n, frames, flags, data = c_uint(), c_uint(), c_ulong(), c_void_p()
    count = 0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(0.01)
        while True:
            cap.call(5, (POINTER(c_uint),), byref(n), what="GetNextPacketSize")
            if not n.value:
                break
            cap.call(3, (POINTER(c_void_p), POINTER(c_uint), POINTER(c_ulong), c_void_p,
                         c_void_p), byref(data), byref(frames), byref(flags), None, None,
                     what="GetBuffer")
            try:
                if not flags.value & AUDCLNT_BUFFERFLAGS_SILENT and data.value \
                        and any(ctypes.string_at(data.value, frames.value * align)):
                    return None
                count += frames.value
            finally:
                cap.call(4, (c_uint,), frames.value, what="ReleaseBuffer")
    return count


def record_mic(guid: str, seconds: float, wait: float = 8.0,
               started: threading.Event | None = None) -> tuple[np.ndarray, int] | None:
    """Record the recording endpoint `guid` for `seconds`: (mono float32, its rate), or
    None when it can't (not back within `wait`, muted or at 0%, Windows refused).
    `started` is set once it's recording. Its own shared-mode format, so nothing is
    converted on the way but the samples to float."""
    if not _win or np is None:
        return None
    own = _co_init()
    try:
        dev = _active_capture(guid if guid.startswith("{") else "{" + guid + "}", wait)
        if dev is None:
            return None
        with dev:
            return _record(dev, seconds, started)
    except ComError:
        log.info("couldn't record mic %s", guid, exc_info=True)
        return None
    finally:
        if own:
            _ole32.CoUninitialize()


def _record(dev: Com, seconds: float, started) -> tuple[np.ndarray, int]:
    out = c_void_p()
    dev.call(3, (POINTER(GUID), c_ulong, c_void_p, POINTER(c_void_p)),
             byref(IID_IAudioClient), CLSCTX_ALL, None, byref(out),
             what="Activate(IAudioClient)")
    with Com(out.value) as client:
        pfmt = c_void_p()
        client.call(8, (POINTER(c_void_p),), byref(pfmt), what="GetMixFormat")
        try:
            fmt = WAVEFORMATEX.from_buffer_copy(cast(pfmt, POINTER(WAVEFORMATEX))[0])
            is_float = fmt.wFormatTag == WAVE_FORMAT_IEEE_FLOAT or (
                fmt.wFormatTag == WAVE_FORMAT_EXTENSIBLE
                and cast(pfmt, POINTER(WAVEFORMATEXTENSIBLE))[0].SubFormat
                == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT)
            client.call(3, (c_ulong, c_ulong, c_int64, c_int64, c_void_p, c_void_p),
                        AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, pfmt, None,
                        what="Initialize")
        finally:
            _ole32.CoTaskMemFree(pfmt)
        out = c_void_p()
        client.call(14, (POINTER(GUID), POINTER(c_void_p)), byref(IID_IAudioCaptureClient),
                    byref(out), what="GetService(IAudioCaptureClient)")
        chunks: list[bytes] = []
        n, frames, flags, data = c_uint(), c_uint(), c_ulong(), c_void_p()
        with Com(out.value) as cap:
            client.call(10, (), what="Start")
            if started is not None:
                started.set()
            try:
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    time.sleep(0.01)
                    while True:
                        cap.call(5, (POINTER(c_uint),), byref(n), what="GetNextPacketSize")
                        if not n.value:
                            break
                        cap.call(3, (POINTER(c_void_p), POINTER(c_uint), POINTER(c_ulong),
                                     c_void_p, c_void_p), byref(data), byref(frames),
                                 byref(flags), None, None, what="GetBuffer")
                        try:
                            size = frames.value * fmt.nBlockAlign
                            chunks.append(bytes(size) if flags.value & AUDCLNT_BUFFERFLAGS_SILENT
                                          or not data.value else ctypes.string_at(data.value, size))
                        finally:
                            cap.call(4, (c_uint,), frames.value, what="ReleaseBuffer")
            finally:
                client.call(11, (), what="Stop")
    x = to_stereo_f32(b"".join(chunks), fmt, is_float)
    return x.mean(axis=1).astype(np.float32), int(fmt.nSamplesPerSec)


def endpoint_names(kind: str) -> set[str] | None:
    """Names of Windows' active playback ('output') or recording ('input') devices,
    asked now (PortAudio's list is from when it started or was last re-scanned).
    None if Windows can't be asked."""
    if not _win:
        return None
    own = _co_init()
    try:
        with _enumerator() as en:
            devs = _render_devices(en, E_CAPTURE if kind == "input" else E_RENDER)
        try:
            return {n for n in map(_device_name, devs) if n}
        finally:
            for d in devs:
                d.release()
    except ComError:
        log.debug("listing %s devices failed", kind, exc_info=True)
        return None
    finally:
        if own:
            _ole32.CoUninitialize()


MMDEVICES_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
REG_NOTIFY_CHANGE_NAME, REG_NOTIFY_CHANGE_LAST_SET = 0x1, 0x4
REG_NOTIFY_THREAD_AGNOSTIC = 0x10000000   # the watch outlives the thread that armed it


class EndpointWatch:
    """Says when Windows' recording ('input') or playback ('output') devices may have
    changed (one plugged in, or enabled or disabled in Windows' sound settings) without
    asking Windows anything until then: Windows keeps its endpoints in the registry and
    signals an event when that part is written (RegNotifyChangeKeyValue), and changed()
    only looks at the event. Not on Windows, or when the key can't be watched, changed()
    is always False."""

    def __init__(self, kind: str):
        self._key = None
        self._event = None
        if not _win:
            return
        import winreg
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._k32.CreateEventW.restype = c_void_p
        self._k32.CreateEventW.argtypes = (c_void_p, c_int, c_int, c_wchar_p)
        self._k32.WaitForSingleObject.argtypes = (c_void_p, c_ulong)
        self._k32.WaitForSingleObject.restype = c_ulong
        self._k32.CloseHandle.argtypes = (c_void_p,)
        self._adv.RegNotifyChangeKeyValue.argtypes = (c_void_p, c_int, c_ulong, c_void_p, c_int)
        self._adv.RegNotifyChangeKeyValue.restype = ctypes.c_long
        try:
            self._key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                MMDEVICES_KEY + ("\\Capture" if kind == "input" else "\\Render"),
                0, winreg.KEY_NOTIFY)
        except OSError:
            log.debug("can't watch Windows' %s devices", kind, exc_info=True)
            return
        self._event = self._k32.CreateEventW(None, 0, 0, None)   # resets when looked at
        if not self._event or not self._arm():
            log.debug("can't watch Windows' %s devices", kind)
            self.close()

    def _arm(self) -> bool:
        """Ask for the next write's signal (each request is good for one)."""
        assert self._key is not None
        return self._adv.RegNotifyChangeKeyValue(
            c_void_p(int(self._key)), 1,
            REG_NOTIFY_CHANGE_NAME | REG_NOTIFY_CHANGE_LAST_SET | REG_NOTIFY_THREAD_AGNOSTIC,
            c_void_p(self._event), 1) == 0

    def changed(self) -> bool:
        """Windows' devices were written since the last call (one system call)."""
        if self._event is None:
            return False
        if self._k32.WaitForSingleObject(c_void_p(self._event), 0) != 0:   # WAIT_OBJECT_0
            return False
        if not self._arm():
            self.close()
        return True

    def close(self):
        if self._event:
            self._k32.CloseHandle(c_void_p(self._event))
        self._event = None
        if self._key is not None:
            self._key.Close()
            self._key = None


def capture_mics() -> list[tuple[str, str]] | None:
    """Windows' active recording devices as [(endpoint GUID, name)], asked now: the
    names PortAudio's list shows, straight from Windows rather than from the registry
    (directmic.mic_lookup's last try). None if Windows can't be asked."""
    return endpoints("input")


def endpoints(kind: str) -> list[tuple[str, str]] | None:
    """capture_mics for either kind of device ('input' or 'output')."""
    if not _win:
        return None
    own = _co_init()
    try:
        with _enumerator() as en:
            devs = _render_devices(en, E_CAPTURE if kind == "input" else E_RENDER)
        out = []
        try:
            for d in devs:
                p = c_void_p()
                d.call(5, (POINTER(c_void_p),), byref(p), what="GetId")
                guid = _cotaskmem_str(p).rpartition(".")[2].lower()
                name = _device_name(d)
                if guid.startswith("{") and name:
                    out.append((guid, name))
        finally:
            for d in devs:
                d.release()
        return out
    except ComError:
        log.debug("listing %s devices failed", kind, exc_info=True)
        return None
    finally:
        if own:
            _ole32.CoUninitialize()

