"""The engine's stream callbacks: the outputs' (the send device, the headphones and the
stream output), whose blocks the native engine plays (enginenative: Python only keeps
each sound's place and the meters), and the mic's, with the mic block and what it feeds
and the howl guard. Each callback is a thin guard around the work (an exception that
escaped one would end its stream). Part of soundboard.audio.engine. Python's own block
mixers, the reference the native engine is tested against, are soundboard.audio.reference
(the app never imports it).
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

import numpy as np

from soundboard.mic import directmic
from soundboard.audio.howl import HowlGuard
from soundboard.audio.sendfx import (
    CEILING_DB,
    SAFETY_DB,
    VoiceLeveler,
)
from soundboard.core import errors
from soundboard.audio.engineparts import (
    CH,
    peak,
    finite,
    finite_peak,
    is_xrun,
    AuxSource,
    StreamResampler,
)

if TYPE_CHECKING:
    from soundboard.audio.devicelist import CableTap
    from soundboard.audio.enginenative import NativeCopy
    from soundboard.audio.engineparts import DirectFifo, LivePitch, Ring, Voice

log = logging.getLogger("soundboard.audio.engine")


# where Sounds over 100 % round their peaks to: the limiter that follows them
LOUD_SEND = 10 ** (CEILING_DB / 20)
LOUD_SAFE = 10 ** (SAFETY_DB / 20)


class EngineBus:
    """The engine's stream callbacks and the buses each one sends. A mixin Engine
    inherits, so every `self.` lookup is the same as before."""

    if TYPE_CHECKING:   # the engine's own (Engine.__init__, its devices), used here
        voices: tuple[Voice, ...]
        aux: tuple[AuxSource, ...]
        sound_speed: float
        sound_pitch: float
        sound_keep_pitch: bool
        _rec_buf: list[np.ndarray] | None
        rates: dict[str, int]
        errors: dict[str, str]
        cb_errors: dict[str, int]
        _cb_err_base: dict[str, int]
        _last_cb: dict[str, float]
        cb_gap_max: dict[str, float]
        _fresh: set[str]
        xruns: dict[str, int]
        main_stream: Any
        mon_stream: Any
        mic_stream: Any
        obs_stream: Any
        main_direct: bool
        direct_mode: int
        fifo_direct: DirectFifo
        copies: tuple[CableTap | NativeCopy, ...]
        main_tap: list[np.ndarray] | None
        ring_main: Ring
        ring_mon: Ring
        ring_obs: Ring
        ring_sent: Ring
        ring_rmain: Ring
        ring_rmon: Ring
        ring_robs: Ring
        _rs_main: StreamResampler
        _rs_mon: StreamResampler
        _rs_obs: StreamResampler
        _rs_sent: StreamResampler
        _sent_want: bool
        _sent_on: bool
        _sent_since: float
        sending: bool
        limiter_on: bool
        send_mono: bool
        duck_db: float
        sound_vol: float
        sound_fx: dict
        mic_enabled: bool
        mic_muted: bool
        mic_gate: bool
        mic_vol: float
        mon_vol: float
        mon_voice_only: bool
        voice_test: bool
        monitor_sounds: bool
        obs_voice: bool
        obs_vol: float
        radio_live: bool
        radio_monitor: bool
        radio_vol: float
        voice_chain: Any
        voice_level: bool
        dest: Any
        _gate: dict[str, float]
        _glides: dict
        _idle_n: dict[str, int]
        _quiet: dict[str, int]
        _mic_pow: list[float]
        _mic_rec: list[np.ndarray] | None
        _take: list[np.ndarray] | None
        _take_fx: bool
        _play_take: list[np.ndarray] | None
        play_take_out: str
        _send: dict[tuple[str, str], Any]
        _sfx: dict
        _fx_gen: dict[str, int]
        _spitch: dict[str, LivePitch]
        _dests: dict
        _eqs: dict

        native: Any

        def _native_lane(self, out: str) -> None: ...
        def _native_track(self, out: str, frames: int) -> None: ...
        def _native_mic(self, x: np.ndarray, main: bool, obs: bool,
                        mon: bool = False) -> None: ...
        def _native_sent(self, mix: np.ndarray | None, frames: int) -> None: ...
        def direct_stream(self) -> Any: ...

    # Each PortAudio callback is a thin guard around the real work: an exception that
    # escapes a callback makes PortAudio abort the stream for good, silently. Here it
    # is logged (once per opened stream, so the audio thread never does repeated file
    # I/O), counted, and the block is left silent. check_streams() reports the key.
    def _guard(self, key: str, exc: BaseException):
        self.cb_errors[key] += 1
        if self.cb_errors[key] - self._cb_err_base[key] == 1:
            log.error("exception in %s audio callback", key, exc_info=exc)
            self.errors[key] = f"audio callback failed: {errors.plain(exc)}"

    def _cb_seen(self, key: str):
        """Output `key` made a block now: the stall watch's clock and the longest gap."""
        now = time.monotonic()
        if key in self._fresh:   # the wait for a new stream's first one isn't a gap
            self._fresh.discard(key)
        elif now - self._last_cb[key] > self.cb_gap_max[key]:
            self.cb_gap_max[key] = now - self._last_cb[key]
        self._last_cb[key] = now

    def _sound_st(self) -> float:
        """The live pitch's shift in semitones (see _pitch)."""
        st = float(self.sound_pitch)
        if self.sound_keep_pitch and abs(self.sound_speed - 1.0) >= 1e-4:
            st -= 12.0 * float(np.log2(max(self.sound_speed, 1e-3)))
        return st

    def _cb_out(self, key, outdata, frames, status):
        """Output `key`'s block: its native lane plays it, on its own stream on the same
        device (or, for what's sent into the mic effect, the native mic pump). This stream
        stays silent and is the clock Python keeps each sound's place by (_native_track).
        No native engine (its DLL didn't load): silence, said once (Engine.__init__)."""
        self._cb_seen(key)
        if is_xrun(status):
            self.xruns[key] += 1
        outdata.fill(0)
        try:
            if key == "main" and self.main_direct:
                self._direct_mic_gain()   # (the mic effect's own level for the real mic)
            else:
                self._native_lane(key)
            self._native_track(key, frames)
        except Exception as e:  # noqa: BLE001
            self._guard(key, e)

    def _cb_main(self, outdata, frames, t, status):
        self._cb_out("main", outdata, frames, status)

    def _cb_mon(self, outdata, frames, t, status):
        self._cb_out("mon", outdata, frames, status)

    def _cb_obs(self, outdata, frames, t, status):
        self._cb_out("obs", outdata, frames, status)

    DIRECT_LOCK_S = 0.02   # longest the mic callback waits on the mic effect's feed

    def _cb_mic(self, indata, frames, t, status):
        self._last_cb["mic"] = time.monotonic()
        if is_xrun(status):
            self.xruns["mic"] += 1
        try:
            d = self.direct_stream()
            if d is None:
                self._mic(indata)
                return
            if not d.mic_live:
                # under the stream's lock: its thread can go live on the clean mic (and
                # switch the mic's rate) mid-block, and _mic must not run on both
                if not d.lock.acquire(timeout=self.DIRECT_LOCK_S):
                    return   # its thread is stuck: the watchdog sees to that
                try:
                    live = d.mic_live
                    if not live:
                        self._mic(indata)
                finally:
                    d.lock.release()
                if not live:
                    return
            # this block went through the mic effect, sounds and all: the clean one
            # came from the effect already; take it now rather than at the next poll
            d.pump()
        except Exception as e:  # noqa: BLE001
            self._guard("mic", e)

    MON_SENT = True       # False: the headphones always mix what's sent themselves
    SENT_STALE_S = 0.25   # main's callback this late: the headphones mix it themselves

    def _sent_ok(self) -> bool:
        """The send device is playing, so the headphones can hear its mix (_mon_sent)."""
        return (self.MON_SENT and self.main_stream is not None
                and time.monotonic() - self._last_cb["main"] < self.SENT_STALE_S)

    def _feed_sent(self, mix: np.ndarray | None, frames: int):
        """_main's block of what's sent (None: silence) on its way to the headphones,
        at their rate."""
        r = self.rates
        rs = self._rs_sent
        if rs.src != r["main"] or rs.dst != r["mon"]:
            rs = self._rs_sent = StreamResampler(r["main"], r["mon"])
            self.ring_sent.configure(r["mon"])
        self.ring_sent.write(rs(np.zeros((frames, CH), np.float32) if mix is None else mix))
        if self.native is not None:   # the headphones' lane's copy (enginenative)
            self._native_sent(mix, frames)

    def device_delay(self) -> float | None:
        """Seconds your mic and send device add on their own (what the drivers report,
        plus the mic ring's cushion), or None while they aren't open."""
        try:
            mic, out = self.mic_stream, self.main_stream
            if mic is None or out is None:
                return None
            # one-way streams: a float each (a tuple is for duplex ones)
            return (float(mic.latency) + float(out.latency)   # pyright: ignore[reportArgumentType]
                    + self.ring_main.prefill_s)
        except Exception:  # noqa: BLE001 - a stream closing meanwhile
            return None

    def _loud_ceiling(self) -> float:
        """Where loud_boost rounds the peaks to: the ceiling of the limiter after it."""
        return LOUD_SEND if self.limiter_on else LOUD_SAFE

    def mic_only(self) -> bool:
        """"Others hear" is off, but your own voice still goes out: your mic is sent
        (Send my mic) and no voice changer is on, so only your sounds, the radio and
        programs are cut. With a changed voice, off is silence, as before."""
        if self.sending or not self.mic_enabled or self.mic_muted or self.voice_test:
            return False
        chain = self.voice_chain
        return not (chain is not None and chain.changes_voice)

    def _direct_mic_gain(self):
        """The real mic's level, applied by the mic effect (mute, mic volume, the gate
        while a sound plays, and nothing at all while sending is off). Add mode: always
        heard. Replace mode: only when the effect fills in for a block the board was
        late with; a changed voice then stays quiet rather than let the real one out.
        Off with mic_only: your plain voice still goes."""
        d = self.direct_stream()
        if d is None:
            return
        on = (self.mic_enabled and not self.mic_muted and not self.voice_test
              and (self.sending or self.mic_only()))
        if self.direct_mode == directmic.MODE_REPLACE:
            chain = self.voice_chain
            on = on and not (chain is not None and getattr(chain, "changes_voice", True))
        d.set_mic_gain(self.mic_vol * self._gate.get("main", 1.0) if on else 0.0)

    MIC_DEAD = 0.01   # a mic channel under this share of the other's power (-20 dB) is dead
    MIC_ALIVE = 0.05  # ...and alive again above this (-13 dB): no flapping in between

    def _mic_channels(self, x: np.ndarray) -> np.ndarray:
        """A two-channel mic with one live input (an audio interface's input 1, a
        headset adapter): the live channel is copied over the dead one. Otherwise
        voice chat's mono mix would halve it (-6 dB), and mic check is one-sided."""
        p = np.einsum("ij,ij->j", x, x)   # each channel's power, in one go
        a = self._mic_pow
        a[0] += (float(p[0]) - a[0]) * 0.05   # ~0.2 s at 10 ms blocks
        a[1] += (float(p[1]) - a[1]) * 0.05
        if a[0] + a[1] > 1e-6 * len(x):   # the mic hears something (about -60 dBFS)
            d = self._mic_dead
            if d is not None and a[d] > a[1 - d] * self.MIC_ALIVE:
                d = None
            if d is None:
                d = 0 if a[0] < a[1] * self.MIC_DEAD else 1 if a[1] < a[0] * self.MIC_DEAD else None
            self._mic_dead = d
        d = self._mic_dead
        if d is not None:
            x[:, d] = x[:, 1 - d]
        return x

    def _howling(self, heard) -> bool:
        """Hear what they hear on speakers: the mic picks the speakers up, and loud
        enough the loop squeals (soundboard.audio.howl). Once it does, mic_check goes off
        here, at once; the UI sees howl_stopped, unticks the switch and says why."""
        g = self._howl
        if g is None or g.rate != self.rates["mic"]:
            g = self._howl = HowlGuard(self.rates["mic"])
        if not g.feed(heard):
            return False
        g.reset()
        self.mic_check = self.voice_test = False
        self.howl_stopped = True
        return True

    def _mic(self, indata, direct: bool = False) -> np.ndarray | None:
        rec = self._mic_rec
        want_rec = rec is not None and self._rec_buf is not None
        take = self._take
        listening = self.mic_check or self.voice_test
        send_main = self.main_stream is not None and (not self.main_direct or direct)
        send_obs = self.obs_voice and self.obs_stream is not None
        need_audio = want_rec or take is not None or listening or send_main or send_obs

        # Fast path when nothing consumes processed mic audio (e.g. direct-mic idle or
        # no send/monitor/recording): avoid copying, dead-channel math, voice chain and
        # VoiceLeveler 100 times/sec; still update the mic meter and drain stale rings.
        if not need_audio:
            raw_in = indata[:, :2] if indata.shape[1] >= 2 else indata
            if np.isfinite(raw_in).all():
                pk = peak(raw_in)
            else:
                pk = finite_peak(raw_in.astype(np.float32, copy=True))
            self.level_mic = max(pk, self.level_mic * 0.85)
            if self._mon_fed:
                self.ring_mon.clear()
                if self._howl is not None:
                    self._howl.reset()
                self._mon_fed = False
                if self.native is not None:
                    self._native_mic(raw_in[:0], False, False)
            if self._obs_fed:
                self.ring_obs.clear()
                self._obs_fed = False
            return

        frames = len(indata)
        buf = getattr(self, "_mic_buf", None)
        if buf is None or buf.shape != (frames, 2):
            buf = self._mic_buf = np.empty((frames, 2), dtype=np.float32)
        two = indata.shape[1] >= 2
        if two:
            np.copyto(buf, indata[:, :2], casting="unsafe")
        else:
            col = indata[:, 0]
            buf[:, 0] = col
            buf[:, 1] = col
        x = buf
        # a NaN / Inf from the mic (a driver's effect, or the clean mic in the ring
        # file, which anyone signed in can write) broke voice effects for the session
        # (bypassed: the real voice went out), and stuck in what's sent and in the
        # dead-channel check's averages
        if two:   # (the dead-channel fix can change the peak: measured after it)
            x = self._mic_channels(finite(x))
            pk = peak(x)
        else:
            pk = finite_peak(x)
        self.level_mic = max(pk, self.level_mic * 0.85)
        raw = x[:, 0].copy() if want_rec else None
        if take is not None and not self._take_fx:
            take.append(x.copy())
        # the native mic pump feeds the headphones your voice itself, howl guard and all
        # (enginenative._native_pump_entry): nothing of Python's needed for hearing yourself
        pump_hears = direct and getattr(self, "_nat_hear", False)
        heard = x[:, 0].copy() if listening and not pump_hears else None   # (the howl check)
        chain = self.voice_chain
        others = want_rec or take is not None or (listening and not pump_hears) or send_obs
        if (direct and getattr(self, "_nat_voice", False) and not others
                and chain is not None and chain.tap is None):
            # the native mic pump makes your voice itself (enginenative._native_pump_voice)
            # and nothing else here wants it: no second run of the effects. Silence, never
            # your own voice, is what Python has for a block the pump might still take
            x = np.zeros_like(x)
        elif chain is not None:   # after the meter: that judges the real mic
            x = chain.process(x, self.rates["mic"])
        if self.voice_level:   # after the voice changer: it levels what's sent
            lv = self._leveler
            if lv is None or lv.rate != self.rates["mic"]:
                lv = self._leveler = VoiceLeveler(self.rates["mic"])
            x = lv.process(x)
        if raw is not None and rec is not None:   # a test: the real mic and what's sent
            rec.append(np.stack([raw, x[:, 0]], 1))
        if take is not None and self._take_fx:
            take.append(x.copy())
        if send_main:
            if not self.main_direct:
                self.ring_main.write(self._rs_main(x))
            elif direct:   # straight into the mic: the same stretch goes out right after
                self.fifo_direct.write(self._rs_main(x))
        fed = listening and self.mon_stream is not None and not pump_hears
        if fed and heard is not None and self._howling(heard):
            fed = False   # the mic hears its own playback (speakers): stop feeding it
        if self.native is not None:   # the native lanes' own copy (enginenative)
            self._native_mic(x, send_main and not self.main_direct, send_obs, fed)
        if fed:
            self.ring_mon.write(self._rs_mon(x))
        elif self._mon_fed:   # mic check stopped: an emptied ring isn't clock drift
            self.ring_mon.clear()
            if self._howl is not None:
                self._howl.reset()
        self._mon_fed = fed
        if send_obs:
            self.ring_obs.write(self._rs_obs(x))
        elif self._obs_fed:
            self.ring_obs.clear()
        self._obs_fed = send_obs
        return x if direct else None   # (the native mic pump's insert: MicPumpLink)

