"""A sound device that won't open: each reason faked, what the engine does about it, and what
its log line says (a warning only when something is wrong; the reason as a fixed word)."""
import logging
import math
import time

import pytest

from engine.capture import appaudio
from engine.mic import micadmin
from engine.playback import engine as eng
from engine.playback import enginedevices, nativeengine, openwhy
from engine.playback.engineparts import RETRY_S, STALL_S
from soundboard.core.reports import usagelog

SERVICE_DOWN = openwhy.service_down   # (the real one: conftest says it runs)
HEAR, SPEAKERS = nativeengine.LANE_HEAR, "Speakers"


class Lib:
    """The engine's DLL, its answers to an open picked by the test."""

    def __init__(self):
        self.result, self.err, self.hr, self.way = 0, 0, 0, 0

    def ob_eng_open(self, *_a):
        return self.result

    def ob_eng_open_err(self, _lane):
        return self.err

    def ob_eng_open_hr(self, _lane):
        return self.hr

    def ob_eng_open_way(self, _lane):
        return self.way

    def ob_eng_open_ways(self, buf, _n):
        buf.value = b"as asked|a bigger buffer|DirectSound|the default device"
        return 1

    def ob_eng_device_rate(self, _lane):
        return 48000

    def ob_eng_running(self, _lane):
        return 1

    def __getattr__(self, _name):
        return lambda *_a: 0


@pytest.fixture
def lib():
    return Lib()


@pytest.fixture
def board(monkeypatch, lib):
    """An Engine whose headphones are "Speakers", on the faked DLL."""
    e = eng.Engine()
    nat = nativeengine.NativeEngine((lib, lib))
    nat.fault_level = e._fault_level
    e.native = nat
    monkeypatch.setattr(eng, "find_device", lambda kind, name: 0)
    monkeypatch.setattr(eng, "list_devices", lambda kind: [])
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda *_a: {
        "name": SPEAKERS, "max_output_channels": 2, "max_input_channels": 1,
        "default_samplerate": 48000.0})
    yield e
    e.shutdown()


def lines(caplog, level=logging.WARNING):
    return [r for r in caplog.records if r.levelno >= level and hasattr(r, "why")]


REASONS = [(-3, -19, "in-use"), (-3, -6, "not-allowed"), (-3, -200, "format"),
           (-3, -202, "exclusive"), (-3, -47, "no-service"), (-3, -22, "changed"),
           (-3, -401, "driver"), (-3, -1, "other"), (-4, 0, "same-name")]


@pytest.mark.parametrize("result, err, why", REASONS)
def test_a_device_that_wont_open_says_why_and_is_tried_again(board, lib, caplog, result, err, why):
    lib.result, lib.err = result, err
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
        board.set_mon_device(SPEAKERS)
    said = lines(caplog)
    assert len(said) == 2   # (the lane's line and the engine's, once each, not every try)
    for r in said:
        sent, _ = usagelog._read(r)
        assert (sent["why"], sent["dev"], sent.get("code", 0)) == (why, "headphones", err)
        assert SPEAKERS not in str(sent)
    assert "mon" in board.errors and board.mon_stream is None   # the window says so
    lib.result = lib.err = 0
    board._last_try["mon"] = time.monotonic() - RETRY_S * 2 - 0.1
    board._watch(time.monotonic())
    assert "mon" not in board.errors and board.native.is_open(HEAR)


@pytest.mark.parametrize("err, windows, why", [
    (-200, 0x88890010, "no-service"), (-200, 0x800706BA, "no-service"),
    (-200, 0x88890004, "changed"), (-200, 0x88890008, "format"), (-1, 0x80070490, "other")])
def test_windows_own_number_says_why_headphones_wont_open(board, lib, caplog, err, windows, why):
    """One answer of miniaudio's stands for many of Windows' errors: a device that went away
    and an audio service that was just restarting were both "format not supported"."""
    lib.result, lib.err, lib.hr = -3, err, windows - (1 << 32)   # (a C int)
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
    said = lines(caplog)
    assert len(said) == 2
    for r in said:
        sent, _ = usagelog._read(r)
        assert (sent["why"], sent["dev"]) == (why, "headphones")
        assert sent["code"] & 0xFFFFFFFF == windows


