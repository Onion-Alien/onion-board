"""The engine's devices: opening each output and the mic at its native rate, the
straight-into-my-mic stream and its cable copies, and the watchdog that reopens a
stream that stalled or failed to open (on the device thread, DeviceWorker).

A mixin Engine inherits, so every `self.` lookup is the same as before. Nothing here
runs per audio block: the stream callbacks and what they call are in enginebus.py.
`find_device` is looked up in engine.playback.engine when called (tests swap it
there).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from engine.mic import directmic
from engine.playback import nativeengine, openwhy
from engine.playback.enginenative import MicPumpLink, NativeCopy
from soundboard.core.diagnostics import errors
from engine.playback.engineparts import (DIRECT_STALL_S, GAP_NOTE_S, MIC_BUFFER, SONG_WAIT_S, SR,
                                         RESTART_QUIET_S, RETRY_S, STALL_DUMP_MAX, STALL_S, DEVICES,
                                         _holding_devices, close_quietly)
from engine.playback.portaudio import INVALID_CHANNELS, open_input, sd
from soundboard.i18n import _

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from typing import Any
    import numpy as np
    from engine.playback.engineparts import AuxSource, DeviceWorker, Voice
    from engine.playback.reopens import Reopens

# the engine's logger, as before the move (log lines and filters keep their name)
log = logging.getLogger("engine.playback.engine")

STALL_DUMP_NAME = "stream-stall.txt"   # thread dumps taken at stalls, next to the log
STALL_DUMP_FRAMES = 25   # innermost frames kept per thread
# a device that keeps failing is tried less often (_retry_wait): RETRY_S doubled for each
# failure after the first, up to this. A re-scan (a device plugged in) starts it over
RETRY_MAX_S = 60.0
RESTART_RETRY_S = 1.5   # ...and while Windows' audio restarts for the mic effect
HOLD_S = 1.0   # a tick this late (4 to 24 a second): the whole app was held up, or the PC slept
AFTER_HOLD_S = 60.0   # a stream that stops this soon after a hold: the report says so
QUIET_S = STALL_S / 2   # no block for this long, as another device stopped: it stopped too
# straight into the mic while the native pump sends: the feed's own (Python) thread may be this
# late. A slow disk held it for up to 27 s in users' reports; past that it's opened again
FEED_LATE_S = 30.0
# headphones another app has to itself: how often it's looked at whether they're free, and how
# long they must have been to go back (doubled for each time within BACK_OK_S, up to
# RETRY_MAX_S: a program that takes and frees them over and over doesn't move your sound along)
HELD_LOOK_S = 2.0
BACK_OK_S = 300.0
LANE_OK_S = 15.0   # an output's lane that has played this long since its reopen is fine again


class LaneOut:
    """An output its native lane plays (the lane has the device itself): what
    `{key}_stream` holds, with no Python stream or callback under it. No native engine (its
    DLL didn't load): nothing plays, said once (Engine.__init__)."""
    latency = 0.02   # (what device_delay counts: miniaudio's shared-mode buffer)

    def start(self):
        pass

    def stop(self):
        pass

    abort = close = stop


class EngineDevices:
    """Opening, watching and reopening the streams (see the module)."""

    if TYPE_CHECKING:   # the engine's own (Engine.__init__, the audio path), used here
        lock: threading.Lock
        voices: tuple[Voice, ...]
        latency: str
        native: Any

        def native_follow(self, out: str, name: str | None, endpoint: str | None = None,
                          only: bool = False) -> bool: ...
        def native_down(self, out: str) -> bool: ...
        def native_quiet(self, out: str) -> float: ...
        block_s: float
        names: dict[str, Any]
        rates: dict[str, int]
        errors: dict[str, str]
        whys: dict[str, str]
        devices: DeviceWorker
        reopens: Reopens
        _copies_lock: threading.Lock
        main_stream: Any
        mon_stream: Any
        obs_stream: Any
        cb_errors: dict[str, int]
        _cb_err_base: dict[str, int]
        _cb_err_seen: dict[str, int]
        _cushioned: bool
        _last_cb: dict[str, float]
        cb_gap_max: dict[str, float]
        _fresh: set[str]
        _stall_mark: dict[str, float]
        _no_block: dict[str, float]
        _awake: Callable[[], float]
        device_back: Callable[..., object]
        song_waited: Callable[[], object]
        _lane_down: dict[str, float]
        stand_ins: dict[str, str]
        _asked: dict[str, float]
        _taken: dict[str, float]
        _gaps_noted: float
        _waits_noted: int
        _direct_seen: float
        _direct_grace: float
        _tick_seen: float | None
        _tick_awake: float
        _held_at: float
        _held_why: str
        _gone: dict[str, list]
        _stall_dumps: int
        stalls: int
        _last_try: dict[str, float]
        _copy_try: dict[str, float]
        _open_warned: dict[str, dict[str, int]]
        _touched_lock: threading.Lock
        sound_speed: float
        aux: tuple[AuxSource, ...]
        direct_mode: Any
        _mic_pick: np.ndarray
        direct_lead_s: float

        def _cb_direct(self, outdata, frames, t, status) -> None: ...
        def _cb_mic(self, indata, frames, t, status) -> None: ...
        def _direct_batch_ok(self) -> bool: ...
        def _check_cushion(self, now: float) -> None: ...
        def direct_stream(self) -> Any: ...
        def _mic_direct(self, x: np.ndarray, rate: int) -> np.ndarray | None: ...
        def _mic_direct_stopped(self) -> None: ...

    KEYS = ("main", "mon", "mic", "obs")
    _restart_until = 0.0   # (note_audio_restart)
    # (_look_back) when it last looked, since when they're free, and the times it went back
    _held_look = 0.0
    _free_since: float | None = None
    _backs: tuple[float, ...] = ()

    _close_quietly = staticmethod(close_quietly)

    # ----------------------------------------------------------------- streams
    def set_block(self, seconds: float):
        """Every stream's block from the next (re)open: `seconds` (lite mode's
        LITE_BLOCK_S), or 0 for the driver's own (10 ms on Windows). change_block does
        this and the streams, on the device thread."""
        self.block_s = seconds

    def _blocksize(self, rate: int) -> int:
        """sounddevice's blocksize for a stream at `rate` (0: whatever the driver gives)."""
        return round(rate * self.block_s)

    @staticmethod
    def _native_rate(idx: int) -> int:
        return int(sd.query_devices(idx)["default_samplerate"])

    def _open_out(self, key, name):
        if key == "main" and name == directmic.DEVICE:
            return self._open_direct(self._cb_direct)
        idx = _eng.find_device("output", name)
        if idx is None:
            raise openwhy.WontOpen(_("device not found: {device}", device=name),
                                   openwhy.UNPLUGGED)
        rate = self._native_rate(idx)
        self._out_opened(key, rate)
        # its native lane plays it, on the device itself (enginenative): without it nothing
        # would, so it's shown and retried as a device that won't open, not left silent
        # (and "opened" only once it did: a retry of a switched-off device said it every try)
        if self.native is not None and not self.native_follow(
                key, str(sd.query_devices(idx)["name"]), *self._which(name, idx)):
            why, code = self.native.open_why[nativeengine.LANES[key]]
            raise openwhy.WontOpen(_(
                "Your PC has two devices called {device}, and the app can't tell which one is "
                "yours. Give one of them another name in your PC's sound settings.",
                device=_eng.copy_of(name)[0]) if why == openwhy.SAME_NAME else _(
                "That audio device isn't available (unplugged, or another app has it to "
                "itself)."), why, code)
        if self.native is not None and self.native.stands_in(nativeengine.LANES[key]):
            other = self._default_name() or "default"
            log.info("opened %s output: %s, Windows' default, in place of %s", key, other, name)
            if self.native.open_why[nativeengine.LANES[key]][0] == openwhy.IN_USE:
                self.stand_ins[key] = other
                self._held_look, self._free_since = time.monotonic(), None
        else:
            log.info("opened %s output: %s @ %d Hz", key, name, rate)
        return LaneOut()

    @staticmethod
    def _default_name() -> str | None:
        """Windows' default output, asked now."""
        from engine.capture import appaudio
        return appaudio.default_output_name()

    def _look_back(self, key: str, name: str, now: float) -> bool:
        """(device thread) `key` plays on Windows' default device, as another app has its own,
        `name`, to itself: whether that's free again, and has been for long enough to go back.
        Only asked of Windows, so what plays goes on; it doesn't say when that app lets go."""
        from engine.capture import appaudio
        self._held_look = now
        idx = _eng.find_device("output", name)
        guid = _eng.endpoint_of(idx) if idx is not None else None
        if guid is None or not appaudio.output_free(guid):
            self._free_since = None
            return False
        if self._free_since is None:
            self._free_since = now
        self._backs = tuple(t for t in self._backs if now - t < BACK_OK_S)
        if now - self._free_since < min(HELD_LOOK_S * 2 ** len(self._backs), RETRY_MAX_S):
            return False
        self._backs += (now,)
        return True

    def _look_taken(self):
        """(the UI's tick) An output whose device just stopped: Windows is asked right away, on
        the device thread, whether another app has it to itself. By its reopen, STALL_S later,
        that app may have let go: it looked like a device that keeps failing, and each time you
        heard nothing for longer (5, 10, 20 s) before it was opened again."""
        for key in nativeengine.LANES:
            opened = self._last_try[key]
            if not self.native_down(key):   # (just opened, it can look stopped for a moment)
                self._asked.pop(key, None)
            elif (self._asked.get(key) != opened and self.names[key]
                    and self.devices.claim()):   # (busy: at the next tick)
                self._asked[key] = opened
                self.devices.run(lambda k=key, o=opened: self._ask_taken(k, o),
                                 lambda _: self.devices.release())

    def _ask_taken(self, key: str, opened: float):
        from engine.capture import appaudio
        name = self.names[key]
        idx = _eng.find_device("output", name) if name and not self._shut else None
        guid = _eng.endpoint_of(idx) if idx is not None else None
        if guid and appaudio.output_opens(guid) == appaudio.DEVICE_IN_USE:
            self._taken[key] = opened

    def _was_taken(self, key: str) -> bool:
        """`key`'s device stopped as another app took it to itself: no fault of the device's."""
        return self._taken.get(key) == self._last_try[key]

    @staticmethod
    def _which(name: str, idx: int) -> tuple[str | None, bool]:
        """(nativeengine.open's `endpoint` and `only`) which of the devices of that name the
        listed output `idx` is: the engine lists them itself, and refused to guess between two
        of one name (silence, whichever was picked). It's never the other one instead, as long
        as both are listed; one that came back under a new id is found by its name."""
        return _eng.endpoint_of(idx), len(_eng.twins(name)) > 1

    def _copy_on(self, name: str) -> NativeCopy:
        """A copy lane on the listed output `name`."""
        same = _eng.twins(name)
        idx = _eng.find_device("output", name)
        if idx is None or not any(d["index"] == idx for d in same):
            if any(_eng.is_other_twin(name, d["name"]) for d in same):
                raise openwhy.WontOpen(f"not plugged in: {name!r}", openwhy.UNPLUGGED)
            return NativeCopy(self.native, name)   # (not listed yet: the engine looks itself)
        endpoint, only = self._which(name, idx)
        t = NativeCopy(self.native, _eng.copy_of(name)[0], endpoint=endpoint, only=only)
        t.name = name   # (as it's listed and was picked)
        return t

    def _other_ends(self, name: str, e: Exception, key: str = "") -> list[str]:
        """`name` won't open (`e`): the other ends of its cable to play into instead, when it's
        another program on one of them that keeps it out. What others hear comes out of the
        same mic. Never one that another output of ours is on."""
        if openwhy.of(e)[0] != openwhy.IN_USE:
            return []
        ours = {n for k, n in self.names.items() if k != key} | set(self.copy_names)
        return [n for n in _eng.other_ends(name) if n not in ours]

    def _open_end(self, key: str, name: str):
        """_open_out, or the other end of the same cable while another program keeps `name`
        out: nobody heard anything until that program stopped."""
        try:
            return self._open_out(key, name)
        except openwhy.WontOpen as e:
            for end in self._other_ends(name, e, key):
                self._close(f"{key}_stream")   # (its sounds wait for the end that opens)
                try:
                    s = self._open_out(key, end)
                except Exception:  # noqa: BLE001 - `name`'s own error is the one to show
                    log.debug("%s won't open either", end, exc_info=True)
                    continue
                log.info("%s is in use: playing into %s, the same cable", name, end)
                return s
            raise

    def _new_direct(self, callback, **kw) -> directmic.DirectMicStream:
        """The stream itself."""
        return directmic.DirectMicStream(callback, **kw)

    def _open_direct(self, callback):
        """What others hear -> straight into the real mic (engine.mic.directmic)."""
        try:
            s = self._new_direct(callback, mic_callback=self._mic_direct,
                                 mic_stopped=self._mic_direct_stopped,
                                 mode=self.direct_mode, lead_s=self.direct_lead_s,
                                 batch_ok=self._direct_batch_ok,
                                 native=None if self.native is None else MicPumpLink(self))
        except FileNotFoundError:
            raise RuntimeError(_("Onion Board isn't attached to your mic yet")) from None
        self._only_mic(s)
        self._cushioned = False   # a new stream starts at LEAD_S (check_streams re-cushions)
        self._last_cb["main"] = time.monotonic()
        self._fresh.add("main")
        s.start()
        self._out_opened("main", directmic.RATE)
        log.info("opened main output: straight into the mic")
        return s

    def _only_mic(self, s=None):
        """The mic effect can be on several mics: the board's sounds go into the mic it
        records (names["mic"]) only, the others carry on as they are."""
        s = self.main_stream if s is None else s
        if not isinstance(s, directmic.DirectMicStream):
            return
        try:
            s.only_mic(directmic.endpoint_for(self.names.get("mic")))
        except Exception:  # noqa: BLE001 - the effect then runs on every mic it's on
            log.warning("couldn't tell the mic effect which mic to use", exc_info=True)

    def watch_mic_effect(self, name: str | None):
        """What others hear goes elsewhere: the ring says when the effect runs on the mic
        called `name`, whatever other mics it's on (micring.watch_mic)."""
        try:
            directmic.watch_mic(directmic.endpoint_for(name))
        except Exception:  # noqa: BLE001 - the effect on another mic then counts too
            log.warning("couldn't tell the mic effect which mic to watch", exc_info=True)

    def effect_alive(self) -> bool:
        """The mic effect is running: a program is recording the mic it's on."""
        s = self.main_stream
        return isinstance(s, directmic.DirectMicStream) and s.effect_alive()

    def set_copy_devices(self, names):
        """Also play what others hear into each of `names` (Setup -> Devices -> Also play
        on: Voicemeeter, OBS, a second cable...). Ones already open stay open; one that
        won't open is retried by check_streams."""
        names = tuple(dict.fromkeys(n for n in names if n))
        with self._copies_lock:
            keep = {t.name: t for t in self.copies if t.name in names}
            old, self.copies = self.copies, tuple(keep.values())
        self.copy_names = names
        self.open_each([(f"copy:{t.name}", t.close) for t in old if t.name not in keep]
                       + [(f"copy:{n}", lambda n=n: self._open_copy(n))
                          for n in names if n not in keep])

    def open_each(self, steps: Iterable[tuple[str | None, Callable[[], object]]]):
        """Each step's work() (its device: "main", "mon", "obs", "mic", "copy:<name>", or
        None), a stuck driver never holding up the others (reopens.Reopens.each). On the
        device thread, by whoever holds its claim; not one more once the app quits."""
        def unless_shut(work):
            return lambda: None if self._shut else work()
        self.reopens.each([(device, unless_shut(work)) for device, work in steps])

    def slow_to_open(self) -> list[str]:
        """The devices (as open_each names them) being opened whose driver hasn't answered
        for reopens.STUCK_S."""
        return self.reopens.waiting()

    def _retry_counts(self) -> dict[str, int]:
        """Failed opens in a row, by tag (an output's key, "mic", "lane:<key>",
        "copy:<name>"). (Engine.__init__ isn't this mixin's: made on first use.)"""
        return self.__dict__.setdefault("_retry_n", {})

    def _retry_wait(self, tag: str) -> float:
        """How long `tag` waits before its next try: RETRY_S, doubled for each failure
        after the first, at most RETRY_MAX_S. A re-scan (close_streams) or another
        device starts it over. While Windows' audio restarts, RESTART_RETRY_S: it's back
        within seconds, and what was silent meanwhile plays again at once."""
        if self._restarting():
            return RESTART_RETRY_S
        n = self._retry_counts().get(tag, 0)
        return min(RETRY_S * 2 ** min(max(n - 1, 0), 30), RETRY_MAX_S)

    def _retry_bump(self, tag: str, why: str = ""):
        """One more failure of `tag`. One another app has to itself (openwhy.IN_USE) stays at
        RETRY_S: it's free the moment that app lets go, and Windows doesn't say when."""
        if self._restarting():
            return   # (not the device's fault)
        d = self._retry_counts()
        d[tag] = 1 if why == openwhy.IN_USE else d.get(tag, 0) + 1

    def _retry_clear(self, tag: str):
        self._retry_counts().pop(tag, None)

    def _new_copy(self, name: str) -> NativeCopy:
        """The copy on `name`, or on the other end of its cable (see _open_end)."""
        try:
            return self._copy_on(name)
        except openwhy.WontOpen as e:
            for end in self._other_ends(name, e, "copy"):
                try:
                    t = self._copy_on(end)
                except Exception:  # noqa: BLE001
                    log.debug("%s won't open either", end, exc_info=True)
                    continue
                t.name = name   # (the one that was picked: what it's kept and shown by)
                log.info("%s is in use: playing into %s, the same cable", name, end)
                return t
            raise

    def _open_copy(self, name: str):
        self._copy_try[name] = time.monotonic()
        try:
            if self.native is not None:   # a lane of the native engine's, fed in C++
                t = self._new_copy(name)   # (past MAX_COPIES: refused, logged)
            else:
                raise RuntimeError("no native playback engine")
        except Exception as err:  # noqa: BLE001 - the rest still works; retried
            e = self._real_reason(err)
            self._retry_bump(f"copy:{name}", openwhy.of(e)[0])
            self._open_failed(name, e)
            return
        self._retry_clear(f"copy:{name}")
        self._opened(name)
        with self._copies_lock:
            self.copies = (*self.copies, t)

    @staticmethod
    def _real_reason(e: Exception) -> Exception:
        """`e`, a failed open, or what's behind it when Windows' audio service isn't running:
        no device opens then, and "doesn't support the sample rate" sent people looking in the
        wrong place."""
        why, code = openwhy.of(e)
        if why != openwhy.SERVICE and not openwhy.service_down():
            return e
        return openwhy.WontOpen(_(
            "Windows' audio service isn't running, so no sound device works. It's tried again "
            "by itself. If it stays like this, restart your PC."), openwhy.SERVICE, code)

    def _open_failed(self, name: str, e: Exception):
        self._warn_open(f"copy:{name}", "can't also send into %s: %s", name, e, error=e)

    def _opened(self, name: str):
        self._open_warned.pop(f"copy:{name}", None)
        log.info("also sending into %s", name)

    def _warn_open(self, tag: str, msg: str, *args, error: BaseException | None = None,
                   more: dict | None = None):
        """A device that won't open: a warning the first time for each reason, then debug
        lines while it's retried, until it opens (the setter drops `tag`). One that isn't
        there (unplugged) is only an info line: nothing is wrong, and it's opened once it's
        back. The same while Windows' audio restarts for the mic effect: no device opens
        until it's back (still failing after that: then it's a warning). `more`: what else
        the line says (openwhy.listed_as)."""
        why, code = openwhy.of(error) if error is not None else (openwhy.OTHER, 0)
        said = self._open_warned.setdefault(tag, {})
        extra = openwhy.extra(tag.partition(":")[0], why, code) | (more or {})
        if why == openwhy.SERVICE:
            # Once the quiet period ends, distinguish an outage following
            # mic setup from one with no setup in this run.
            until = self._restart_until
            extra["mic_setup"] = ("none" if not until else "recent"
                                  if time.monotonic() - (until - RESTART_QUIET_S) <= 60
                                  else "earlier")
        level = logging.INFO if why == openwhy.UNPLUGGED else self._fault_level()
        if said.get(why, 0) >= level:
            log.debug("still: " + msg, *args, extra=extra)
            return
        said[why] = level
        log.log(level, msg + " (trying again every %.0f s)", *args, RETRY_S, extra=extra)

    def note_audio_restart(self):
        """The mic effect is being set up, updated or taken off right now (the window's
        tick, while it is): Windows' audio restarts, every stream stops and no device
        opens for a few seconds. Those are logged as info until RESTART_QUIET_S after."""
        self._restart_until = time.monotonic() + RESTART_QUIET_S

    def _restarting(self) -> bool:
        """Windows' audio is restarting for the mic effect (note_audio_restart)."""
        return time.monotonic() < self._restart_until

    def _fault_level(self) -> int:
        """A stall's or a failed open's log level: a warning, unless Windows' audio is
        restarting for the mic effect (note_audio_restart)."""
        return logging.INFO if self._restarting() else logging.WARNING

    def copies_down(self) -> list[str]:
        """The "Also play on" devices that aren't open (unplugged, or busy)."""
        up = {t.name for t in self.copies}
        return [n for n in self.copy_names if n not in up]

    def _copies_due(self, now: float) -> bool:
        return any(self.reopens.free(f"copy:{n}") and self._copy_due(n, now)
                   for n in self._copies_seen())

    def _copies_seen(self) -> list[str]:
        """The "Also play on" devices: the open ones, then the others."""
        return list(dict.fromkeys([*(t.name for t in self.copies), *self.copy_names]))

    def _copy_due(self, name: str, now: float) -> bool:
        t = next((t for t in self.copies if t.name == name), None)
        if t is not None:
            return self._copy_stalled(t, now)
        return now - self._copy_try.get(name, 0.0) >= self._retry_wait(f"copy:{name}")

    def _copy_stalled(self, t: NativeCopy, now: float) -> bool:
        return now - max(t.last_cb, self._held_at) > STALL_S

    def _check_copies(self, now: float):
        """The "Also play on" copies' watchdog (see check_streams)."""
        sounding = self._sounding(now)
        for name in self._copies_seen():
            self._reopen(f"copy:{name}", lambda n=name: self._check_copy(n, now, sounding))

    def _check_copy(self, name: str, now: float, sounding: dict[str, bool]):
        if not self._copy_due(name, now):
            return
        t = next((t for t in self.copies if t.name == name), None)
        if t is not None:
            how = "silent" if t.playing else "stopped"
            log.log(self._fault_level(), "copy to %s stalled; reopening", name,
                    extra=self._stop_words("copy", how, now,
                                           self._others(sounding, f"copy:{name}")))
            self._drop_copy(t)
        self._open_copy(name)

    def _drop_copy(self, t: NativeCopy):
        with self._copies_lock:
            self.copies = tuple(c for c in self.copies if c is not t)
        t.close()

    def _reopen(self, device: str, work: Callable[[], object]):
        """work(), the reopening of `device` (an output's key, "mic" or "copy:<name>"), or
        nothing while another thread does it (reopens.Reopens)."""
        if self._shut or not self.reopens.take(device):
            return
        try:
            work()
        finally:
            self.reopens.drop(device)
        if self._shut:   # the app quit meanwhile, and closed the others beside this one
            self.close_streams()

    def direct_apps(self) -> int:
        """Apps whose mic stream carries the board right now (its own one too)."""
        s = self.direct_stream()
        return s.apps() if s is not None else 0

    def direct_mic_silent_s(self) -> float:
        """How long the mic has sent nothing but silence into the mic effect (see
        DirectMicStream.mic_silent_s); 0 when it hasn't, or nothing to tell."""
        s = self.direct_stream()
        return s.mic_silent_s() if s is not None else 0.0

    def direct_mic_heard(self) -> bool:
        """Sound has come from the mic through the mic effect (DirectMicStream.mic_heard)."""
        s = self.direct_stream()
        return s is not None and s.mic_heard()

    def _resume_voices(self, key: str, rate: int):
        """Output `key` was reopened: sounds still playing on another output pick
        up here again, at the same spot (with a short fade in); sounds this output
        was cut from while every output was closed (a device rescan) pick up where
        they were cut. At another rate (the headphones moved to a 96 kHz device in
        the middle of a sound), the data made for the old one is read at the new one,
        as a sound plays while its resampled copy isn't ready (Engine.play's `step`):
        the sound used to stop there."""
        with self.lock:
            for v in self.voices:
                if key not in v.done or v.stopping or not len(v.data.get(key, ())):
                    continue
                was = v.rates.get(key)
                if not was:
                    v.cut.discard(key)   # can't tell its rate: let it finish
                    continue
                if was != rate:   # (set before done is cleared: the callback reads them)
                    v.step[key] = v.step.get(key, 1.0) * was / rate
                    v.rates[key] = rate
                other = next((o for o in v.data if o != key and o not in v.done
                              and len(v.data[o])), None)
                if other is None:
                    if key not in v.cut:
                        continue
                    other = key   # nothing else playing it: its own spot
                d = v.data[other]
                frac = v.seek_to.get(other)
                if frac is None:
                    frac = (v.pos[other] % len(d)) / len(d)
                v.cut.discard(key)
                v.seek_to.pop(key, None)
                v.pos[key] = int(frac * len(v.data[key]))
                v.gate[key] = 0.0
                v.fading.discard(key)
                v.done.discard(key)   # last: the callback may render it from here on

    def _stream_opened(self, key):
        # callback errors are counted per stream from here: the first failure on the
        # new stream is logged and reported again (cb_errors stays a running total)
        self._cb_err_base[key] = self.cb_errors[key]

    def _out_opened(self, key: str, rate: int):
        self._stream_opened(key)
        self.rates[key] = rate
        self._resume_voices(key, rate)

    def _let_go(self, name: str):
        """An output is about to open on `name`: another of ours that has it to itself stops
        first. The settings never give two outputs one device, so that one is on its way off
        it (your headphones picked on a device "Also play on" had). Left there, it kept the
        new one out: headphones went to Windows' default device and stayed on it."""
        for lane in self.native.alone_on(name) if self.native is not None else ():
            log.info("lane %d lets go of %s for another output", lane, name)
            # (one being reopened on another thread right now lets go of it by itself)
            for key, at in nativeengine.LANES.items():
                if at == lane and self.reopens.take(key):
                    try:
                        self._set_out(key, None, "")
                    finally:
                        self.reopens.drop(key)
            for t in self.copies:
                if t.lane == lane and self.reopens.take(f"copy:{t.name}"):
                    try:
                        self.copy_names = tuple(n for n in self.copy_names if n != t.name)
                        self._drop_copy(t)
                    finally:
                        self.reopens.drop(f"copy:{t.name}")

    def _set_out(self, key: str, name: str | None, what: str):
        prev = self.names.get(key)
        self._close(f"{key}_stream")
        self.errors.pop(key, None)
        self.whys.pop(key, None)
        self._lane_down.pop(key, None)
        self.names[key] = name
        if name != prev:
            self._retry_clear(key)
            self._retry_clear(f"lane:{key}")
        if key == "main":
            self.main_direct = name == directmic.DEVICE
        self._last_try[key] = time.monotonic()
        if name:
            self._let_go(name)
            try:
                setattr(self, f"{key}_stream", self._open_end(key, name))
            except Exception as err:  # noqa: BLE001
                e = self._real_reason(err)
                self.whys[key] = openwhy.of(e)[0]
                self._retry_bump(key, self.whys[key])
                self._warn_open(f"{key}:{name}", f"can't open {what} %r: %s", name, e,
                                error=e)
                self.errors[key] = errors.plain(e)
            else:
                self._retry_clear(key)
                self._open_warned.pop(f"{key}:{name}", None)

    # (the outputs don't hold DEVICES: a mic stuck in PortAudio would keep them all out. They
    # are the native engine's, and only look in PortAudio's list; whoever holds the device
    # thread's claim keeps a re-scan away)
    def set_main_device(self, name: str | None):
        self._set_out("main", name, "main output")

    def set_mon_device(self, name: str | None):
        self._set_out("mon", name, "headphone output")

    def set_obs_device(self, name: str | None):
        """The stream output: a device OBS captures (None = off)."""
        self._set_out("obs", name, "stream output")

    def mic_live(self) -> bool:
        """The mic is open and its sound is coming in right now (its callback just ran)."""
        return self.mic_stream is not None and time.monotonic() - self._last_cb["mic"] < STALL_S

    def mic_stalled(self) -> bool:
        """The mic is open, but no sound comes from it: its callback stopped, or hasn't run
        since the watchdog opened it again (a wireless headset switched off, its dongle
        still plugged in)."""
        return self.mic_stream is not None and (not self.mic_live() or self._never_ran("mic"))

    def own_mic_line(self, guid: str | None) -> str:
        """For the mic set-up log: the mic the app itself records, next to the one the
        effect is on (`guid`), and when its last sound came. "Not running" rests on this
        stream getting sound while the effect gets none."""
        s = self.mic_stream
        if s is None:
            return "the app's own mic: closed"
        on = _eng.endpoint_of(s.device) if isinstance(s.device, int) else None
        which = "can't tell which" if not on or not guid else \
            "this mic" if on == guid.lower() else "ANOTHER mic"
        if self._no_first("mic") or self._never_ran("mic"):
            return f"the app's own mic: {which}, no sound since it opened"
        return (f"the app's own mic: {which}, last sound "
                f"{time.monotonic() - self._last_cb['mic']:.1f} s ago")

    def _open_mic(self, name: str, idx: int, rate: int):
        """(the mic's stream, not started yet; its channels). Two channels, or its one. Windows
        only opens a mic with as many as it has, so one with more (a mic array, an audio
        interface with many inputs) is then asked for all of them: the first two are used, or
        the one that carries the sound (ob_mic_in, micpick.h)."""
        own = sd.query_devices(idx)["max_input_channels"]
        want: dict = {"device": idx, "samplerate": rate, "dtype": "float32",
                      "latency": MIC_BUFFER.get(self.latency, "low"),
                      "blocksize": self._blocksize(rate), "callback": self._cb_mic}
        try:
            return open_input(channels=min(2, own), **want), min(2, own)
        except sd.PortAudioError as e:
            why, code = openwhy.of(e)
            if own <= 2 or code != INVALID_CHANNELS:
                raise
            self._mic_pick[:] = 0   # (which input to use: found out anew)
            s = open_input(channels=own, **want)
        said = self._open_warned.setdefault(f"way:{name}", {})
        if not said:   # (once: it's opened again for every new block or latency)
            said[why] = level = self._fault_level()
            log.log(level, "mic %r doesn't open with two channels: using all its %d", name, own,
                    extra=openwhy.extra("mic", why, code) | {"way": openwhy.OWN_CHANNELS}
                    | self._mic_listed(idx))
        return s, own

    @staticmethod
    def _mic_listed(idx: int | None) -> dict:
        """openwhy.listed_as of input `idx`; {} when it can't be asked."""
        try:
            d = sd.query_devices(idx)
            return openwhy.listed_as(d["max_input_channels"], d["default_samplerate"],
                                     sd.query_hostapis(d["hostapi"])["name"])
        except Exception:  # noqa: BLE001 - only for what the log line says
            return {}

    @_holding_devices
    def set_mic_device(self, name: str | None):
        prev = self.names.get("mic")
        self._close("mic_stream")
        self.errors.pop("mic", None)
        self.whys.pop("mic", None)
        self.names["mic"] = name
        if name != prev:
            self._retry_clear("mic")
        self._last_try["mic"] = time.monotonic()
        self._only_mic()
        if name:
            idx = _eng.find_device("input", name)
            old_rate = self.rates["mic"]
            s = None
            try:
                if idx is None:
                    raise openwhy.WontOpen(_("device not found: {device}", device=name),
                                           openwhy.UNPLUGGED)
                rate = self._native_rate(idx)
                try:
                    s, chans = self._open_mic(name, idx, rate)
                except sd.PortAudioError as e:
                    if openwhy.of(e)[0] == openwhy.IN_USE:
                        raise openwhy.WontOpen(_(
                            "Another app has this mic to itself, so Onion Board can't use it. "
                            "Close that app, or pick another mic."),
                            openwhy.IN_USE, openwhy.of(e)[1]) from e
                    if not openwhy.is_gone(e):
                        raise
                    # just unplugged: it's in PortAudio's list until the next re-scan
                    raise openwhy.WontOpen(_("device not found: {device}", device=name),
                                           openwhy.UNPLUGGED, openwhy.of(e)[1]) from e
                # the mic callback reads the rate from its first block, so it's set before
                # start and undone if it fails
                self.rates["mic"] = rate
                self._last_cb["mic"] = opened = time.monotonic()
                s.start()
                if self._last_cb["mic"] == opened:   # (a slow driver's start isn't a stall)
                    self._last_cb["mic"] = time.monotonic()
                    self._no_block["mic"] = self._last_cb["mic"]
                self._stream_opened("mic")
                self.mic_stream = s
                self._mic_dev_rate = rate
                self._retry_clear("mic")
                self._open_warned.pop(f"mic:{name}", None)
                log.info("opened mic: %s @ %d Hz, %d ch", name, rate, chans)
            except Exception as err:  # noqa: BLE001
                e = self._real_reason(err)
                self.whys["mic"] = openwhy.of(e)[0]
                self._retry_bump("mic", self.whys["mic"])
                self._warn_open(f"mic:{name}", "can't open mic %r: %s", name, e, error=e,
                                more=self._mic_listed(idx) if self.whys["mic"] == openwhy.FORMAT
                                else None)
                self.errors["mic"] = errors.plain(e)
                if s is not None:
                    self._close_quietly(s, "mic")
                self.rates["mic"] = old_rate

    def _renew_mic(self):
        """The mic again on the same device, for a new block or latency: the new stream is
        opened while the old one still plays, and they change places in about a millisecond
        (closing first left a gap). Anything else: the plain close and open."""
        old, name = self.mic_stream, self.names["mic"]
        if old is None or not name:
            self.set_mic_device(name)
            return
        new = None
        try:
            idx = _eng.find_device("input", name)
            rate = self.rates["mic"]
            if idx is None or self._native_rate(idx) != rate:
                self.set_mic_device(name)
                return
            new, _chans = self._open_mic(name, idx, rate)
            old.abort()
            self._last_cb["mic"] = time.monotonic()
            new.start()
        except Exception:  # noqa: BLE001 - PortAudio's errors
            log.info("couldn't swap the mic stream: reopening it", exc_info=True)
            if new is not None:
                self._close_quietly(new, "mic")
            self.set_mic_device(name)
            return
        self.mic_stream = new
        self._stream_opened("mic")
        self._close_quietly(old, "mic")

    def _renew_streams(self):
        """Every stream that takes the block or the latency, with the same devices.
        Straight into the mic takes neither (always 10 ms, at the effect's lead), so
        it isn't touched: reopening it stops what others hear."""
        self._renew_mic()   # (an output's lane keeps its own buffer: nothing to renew)

    @_holding_devices
    def change_block(self, seconds: float):
        """Every stream on a new block (set_block), with the sounds going on."""
        self.set_block(seconds)
        self._renew_streams()

    @_holding_devices
    def reopen_all(self):
        """Every stream again with the same devices (after a latency change), with the
        sounds going on. The Also play on copies only take the latency."""
        self._renew_streams()
        copies = self.copy_names
        self.set_copy_devices(())
        self.set_copy_devices(copies)

    def _key_due(self, key: str, now: float) -> str | None:
        """'retry' (didn't open, and RETRY_S is up), 'stall' (its callback stopped), 'lane'
        (its native lane's device stopped), 'held' (another plays in place of its device:
        time to look whether that's free) or None, for stream `key`."""
        if not self.names[key]:
            return None
        if getattr(self, f"{key}_stream") is None:
            return "retry" if now - self._last_try[key] >= self._retry_wait(key) else None
        if key == "main" and self.main_direct and key not in self._fresh:
            # (a new feed's first block can take ~0.4 s on a slower PC: STALL_S till then)
            since = max(self._last_cb[key], self._direct_grace)
            if now - since <= DIRECT_STALL_S:
                return None
            if self._all_held(now):
                self._direct_grace = now   # it runs again as soon as the app does
                return None
            if now - since <= FEED_LATE_S and self._pump_sends():
                return None
            return "stall"
        if not isinstance(getattr(self, f"{key}_stream"), LaneOut):   # (the mic)
            # not one callback since it opened (a headset switched off, or one that takes
            # seconds to start its mic: closing it then made it start over): as a device
            # that won't open, not every STALL_S for hours
            limit = RETRY_S if self._never_ran(key) or self._no_first(key) else STALL_S
            return "stall" if now - max(self._last_cb[key], self._held_at) > limit else None
        # an output's lane device stopped (unplugged, taken by another app): as stalled
        if self.native is not None and self.native_down(key):
            since = self._lane_down.setdefault(key, now)
            tag = f"lane:{key}"
            wait = (self._retry_wait(tag) if tag in self._retry_counts()
                    and not self._was_taken(key) else STALL_S)
            return "lane" if now - since > wait else None
        self._lane_down.pop(key, None)
        if self.native is not None and self._lane_silent(key, now):
            return "lane"
        if now - self._last_try[key] > LANE_OK_S:   # (it has played since its last reopen)
            self._retry_clear(f"lane:{key}")
        return "held" if key in self.stand_ins and now - self._held_look >= HELD_LOOK_S else None

    def _pump_sends(self) -> bool:
        """Straight into the mic, the native pump is sending right now, on its own thread:
        others hear you and your sounds, only the feed's Python side is late (waiting for a
        slow disk). A reopen then stopped a feed that worked, and waited for that very
        thread to do it: 5 to 25 s without sounds."""
        if self.native is None or self.direct_stream() is None:
            return False
        return (self.native.mic_state() == nativeengine.MIC_RUNNING
                and 0 <= self.native.since(nativeengine.LANES["main"]) < DIRECT_STALL_S)

    def _standing_still(self) -> bool:
        """(device thread) The window's tick is late by HOLD_S: the whole app is held up, or
        was until just now and this thread woke first. Every stream looks stopped then."""
        return self._tick_seen is not None and time.monotonic() - self._tick_seen > HOLD_S

    def _never_ran(self, key: str) -> bool:
        """`key` was reopened after a stall, and its callback hasn't run since."""
        return self._stall_mark.get(key) == self._last_cb[key]

    def _no_first(self, key: str) -> bool:
        """`key`'s stream hasn't called back once since it opened."""
        return self._no_block.get(key) == self._last_cb[key]

    def _lane_silent(self, key: str, now: float) -> bool:
        """`key`'s lane says it plays, but hasn't asked for a block for too long."""
        quiet = self.native_quiet(key)
        since = self._last_try[key] if quiet < 0 else now - quiet
        tag = f"lane:{key}"
        wait = self._retry_wait(tag) if tag in self._retry_counts() else STALL_S
        if quiet < 0:   # (not one yet: a slow driver's start)
            wait = max(wait, RETRY_S)
        return now - max(since, self._held_at) > wait

    def _note_tick(self, now: float):
        """Every UI tick: one that came HOLD_S late means the whole app was held up (a busy
        or paging PC) or the PC slept. The streams run again when the app does, so their
        stall clocks start over; reopening them all at that moment only made gaps."""
        seen, was = self._tick_seen, self._tick_awake
        self._tick_seen, self._tick_awake = now, self._awake()
        if seen is None or now - seen <= HOLD_S:
            return
        self._held_at = now
        self._held_why = "slept" if (now - seen) - (self._tick_awake - was) > HOLD_S else "held"

    def _stop_words(self, lane: str, why: str, now: float, others: str = "") -> dict[str, str]:
        """What a stopped stream's report says, in our own words only (usagelog.EXTRA):
        which lane, how it stopped, what the PC did just before, and what our other
        devices did (_others)."""
        after = self._held_why if now - self._held_at < AFTER_HOLD_S else ""
        return {"lane": lane, "why": why, "after": after, "others": others}

    def _sounding(self, now: float) -> dict[str, bool]:
        """Each device that's open (a lane, or "copy:" and its name): sound went through it
        just now. Not the feed straight into the mic: it's no device."""
        on = {f"copy:{t.name}": now - t.last_cb < QUIET_S for t in self.copies}
        for key in self.KEYS:
            s = getattr(self, f"{key}_stream")
            if s is None or (key == "main" and self.main_direct):
                continue
            if isinstance(s, LaneOut):
                on[key] = not self.native_down(key) and 0 <= self.native_quiet(key) < QUIET_S
            else:
                on[key] = now - self._last_cb[key] < QUIET_S
        return on

    @staticmethod
    def _others(sounding: dict[str, bool], but: str) -> str:
        """What the other devices did when `but` stopped. "silent": they all had too, so it's
        Windows' audio itself that hangs (its audio engine paused on a test PC: every stream
        stays open and none is called). "playing": it's that one device or its driver.
        "none": no other was open."""
        rest = [on for tag, on in sounding.items() if tag != but]
        return "none" if not rest else "playing" if any(rest) else "silent"

    def _stopped_how(self, key: str, why: str) -> str:
        """(device thread, before the reopen) "stopped": the device ended the stream,
        "silent": it's still open and calls nothing, "never": it never did."""
        if why == "lane":
            return "stopped" if self.native_down(key) else "silent"
        if self._no_first(key) or self._never_ran(key):
            return "never"
        try:
            on = getattr(self, f"{key}_stream").active
        except Exception:  # noqa: BLE001 - no such thing (the mic effect's feed), or it's dead
            return "silent"
        return "silent" if on else "stopped"

    def _say_stopped(self, key: str, name: str, level: int, msg: str, *args, extra: dict):
        """_watch's line about a stopped stream, written once it was opened again: that says
        whether the device was only unplugged, which is no fault."""
        if openwhy.UNPLUGGED in self._open_warned.get(f"{key}:{name}", ()):
            level = min(level, logging.INFO)
        log.log(level, msg, *args, extra=extra)

    def _note_gone(self, key: str, since: float, how: str):
        """`key` stopped at `since`: _note_back says how long it was gone (a night asleep
        left out)."""
        self._gone.setdefault(key, [max(since, self._held_at), how, "at-once",
                                    self.names[key]])

    def _note_back(self, now: float):
        """check_streams: a stopped output or mic that plays again, and how long it took."""
        for key, (since, how, back, name) in list(self._gone.items()):
            if self.names[key] != name:   # another device was picked, or none
                self._gone.pop(key, None)
                continue
            s = getattr(self, f"{key}_stream")
            if s is None:
                if key in self.errors:
                    self._gone[key][2] = "later"
                continue
            if isinstance(s, LaneOut):
                quiet = self.native_quiet(key)
                on = not self.native_down(key) and 0 <= quiet < STALL_S
            else:
                on = (now - self._last_cb[key] < STALL_S and not self._no_first(key)
                      and not self._never_ran(key))
            if on and self._gone.pop(key, None):
                log.info("%s plays again after %.1f s", key, now - since)
                self.device_back(now - since, lane=key, why=how, back=back)

    def _all_held(self, now: float) -> bool:
        """Straight into the mic stopped, and so did every other stream that's open
        (headphones, the mic, the second output): the whole app was held up (a busy or
        paging PC), not the feed. The feed is the board's own thread: it runs again as
        soon as the app does, and a reopen then only makes a gap of its own (closing
        waits for that thread: a 0.5 s hold became 2.4 s). With nothing else open there
        is nothing to tell by, and the feed's own limit stays."""
        others = [k for k in ("mic",)   # (the outputs' lanes have no Python callback)
                  if getattr(self, f"{k}_stream") is not None and k not in self._fresh]
        return bool(others) and all(now - self._last_cb[k] > DIRECT_STALL_S for k in others)

    def check_direct(self):
        """Every UI tick (4 to 24 a second): straight into the mic, a stopped feed is
        reopened after DIRECT_STALL_S, not on check_streams' once a second. When this
        check itself ran late (the whole app was held up, not only the feed), the feed
        gets a fresh DIRECT_STALL_S from now: it runs again as soon as the app does, and
        a reopen then would only make a gap of its own."""
        if self._shut:
            return
        now = time.monotonic()
        self._note_tick(now)
        if not self.main_direct:
            return
        late = now - self._direct_seen > DIRECT_STALL_S
        self._direct_seen = now
        if late:
            self._direct_grace = now
        elif self.reopens.free("main") and self._key_due("main", now) == "stall":
            self._start_watch()

    def _note_gaps(self, now: float):
        """check_streams: once a minute at most, the streams that waited longer than
        GAP_NOTE_S for their callback (how close a busy PC came to a stall). Written on
        the device thread: a log line needs over 300 pages of memory that nothing else
        used in that minute (an ordinary check: none). On a PC short of memory those are
        out on the disk, and reading them back held the window for 10 s and more."""
        if now - self._gaps_noted < 60.0:
            return
        self._gaps_noted = now
        long = {k: g for k, g in self.cb_gap_max.items() if g > GAP_NOTE_S}
        for k in self.cb_gap_max:
            self.cb_gap_max[k] = 0.0
        waited = 0
        if self.native is not None:
            frames = self.native.page_waits()
            waited, self._waits_noted = frames - self._waits_noted, frames
        if long or waited > 0:
            self.devices.run(lambda: self._write_gaps(long, waited))

    def _write_gaps(self, long: dict[str, float], waited: int):
        """_note_gaps' lines, on the device thread."""
        if long:
            log.info("longest wait for a callback in the last minute: %s",
                     ", ".join(f"{k} {g * 1000:.0f} ms" for k, g in long.items()))
        if waited > 0:
            log.info("songs waited for their file in the last minute (a slow drive), "
                     "every output's wait added up: %.2f s", waited / SR)
        if waited >= SONG_WAIT_S * SR:   # (long enough to hear)
            self.song_waited()

    def _dump_threads(self, key: str, waited: float):
        """A stall found: what every thread is doing right now, into stream-stall.txt
        next to the log (STALL_DUMP_MAX a run, one per stall). sys._current_frames(),
        never faulthandler: see bootmark._stacks. Which thread holds Python's lock
        can't be seen from inside: the one asking does, while it asks."""
        if self._stall_dumps >= STALL_DUMP_MAX:
            return
        self._stall_dumps += 1
        from soundboard.core.startup import bootmark
        try:
            text = bootmark._stacks(frames=STALL_DUMP_FRAMES)
            path = bootmark.app_dir() / STALL_DUMP_NAME
            if self._stall_dumps == 1:
                path.unlink(missing_ok=True)   # this run's stalls only
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"=== {time.strftime('%H:%M:%S')} {key} stream: "
                        f"{waited:.2f}s without a callback ===\n{text}\n")
        except Exception:  # noqa: BLE001 - a note about a stall must never stop the reopen
            log.debug("couldn't write the stall's thread dump", exc_info=True)
            return
        log.info("thread dump at the stall: %s", STALL_DUMP_NAME)

    def check_streams(self) -> list[str]:
        """Watchdog (call about once a second from the UI thread).

        A stream whose callback has stopped being called (headset unplugged, Windows
        changed its sample rate, PC came back from sleep) is closed and reopened. A
        device that failed to open is retried every RETRY_S. Both happen on the device
        thread (self.devices: closing a dead device's stream or opening a missing one
        can take the driver seconds), one check at a time. Returns the keys that were
        touched (reopened or came back since the last check, or whose callback raised),
        so the UI can refresh its status from errors_snapshot()."""
        if self._shut:
            return []
        now = time.monotonic()
        self._check_cushion(now)
        self._note_gaps(now)
        self._note_back(now)
        if self.native is not None:
            self.native.tidy()   # (else what's let go of waits for the next press)
        with self._touched_lock:
            touched, self._touched = self._touched, []
        touched += self.reopens.opened()   # (while another one is stuck)
        for key in self.KEYS:
            n_err = self.cb_errors[key]
            if n_err != self._cb_err_seen[key]:
                self._cb_err_seen[key] = n_err
                touched.append(key)
        due = (self._copies_due(now)
               or any(self.reopens.free(k) and self._key_due(k, now) for k in self.KEYS))
        if due:
            self._start_watch()
        return list(dict.fromkeys(touched))

    def _start_watch(self):
        self.reopens.start(lambda: self._watch(time.monotonic()), self._watched)

    def _watched(self, keys: list[str] | None):
        with self._touched_lock:
            self._touched += keys or []
        self.reopens.finished()

    def _watch(self, now: float) -> list[str]:
        """check_streams' reopens, on the device thread (or beside it: reopens.Reopens).
        Returns the keys touched."""
        if self._shut:   # queued before shutdown() closed everything
            return []
        if self._standing_still():   # (the next check tells, once the window ticks again)
            return []
        touched: list[str] = []
        # (looked at before the first reopen: with Windows' audio stuck that one waits until
        # it's over, and the others run again by then)
        sounding = self._sounding(now)
        self._check_copies(now)
        for key in self.KEYS:
            self._reopen(key, lambda k=key: self._check_key(k, now, sounding, touched))
        return touched

    def _check_key(self, key: str, now: float, sounding: dict[str, bool], touched: list[str]):
        """_watch's look at one output or the mic, reopened if it stopped."""
        why = self._key_due(key, now)
        if why is None:
            return
        name = self.names[key]
        setter = getattr(self, f"set_{key}_device")
        if why == "held":
            was = self.stand_ins.get(key)
            if self._look_back(key, name, now):
                log.info("%s is free again: %s goes back to it", name, key)
                setter(name)
            elif was and (other := self._default_name()) and other != was:
                self.stand_ins[key] = other   # (the lane moved with Windows' default)
            if self.stand_ins.get(key) != was:
                touched.append(key)
        elif why == "stall":
            waited = now - self._last_cb[key]
            how = self._stopped_how(key, why)
            level = logging.DEBUG if self._never_ran(key) else self._fault_level()
            said = self._stop_words(key, how, now, self._others(sounding, key))
            self._note_gone(key, self._last_cb[key], how)
            self._dump_threads(key, waited)
            self.stalls += 1
            setter(name)
            self._say_stopped(key, name, level,
                              "%s stream stalled (%.1fs without a callback, %s); reopening %s",
                              key, waited, how, name, extra=said)
            self._stall_mark[key] = self._last_cb[key]
            touched.append(key)
        else:
            stopped: dict[str, str] | None = None
            if why == "lane":
                taken = self._was_taken(key)
                if not taken:
                    self._retry_bump(f"lane:{key}")
                # (said the first time; none counted while Windows' audio restarts)
                again = self._retry_counts().get(f"lane:{key}", 0) > 1
                how = self._stopped_how(key, why)
                level = (logging.INFO if taken else logging.DEBUG if again
                         else self._fault_level())
                stopped = self._stop_words(key, how, now, self._others(sounding, key))
                self._note_gone(key, min(self._lane_down.get(key, now),
                                         now - max(self.native_quiet(key), 0.0)), how)
                touched.append(key)
            own = key not in self.stand_ins
            setter(name)
            if own and key in self.stand_ins:
                # (another app took it: not the device's fault. Counted, each time it did
                # left your headphones silent for longer before another device played)
                self._retry_clear(f"lane:{key}")
            if stopped is not None:
                self._say_stopped(key, name, level,
                                  "%s device stopped playing (%s); reopening %s",
                                  key, stopped["why"], name, extra=stopped)
            if key not in self.errors and why == "retry":
                log.info("%s device came back: %s", key, name)
                touched.append(key)

    def errors_snapshot(self) -> dict[str, str]:
        """A copy of `errors` that is safe to iterate. A failing audio callback adds
        to `errors` from its own thread, so iterating the live dict on the UI thread
        can raise "dictionary changed size during iteration". Copying a str-keyed
        dict never releases the GIL, so the copy itself can't be torn."""
        return dict(self.errors)

    def _close(self, attr):
        s = getattr(self, attr)
        setattr(self, attr, None)
        out = {"main_stream": "main", "mon_stream": "mon", "obs_stream": "obs"}.get(attr)
        if out:
            self.stand_ins.pop(out, None)
        if out and self.native is not None:
            self.native_follow(out, None)
        if out:  # voices can't finish on a device that's gone
            with self.lock:
                for v in self.voices:
                    if out in v.data and out not in v.done:
                        v.cut.add(out)
                        v.cut_at = time.monotonic()
                    v.done.add(out)
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:  # noqa: BLE001
                log.debug("closing %s raised", attr, exc_info=True)

    def shutdown(self, wait_s: float = 5.0):
        """Quitting: close every stream, and the watchdog never reopens one again. They're
        closed on the device thread, after what it's doing, and waited for up to `wait_s`
        in all: a driver that never answers holds up that thread, not the quit."""
        self._shut = True
        closed = threading.Event()
        self.devices.run(self.close_streams, lambda _: closed.set(), "close")
        if not closed.wait(wait_s):
            log.warning("a sound device didn't close in %.1f s; quitting anyway", wait_s)

    def close_streams(self, wait_s: float = 5.0):
        """Close every stream, for a re-scan that opens them again: unlike shutdown(),
        the watchdog keeps watching them (a re-scan used to switch it off for good, so
        a device pulled out after one was never noticed or brought back)."""
        held = DEVICES.acquire(timeout=wait_s)
        if not held:
            log.warning("the device thread is stuck; closing the streams anyway")
        try:
            for a in ("mic_stream", "main_stream", "mon_stream", "obs_stream"):
                self._close(a)
            self._retry_counts().clear()   # (a device plugged in: tried again at once)
            # what set_copy_devices(()) does, without its wait
            copies, self.copies, self.copy_names = self.copies, (), ()
            for t in copies:
                t.close()
        finally:
            if held:
                DEVICES.release()

    def active_outputs(self) -> set:
        return {k for k, s in (("main", self.main_stream), ("mon", self.mon_stream),
                               ("obs", self.obs_stream)) if s is not None}


# last, so either module can be imported first: engine imports this one for the
# mixin, this one only needs engine's names when a method runs
from engine.playback import engine as _eng  # noqa: E402
