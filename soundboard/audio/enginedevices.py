"""The engine's devices: opening each output and the mic at its native rate, the
straight-into-my-mic stream and its cable copies, and the watchdog that reopens a
stream that stalled or failed to open (on the device thread, DeviceWorker).

A mixin Engine inherits, so every `self.` lookup is the same as before. Nothing here
runs per audio block: the stream callbacks and what they call are in enginebus.py.
`find_device` is looked up in soundboard.audio.engine when called (tests swap it
there).
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import sounddevice as sd

from soundboard.mic import directmic
from soundboard.audio.enginenative import MicPumpLink, NativeCopy
from soundboard.core import errors
from soundboard.audio.engineparts import (
    BUFFER,
    CH,
    DIRECT_STALL_S,
    GAP_NOTE_S,
    MIC_BUFFER,
    MIC_RING_BIG_S,
    MIC_RING_S,
    SENT_RING_BIG_S,
    SENT_RING_S,
    RESTART_QUIET_S,
    RETRY_S,
    SR,
    STALL_DUMP_MAX,
    STALL_S,
    DEVICES,
    StreamResampler,
    _holding_devices,
    close_quietly,
    start_or_close,
)
from soundboard.i18n import _

if TYPE_CHECKING:
    import threading
    from typing import Any
    import numpy as np
    from soundboard.audio.engineparts import AuxSource, DeviceWorker, DirectFifo, Ring, Voice

# the engine's logger, as before the move (log lines and filters keep their name)
log = logging.getLogger("soundboard.audio.engine")

HOST_RETRY_S = 0.3   # an output Windows refused to start once: tried again after this
STALL_DUMP_NAME = "stream-stall.txt"   # thread dumps taken at stalls, next to the log
STALL_DUMP_FRAMES = 25   # innermost frames kept per thread


class EngineDevices:
    """Opening, watching and reopening the streams (see the module)."""

    if TYPE_CHECKING:   # the engine's own (Engine.__init__, the audio path), used here
        lock: threading.Lock
        voices: tuple[Voice, ...]
        latency: str
        native: Any

        def native_follow(self, out: str, name: str | None) -> bool: ...
        def native_down(self, out: str) -> bool: ...
        block_s: float
        names: dict[str, Any]
        rates: dict[str, int]
        errors: dict[str, str]
        devices: DeviceWorker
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
        _lane_down: dict[str, float]
        _gaps_noted: float
        _direct_seen: float
        _direct_grace: float
        _stall_dumps: int
        _restart_until: float
        stalls: int
        _last_try: dict[str, float]
        _copy_try: dict[str, float]
        _open_warned: set[str]
        _touched_lock: threading.Lock
        sound_speed: float
        aux: tuple[AuxSource, ...]
        direct_mode: Any
        direct_lead_s: float
        fifo_direct: DirectFifo
        ring_main: Ring
        ring_mon: Ring
        ring_obs: Ring
        ring_sent: Ring
        ring_rmain: Ring
        ring_rmon: Ring
        ring_robs: Ring

        def _cb_main(self, outdata, frames, t, status) -> None: ...
        def _cb_mon(self, outdata, frames, t, status) -> None: ...
        def _cb_obs(self, outdata, frames, t, status) -> None: ...
        def _cb_mic(self, indata, frames, t, status) -> None: ...
        def _direct_batch_ok(self) -> bool: ...
        def _check_cushion(self, now: float) -> None: ...
        def direct_stream(self) -> Any: ...
        def _mic_direct(self, x: np.ndarray, rate: int) -> np.ndarray | None: ...
        def _mic_direct_stopped(self) -> None: ...
        def _reconfigure_mic_resamplers(self) -> None: ...

    KEYS = ("main", "mon", "mic", "obs")

    _close_quietly = staticmethod(close_quietly)

    # ----------------------------------------------------------------- streams
    def set_block(self, seconds: float):
        """Every stream's block from the next (re)open: `seconds` (lite mode's
        LITE_BLOCK_S), or 0 for the driver's own (10 ms on Windows). The mic rings get
        the cushion, ceiling and clock fits that block needs (MIC_RING_BIG_S); they
        start over empty, as at any reopen. change_block does this and the streams, on
        the device thread."""
        self.block_s = seconds
        big = seconds > 0.01
        for r in (self.ring_main, self.ring_mon, self.ring_obs):
            r.prefill_s, r.max_s = MIC_RING_BIG_S if big else MIC_RING_S
            r.est_scale = seconds / 0.01 if big else 1.0
            r.configure(r.rate)
        s = SENT_RING_BIG_S if big else SENT_RING_S
        self.ring_sent.prefill_s, self.ring_sent.max_s, self.ring_sent.grow_to_s = s
        self.ring_sent.est_scale = seconds / 0.01 if big else 1.0
        self.ring_sent.configure(self.ring_sent.rate)

    def _blocksize(self, rate: int) -> int:
        """sounddevice's blocksize for a stream at `rate` (0: whatever the driver gives)."""
        return round(rate * self.block_s)

    @staticmethod
    def _native_rate(idx: int) -> int:
        return int(sd.query_devices(idx)["default_samplerate"])

    def _open_out(self, key, name, callback):
        if key == "main" and name == directmic.DEVICE:
            return self._open_direct(callback)
        idx = _eng.find_device("output", name)
        if idx is None:
            raise RuntimeError(_("device not found: {device}", device=name))
        rate = self._native_rate(idx)
        chans = min(CH, sd.query_devices(idx)["max_output_channels"])
        if chans < CH:
            raise RuntimeError(_("mono output devices aren't supported"))
        # Right after Windows' default output moved to a device, Windows can refuse to
        # start it once ("Unanticipated host error", seen with SteelSeries Sonar's): the
        # headphones showed an error until the watchdog's next try. One more try first.
        for tries_left in (1, 0):
            s = _eng.output_stream(idx, rate, latency=BUFFER.get(self.latency, "low"),
                                   blocksize=self._blocksize(rate), callback=callback)
            self._last_cb[key] = time.monotonic()
            self._fresh.add(key)
            try:
                start_or_close(s, key)
                break
            except sd.PortAudioError as e:
                if not tries_left or "Unanticipated host error" not in str(e):
                    raise
                log.info("%s output %s refused to start: trying again", key, name)
                time.sleep(HOST_RETRY_S)
        # committed only now, so a failed open leaves the rate and the rings alone.
        # Nothing plays on or writes to this output until its *_stream attribute is
        # set, so callbacks that run before this line render silence and do no harm.
        self._out_opened(key, rate)
        log.info("opened %s output: %s @ %d Hz (latency %s)", key, name, rate, self.latency)
        if self.native is not None:   # its native lane, on the same device (enginenative)
            if not self.native_follow(key, str(sd.query_devices(idx)["name"])):
                # the lane plays it, so without it nothing would: shown and retried as a
                # device that won't open, not left silent
                close_quietly(s, key)
                raise RuntimeError(_(
                    "That audio device isn't available (unplugged, or another app has it to "
                    "itself)."))
        return s

    def _new_direct(self, callback, **kw) -> directmic.DirectMicStream:
        """The stream itself (the tests' reference mixers have their own: ReferencePump)."""
        return directmic.DirectMicStream(callback, **kw)

    def _open_direct(self, callback):
        """What others hear -> straight into the real mic (soundboard.mic.directmic)."""
        try:
            s = self._new_direct(callback, mic_callback=self._mic_direct,
                                 mic_stopped=self._mic_direct_stopped,
                                 mode=self.direct_mode, lead_s=self.direct_lead_s,
                                 batch_ok=self._direct_batch_ok,
                                 native=None if self.native is None else MicPumpLink(self))
        except FileNotFoundError:
            raise RuntimeError(_("Onion Board isn't attached to your mic yet")) from None
        self.fifo_direct.clear()
        self._cushioned = False   # a new stream starts at LEAD_S (check_streams re-cushions)
        self._last_cb["main"] = time.monotonic()
        self._fresh.add("main")
        s.start()
        self._out_opened("main", directmic.RATE)
        log.info("opened main output: straight into the mic")
        return s

    def effect_alive(self) -> bool:
        """The mic effect is running: a program is recording the mic it's on."""
        s = self.main_stream
        return isinstance(s, directmic.DirectMicStream) and s.effect_alive()

    @_holding_devices
    def set_copy_devices(self, names):
        """Also play what others hear into each of `names` (Setup -> Devices -> Also play
        on: Voicemeeter, OBS, a second cable...). Ones already open stay open; one that
        won't open is retried by check_streams."""
        names = tuple(dict.fromkeys(n for n in names if n))
        keep = {t.name: t for t in self.copies if t.name in names}
        old, self.copies = self.copies, tuple(keep.values())
        self.copy_names = names
        for t in old:
            if t.name not in keep:
                t.close()
        for n in names:
            if n not in keep:
                self._open_copy(n)

    def _open_copy(self, name: str):
        self._copy_try[name] = time.monotonic()
        try:
            if self.native is not None:   # a lane of the native engine's, fed in C++
                t = NativeCopy(self.native, name)   # (past MAX_COPIES: refused, logged)
            else:
                raise RuntimeError("no native playback engine")
        except Exception as e:  # noqa: BLE001 - the rest still works; retried
            self._open_failed(name, e)
            return
        self._opened(name)
        self.copies = (*self.copies, t)

    def _open_failed(self, name: str, e: Exception):
        self._warn_open(f"copy:{name}", "can't also send into %s: %s", name, e)

    def _opened(self, name: str):
        self._open_warned.discard(f"copy:{name}")
        log.info("also sending into %s", name)

    def _warn_open(self, tag: str, msg: str, *args):
        """A device that won't open: a warning the first time, then debug lines while
        it's retried every RETRY_S, until it opens (the setter discards `tag`). While
        Windows' audio restarts for the mic effect, only an info line: no device opens
        until it's back, and the retry brings it back."""
        if tag in self._open_warned:
            log.debug("still: " + msg, *args)
        else:
            self._open_warned.add(tag)
            log.log(self._fault_level(), msg + " (trying again every %.0f s)", *args, RETRY_S)

    def note_audio_restart(self):
        """The mic effect is being set up, updated or taken off right now (the window's
        tick, while it is): Windows' audio restarts, every stream stops and no device
        opens for a few seconds. Those are logged as info until RESTART_QUIET_S after."""
        self._restart_until = time.monotonic() + RESTART_QUIET_S

    def _fault_level(self) -> int:
        """A stall's or a failed open's log level: a warning, unless Windows' audio is
        restarting for the mic effect (note_audio_restart)."""
        return logging.INFO if time.monotonic() < self._restart_until else logging.WARNING

    def copies_down(self) -> list[str]:
        """The "Also play on" devices that aren't open (unplugged, or busy)."""
        up = {t.name for t in self.copies}
        return [n for n in self.copy_names if n not in up]

    def _copies_due(self, now: float) -> bool:
        return (any(now - t.last_cb > STALL_S for t in self.copies)
                or any(now - self._copy_try.get(n, 0.0) >= RETRY_S for n in self.copies_down()))

    @_holding_devices
    def _check_copies(self, now: float):
        """The "Also play on" copies' watchdog (see check_streams)."""
        for t in self.copies:
            if now - t.last_cb > STALL_S:
                log.warning("copy to %s stalled; reopening", t.name)
                self.copies = tuple(c for c in self.copies if c is not t)
                t.close()
                self._open_copy(t.name)
        for n in self.copies_down():
            if now - self._copy_try.get(n, 0.0) >= RETRY_S:
                self._open_copy(n)

    def direct_apps(self) -> int:
        """Apps whose mic stream carries the board right now (its own one too)."""
        s = self.direct_stream()
        return s.apps() if s is not None else 0

    def direct_mic_silent_s(self) -> float:
        """How long the mic has sent nothing but exact zeros into the mic effect (see
        DirectMicStream.mic_silent_s); 0 when it hasn't, or nothing to tell."""
        s = self.direct_stream()
        return s.mic_silent_s() if s is not None else 0.0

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
        if rate != self.rates[key]:
            self.rates[key] = rate
            self._reconfigure_out(key)
        else:   # same rate: only drop what was queued for the old stream
            self._clear_out(key)
        self._resume_voices(key, rate)

    def _set_out(self, key: str, name: str | None, callback, what: str):
        self._close(f"{key}_stream")
        self.errors.pop(key, None)
        self._lane_down.pop(key, None)
        self.names[key] = name
        if key == "main":
            self.main_direct = name == directmic.DEVICE
        self._last_try[key] = time.monotonic()
        if name:
            try:
                setattr(self, f"{key}_stream", self._open_out(key, name, callback))
            except Exception as e:  # noqa: BLE001
                self._warn_open(f"{key}:{name}", f"can't open {what} %r: %s", name, e)
                self.errors[key] = errors.plain(e)
            else:
                self._open_warned.discard(f"{key}:{name}")

    @_holding_devices
    def set_main_device(self, name: str | None):
        self._set_out("main", name, self._cb_main, "main output")

    @_holding_devices
    def set_mon_device(self, name: str | None):
        self._set_out("mon", name, self._cb_mon, "headphone output")

    @_holding_devices
    def set_obs_device(self, name: str | None):
        """The stream output: a device OBS captures (None = off)."""
        self._set_out("obs", name, self._cb_obs, "stream output")

    def mic_live(self) -> bool:
        """The mic is open and its sound is coming in right now (its callback just ran)."""
        return self.mic_stream is not None and time.monotonic() - self._last_cb["mic"] < STALL_S

    @_holding_devices
    def set_mic_device(self, name: str | None):
        self._close("mic_stream")
        self.errors.pop("mic", None)
        self.names["mic"] = name
        self._last_try["mic"] = time.monotonic()
        if name:
            idx = _eng.find_device("input", name)
            old_rate = self.rates["mic"]
            s = None
            try:
                if idx is None:
                    raise RuntimeError(_("device not found: {device}", device=name))
                rate = self._native_rate(idx)
                chans = min(2, sd.query_devices(idx)["max_input_channels"])
                s = sd.InputStream(device=idx, samplerate=rate, channels=chans, dtype="float32",
                                   latency=MIC_BUFFER.get(self.latency, "low"),
                                   blocksize=self._blocksize(rate),
                                   callback=self._cb_mic)
                # the mic callback resamples with these from its first block, so they're
                # set before start (cheap: no ring is touched) and undone if it fails
                if rate != old_rate:
                    self.rates["mic"] = rate
                    self._reconfigure_mic_resamplers()
                self._last_cb["mic"] = time.monotonic()
                s.start()
                self._stream_opened("mic")
                self.mic_stream = s
                self._mic_dev_rate = rate
                self._open_warned.discard(f"mic:{name}")
                log.info("opened mic: %s @ %d Hz, %d ch", name, rate, chans)
            except Exception as e:  # noqa: BLE001
                self._warn_open(f"mic:{name}", "can't open mic %r: %s", name, e)
                self.errors["mic"] = errors.plain(e)
                if s is not None:
                    self._close_quietly(s, "mic")
                if self.rates["mic"] != old_rate:
                    self.rates["mic"] = old_rate
                    self._reconfigure_mic_resamplers()

    def _rewind_voices(self, key: str, seconds: float):
        """Output `key`'s stream was dropped with `seconds` of sound queued that nobody
        heard: its sounds go back that far, and come back in with a short fade, so the
        next stream carries on from what was heard last."""
        rate = self.rates[key]
        speed = float(self.sound_speed)
        with self.lock:
            for v in self.voices:
                d = v.data.get(key)
                if d is None or key in v.done or v.paused or not len(d):
                    continue
                vspeed =(1.0 if v.fixed else speed) * v.step.get(key, 1.0)
                p = v.pos[key] - seconds * rate * vspeed
                if p < 0:   # (a loop that just came round: back before its end)
                    p = max(0.0, len(d) + p) if v.loop else 0.0
                v.pos[key] = int(p) if abs(vspeed - 1.0) < 1e-4 else p
                if not v.stopping:
                    v.gate[key] = 0.0
                    v.fading.discard(key)

    def _renew_out(self, key: str, setter):
        """Output `key` again on the same device, for a new block or latency, with its
        sounds going on: the new stream is opened while the old one still plays, and
        they change places in about a millisecond. Closing first and then finding the
        sounds' place again left a gap, and a jump in the song. Anything else (nothing
        open, the device gone or at another rate, one that takes one stream at a time):
        `setter`, the plain close and open."""
        old, name = getattr(self, f"{key}_stream"), self.names[key]
        if old is None or not name:
            setter(name)
            return
        new = None
        try:
            idx = _eng.find_device("output", name)
            if idx is None or self._native_rate(idx) != self.rates[key]:
                setter(name)
                return
            new = _eng.output_stream(idx, self.rates[key],
                                     latency=BUFFER.get(self.latency, "low"),
                                     blocksize=self._blocksize(self.rates[key]),
                                     callback=getattr(self, f"_cb_{key}"))
            queued = float(old.latency)
            old.abort()
            self._rewind_voices(key, queued)
            self._last_cb[key] = time.monotonic()
            self._fresh.add(key)
            new.start()
        except Exception:  # noqa: BLE001 - PortAudio's errors, a stream without latency
            log.info("couldn't swap the %s stream: reopening it", key, exc_info=True)
            if new is not None:
                self._close_quietly(new, key)
            setter(name)
            return
        setattr(self, f"{key}_stream", new)
        self._stream_opened(key)
        self._close_quietly(old, key)
        log.info("renewed %s output: %s (latency %s, block %d ms)", key, name, self.latency,
                 round(self.block_s * 1000))

    def _renew_mic(self):
        """The mic again on the same device, as _renew_out: the new one is opened first."""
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
            chans = min(2, sd.query_devices(idx)["max_input_channels"])
            new = sd.InputStream(device=idx, samplerate=rate, channels=chans, dtype="float32",
                                 latency=MIC_BUFFER.get(self.latency, "low"),
                                 blocksize=self._blocksize(rate), callback=self._cb_mic)
            old.abort()
            self._last_cb["mic"] = time.monotonic()
            new.start()
        except Exception:  # noqa: BLE001 - as _renew_out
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
        self._renew_mic()
        if not self.main_direct:
            self._renew_out("main", self.set_main_device)
        self._renew_out("mon", self.set_mon_device)
        self._renew_out("obs", self.set_obs_device)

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
        (its native lane's device stopped) or None, for stream `key`."""
        if not self.names[key]:
            return None
        if getattr(self, f"{key}_stream") is None:
            return "retry" if now - self._last_try[key] >= RETRY_S else None
        if key == "main" and self.main_direct and key not in self._fresh:
            # (a new feed's first block can take ~0.4 s on a slower PC: STALL_S till then)
            since = max(self._last_cb[key], self._direct_grace)
            if now - since <= DIRECT_STALL_S:
                return None
            if self._all_held(now):
                self._direct_grace = now   # it runs again as soon as the app does
                return None
            return "stall"
        # reopened for a stall and not one callback since (a monitor's speakers asleep, a
        # headset switched off): as a device that won't open, not every STALL_S for hours
        limit = RETRY_S if self._never_ran(key) else STALL_S
        if now - self._last_cb[key] > limit:
            return "stall"
        # its native lane's device stopped while the stream's callback goes on: as stalled
        if self.native is not None and self.native_down(key):
            since = self._lane_down.setdefault(key, now)
            return "lane" if now - since > STALL_S else None
        self._lane_down.pop(key, None)
        return None

    def _never_ran(self, key: str) -> bool:
        """`key` was reopened after a stall, and its callback hasn't run since."""
        return self._stall_mark.get(key) == self._last_cb[key]

    def _all_held(self, now: float) -> bool:
        """Straight into the mic stopped, and so did every other stream that's open
        (headphones, the mic, the second output): the whole app was held up (a busy or
        paging PC), not the feed. The feed is the board's own thread: it runs again as
        soon as the app does, and a reopen then only makes a gap of its own (closing
        waits for that thread: a 0.5 s hold became 2.4 s). With nothing else open there
        is nothing to tell by, and the feed's own limit stays."""
        others = [k for k in ("mon", "obs", "mic")
                  if getattr(self, f"{k}_stream") is not None and k not in self._fresh]
        return bool(others) and all(now - self._last_cb[k] > DIRECT_STALL_S for k in others)

    def check_direct(self):
        """Every UI tick (4 to 24 a second): straight into the mic, a stopped feed is
        reopened after DIRECT_STALL_S, not on check_streams' once a second. When this
        check itself ran late (the whole app was held up, not only the feed), the feed
        gets a fresh DIRECT_STALL_S from now: it runs again as soon as the app does, and
        a reopen then would only make a gap of its own."""
        if self._shut or not self.main_direct:
            return
        now = time.monotonic()
        late = now - self._direct_seen > DIRECT_STALL_S
        self._direct_seen = now
        if late:
            self._direct_grace = now
        elif self._key_due("main", now) == "stall" and self.devices.claim():
            self.devices.run(lambda: self._watch(time.monotonic()), self._watched)

    def _note_gaps(self, now: float):
        """check_streams: once a minute at most, the streams that waited longer than
        GAP_NOTE_S for their callback (how close a busy PC came to a stall)."""
        if now - self._gaps_noted < 60.0:
            return
        self._gaps_noted = now
        long = {k: g for k, g in self.cb_gap_max.items() if g > GAP_NOTE_S}
        for k in self.cb_gap_max:
            self.cb_gap_max[k] = 0.0
        if long:
            log.info("longest wait for a callback in the last minute: %s",
                     ", ".join(f"{k} {g * 1000:.0f} ms" for k, g in long.items()))

    def _dump_threads(self, key: str, waited: float):
        """A stall found: what every thread is doing right now, into stream-stall.txt
        next to the log (STALL_DUMP_MAX a run, one per stall). sys._current_frames(),
        never faulthandler: see bootmark._stacks. Which thread holds Python's lock
        can't be seen from inside: the one asking does, while it asks."""
        if self._stall_dumps >= STALL_DUMP_MAX:
            return
        self._stall_dumps += 1
        from soundboard.core import bootmark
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
        if self.native is not None:
            self.native.tidy()   # (else what's let go of waits for the next press)
        with self._touched_lock:
            touched, self._touched = self._touched, []
        for key in self.KEYS:
            n_err = self.cb_errors[key]
            if n_err != self._cb_err_seen[key]:
                self._cb_err_seen[key] = n_err
                touched.append(key)
        due = (self._copies_due(now)
               or any(self._key_due(k, now) for k in self.KEYS))
        if due and self.devices.claim():
            self.devices.run(lambda: self._watch(time.monotonic()), self._watched)
        return list(dict.fromkeys(touched))

    def _watched(self, keys: list[str] | None):
        with self._touched_lock:
            self._touched += keys or []
        self.devices.release()

    @_holding_devices
    def _watch(self, now: float) -> list[str]:
        """check_streams' reopens, on the device thread. Returns the keys touched."""
        if self._shut:   # queued before shutdown() closed everything
            return []
        touched = []
        self._check_copies(now)
        for key in self.KEYS:
            why = self._key_due(key, now)
            if why is None:
                continue
            name = self.names[key]
            setter = getattr(self, f"set_{key}_device")
            if why == "stall":
                waited = now - self._last_cb[key]
                log.log(logging.DEBUG if self._never_ran(key) else self._fault_level(),
                        "%s stream stalled (%.1fs without a callback); reopening %s",
                        key, waited, name)
                self._dump_threads(key, waited)
                self.stalls += 1
                setter(name)
                self._stall_mark[key] = self._last_cb[key]
                touched.append(key)
            else:
                if why == "lane":
                    log.log(self._fault_level(), "%s device stopped playing; reopening %s",
                            key, name)
                    touched.append(key)
                setter(name)
                if key not in self.errors and why == "retry":
                    log.info("%s device came back: %s", key, name)
                    touched.append(key)
        return touched

    def errors_snapshot(self) -> dict[str, str]:
        """A copy of `errors` that is safe to iterate. A failing audio callback adds
        to `errors` from its own thread, so iterating the live dict on the UI thread
        can raise "dictionary changed size during iteration". Copying a str-keyed
        dict never releases the GIL, so the copy itself can't be torn."""
        return dict(self.errors)

    def _reconfigure_out(self, key: str):
        """Rebuild what feeds output `key` for its (new) rate. Only that output's
        rings are reset: the other output plays on without a gap."""
        r = self.rates
        setattr(self, f"_rs_{key}", StreamResampler(r["mic"], r[key]))
        setattr(self, f"_rs_r{key}", StreamResampler(SR, r[key]))
        for ring in (getattr(self, f"ring_{key}"), getattr(self, f"ring_r{key}")):
            ring.configure(r[key])
        for a in self.aux:
            a.configure(r, (key,))

    def _clear_out(self, key: str):
        """Drop everything queued for output `key` (its stream was reopened)."""
        rings = [getattr(self, f"ring_{key}"), getattr(self, f"ring_r{key}")]
        rings += [getattr(a, f"ring_{key}") for a in self.aux]
        if key in ("main", "mon"):   # the send mix on its way to the headphones
            rings.append(self.ring_sent)
        for ring in rings:
            ring.clear()

    def _close(self, attr):
        s = getattr(self, attr)
        setattr(self, attr, None)
        out = {"main_stream": "main", "mon_stream": "mon", "obs_stream": "obs"}.get(attr)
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
        """Quitting: close every stream, and the watchdog never reopens one again. Waits
        up to `wait_s` for the device thread's work (quitting mustn't hang on a driver
        that never answers)."""
        self._shut = True
        self.close_streams(wait_s)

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
from soundboard.audio import engine as _eng  # noqa: E402