@pytest.mark.parametrize("key", ["main", "mon", "obs"])
def test_an_output_with_one_channel_plays(board, monkeypatch, caplog, key):
    """A Bluetooth headset in its call mode, or a device set to mono in Windows: refused with
    "mono output devices aren't supported", though the engine mixes down for it."""
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda *_a: {
        "name": SPEAKERS, "max_output_channels": 1, "max_input_channels": 1,
        "default_samplerate": 16000.0})
    with caplog.at_level(logging.DEBUG):
        board._set_out(key, SPEAKERS, "output")
    assert not board.errors and not lines(caplog)
    assert board.native.is_open(nativeengine.LANES[key])


def test_an_unplugged_device_is_no_warning(board, lib, caplog, monkeypatch):
    """Gone from Windows' list, or never there at the start: nothing is wrong."""
    with caplog.at_level(logging.DEBUG):
        lib.result = -2
        board.set_mon_device(SPEAKERS)
        monkeypatch.setattr(eng, "find_device", lambda kind, name: None)
        board.set_mon_device("Headset")
        board.set_mic_device("Headset mic")
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert {r.why for r in lines(caplog, logging.INFO)} == {"unplugged"}
    assert set(board.errors) == {"mon", "mic"}   # ...but the window still says it


def no_input_stream(monkeypatch, windows, args=("Error opening InputStream", -9992)):
    """sounddevice, not opening the mic: PortAudio's answer, and the error of Windows' that
    PortAudio keeps (what a real mic switched off in Windows gives: -9992, 0x88890004)."""
    sd = enginedevices.sd
    info = sd._ffi.new("PaHostErrorInfo *", {"hostApiType": 13, "errorCode": 0x1234})
    info.errorText = text = sd._ffi.new("char[]", b"what Windows said")

    class NoStream:
        def __init__(self, **_kw):
            if windows:
                info.errorCode = windows - (1 << 32)
            raise sd.PortAudioError(*args)

    class Lib:
        keep, paHostApiNotFound = text, -9979

        def Pa_GetLastHostErrorInfo(self):
            return info

        def Pa_HostApiTypeIdToHostApiIndex(self, _type):
            return 0
    monkeypatch.setattr(sd, "_lib", Lib())
    monkeypatch.setattr(sd, "query_hostapis", lambda *_a: {"name": "Windows WASAPI"})
    monkeypatch.setattr(sd, "InputStream", NoStream)


def a_mic_with(monkeypatch, channels, opens=True):
    """The mic as Windows and PortAudio have it (checked on a virtual mic set to 1, 2, 4 and 8
    channels): it opens with the channels it has and nothing else, or one of two. Every
    number it was asked for."""
    sd, asked = enginedevices.sd, []

    class Mic:
        latency, active = 0.01, True

        def __init__(self, **kw):
            asked.append(kw["channels"])
            n = kw["channels"]
            if not opens or not (n == channels or (n, channels) == (1, 2)):
                raise sd.PortAudioError("Error opening InputStream", -9998)
            self.kw, self.device = kw, kw["device"]

        def start(self): pass
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
    monkeypatch.setattr(sd, "InputStream", Mic)
    monkeypatch.setattr(sd, "query_hostapis", lambda *_a: {"name": "Windows WASAPI"})
    monkeypatch.setattr(sd, "query_devices", lambda *_a: {
        "name": "Interface", "hostapi": 2, "max_output_channels": 0, "max_input_channels": channels,
        "default_samplerate": 48000.0})
    return asked


@pytest.mark.parametrize("channels, asked, listed", [
    (1, [1], ""), (2, [2], ""), (3, [2, 3], "3-4"), (4, [2, 4], "3-4"), (8, [2, 8], "5-8"),
    (18, [2, 18], "9-plus")])
def test_a_mic_opens_with_the_channels_it_has(board, caplog, monkeypatch, channels, asked, listed):
    """More than two: "Invalid number of channels", every try, so that mic never worked."""
    opened = a_mic_with(monkeypatch, channels)
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Interface")
        assert board.mic_stream is not None and "mic" not in board.errors
        assert opened == asked
        board._renew_mic()   # (a new block or latency)
        assert opened == asked * 2 and board.mic_stream.kw["channels"] == channels
    said = lines(caplog)
    assert len(said) == bool(listed)   # (once, and nothing for a mic that opens as asked)
    for r in said:
        sent, _ = usagelog._read(r)
        assert {k: sent[k] for k in ("why", "dev", "code", "way", "channels", "rate", "api")} == {
            "why": "format", "dev": "mic", "code": -9998, "way": "own-channels",
            "channels": listed, "rate": "48000", "api": "wasapi"}
        assert "Interface" not in str(sent)


def test_a_mic_that_opens_in_no_format_says_how_its_listed(board, caplog, monkeypatch):
    a_mic_with(monkeypatch, 4, opens=False)
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Interface")
    assert "mic" in board.errors and board.mic_stream is None
    (r,) = lines(caplog)
    sent, _ = usagelog._read(r)
    assert (sent["why"], sent["code"], sent["channels"], sent["rate"], sent["api"]) == (
        "format", -9998, "3-4", "48000", "wasapi")
    assert "way" not in sent and "Interface" not in str(sent)


@pytest.mark.parametrize("channels, rate, api, words", [
    (0, 44100.0, "MME", ("0", "44100", "mme")),
    (2, 12345.0, "Windows DirectSound", ("2", "other", "directsound")),
    (64, 192000.0, "Something else", ("9-plus", "192000", "other"))])
def test_how_a_mic_is_listed_is_fixed_words(channels, rate, api, words):
    d = openwhy.listed_as(channels, rate, api)
    assert (d["channels"], d["rate"], d["api"]) == words
    assert all(v in usagelog.EXTRA[k] for k, v in d.items())


def test_a_mic_just_unplugged_is_not_insufficient_memory(board, caplog, monkeypatch):
    """It's in PortAudio's list until the next re-scan, and opening it says "Insufficient
    memory": that was shown, and reported as a mic that won't open for no known reason."""
    no_input_stream(monkeypatch, 0x88890004)
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Headset mic")
    (r,) = lines(caplog, logging.INFO)
    assert (r.levelno, r.why, r.dev) == (logging.INFO, "unplugged", "mic")
    assert "Headset mic" in board.errors["mic"] and "memory" not in board.errors["mic"]


@pytest.mark.parametrize("windows, why, code", [
    (0x80070005, "not-allowed", 0x80070005), (0x88890010, "no-service", 0x88890010),
    (0x80070490, "other", 0x80070490), (0, "other", -9992)])   # (0: really no memory)
def test_a_mic_that_wont_open_says_windows_own_reason(board, caplog, monkeypatch, windows, why,
                                                      code):
    no_input_stream(monkeypatch, windows)
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Headset mic")
    (r,) = lines(caplog)
    assert (r.why, r.dev, r.code & 0xFFFFFFFF) == (why, "mic", code & 0xFFFFFFFF)
    assert "mic" in board.errors and board.mic_stream is None


@pytest.mark.parametrize("windows, why, code", [
    (0x88890004, "unplugged", 0x88890004), (0x88890008, "format", 0x88890008),
    (0, "changed", -9996)])   # (0: PortAudio's own answer, no such device)
def test_invalid_device_says_windows_own_reason(board, caplog, monkeypatch, windows, why, code):
    no_input_stream(monkeypatch, windows, ("Error opening InputStream", -9996))
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Headset mic")
    (r,) = lines(caplog, logging.INFO)
    assert (r.why, r.code & 0xFFFFFFFF) == (why, code & 0xFFFFFFFF)


def test_a_mic_another_app_has_to_itself_is_said_as_that(board, caplog, monkeypatch):
    """A real mic held by another program: PortAudio says "Invalid device" (-9996), with
    0x8889000A behind it. It was shown as unplugged and re-scanned for, which can't help and
    cuts every other device's sound. Tried again every RETRY_S: it's free any moment."""
    no_input_stream(monkeypatch, 0x8889000A, ("Error opening InputStream", -9996))
    with caplog.at_level(logging.DEBUG):
        for _again in range(4):
            board.set_mic_device("Headset mic")
    (r,) = lines(caplog)
    assert (r.why, r.dev, r.code & 0xFFFFFFFF) == ("in-use", "mic", 0x8889000A)
    assert board.whys["mic"] == openwhy.IN_USE   # (no re-scan: _recover_devices)
    assert "Another app has this mic to itself" in board.errors["mic"]
    assert board._retry_wait("mic") == RETRY_S


def test_portaudios_other_errors_stay_as_they_are(board, caplog, monkeypatch):
    no_input_stream(monkeypatch, 0x88890008, ("Error opening InputStream", -9997))
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Headset mic")
    (r,) = lines(caplog)
    assert (r.why, r.code) == ("format", -9997)


def audio_service(monkeypatch, state):
    monkeypatch.setattr(openwhy, "service_down", SERVICE_DOWN)
    monkeypatch.setattr(micadmin, "_service_states", lambda: state and {
        "AudioEndpointBuilder": "Running", "Audiosrv": state})


@pytest.mark.parametrize("state, mic, headphones", [
    ("Stopped", "no-service", "no-service"), ("StartPending", "no-service", "no-service"),
    ("Running", "format", "format"), (None, "format", "format")])   # (None: can't tell)
def test_windows_audio_service_off_is_said_as_that(board, lib, caplog, monkeypatch, state, mic,
                                                   headphones):
    """Both libraries call it a format the device can't do (a real PC with the service
    stopped: -9997 with 0x88890008, and miniaudio's -200)."""
    audio_service(monkeypatch, state)
    no_input_stream(monkeypatch, 0x88890008, ("Invalid sample rate", -9997))
    lib.result, lib.err = -3, -200
    with caplog.at_level(logging.DEBUG):
        board.set_mic_device("Headset mic")
        board.set_mon_device(SPEAKERS)
    said = {(r.dev, r.why, r.code) for r in lines(caplog)}
    assert said == {("mic", mic, -9997), ("headphones", headphones, -200)}
    off = mic == "no-service"
    for key in ("mic", "mon"):
        assert ("audio service isn't running" in board.errors[key]) == off
        assert (board.whys.get(key) == openwhy.SERVICE) == off
    audio_service(monkeypatch, "Running")   # it runs again: so do they, and nothing is left
    lib.result = lib.err = 0
    board.set_mon_device(SPEAKERS)
    assert "mon" not in board.errors and "mon" not in board.whys


@pytest.mark.parametrize("windows, level", [(0x88890004, logging.INFO),
                                            (0x80070005, logging.WARNING)])
def test_a_mic_that_stopped_is_a_warning_unless_it_was_unplugged(board, caplog, monkeypatch,
                                                                 windows, level):
    no_input_stream(monkeypatch, windows)
    board.names["mic"] = "Headset mic"
    board.mic_stream = type("Mic", (), {"active": False, "stop": lambda s: None,
                                        "close": lambda s: None})()
    board._last_cb["mic"] = time.monotonic() - 3.0
    monkeypatch.setattr(board, "_dump_threads", lambda *_a: None)
    with caplog.at_level(logging.DEBUG):
        assert board._watch(time.monotonic()) == ["mic"]
    (r,) = [r for r in caplog.records if hasattr(r, "lane")]
    assert (r.levelno, r.lane, r.why) == (level, "mic", "stopped")


@pytest.mark.parametrize("result, level", [(-2, logging.INFO), (-3, logging.WARNING)])
def test_headphones_that_stopped_are_a_warning_unless_unplugged(board, lib, caplog, result,
                                                                level):
    board.set_mon_device(SPEAKERS)
    lib.ob_eng_running = lambda _lane: 0
    lib.result, lib.err = result, -401
    board._lane_down["mon"] = time.monotonic() - 5.0
    with caplog.at_level(logging.DEBUG):
        assert board._watch(time.monotonic()) == ["mon"]
    (r,) = [r for r in caplog.records if hasattr(r, "lane")]
    assert (r.levelno, r.lane, r.why) == (level, "mon", "stopped")


def test_plugged_in_again_but_in_use_is_still_a_warning(board, lib, caplog):
    lib.result = -2
    board.set_mon_device(SPEAKERS)
    lib.result, lib.err = -3, -19
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
    assert {r.why for r in lines(caplog)} == {"in-use"}


@pytest.mark.parametrize("age, expected", [(None, "none"), (45, "recent"), (300, "earlier")])
def test_service_warning_says_if_mic_setup_was_recent(board, caplog, age, expected):
    from soundboard.core.reports import usagelog
    if age is not None:
        board.note_audio_restart()
        board._restart_until -= age
    error = openwhy.WontOpen("unavailable", openwhy.SERVICE, -9997)
    board._warn_open("mic:example", "unavailable", error=error)
    record = next(r for r in caplog.records if getattr(r, "why", None) == "no-service")
    attrs, _ = usagelog._read(record)
    assert attrs["mic_setup"] == expected


def test_a_restart_of_windows_audio_is_no_warning_and_is_over_soon(board, lib, caplog):
    """The mic effect's set-up restarts Windows' audio: no device opens for some seconds.
    Expected, so no warning (the native engine's own line was one: most of all the reports
    of a device that won't open), and tried again at a steady pace, not a doubling one:
    the headphones stayed silent for seconds after Windows' audio was back."""
    lib.result, lib.err = -3, -200
    board.note_audio_restart()
    with caplog.at_level(logging.DEBUG):
        for _ in range(8):
            board.set_mon_device(SPEAKERS)
            assert board._retry_wait("mon") <= 2.0
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    caplog.clear()
    board._restart_until = 0.0   # over, and it still doesn't open: that's a fault
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
        board.set_mon_device(SPEAKERS)
    assert len(lines(caplog)) == 2
    assert board._retry_wait("mon") == RETRY_S * 2   # (counted from the restart's end)


def test_a_lane_that_stops_while_windows_audio_restarts_is_reopened(board, lib, monkeypatch):
    board.set_mon_device(SPEAKERS)
    lib.ob_eng_running = lambda _lane: 0
    board.note_audio_restart()
    board._lane_down["mon"] = time.monotonic() - 5.0
    opened = []
    monkeypatch.setattr(board, "set_mon_device", opened.append)
    assert board._watch(time.monotonic()) == ["mon"] and opened == [SPEAKERS]


def test_another_way_in_says_why_the_first_didnt_work(board, lib, caplog):
    lib.err, lib.way = -19, 2
    with caplog.at_level(logging.DEBUG):
        board.set_mon_device(SPEAKERS)
    (r,) = lines(caplog)
    assert (r.why, r.dev, r.code) == ("in-use", "headphones", -19)
    assert "DirectSound" in r.getMessage() and board.native.is_open(HEAR)


@pytest.mark.parametrize("args, why, code", [
    (("x", -9999, (2, -2004287478, "")), "in-use", -2004287478),    # 0x8889000A, signed
    (("x", -9999, (2, 0x80070005, "")), "not-allowed", 0x80070005),
    (("x", -9999, (2, 0x88890010, "")), "no-service", 0x88890010),
    (("x", -9997), "format", -9997), (("x", -9985), "in-use", -9985),
    (("x", -1), "other", -1), (("x",), "other", 0), (("x", None), "other", 0)])
def test_the_mics_errors_have_the_same_words(args, why, code):
    assert openwhy.of(Exception(*args)) == (why, code)


def test_only_fixed_words_and_a_number_leave_the_pc():
    def read(**extra):
        r = logging.LogRecord("engine.playback.engine", logging.WARNING, "engine/x.py", 1,
                              "%s", ("Bob's Headset",), None)
        r.__dict__.update(extra)
        return usagelog._read(r)[0]
    good = read(why="in-use", dev="mic", code=-19)
    assert (good["why"], good["dev"], good["code"]) == ("in-use", "mic", -19)
    for bad in ({"why": "Bob's Headset"}, {"why": "in-use", "dev": "Bob's Headset"},
                {"why": "in-use", "code": "Bob's Headset"}, {"why": "in-use", "code": 1 << 40}):
        assert "Bob" not in str(read(**bad)) and "code" not in read(**bad)


def test_one_another_app_has_is_tried_every_few_seconds(board, lib):
    """Not 5, 10, 20, 40, 60 s apart: it's free the moment that app lets go."""
    lib.result, lib.err = -3, -19
    for _ in range(6):
        board.set_mon_device(SPEAKERS)
    assert board._retry_wait("mon") == RETRY_S and board.whys == {"mon": "in-use"}
    lib.err = -401
    for _ in range(3):
        board.set_mon_device(SPEAKERS)
    assert board._retry_wait("mon") > RETRY_S and board.whys == {"mon": "driver"}
    lib.result = 0
    board.set_mon_device(SPEAKERS)
    assert board.whys == {}


CABLE, CABLE_16 = "CABLE Input (VB-Audio Virtual Cable)", "CABLE In 16ch (VB-Audio Virtual Cable)"
STRIPS = ("Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
          "Voicemeeter In 2 (VB-Audio Voicemeeter VAIO)")
LINES = ("Line 1 (Virtual Audio Cable)", "Line 2 (Virtual Audio Cable)")
MICS = ("CABLE Output (VB-Audio Virtual Cable)",
        "Voicemeeter Output (VB-Audio Voicemeeter VAIO)", *LINES)


@pytest.fixture
def cable(board, lib, monkeypatch):
    """The board on a PC with VB-Cable, Voicemeeter and speakers. `busy`: the ones Windows says
    are in use; `on`: what each lane plays into."""
    names = [SPEAKERS, CABLE_16, CABLE, *STRIPS, *LINES]
    monkeypatch.setattr(eng, "list_devices", lambda kind: [
        {"index": i, "name": n} for i, n in enumerate(names if kind == "output" else MICS)])
    monkeypatch.setattr(eng, "find_device", lambda kind, name: names.index(name)
                        if name in names else None)
    monkeypatch.setattr(enginedevices.sd, "query_devices", lambda i: {
        "name": names[i], "max_output_channels": 2, "default_samplerate": 48000.0})
    board.busy, board.on = set(), {}

    def opens(lane, name, *_a):
        name = name.decode()
        lib.result, lib.err = (-3, -19) if name in board.busy else (0, 0)
        if not lib.result:
            board.on[lane] = name
        return lib.result
    lib.ob_eng_open = opens
    return board


SEND = nativeengine.LANES["main"]


@pytest.mark.parametrize("picked, other", [(CABLE_16, CABLE), (CABLE, CABLE_16)])
def test_a_cables_other_end_plays_when_another_program_is_on_it(cable, picked, other):
    """VB-Cable plays from one of its two ends at a time: with another program's sound on
    one, the other is "in use", and nobody heard the app until that program stopped."""
    cable.busy = {picked}
    cable.set_main_device(picked)
    assert cable.main_stream is not None and cable.on[SEND] == other
    assert not cable.errors and not cable.whys
    assert cable.names["main"] == picked   # (still the one that was picked)
    cable.busy = set()
    cable.set_main_device(picked)   # opened again later: back on it
    assert cable.on[SEND] == picked


def test_one_more_device_at_most_is_tried(cable, monkeypatch):
    """(each is opened while DEVICES is held)"""
    more = [CABLE, CABLE_16, "CABLE In 8ch (VB-Audio Virtual Cable)"]
    monkeypatch.setattr(eng, "list_devices", lambda kind: [
        {"index": i, "name": n} for i, n in enumerate(more if kind == "output" else MICS)])
    monkeypatch.setattr(eng, "find_device", lambda kind, name: more.index(name))
    assert eng.other_ends(CABLE) == [CABLE_16]


def test_a_sound_playing_goes_on_in_the_other_end(cable):
    import numpy as np
    cable.set_main_device(CABLE)
    cable.play("a", np.zeros((48000 * 5, 2), np.float32), 1.0)
    (v,) = cable.voices
    cable.busy = {CABLE}
    cable.set_main_device(CABLE)
    assert cable.on[SEND] == CABLE_16 and "main" not in v.done and "main" not in v.cut


def test_both_ends_in_use_is_still_said_and_tried_again(cable):
    cable.busy = {CABLE, CABLE_16}
    cable.set_main_device(CABLE)
    assert cable.main_stream is None and cable.whys == {"main": "in-use"}
    assert cable._retry_wait("main") == RETRY_S
    cable.busy = {CABLE}
    cable._last_try["main"] = time.monotonic() - RETRY_S - 0.1
    cable._watch(time.monotonic())
    assert not cable.errors and cable.on[SEND] == CABLE_16


def test_only_the_same_cable_stands_in(cable, lib):
    """Never another device: not Voicemeeter's next strip or Virtual Audio Cable's next line
    (another cable: its sounds come out of another mic), nor one the app is on already; and
    only when it's in use, not for a cable that's broken."""
    for picked in (STRIPS[0], LINES[0], SPEAKERS):
        cable.busy = {picked}
        cable.set_main_device(picked)
        assert cable.main_stream is None and cable.whys == {"main": "in-use"}
    cable.busy = {CABLE_16}
    cable.set_mon_device(CABLE)
    cable.set_main_device(CABLE_16)   # (your own headphones there: you'd be sent twice)
    assert cable.main_stream is None
    cable.set_mon_device(None)
    lib.ob_eng_open = lambda *_a: -3
    lib.err = -401
    cable.on.clear()
    cable.set_main_device(CABLE)
    assert cable.whys == {"main": "driver"} and not cable.on


def test_also_play_on_uses_the_other_end_too(cable, lib):
    lib.ob_eng_params = lambda *_a: 1   # (taken)
    cable.set_main_device(SPEAKERS)
    cable.busy = {CABLE}
    cable.set_copy_devices((CABLE,))
    (t,) = cable.copies
    assert cable.on[t.lane] == CABLE_16 and t.name == CABLE and not cable.copies_down()


# ------------------------------------- headphones another app has to itself, then lets go of
@pytest.fixture
def held(board, lib, monkeypatch):
    """The board's headphones, had by another app: `look(seconds)` is the watchdog's next
    look that much later, `free[0]` whether Windows says they'd open."""
    # (from a whole second: 2 s after 510.3 is a hair less than 2 s, as numbers lose a digit
    # past 512, and a look that's due every 2 s wasn't yet)
    free, clock = [False], [float(math.ceil(time.monotonic()))]
    monkeypatch.setattr(appaudio, "output_free", lambda _guid: free[0], raising=False)
    monkeypatch.setattr(appaudio, "default_output_name", lambda: "TV")
    monkeypatch.setattr(eng, "endpoint_of", lambda _i: "{a}")
    monkeypatch.setattr(enginedevices.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(board, "native_quiet", lambda _out: 0.01)
    monkeypatch.setattr(board, "_standing_still", lambda: False)

    def take(on):
        free[0] = not on
        lib.err, lib.hr, lib.way = (-19, -2004287478, 3) if on else (0, 0, 0)

    def look(seconds=enginedevices.RETRY_S):
        clock[0] += seconds
        return board._watch(clock[0])

    def stands_in():
        return lib.way == 3 and board.native.is_open(HEAR)
    board.take, board.look, board.stands_in = take, look, stands_in
    take(True)
    board.set_mon_device(SPEAKERS)
    return board


def test_headphones_go_back_once_the_other_app_lets_go(held, caplog):
    """They stayed on Windows' default device till the app was started again."""
    assert held.stands_in()
    opened = held._last_try["mon"]
    for _ in range(10):
        held.look()
    assert held._last_try["mon"] == opened   # (what plays there isn't cut to find out)
    held.take(False)
    with caplog.at_level(logging.INFO):
        touched = held.look(2.0) + held.look(2.0)
    assert held._last_try["mon"] > opened and touched == ["mon"]
    assert "opened mon output: Speakers" in caplog.text


def test_the_log_and_the_app_name_the_device_that_plays(held, monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        held.set_mon_device(SPEAKERS)
    said = [r.getMessage() for r in caplog.records]
    assert any("TV" in s and s.startswith("opened mon output") for s in said)
    assert not any("playing on 'Speakers'" in s for s in said)
    assert held.stand_ins == {"mon": "TV"}
    monkeypatch.setattr(appaudio, "default_output_name", lambda: "Desk speakers")
    assert held.look() == ["mon"] and held.stand_ins == {"mon": "Desk speakers"}
    held.set_mon_device(None)
    assert held.stand_ins == {}


def test_an_app_that_takes_and_frees_them_over_and_over_doesnt_move_the_sound_along(held):
    """Each time it goes back, they must have been free for longer first."""
    waits = []
    for _ in range(4):
        held.take(False)
        opened, waited = held._last_try["mon"], 0
        while held._last_try["mon"] == opened and waited < 60:
            held.look(2.0)
            waited += 2
        waits.append(waited)
        held.take(True)
        held.set_mon_device(SPEAKERS)
    assert waits == [4, 6, 10, 18]


def test_headphones_taken_again_and_again_are_never_silent_for_long(held, lib):
    """Each time counted as a device that keeps failing: up to a minute without a sound."""
    for _ in range(4):
        held.take(False)
        held.set_mon_device(SPEAKERS)            # (back on them)
        held.take(True)
        lib.ob_eng_running = lambda _lane: 0     # taken while they play: their lane stops
        held.look(1.0)
        held.look(STALL_S + 0.1)
        lib.ob_eng_running = lambda _lane: 1
        assert held.stands_in() and held._lane_down == {}
        assert held.stand_ins == {"mon": "TV"}


def test_headphones_that_wont_open_for_another_reason_stay_where_they_play(board, lib):
    lib.err, lib.way = -200, 3
    board.set_mon_device(SPEAKERS)
    assert board.stand_ins == {}


# ---------------------------------- an app that takes the headphones for a second at a time
@pytest.fixture
def grabbed(held, lib, monkeypatch):
    """The board on its headphones; `grab(says)`: their lane stops, Windows says `says` to
    opening them just then, and they're free again long before the reopen. Gives how long
    nothing played."""
    says = [0]
    monkeypatch.setattr(appaudio, "output_opens", lambda _guid: says[0], raising=False)
    monkeypatch.setattr(held, "_native_lane", lambda _out: None)
    monkeypatch.setattr(held, "native_places", lambda: None)
    monkeypatch.setattr(held, "_native_tap", lambda: None)
    monkeypatch.setattr(held.native, "meter", lambda _lane: (0.0, 0.0, 0.0))
    held.take(False)
    held.set_mon_device(SPEAKERS)

    def grab(hr):
        says[0], lib.ob_eng_running = hr, lambda _lane: 0
        held.look(0.1)
        held.native_tick()
        assert held.devices.wait(5)
        says[0], opened, waited = 0, held._last_try["mon"], 0.1
        while held._last_try["mon"] == opened and waited < 100:
            held.look(0.5)
            held.native_tick()
            assert held.devices.wait(5)
            waited += 0.5
        lib.ob_eng_running = lambda _lane: 1
        held.native_tick()
        held.look(3.0)
        return waited
    held.grab = grab
    return held


IN_USE_HR = 0x8889000A
GONE_HR = 0x88890004


def test_an_app_that_takes_the_headphones_for_a_second_isnt_a_fault(grabbed, caplog):
    """It had let go by the reopen, so each time counted as a failing device: you heard
    nothing for 5, 10, then 20 s after it."""
    with caplog.at_level(logging.INFO):
        assert all(grabbed.grab(IN_USE_HR) < 3 for _ in range(6))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert grabbed.stand_ins == {}


@pytest.mark.parametrize("hr", [0, GONE_HR, None])
def test_headphones_that_stop_by_themselves_are_still_tried_less_often(grabbed, hr):
    waits = [grabbed.grab(hr) for _ in range(4)]
    assert waits[0] < 3 and waits[1] > 4 and waits[2] > 9 and waits[3] > 19


def test_a_failing_device_taken_once_isnt_made_to_wait_and_keeps_its_count(grabbed):
    for _ in range(3):
        grabbed.grab(GONE_HR)
    assert grabbed.grab(IN_USE_HR) < 3
    assert grabbed.grab(GONE_HR) > 9


def test_windows_is_asked_once_for_each_stop_and_never_while_it_plays(grabbed, monkeypatch, lib):
    asked = []
    monkeypatch.setattr(appaudio, "output_opens", lambda g: asked.append(g) or 0)
    for _ in range(5):
        grabbed.native_tick()
    assert grabbed.devices.wait(5) and asked == []
    lib.ob_eng_running = lambda _lane: 0
    for _ in range(5):
        grabbed.native_tick()
        assert grabbed.devices.wait(5)
    assert asked == ["{a}"]
