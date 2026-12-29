"""The engine's side of the native playback engine (engine.playback.nativeengine): every
output plays on it. Part of engine.playback.engine.

Each output the engine opens is a native lane on that device; Python has no stream of its
own there (enginedevices.LaneOut). The UI's tick sets each lane up to play the output as it
is now (_native_lane: settings go over only when they changed). The lanes keep each sound's
place, the meters, a play take and the send mix's tap themselves; Python reads them when the
UI draws (native_tick) or when it needs a place (native_places). Also play on and the
headphones hearing what's sent are the send lane's own (Params.copies, hear_sent); a test
recording and the send mix tap get its blocks back (_native_tap). The headphones'
lane plays every way of hearing yourself (_native_mon_mode): mic check as others hear it,
what's sent itself, your voice alone (Test voice), previews alone.
Pad sounds are handed to every lane they play on (Engine.play), the radio, captured
programs and the mic are pushed into the lanes' rings by their own threads, and the
chain's settings go to each lane as a Params block whenever they change.

What a lane can't do is left out and logged once, never handed to Python: a voice on the
sounds with an effect that has no C++ version plays without it, a sound a lane won't take
isn't heard on that output, a 33rd captured program isn't heard, a speed or pitch past
the lanes' limits plays at the limit. No native engine at all (its DLL didn't load): the
outputs are silent, and the app says why.

Straight into the mic (the mic effect, main_direct) there's no device to play: the send lane
is pulled by the native mic pump instead (obengine.cpp), which DirectMicStream starts
(MicPumpLink, below). Your voice effects stay in Python there, as an insert: the pump uses
their block if it comes in time, else that block's voice is the clean mic, or silence while
your voice is changed."""
from __future__ import annotations

import logging
import threading
import time
import weakref
from typing import TYPE_CHECKING, Any, ClassVar

import numpy as np

from engine.playback import nativeengine, openwhy
from engine.dsp.dsp import butter
from engine.dsp import liveknobs, volumeline
from engine.playback.engineparts import _aa_taps
from engine.dsp.voicefx.builtin.parts import _one_pole_lowpass, _Oversampled
from engine.dsp.eq import design as eq_design
from engine.playback.engineparts import STALL_S, StreamResampler
from engine.dsp.sendfx import VoiceLeveler
from engine.mic import destination, directmic

if TYPE_CHECKING:
    from engine.playback.engineparts import AuxSource, Voice

log = logging.getLogger("engine.playback.engine")

LANES = nativeengine.LANES
# the live pitch a lane plays, semitones: Redline's 36 st plus Keep pitch's correction at
# 0.1x (~40 st) is the most the controls make
MAX_ST = 80.0
NOW_S = 60.0    # a sound at another rate up to this long is made 48 kHz as it's played
REFUSED_S = 0.25  # a lane that won't take a sound this long: it's over on that output
STEP_MIN = 0.25  # a longer one below 48 kHz is read as it is at a step down to this (ob_eng_play)


def thin_line(pts: np.ndarray, most: int) -> np.ndarray:
    """A volume line's placed points (volumeline.points: seconds, level, bend) cut down to
    `most`, for a lane that holds that many: the point whose going changes the line least
    goes first, again and again. Its ends always stay."""
    if len(pts) <= most:
        return pts
    t = np.unique(np.concatenate([np.linspace(pts[0, 0], pts[-1, 0], 4096), pts[:, 0]]))
    want = volumeline.gain_of(pts.tolist(), t)
    keep = list(range(len(pts)))
    while len(keep) > most:
        cost = np.full(len(keep), np.inf)
        for j in range(1, len(keep) - 1):   # (the ends never go)
            a, b = keep[j - 1], keep[j + 1]
            m = (t >= pts[a, 0]) & (t <= pts[b, 0])
            seg = pts[[a, b]].tolist()
            cost[j] = float(np.max(np.abs(volumeline.gain_of(seg, t[m]) - want[m]), initial=0.0))
        # the cheapest few at once (never two side by side: each one's cost assumed the other)
        drop: set[int] = set()
        for j in np.argsort(cost)[:max(1, (len(keep) - most + 1) // 2)]:
            if np.isfinite(cost[j]) and j - 1 not in drop and j + 1 not in drop:
                drop.add(int(j))
        # (at most half of what's over: never under `most`)
        keep = [k for j, k in enumerate(keep) if j not in drop]
    return pts[keep]


def _st(st) -> float:
    """A pitch in semitones, at the lanes' limit (MAX_ST: the UI never goes past it)."""
    return min(max(float(st), -MAX_ST), MAX_ST)


def _stage_key(stage: tuple) -> tuple:
    """A liveknobs.Stage as something to compare (its stages are dicts)."""
    speed, st, stages, gain = stage
    return speed, st, tuple(tuple(sorted(d.items())) for d in stages), gain


_FIXED: tuple | None = None


def _fixed_fx() -> tuple:
    """The live effects' filters that never move, at the lanes' rate: Echo's 7 kHz tone,
    Reverb's 150 Hz highpass and _Oversampled's lowpass taps (float32, as they use them)."""
    global _FIXED
    if _FIXED is None:
        rate = nativeengine.RATE
        _FIXED = (nativeengine.sos(_one_pole_lowpass(7000, rate)),
                  nativeengine.sos(butter(2, 150, btype="high", fs=rate).astype(np.float32)),
                  [float(t) for t in _Oversampled(rate).h])
    return _FIXED


class EngineNative:
    """A mixin Engine inherits: see the module docstring."""

    if TYPE_CHECKING:   # the engine's own (Engine.__init__), used here
        voices: tuple[Voice, ...]
        aux: tuple[AuxSource, ...]
        rates: dict[str, int]
        lock: threading.Lock
        main_direct: bool
        monitor_sounds: bool
        mic_check: bool
        voice_test: bool
        mic_enabled: bool
        mic_muted: bool
        mic_vol: float
        mic_gate: bool
        _fx_gen: dict[str, int]
        sending: bool
        sound_vol: float
        sound_speed: float
        sound_pitch: float
        sound_fx: dict
        sound_voice: dict
        _sound_voice_gen: int
        radio_fx: dict
        radio_pitch: float
        apps_fx: dict
        apps_pitch: float
        radio_live: bool
        radio_monitor: bool
        radio_vol: float
        mon_vol: float
        obs_vol: float
        obs_voice: bool
        limiter_on: bool
        send_mono: bool
        duck_db: float
        eq_gains: list[float] | None
        eq_target: str
        dest: Any
        _play_take: Any
        play_take_out: str
        direct_mode: int
        voice_chain: Any
        voice_level: bool
        _mic_rec: Any
        _take: Any
        _mon_fed: bool
        _howl: Any
        level_mic: float
        _last_cb: dict[str, float]
        obs_stream: Any

        def _fault_level(self) -> int: ...
        def _look_taken(self) -> None: ...

        copies: tuple
        main_tap: Any
        _rec_buf: Any
        _sent_want: bool
        _sent_since: float
        _rec_frames_left: int
        _rec_done: Any
        mon_voice_only: bool
        mon_stream: Any
        howl_stopped: bool
        level_main: float
        level_play: float
        level_mon: float
        level_obs: float
        cb_gap_max: dict[str, float]

        def mic_only(self) -> bool: ...
        def _cached(self, sid: str, data: np.ndarray, rate: int,
                    src_rate: int) -> np.ndarray | None: ...
        def _resample_soon(self, sid: str, data: np.ndarray, rate: int,
                           src_rate: int) -> None: ...
        def data_for(self, sid: str, data: np.ndarray, rate: int,
                     src_rate: int = ...) -> np.ndarray: ...
        def _sound_st(self) -> float: ...
        def _loud_ceiling(self) -> float: ...
        def _note_mic_peak(self, peak: float) -> None: ...
        def _cb_seen(self, key: str) -> None: ...
        def _sent_ok(self) -> bool: ...

    def _native_init(self):
        # the native playback engine (nativeengine: None when its DLL didn't load, and
        # then nothing plays)
        self.native = nativeengine.get()
        if self.native is not None:   # (weakly: the native engine outlives this one in tests)
            level = weakref.WeakMethod(self._fault_level)
            self.native.fault_level = lambda: f() if (f := level()) else logging.WARNING
        self._nat_sig: dict[str, tuple] = {}     # what each lane's Params were made from
        self._nat_lowcut = 0                     # the low cut the send lane's sounds have
        # (voice, out) -> the lane's mixing count when a seek was sent: its place is the
        # seek's until the lane has mixed a block since (native_places)
        self._nat_seeks: dict[tuple[int, str], int] = {}
        self._nat_eq: tuple = (None, 0, None)    # (gains, key, sections)
        self._nat_dest: tuple = (None, 0)        # (its filters, key)
        self._nat_aux: dict = {}                 # captured program -> its rings' slot
        self._nat_aux_lock = threading.Lock()
        self._nat_places_lock = threading.Lock()
        self._nat_aux_full: set = set()           # programs that found no slot free (logged)
        self._nat_said_once: set = set()          # what was left out and logged (_native_once)
        self._nat_err: set = set()                # outputs whose lane failed (logged once)
        self._nat_said: set = set()               # outputs a lane has played (logged once)
        self._nat_rs: StreamResampler | None = None   # the mic, to the lanes' rate
        # designs sent to the lanes, by what they're made from: the pitch shifter's lowpass
        # (by its key), a shelf (by its bass, treble and muffle: key, sections), the
        # distortion's tone (by its amount)
        self._nat_pas: dict = {}
        self._nat_shelves: dict = {}
        self._nat_crunch: dict = {}
        self._nat_keys = 0
        self._nat_lines: dict = {}   # (line, frames) -> its points placed (_native_line)
        # a play take recorded from a lane (_native_take): the take it's for and its
        # resampler to the output's rate
        self._nat_take: Any = None
        self._nat_take_rs: StreamResampler | None = None
        # what the send lane plays, handed back (_native_tap): its resampler to the send
        # output's rate, and whether the lane hands it back
        self._nat_tap_rs: StreamResampler | None = None
        self._nat_tap_on = False
        self._nat_sent_rs: StreamResampler | None = None   # what's sent, to the lanes' rate
        # the headphones' lane: the way it plays now (_native_mon_mode), the one it fades
        # over to (and the lane's block count when its fade-out went), its voices' gains made
        # for (mode, monitor_sounds, low cut)
        self._nat_mon = "plain"
        self._nat_mon_next: tuple | None = None
        self._nat_mon_ways = 0   # ways it has gone over to (Params.bus_new: each starts clean)
        self._nat_mon_gains: tuple = ("plain", True, 0)
        self._nat_mic_mon = False   # the mic is fed to the headphones' lane
        # the native mic pump runs your voice's effects itself (voicefx.native.PumpVoice):
        # Python's own run of them isn't needed for what's sent (EngineBus._mic)
        self._nat_voice = False
        self._nat_clean = False   # the pump runs Clean mic too (voicefx.native.pump_clean)
        self._nat_strong_err = 0
        self._nat_strong_warned: set[int] = set()
        # ...and the mic's way in: Keep my voice at one volume, and your voice into the
        # headphones' lane while you hear yourself, with its howl guard (_native_pump_entry)
        self._nat_level = False
        self._nat_hear = False
        self._nat_quiet = (0, -1)   # ob_mp_quiet's last (_native_pump_flags)
        self._nat_gain: float | None = None   # the mic effect's own level last sent (mic_gain)
        # a voice on the sounds, run by each lane's own C++ chain (_native_sound_voice)
        self._nat_sv: tuple | None = None   # (gen, does anything, its VoiceChain or None)
        self._nat_sv_on: dict[int, int | None] = {}   # lane -> the gen its chain is set to
        self._nat_sv_lock = threading.Lock()

    # ----------------------------------------------------------------- devices
    def native_follow(self, out: str, name: str | None, endpoint: str | None = None,
                      only: bool = False) -> bool:
        """(device thread) Output `out`'s stream opened on `name` (None: closed; `endpoint`,
        `only`: nativeengine.open): its lane goes with it. False: the lane wouldn't open
        there (the output plays nothing)."""
        nat = self.native
        if nat is None or out not in LANES:
            return True
        lane = LANES[out]
        self._nat_sig.pop(out, None)
        if name is None:
            nat.close(lane)
            return True
        return nat.open(lane, name, endpoint=endpoint, only=only)

    def native_down(self, out: str) -> bool:
        """Output `out`'s lane was opened but its device has stopped (unplugged, taken by
        another app): nothing plays there till it's opened again."""
        nat = self.native
        if nat is None or out not in LANES:
            return False
        lane = LANES[out]
        return nat.is_open(lane) and not nat.alive(lane)

    def native_quiet(self, out: str) -> float:
        """Seconds output `out`'s lane has been open without asking for a block, though its
        device says it plays (DirectSound never says it stopped: a headset pulled out left
        that lane silent for good); -1: not one since it opened, 0: nothing to tell."""
        nat = self.native
        if nat is None or out not in LANES or not nat.is_open(LANES[out]):
            return 0.0
        return 0.0 if nat.device[LANES[out]] == "pulled" else nat.since(LANES[out])

    # ----------------------------------------------------------------- voices
    def _native_fits(self, v: Voice, data, rate: int) -> bool:
        """The lanes can play this new voice from `data` itself (read in place, at `rate`:
        48 kHz, or a step below it). A long sound on disk too: the read-ahead keeps the
        pages the lanes read in (Engine._read_ahead), so no lane reads from the disk."""
        return (self.native is not None and nativeengine.playable(data)
                and STEP_MIN * nativeengine.RATE <= rate <= nativeengine.RATE)

    def _native_source(self, sid: str, data, src_rate: int,
                       per_out: dict) -> tuple[Any, int] | None:
        """What the lanes play the sound from, and its rate: as it is (48 kHz), a copy an
        output at 48 kHz already has, one made now (a speech clip, the mic check's probe:
        short), or a long one below 48 kHz as it is, read at a step (as Python reads it
        while its copy is made on a thread, for the next press). None: no engine, or a
        stream read from its file at another rate."""
        if self.native is None:
            return None
        rate = nativeengine.RATE
        if src_rate == rate:
            return data, rate
        for o, d in per_out.items():
            if self.rates.get(o) == rate and d is not data:
                return d, rate   # (resampled for that output: the same copy)
        from engine.playback import mapped
        if mapped.is_stream(data):
            return None
        hit = self._cached(sid, data, rate, src_rate)
        if hit is not None:
            return hit, rate
        if len(data) > NOW_S * src_rate:
            self._resample_soon(sid, data, rate, src_rate)
            if STEP_MIN * rate <= src_rate < rate:
                return data, src_rate
            # (above 48 kHz it would need its own lowpass: made now, rare and slow)
        return self.data_for(sid, data, rate, src_rate), rate

    def _native_line(self, line: tuple | None, frames: int,
                     rate: int = nativeengine.RATE) -> np.ndarray | None:
        """A volume line placed over a sound `frames` long at `rate`, as
        the lane reads it (volumeline.points: seconds, level, bend), or None."""
        if line is None or not frames:
            return None
        key = (line, frames, rate)
        pts = self._nat_lines.get(key)
        if pts is None:
            if len(self._nat_lines) > 64:
                self._nat_lines.clear()
            pts = self._nat_lines[key] = thin_line(np.array(
                volumeline.points(line, frames / rate), np.float64).reshape(-1, 3),
                nativeengine.MAX_LINE)
        return pts

    def _native_gain(self, v: Voice, out: str) -> float:
        """A voice's gain on `out`'s lane: what's sent gets the make-up for the mode's
        low cut (its make-up), the stream doesn't. The headphones get it
        while they hear what others get (mic check), and nothing while they play previews
        alone (previews only: it still moves on) or only what isn't
        sent (`own`: the rest comes in with what's sent)."""
        d = self.dest
        if out == "mon":
            mode = self._nat_mon
            if not v.preview and (mode in ("previews", "voice")
                                  or (mode == "mine" and not self.monitor_sounds)):
                return 0.0
            if mode == "sent" and "main" in v.data:
                return 0.0
            # Mic check reproduces the outgoing mix, including its pad volume.
            if mode != "hear" and v.mon_gain is not None:
                return v.mon_gain
            if mode == "hear" and d is not None and d.lowcut:
                return float(v.gain) * v.makeup(d.lowcut)
            return float(v.gain)
        if out == "main" and d is not None and d.lowcut:
            return float(v.gain) * v.makeup(d.lowcut)
        return float(v.gain)

    def _native_start(self, v: Voice, data, start: float, rate: int = nativeengine.RATE):
        """Start `v` on each lane open for its outputs, from `data` at `rate` (held paused
        while its first second is still being read in from disk: _native_ok lets it go)."""
        nat = self.native
        if nat is None:
            return
        w = v.warm
        wait = w is not None and not w.done
        frame = int(start * len(data))
        for o in v.data:
            lane = LANES.get(o)
            if lane is None or not nat.is_open(lane):
                continue
            line = v.line
            h = nat.play(lane, data, self._native_gain(v, o), loop=v.loop, start=frame,
                         fade_in=v.fade_in, fade_out=v.fade_out,
                         speed=rate / nativeengine.RATE, preview=v.preview,
                         paused=wait, fixed=v.fixed, staged=v.live is not None,
                         line=self._native_line(line, len(data), rate))
            if h:
                v.nat[o] = h
                v.nat_epoch[o] = nat.epoch[lane]
                v.nat_line[o] = line
        if v.nat:
            v.nat_src, v.nat_rate = data, rate
            v.nat_wait = wait
        elif self.main_direct and "main" in v.data:   # the mic pump's lane may take it later
            v.nat_src, v.nat_rate = data, rate

    def _native_each(self, v: Voice, fn):
        nat = self.native
        if nat is None:
            return
        for o, h in list(v.nat.items()):
            fn(nat, LANES[o], h)

    def _native_stop(self, v: Voice, fade: float | None = None):
        """v.stopping was just set: stop it on its lanes too (its own fade-out)."""
        f = v.fade_out if fade is None else fade
        self._native_each(v, lambda nat, lane, h: nat.stop(lane, h, f))

    def _native_pause(self, v: Voice, paused: bool):
        self._native_each(v, lambda nat, lane, h: nat.pause(lane, h, paused))

    def _native_seek(self, v: Voice, frac: float) -> dict:
        """out -> (its lane's handle, whether the lane took the seek)."""
        nat = self.native
        if nat is None:
            return {}
        for o in v.nat:
            self._nat_seeks[(id(v), o)] = nat.mixing(LANES[o])
        return {o: (h, nat.seek(LANES[o], h, frac)) for o, h in list(v.nat.items())}

    def _native_dropped(self, v: Voice) -> dict:
        """(a debug run's look) out -> the commands its lane has dropped so far."""
        nat = self.native
        if nat is None:
            return {}
        return {o: nat.stats(LANES[o])[2] for o in list(v.nat)}

    def _native_regain(self, v: Voice):
        for o, h in list(v.nat.items()):
            if self.native is not None:
                self.native.gain(LANES[o], h, self._native_gain(v, o))

    # ----------------------------------------------------------------- pushed sources
    def _native_mic(self, x: np.ndarray, main: bool, obs: bool, mon: bool = False):
        """(mic thread) The mic as sent, for the send and stream lanes, and the
        headphones' while you hear yourself (mic check, Test voice)."""
        nat = self.native
        if nat is None:
            return
        if not mon and self._nat_mic_mon:   # stopped: an emptied ring isn't clock drift
            nat.ring_end(LANES["mon"], nativeengine.RING_MIC, clear=True)
        self._nat_mic_mon = mon
        main = main and nat.is_open(LANES["main"])
        obs = obs and nat.is_open(LANES["obs"])
        mon = mon and nat.is_open(LANES["mon"])
        if not (main or obs or mon):
            return
        rs = self._nat_rs
        if rs is None or rs.src != self.rates["mic"]:
            rs = self._nat_rs = StreamResampler(self.rates["mic"], nativeengine.RATE)
        y = rs(np.ascontiguousarray(x, np.float32))
        if main:
            nat.write(LANES["main"], nativeengine.RING_MIC, y)
        if obs:
            nat.write(LANES["obs"], nativeengine.RING_MIC, y)
        if mon:
            nat.write(LANES["mon"], nativeengine.RING_MIC, y)

    def _native_radio(self, x: np.ndarray, outs: tuple[bool, bool, bool]):
        """(radio thread) A chunk of the radio for each lane whose output takes it."""
        nat = self.native
        if nat is None:
            return
        for o, on in zip(("main", "mon", "obs"), outs):
            if on:
                nat.write(LANES[o], nativeengine.RING_RADIO, x)

    def _native_radio_end(self):
        nat = self.native
        if nat is not None:
            for lane in LANES.values():
                nat.ring_end(lane, nativeengine.RING_RADIO)

    def _native_aux(self, src: AuxSource, x: np.ndarray, outs: tuple[bool, bool, bool]):
        """(the capture's thread) A program's chunk for each lane that takes it, in the
        ring slot it was given (none free: not heard, logged once)."""
        nat = self.native
        if nat is None:
            return
        slot = self._nat_aux.get(src.key)
        if slot is None:
            with self._nat_aux_lock:
                used = set(self._nat_aux.values())
                free = [k for k in range(nativeengine.MAX_AUX) if k not in used]
                if not free:
                    if src.key not in self._nat_aux_full:
                        self._nat_aux_full.add(src.key)
                        log.warning("captured program %s not heard: all %d of the native "
                                    "engine's program slots are taken", src.key,
                                    nativeengine.MAX_AUX)
                    return
                slot = self._nat_aux[src.key] = free[0]
                self._nat_aux_full.discard(src.key)
        for o, on in zip(("main", "mon", "obs"), outs):
            if on:
                nat.write(LANES[o], nativeengine.RING_AUX + slot, x)

    def _native_aux_gone(self, key):
        nat = self.native
        if nat is None:
            return
        with self._nat_aux_lock:
            slot = self._nat_aux.pop(key, None)
            self._nat_aux_full.discard(key)
        if slot is not None:
            for lane in LANES.values():
                nat.ring_end(lane, nativeengine.RING_AUX + slot, clear=True)

    # ----------------------------------------------------------------- per block
    def _native_once(self, what, msg: str, *args):
        """Logs `msg` the first time `what` is left out (an audio thread: never per block)."""
        if what not in self._nat_said_once:
            self._nat_said_once.add(what)
            log.warning(msg, *args)

    def _native_lane(self, out: str):
        """(the UI's tick) Its lane set up to play the output as it is now, and heard. A
        lane with no device (it couldn't open: EngineDevices logged why) leaves the output
        silent."""
        nat = self.native
        if nat is None:
            return
        lane = LANES[out]
        if not nat.is_open(lane) or not nat.lock.acquire(blocking=False):
            # (a device opening, or a sound loading, holds the lock: no waiting on an audio
            # thread, the lane goes on as it is)
            return
        try:
            try:
                ok = self._native_ok(out)
            except Exception:  # noqa: BLE001 - a lane that can't be set up stays silent
                if out not in self._nat_err:   # (once: this is an audio thread)
                    self._nat_err.add(out)
                    log.exception("native lane %s couldn't be set up: silent", out)
                ok = False
            if ok != nat.heard(lane):
                if ok:
                    self._native_sync(out)
                    if out not in self._nat_said:   # (once: an audio thread)
                        self._nat_said.add(out)
                        log.info("native lane %s plays it", out)
                nat.active(lane, ok)
        finally:
            nat.lock.release()

    def _native_tapped(self) -> bool:
        """Python reads the send mix: a test recording, the send mix tap (Also play on
        and headphones hearing what's sent are the lanes' own: Params.copies, hear_sent)."""
        return self.main_tap is not None or self._rec_buf is not None

    def _native_tap(self):
        """(the UI's tick) What the send lane played since the last tick, to whatever
        reads the send mix. When something starts reading it,
        what the lane made before is dropped."""
        nat = self.native
        if nat is None:
            return
        lane = LANES["main"]
        if not self._native_tapped():
            if self._nat_tap_on:   # (nothing reads it: drained, it starts afresh)
                self._nat_tap_on = False
                while len(nat.tap(lane)):
                    pass
            return
        rate = self.rates["main"]
        if not self._nat_tap_on:   # (made before anything read it: nobody wants it)
            for _ in range(4):   # (its ring holds less than one read's worth)
                if not len(nat.tap(lane)):
                    break
            self._nat_tap_on = True
            self._nat_tap_rs = None
            return
        y = nat.tap(lane)
        if not len(y):
            return
        if rate != nativeengine.RATE:
            rs = self._nat_tap_rs
            if rs is None or rs.dst != rate:
                rs = self._nat_tap_rs = StreamResampler(nativeengine.RATE, rate)
            y = rs(y)
            if not len(y):
                return
        tap = self.main_tap
        if tap is not None:
            tap.append(y.copy())
        rec = self._rec_buf   # read once: cancel_test_record may clear it meanwhile
        if rec is not None:
            rec.append(y.copy())
            self._rec_frames_left -= len(y)
            if self._rec_frames_left <= 0 and self._rec_buf is rec:   # not cancelled
                self._rec_buf = None
                self._rec_done = (rec, rate)

    def native_places(self):
        """Where every sound is on the native lanes, and which ones ended, as each lane's
        last block left them (nativeengine.NativeEngine.where): read when something needs
        it (the UI's tick, the read-ahead, a seek, a device switch), never each block."""
        nat = self.native
        if nat is None or not self._nat_places_lock.acquire(blocking=False):
            return   # (another thread is reading them now: the UI's tick or the read-ahead)
        try:
            for out, lane in LANES.items():
                if not nat.alive(lane):   # (nothing moves: a lane that's back resumes them)
                    continue
                epoch = nat.epoch[lane]
                vs, hs = [], []
                for v in self.voices:
                    if out not in v.data or out in v.done:
                        continue
                    w = v.warm
                    if w is not None and not w.done:   # still being read in: held where it is
                        if v.stopping:
                            v.done.add(out)
                        continue
                    if not len(v.data[out]):
                        v.done.add(out)
                        continue
                    if v.seek_to.get(out) is not None:   # the lane takes it with its next block
                        m = self._nat_seeks.get((id(v), out))
                        if m is None or nat.mixing(lane) < m + 2 + (m & 1):
                            continue   # (till then its place is the seek's: Voice.progress)
                        self._nat_seeks.pop((id(v), out), None)
                        v._apply_seek(out)   # (its place, and a debug run's note)
                    h = v.nat.get(out)
                    if h and v.nat_epoch.get(out) == epoch:
                        vs.append(v)
                        hs.append(h)
                    elif v.stopping:   # (not on the lane: nothing fades out)
                        v.done.add(out)
                if not hs:
                    continue
                for v, at in zip(vs, nat.where(lane, hs)):
                    if at == nativeengine.WHERE_QUEUED:
                        continue
                    n = len(v.data[out])
                    if at < 0:   # ended (or refused: _native_ok has it start again)
                        if not v.loop:
                            v.pos[out] = n
                        v.done.add(out)
                    else:   # (a whole frame as one: the lane's place comes as a float32 share)
                        p = float(at) * n
                        r = round(p)
                        v.pos[out] = r if abs(p - r) < 0.01 else p
        finally:
            self._nat_places_lock.release()

    def native_tick(self):
        """(the UI's tick) Each lane set up as its output is now (settings go over only
        when they changed: _native_params), then what the lanes did since the last tick:
        where the sounds are, the meters, and what a play take, the send mix's tap and a
        test recording have had (the lanes hold seconds of it)."""
        nat = self.native
        if nat is None:
            return
        for out in LANES:
            if not (out == "main" and self.main_direct):   # (the mic pump sets that one up)
                self._native_lane(out)
        self._look_taken()
        self.native_places()
        (main, play, g), (mon, play_mon, g_mon), (obs, _, g_obs) = (
            nat.meter(LANES[o]) for o in ("main", "mon", "obs"))
        self.level_main = max(main, self.level_main)   # (the UI's tick lets them fall)
        self.level_play = max(play, play_mon, self.level_play)
        self.level_mon, self.level_obs = mon, obs
        for o, gap in (("main", g), ("mon", g_mon), ("obs", g_obs)):   # (_note_gaps')
            self.cb_gap_max[o] = max(self.cb_gap_max[o], gap)
        if self._play_take is not None:
            self._native_take(self.play_take_out)
        self._native_tap()

    def _native_take(self, out: str):
        """(the output's thread) A play take on `out`: what its lane recorded since the last
        block goes onto it, at the output's rate (EngineBus._bus's `took`, made by the lane).
        A new take starts from what comes next."""
        nat = self.native
        take = self._play_take   # read once: the UI may end it meanwhile
        if nat is None or take is None or self.play_take_out != out:
            return
        lane = LANES[out]
        if take is not self._nat_take:   # (what came before the take: nobody wants it)
            for _ in range(4):   # (its ring holds less than one read's worth)
                if not len(nat.take(lane)):
                    break
            self._nat_take = take
            self._nat_take_rs = None
            return
        y = nat.take(lane)
        if not len(y):
            return
        rate = self.rates[out]
        if rate != nativeengine.RATE:
            rs = self._nat_take_rs
            if rs is None or rs.dst != rate:
                rs = self._nat_take_rs = StreamResampler(nativeengine.RATE, rate)
            y = rs(y)
        take.append(y)

    def _native_pump_track(self, frames: int, peak: float = -1.0) -> bool:
        """(the mic effect's feed thread) The native mic pump wrote this stretch of what's
        sent (the lane keeps the sounds' places: native_places); `peak`: the mic's (_mic's)."""
        self._cb_seen("main")   # (the stall watch: what's sent is being made)
        if peak >= 0:
            self._last_cb["mic"] = time.monotonic()
            self.level_mic = max(peak, self.level_mic)
            self._note_mic_peak(peak)
        return True

    def _native_speed(self) -> float:
        """The live speed, at the lanes' limits (the UI never goes past them)."""
        return min(max(float(self.sound_speed), nativeengine.MIN_SPEED), nativeengine.MAX_SPEED)

    def _native_ok(self, out: str, pump: bool = False) -> bool:
        """The lane can play `out` as it is now (and its settings are sent). `pump`: asked
        for the mic pump, which plays what's sent into the mic effect."""
        nat = self.native
        assert nat is not None
        lane = LANES[out]
        if not nat.alive(lane):
            return False
        if out == "main" and self.main_direct and not pump:
            return False   # (what's sent goes into the mic effect: its pump)
        if out == "mon":
            self._native_mon_switch()
        epoch = nat.epoch[lane]
        for v in self.voices:
            if out not in v.data or out in v.done:
                continue
            h = v.nat.get(out)
            if h and v.nat_epoch.get(out) != epoch:   # its lane was reopened since
                v.nat.pop(out, None)
                h = 0
            if not h:
                self._native_resume(v, out)   # (refused: over on this output, logged)
                continue
            if v.nat_wait and (v.warm is None or v.warm.done):
                v.nat_wait = False
                self._native_pause(v, v.paused)
            line = v.line   # (read once: Edit sound swaps it whole)
            if v.nat_line.get(out) != line and v.nat_src is not None:   # its line moved
                if not nat.line(lane, h, self._native_line(line, len(v.nat_src), v.nat_rate)):
                    self._native_once(("line", out), "native lane %s refused a volume line: "
                                      "the sound plays at its last one", out)
                v.nat_line[out] = line
        self._native_params(out)
        if out == "mon" and self._nat_mon_next is not None and self._nat_mon_next[1] is None:
            # the fade-out is sent: it has played once the lane has mixed a whole block from
            # now (the lane's count is odd while a block is under way, read with the old ones)
            m = nat.mixing(lane)
            self._nat_mon_next = (self._nat_mon_next[0], m + 2 + (m & 1))
        return True

    def _native_mon_mode(self) -> str:
        """How the headphones play now (EngineBus._mon's paths): "voice" your voice alone
        (Test voice, Hear my voice), "sent" what's sent itself plus what isn't sent, "hear"
        what others hear made again (no send device playing), "mine" mic check with only
        your voice going out, "plain" your sounds, "previews" previews alone."""
        voice = self.mic_check and self.mic_only()
        check = self.mic_check and self.sending or voice
        if self.voice_test or (check and self.mon_voice_only):
            return "voice"
        if check and not voice:
            return "sent" if self._sent_ok() else "hear"
        if voice:
            return "mine"
        return "plain" if self.monitor_sounds else "previews"

    SENT_FILL_S = 0.25   # (EngineBus's: what's sent hasn't filled the cushion by then)

    def _native_mon_switch(self):
        """(the headphones' thread, under the lane lock) Moves the headphones' lane to the
        way it should play now. As EngineBus._mon does: the old way fades out over a block,
        then the new one comes in from silence (the lane's volume glides back up). Going
        over to what's sent waits for its cushion to fill, as _sent_filled does."""
        nat = self.native
        assert nat is not None
        lane = LANES["mon"]
        want = self._native_mon_mode()
        cur = self._nat_mon
        if want == "sent":
            if not self._sent_want:   # main hands it over from now on (_native_tap, _main)
                if nat.ring_stats(lane, nativeengine.RING_SENT)[2]:   # (from an earlier time:
                    nat.ring_end(lane, nativeengine.RING_SENT, clear=True)   # its reader drops it)
                self._sent_since = time.monotonic()
                self._sent_want = True
            fading_in = self._nat_mon_next is not None and self._nat_mon_next[0] == "sent"
            # (once it's filled and the fade has begun, it goes on: main hands its blocks
            # over in bunches, so the cushion dips between them and would call it off again)
            if cur != "sent" and nat.heard(lane) and not fading_in:
                queued = nat.ring_stats(lane, nativeengine.RING_SENT)[2]
                if (queued < int(0.025 * nativeengine.RATE) + 480
                        and time.monotonic() - self._sent_since <= self.SENT_FILL_S):
                    want = cur   # (not yet: what played goes on)
        elif cur != "sent" and self._sent_want and self._nat_mon_next is None:
            self._sent_want = False   # not any more: main stops handing it over
            nat.ring_end(lane, nativeengine.RING_SENT, clear=True)
        nxt = self._nat_mon_next
        if want == cur:
            self._nat_mon_next = None
        elif not nat.heard(lane):   # (nobody hears the lane: no fade needed)
            self._nat_mon, self._nat_mon_next = want, None
            self._nat_mon_ways += 1
        elif nxt is None:   # the old way fades out first (_native_params: out 0; _native_ok
            self._nat_mon_next = (want, None)   # then notes when it has played)
        elif nxt[1] is not None and nat.mixing(lane) >= nxt[1]:   # it has played the fade-out
            self._nat_mon, self._nat_mon_next = want, None
            self._nat_mon_ways += 1
        else:
            self._nat_mon_next = (want, nxt[1])
        if self._nat_mon_next is None:
            self._native_mon_gains()

    def _native_mon_gains(self):
        """The headphones' voices at the gains the way they play now gives them."""
        nat = self.native
        d = self.dest
        key = (self._nat_mon, bool(self.monitor_sounds), d.lowcut if d is not None else 0)
        if nat is None or key == self._nat_mon_gains:
            return
        self._nat_mon_gains = key
        for v in self.voices:
            h = v.nat.get("mon")
            if h:
                nat.gain(LANES["mon"], h, self._native_gain(v, "mon"))

    def _native_resume(self, v: Voice, out: str) -> bool:
        """A voice playing on `out` that its lane doesn't have (its stream reopened under
        it, or it was pressed before): started there from where Python has it. One the lane
        won't take is over on that output (logged once), as no one would hear it."""
        nat = self.native
        src = v.nat_src
        if nat is None or v.nat_wait or (v.warm is not None and not v.warm.done):
            return False   # (still being read in: started once it's in)
        if src is None:
            v.done.add(out)
            self._native_once(("nosrc", v.sid), "sound %s not played: the native engine "
                              "can't read it", v.sid)
            return False
        d = v.data[out]
        frac = min(max(float(v.pos.get(out, 0)) / len(d), 0.0), 0.999) if len(d) else 0.0
        lane = LANES[out]
        line = v.line
        h = nat.play(lane, src, self._native_gain(v, out), loop=v.loop,
                     start=int(frac * len(src)), fade_out=v.fade_out,
                     speed=v.nat_rate / nativeengine.RATE, preview=v.preview,
                     paused=v.paused, fixed=v.fixed, staged=v.live is not None,
                     line=self._native_line(line, len(src), v.nat_rate))
        if not h:   # (a sound being let go of is taken again a block or two later)
            since = v.nat_refused.setdefault(out, time.monotonic())
            if time.monotonic() - since > REFUSED_S:
                v.done.add(out)
                self._native_once(("refused", v.sid, out), "native lane %s refused sound %s:"
                                  " not played there", out, v.sid)
            return False
        v.nat_refused.pop(out, None)
        v.nat[out] = h
        v.nat_epoch[out] = nat.epoch[lane]
        v.nat_line[out] = line
        if v.stopping:
            nat.stop(lane, h, v.fade_out)
        return True

    def _native_sync(self, out: str):
        """The lane is about to be heard: its voices go to where Python has them (they
        moved on while the lane wasn't heard)."""
        nat = self.native
        assert nat is not None
        lane = LANES[out]
        for v in self.voices:
            h = v.nat.get(out)
            d = v.data.get(out)
            if not h or d is None or not len(d) or out in v.done:
                continue
            nat.seek(lane, h, min(max(float(v.pos.get(out, 0)) / len(d), 0.0), 1.0))

    # ----------------------------------------------------------------- the mic pump
    def _native_pump_ok(self, starting: bool) -> bool:
        """(the mic effect's feed thread) The native mic pump can play what's sent as it is
        now. `starting`: the send lane is set up afresh first (pulled, its voices where
        Python has them); otherwise only checked, and its settings sent."""
        nat = self.native
        if nat is None or not self.main_direct:
            return False
        lane = LANES["main"]
        if not nat.lock.acquire(blocking=False):
            return not starting   # (a device opening holds it: as the last block went)
        try:
            if starting:
                nat.pull(lane)
                self._nat_sig.pop("main", None)   # (its settings are gone: all sent again)
            ok = self._native_ok("main", pump=True)
            if starting and not ok:
                nat.close(lane)
            return ok
        except Exception:  # noqa: BLE001 - nothing is sent but your plain voice
            if "pump" not in self._nat_err:
                self._nat_err.add("pump")
                log.exception("native mic pump couldn't be set up: only your plain voice "
                              "goes out")
            if starting:
                nat.close(lane)
            return False
        finally:
            nat.lock.release()

    def _native_pump_flags(self) -> tuple[bool, bool]:
        """(the voice effects work on the mic, they change your voice): see nativeengine.
        NativeEngine.mic_flags. The pump is told whether it makes your voice itself first."""
        chain = self.voice_chain
        self._native_pump_voice(chain)
        self._native_pump_entry()
        insert = bool(chain is not None and chain.active)   # (the pump levels the rest)
        changed = bool(chain is not None and chain.changes_voice)
        nat = self.native
        if nat is not None:   # (EngineBus._direct_mic_gain: the pump puts the gate on it)
            on = (self.mic_enabled and not self.mic_muted and not self.voice_test
                  and (self.sending or self.mic_only()))
            if self.direct_mode == directmic.MODE_REPLACE:
                on = on and not changed
            g = float(self.mic_vol) if on else 0.0
            if g != self._nat_gain:
                nat.mic_gain(g)
                self._nat_gain = g
            # nothing of Python's reads your voice (EngineBus._mic): the pump stops handing
            # it each block (quiet), and feeds the stream output itself
            # (a voice just picked is swapped in by the next block Python runs: until then
            # Python is handed them, or it never would be)
            q = not (self._take is not None or self._mic_rec is not None or self._mon_fed
                     or ((self.mic_check or self.voice_test) and not self._nat_hear)
                     or (chain is not None and (getattr(chain, "tap", None) is not None
                                                or getattr(chain, "pending", False)
                                                or (insert and not self._nat_voice))))
            q = (int(q), LANES["obs"] if q and self.obs_voice and self.obs_stream else -1)
            if q != self._nat_quiet:
                nat.hold.ob_mp_quiet(*q)
                self._nat_quiet = q
        return insert, changed

    def _native_pump_entry(self):
        """The mic's way in, run by the pump (EngineBus._mic's): Keep my voice at one volume
        on the voice it sends, and while you hear yourself on headphones playing through the
        native lane, your voice into it with the howl guard listening. A howl stops it, as
        EngineBus._howling does."""
        nat = self.native
        if nat is None:
            return
        level = bool(self.voice_level)
        if level != self._nat_level:
            nat.mic_level(_LEVEL_TUNE if level else None)
            self._nat_level = level
        if nat.mic_howled():
            self._nat_hear = False   # (the pump stopped feeding it and emptied the ring)
            self.mic_check = self.voice_test = False
            self.howl_stopped = True
        hear = bool((self.mic_check or self.voice_test) and self.mon_stream is not None
                    and nat.is_open(LANES["mon"]))
        if hear != self._nat_hear:
            nat.mic_hear(hear)
            if not hear:   # stopped: an emptied ring isn't clock drift
                nat.ring_end(LANES["mon"], nativeengine.RING_MIC, clear=True)
            self._nat_hear = hear

    def _native_pump_voice(self, chain) -> bool:
        """Your voice's effects run in the pump itself when every one of them is in C++
        (voicefx.native.PumpVoice): then a late Python block no longer means a block of
        silence. True while it does."""
        from engine.dsp import voicefx
        from engine.dsp.voicefx import native as vnative
        nat = self.native
        pv = vnative.pump_voice(nat) if nat is not None else None
        on = bool(pv is not None and isinstance(chain, voicefx.VoiceChain) and pv.sync(chain))
        if nat is not None:   # Clean mic: in the pump with the rest, or in Python's insert
            muted = ((self.mic_muted or not self.mic_enabled)
                     and not (self.mic_check or self.voice_test or self._mon_fed
                              or self._take is not None or self._mic_rec is not None
                              or getattr(chain, "tap", None) is not None))
            clean = vnative.pump_clean(nat, chain if on else None, muted=muted)
            if on and chain.clean_on and not clean:
                on = False
            self._native_pump_clean(chain, clean)
        if on != self._nat_voice:
            assert nat is not None
            if on and pv is not None:
                pv.reset()   # (fresh, as new Python effects: no state left from before)
                on = nat.mic_voice(pv.h)
            else:
                nat.mic_voice(None)
            self._nat_voice = on
            log.info("native mic pump: your voice's effects run %s",
                     "in the pump" if on else "in Python")
        return on

    def _native_sound_voice_chain(self) -> tuple[bool, Any]:
        """The voice on the sounds (sound_voice): (does anything, its VoiceChain set up at
        the lanes' rate for its settings to be handed to each lane's own C++ chain, or None
        when one of its effects has no C++ twin: the sounds play without it then)."""
        spec, gen = self.sound_voice, self._sound_voice_gen
        if not spec:
            self._nat_sv = None   # (lets go of the last voice's effects)
            return False, None
        with self._nat_sv_lock:
            got = self._nat_sv
            if got is None or got[0] != gen:
                from engine.dsp import voicefx
                from engine.dsp.voicefx import native as vnative
                chain = voicefx.VoiceChain()
                chain.configure(spec)
                chain.settings_only(nativeengine.RATE)   # (no C++ copies: the lanes make theirs)
                effects = chain._effects if chain.enabled else ()
                if effects and not vnative.all_native(effects):
                    # an effect that fails on silence is left out, as on its first block
                    chain.process(np.zeros((8, 2), np.float32), nativeengine.RATE)
                    effects = chain._effects if chain.enabled else ()
                # (no effects: VoiceChain.process hands the sounds back as they are)
                got = self._nat_sv = (gen, bool(effects),
                                      chain if vnative.all_native(effects) else None)
            return got[1], got[2]

    def _native_sound_voice(self, out: str):
        """The lane's own C++ chain set to the voice on the sounds (or taken off)."""
        nat = self.native
        assert nat is not None
        lane = LANES[out]
        does, chain = self._native_sound_voice_chain()
        gen = self._sound_voice_gen if does and chain is not None else None
        if lane in self._nat_sv_on and self._nat_sv_on[lane] == gen:
            return   # (an engine's first settings always say: the DLL's lanes outlive it)
        from engine.dsp.voicefx import native as vnative
        pv = vnative.sound_voice(nat, lane) if gen is not None else None
        if pv is not None and pv.sync(chain):   # (its state kept while off, as Python's)
            if lane not in self._nat_sv_on:
                pv.reset()   # (this engine's first: fresh, as its own new Python chain)
            on = nat.sound_voice(lane, pv.h)
        else:
            nat.sound_voice(lane, None)
            if pv is None:
                vnative.sound_voice_off(lane)
            on = False
            if does:
                self._native_once(("sv", self._sound_voice_gen), "the voice on your sounds "
                                  "has an effect the native engine can't run: they play "
                                  "without it")
        self._nat_sv_on[lane] = gen if on else None

    def _native_pump_clean(self, chain, on: bool):
        """The pump cleans (or not): Clean mic's meters read from it meanwhile."""
        nat = self.native
        if on != self._nat_clean:
            self._nat_clean = on
            log.info("native mic pump: Clean mic runs %s", "in the pump" if on else "in Python")
        meter = nat.mic_clean_meter if on and nat is not None else None
        strong_err = nat.mic_clean_strong_err if on and nat is not None else None
        if chain is not None:
            if getattr(chain, "pump_meter", None) is not meter:
                chain.pump_meter = meter
            if getattr(chain, "pump_strong_err", None) is not strong_err:
                chain.pump_strong_err = strong_err
        code = strong_err() if strong_err is not None else 0
        if code and code != self._nat_strong_err:
            from engine.dsp.voicefx import deepfilter
            if code == deepfilter.TRIED_AGAIN:
                log.info("Clean mic Strong stopped answering: Normal cleans until it's back")
            elif code == deepfilter.RESTING:
                lvl = logging.INFO if code in self._nat_strong_warned else logging.WARNING
                self._nat_strong_warned.add(code)
                log.log(lvl, "Clean mic Strong had too many late runs: Normal cleans until "
                        "it's back", extra={"why": deepfilter.ERROR_WHY[code]})
            else:
                lvl = logging.INFO if code in self._nat_strong_warned else logging.WARNING
                self._nat_strong_warned.add(code)   # (a warning once per reason, a run)
                log.log(lvl, "Clean mic Strong fell back to Normal: %s",
                        deepfilter.error_text(code),
                        extra={"why": deepfilter.ERROR_WHY.get(code, "other")})
        elif self._nat_strong_err and not code and strong_err is not None:
            log.info("Clean mic Strong is back")
        self._nat_strong_err = code

    def _native_pump_ended(self):
        nat = self.native
        if nat is not None:
            self._native_pump_clean(self.voice_chain, False)
            nat.mic_clean(False)
            if self._nat_voice:
                nat.mic_voice(None)
                self._nat_voice = False
            if self._nat_hear:   # (Python feeds the headphones' lane again: EngineBus._mic)
                nat.mic_hear(False)
                self._nat_hear = False
            if self._nat_level:
                nat.mic_level(None)
                self._nat_level = False
            nat.mic_gain(None)   # (EngineBus._direct_mic_gain sets it again)
            self._nat_quiet = (0, -1)   # (ob_mp_start: each block to Python)
            self._nat_gain = None
            nat.close(LANES["main"])

    # ----------------------------------------------------------------- settings
    def _native_live(self, p: nativeengine.Params) -> tuple:
        """The live speed and pitch into `p`: the speed, the lowpass ahead of a faster
        read (engineparts._aa_taps), the pitch in semitones and the lowpass the pitch
        shifter puts ahead of its resampler when it reads faster (PitchShift._add_stretched,
        at the lanes' rate). Returns what they were made from."""
        speed, st = self._native_speed(), _st(self._sound_st())
        p.speed, p.pitch_st = speed, st
        if speed > 1.0 + 1e-4:
            h = _aa_taps(speed)
            p.aa_n = len(h)
            p.aa[:len(h)] = [float(t) for t in h]
        pa = self._nat_pitch_lp(st)
        if pa is not None:
            p.pa_key, p.pa = pa
        return speed, st

    def _nat_pitch_lp(self, st: float) -> tuple | None:
        """(key, sections) of the lowpass the pitch shifter puts ahead of its resampler
        when it reads faster (PitchShift._add_stretched, at the lanes' rate), or None."""
        ratio = 2.0 ** (st / 12.0)
        if abs(st) < 0.01 or ratio <= 1.02:
            return None
        cut = 0.45 * nativeengine.RATE / ratio
        key = round(cut)
        got = self._nat_pas.get(key)
        if got is None:
            if len(self._nat_pas) > 64:
                self._nat_pas.clear()
            rows = butter(4, cut, btype="low", fs=nativeengine.RATE).astype(np.float32)
            got = self._nat_pas[key] = (key, nativeengine.sos(rows))
        return got

    def _nat_fxset(self, f: Any, fx: dict) -> tuple:
        """One BusFx's knobs (a liveknobs.clean dict) into `f` (an FxSet): the shelf's design
        under a key of its own (a new one crossfades in) and the distortion's tone at its
        amount, as BusFx designs them. Returns what they were made from."""
        rate = nativeengine.RATE
        knobs = tuple(float(fx.get(q.key, 0.0)) for q in liveknobs.PARAMS)
        vol = float(fx.get(liveknobs.VOLUME.key, liveknobs.VOLUME.default)) / 100.0
        f.k[:] = knobs
        f.volume, f.on = vol, int(bool(fx))
        shelf = self._nat_shelves.get(knobs[:3])
        if shelf is None:
            if len(self._nat_shelves) > 64:
                self._nat_shelves.clear()
            self._nat_keys += 1
            shelf = self._nat_shelves[knobs[:3]] = (
                self._nat_keys, nativeengine.sos(liveknobs._Shelf(rate).design(*knobs[:3])))
        f.shelf_key, f.shelf = shelf
        a = knobs[5]
        if a:
            lp = self._nat_crunch.get(a)
            if lp is None:
                if len(self._nat_crunch) > 64:
                    self._nat_crunch.clear()
                lp = self._nat_crunch[a] = nativeengine.sos(
                    _one_pole_lowpass(9000 - 3000 * a, rate))
            f.crunch_lp = lp
        return knobs, vol

    def _native_staged(self, out: str) -> list[tuple[int, tuple]]:
        """(handle, stage) of the sounds playing on `out`'s lane with their own live stage."""
        return [(v.nat[out], v.live) for v in self.voices
                if v.live is not None and v.nat.get(out) and out not in v.done
                ][:nativeengine.MAX_STAGED]

    def _native_stage(self, e: Any, h: int, stage: tuple):
        """A sound's own live stage (liveknobs.Stage) into `e` (a StageSet) for its voice `h`:
        the speed it's read at on top of the live speed (and the lowpass ahead of that read),
        its pitch, each Live controls stage and its boost (obengine.cpp's Staged)."""
        speed, st, stages, gain = stage
        stages = stages[:nativeengine.MAX_LIVE]   # (Live has fewer: never cut)
        sp0 = self._native_speed()
        sp = min(max(sp0 * float(speed), nativeengine.MIN_SPEED), nativeengine.MAX_SPEED)
        e.handle, e.nfx = h, len(stages)
        e.speed, e.pitch_st, e.gain = sp / sp0, _st(st), float(gain)
        if sp > 1.0 + 1e-4:
            taps = _aa_taps(sp)
            e.aa_n = len(taps)
            e.aa[:len(taps)] = [float(t) for t in taps]
        pa = self._nat_pitch_lp(_st(st))
        if pa is not None:
            e.pa_key, e.pa = pa
        else:
            e.pa_key = -1
        for i, fx in enumerate(stages):
            self._nat_fxset(e.fx[i], fx)

    def _native_fx(self, p: nativeengine.Params) -> tuple:
        """The live effects on the sounds bus (nativefx.BusFx) into `p`: their knobs, the
        shelf's design (a new key when bass, treble or muffle move: it crossfades in), the
        distortion's tone at its amount and the fixed filters, as BusFx designs them.
        Returns what they were made from."""
        fx = self.sound_fx
        knobs, vol = self._nat_fxset(p.fx, fx)
        p.fx_gen = int(self._fx_gen.get("sounds", 0))
        echo_lp, rev_hp, taps = _fixed_fx()
        p.fx_echo_lp, p.fx_rev_hp = echo_lp, rev_hp
        p.fx_os[:] = taps
        return knobs, vol, bool(fx), p.fx_gen

    def _native_bus_live(self, p: nativeengine.Params) -> tuple:
        """The radio's and the programs' live pitch and effects  into
        `p`. Returns what they were made from."""
        sig = []
        for e, (st, fx, bus) in zip(p.live, ((self.radio_pitch, self.radio_fx, "radio"),
                                              (self.apps_pitch, self.apps_fx, "apps"))):
            st = _st(st)
            e.pitch_st = st
            pa = self._nat_pitch_lp(st)
            if pa is not None:
                e.pa_key, e.pa = pa
            else:
                e.pa_key = -1
            e.gen = int(self._fx_gen.get(bus, 0))
            knobs, vol = self._nat_fxset(e.fx, fx)
            sig.append((st, knobs, vol, bool(fx), e.gen))
        return tuple(sig)

    def _native_eq(self) -> tuple[int, Any]:
        """(key, sections) of the EQ's curve at the lanes' rate."""
        g = self.eq_gains
        gains, key, s = self._nat_eq
        if g != gains:
            gains = None if g is None else list(g)
            rows = None if g is None else eq_design(list(g), nativeengine.RATE)
            s = nativeengine.sos(rows)
            self._nat_eq = (gains, key + 1, s)
            key += 1
        return key, s

    def _native_dest(self) -> tuple[int, tuple]:
        """(key, filters) of the destination mode: the key moves only when its filters do
        (an amount alone keeps their memory, as destination.Processor does)."""
        d = self.dest
        if d is None or not d.active:
            return self._nat_dest[1], (None, None, None, None)
        what = (d.bass > 0, d.lowcut, d.ceiling)
        was, key = self._nat_dest
        if what != was:
            key += 1
            self._nat_dest = (what, key)
        rows = destination._designs(d.bass > 0, d.lowcut, d.ceiling, nativeengine.RATE)
        return key, tuple(nativeengine.sos(r) for r in rows)

    def _native_aux_gains(self, out: str, lowcut: int) -> list[float]:
        """Each slot's gain on `out` (EngineBus._aux_gain, at its target: the lane glides)."""
        g = [0.0] * nativeengine.MAX_AUX
        for a in self.aux:
            slot = self._nat_aux.get(a.key)
            if slot is None:
                continue
            if out == "obs":
                on = a.stream
            elif out == "main":
                on = a.live
            else:
                on = a.monitor
            if on:
                mk = destination.makeup(a.cut_share.get(lowcut, 0.0)) if lowcut else 1.0
                g[slot] = float(a.vol * mk)
        return g

    def _native_params(self, out: str):
        """The lane's chain settings from the engine's (EngineBus._main / _mon / _obs)."""
        nat = self.native
        assert nat is not None
        d = self.dest
        dest_on = d is not None and d.active
        lowcut = d.lowcut if d is not None else 0
        main = out == "main"
        mic_on = self.mic_enabled and not self.mic_muted and not self.voice_test
        aux = self._native_aux_gains(out, lowcut if main else 0)
        staged = self._native_staged(out)
        copies = sum(1 << (c.lane - nativeengine.LANE_COPY) for c in self.copies
                     if isinstance(c, NativeCopy)) if main else 0
        sig = (self.sound_vol, self.radio_vol, self.radio_live, self.radio_monitor,
               self.mic_vol, mic_on, self.mic_gate, self.sending, self.mon_vol, self.obs_vol,
               self.obs_voice, self.limiter_on, self.send_mono, self.duck_db,
               None if self.eq_gains is None else tuple(self.eq_gains), self.eq_target,
               d if dest_on else None, tuple(aux), self.mic_only() if main else False,
               self.sound_speed, self._sound_st(), tuple(sorted(self.sound_fx.items())),
               self._fx_gen.get("sounds", 0),
               tuple((h, _stage_key(s)) for h, s in staged),
               float(self.radio_pitch), tuple(sorted(self.radio_fx.items())),
               self._fx_gen.get("radio", 0),
               float(self.apps_pitch), tuple(sorted(self.apps_fx.items())),
               self._fx_gen.get("apps", 0),
               self._play_take is not None and self.play_take_out == out,
               (self._native_tapped(), self._sent_want) if main else None,
               (self._nat_mon, self._nat_mon_next is not None, self.monitor_sounds,
                self.mon_voice_only, self.main_direct, self.direct_mode, self.voice_test)
               if out == "mon" else (self.main_direct, self.direct_mode) if main else None,
               tuple(a.vol for a in self.aux),
               self._sound_voice_gen if self.sound_voice else None, copies)
        if self._nat_sig.get(out) == sig:
            return
        self._native_sound_voice(out)
        if main and lowcut != self._nat_lowcut:   # the sounds' make-up for the new cut
            self._nat_lowcut = lowcut
            for v in self.voices:
                if "main" in v.nat:
                    nat.gain(LANES["main"], v.nat["main"], self._native_gain(v, "main"))
        p = nativeengine.Params()
        self._native_live(p)
        self._native_fx(p)
        self._native_bus_live(p)
        if self._play_take is not None and self.play_take_out == out:
            p.take, p.take_radio = 1, float(self.radio_vol)
        for k, (h, s) in enumerate(staged):
            self._native_stage(p.stage[k], h, s)
        coef, tune = nativeengine.mono_tune()
        p.mono_coef[:] = [float(c) for c in coef]
        p.mono_tune[:] = [float(t) for t in tune]
        for k, g in enumerate(aux):
            p.aux[k] = g
        p.play_radio = float(self.radio_vol)   # (the playing meter: EngineBus._bus's play)
        for a in self.aux:
            slot = self._nat_aux.get(a.key)
            if slot is not None:
                p.play_aux[slot] = float(a.vol)
        eq_key, eq = self._native_eq()
        if self.eq_gains is not None:
            p.eq_key, p.eq = eq_key, eq
            p.eq_sounds = int(self.eq_target in ("sounds", "all"))
            p.eq_voice = int(self.eq_target in ("voice", "all"))
        if main:
            voice = self.mic_only()
            p.send_shape = 1
            p.sounds = self.sound_vol
            p.radio = self.radio_vol if self.radio_live else 0.0
            p.bus = 0.0 if voice else 1.0
            p.mic, p.mic_on, p.mic_gate = self.mic_vol, int(mic_on), int(self.mic_gate)
            p.send = 1.0 if self.sending or voice else 0.0
            p.loud_send = int(self.sound_vol > 1.0)
            p.loud_ceiling = self._loud_ceiling()
            if dest_on and d is not None:
                key, (lp, bp, cut, ceil) = self._native_dest()
                p.dest_on, p.dest_key = 1, key
                p.bass, p.comp, p.dest_mono = d.bass, d.comp, int(d.mono)
                p.lp, p.bp, p.cut, p.ceil = lp, bp, cut, ceil
            p.duck_db = self.duck_db
            p.mono = int(self.send_mono)
            p.limiter = int(self.limiter_on)
            p.soft = 1
            p.tap = int(self._native_tapped())
            p.hear_sent = int(self._sent_want)
            p.copies = copies
            # the mic effect's add mode: Windows keeps your real mic (EngineBus._send_bus's
            # add_mic), so the pump's mic only gates and ducks
            p.mic_apart = int(self.main_direct and self.direct_mode != directmic.MODE_REPLACE)
        elif out == "mon":
            self._native_mon_params(p, mic_on, dest_on, d)
        else:
            on = self.obs_voice and mic_on
            p.sounds = self.sound_vol
            p.loud_bus = int(self.sound_vol > 1.0)
            p.loud_ceiling = self._loud_ceiling()
            p.radio = self.radio_vol if self.radio_live else 0.0
            p.mic, p.mic_on, p.mic_gate = self.mic_vol, int(on), int(self.mic_gate)
            p.out = self.obs_vol if self.sending else 0.0
            p.limiter = int(self.limiter_on)
            p.safety = 1
        nat.params(LANES[out], p)
        self._nat_sig[out] = sig

    def _native_mon_params(self, p: nativeengine.Params, mic_on: bool, dest_on: bool, d: Any):
        """The headphones' lane, the way it plays now (EngineBus._mon, _mon_voice,
        _mon_sent). Fading over to another way: this one, at volume 0."""
        mode = self._nat_mon
        # the sounds' pitch, echo and reverb start clean in the new way: what played the old
        # way doesn't ring on (over what's sent, which has its own; EngineBus keeps one each)
        p.bus_new = self._nat_mon_ways
        p.out = 0.0 if self._nat_mon_next is not None else self.mon_vol
        p.loud_out = int(self.mon_vol > 1.0)
        p.safety = 1
        p.radio = self.radio_vol if self.radio_monitor else 0.0
        p.eq_voice = 0
        if mode == "voice":   # your voice alone, previews still play (_mon_voice)
            p.sounds, p.radio, p.eq_sounds = 1.0, 0.0, 0
            p.aux[:] = [0.0] * nativeengine.MAX_AUX
            p.mic = self.mic_vol
            p.mic_on = int(self.voice_test or (self.mic_enabled and not self.mic_muted))
        elif mode == "sent":   # what's sent itself, and on top what isn't sent (_mon_sent)
            p.sounds, p.eq_sounds = self.sound_vol, 0
            p.radio = self.radio_vol if self.radio_monitor and not self.radio_live else 0.0
            p.aux[:] = [0.0] * nativeengine.MAX_AUX
            for a in self.aux:
                slot = self._nat_aux.get(a.key)
                if slot is not None and a.monitor and not a.live:
                    p.aux[slot] = float(a.vol)
            p.sent = 1.0
            # (the mic effect adding your mic in Windows: what's sent has no mic in it)
            add = (self.main_direct and self.direct_mode != directmic.MODE_REPLACE
                   and self.mic_enabled and not self.mic_muted)
            p.mic, p.mic_on, p.mic_gate = self.mic_vol, int(add), int(self.mic_gate)
            p.eq_voice = int(self.eq_gains is not None and self.eq_target in ("voice", "all"))
        elif mode in ("hear", "mine"):   # the send stage, your mic in it (_mon with check)
            hear = mode == "hear"
            lowcut = d.lowcut if d is not None and hear else 0
            p.sounds = self.sound_vol if hear else 1.0
            p.radio = (self.radio_vol if self.radio_monitor or (hear and self.radio_live)
                       else 0.0)
            p.aux[:] = [0.0] * nativeengine.MAX_AUX
            for a in self.aux:
                slot = self._nat_aux.get(a.key)
                if slot is not None and (a.monitor or (hear and a.live)):
                    mk = destination.makeup(a.cut_share.get(lowcut, 0.0)) if lowcut else 1.0
                    p.aux[slot] = float(a.vol * mk)
            p.mic, p.mic_on, p.mic_gate = self.mic_vol, int(mic_on), int(self.mic_gate)
            p.eq_voice = int(self.eq_gains is not None and self.eq_target in ("voice", "all"))
            p.limiter = int(self.limiter_on)
            p.out_late = 1   # (its volume after the limiter, as EngineBus._mon)
            if hear:
                p.send_shape = 1
                p.loud_send = int(self.sound_vol > 1.0)
                p.loud_ceiling = self._loud_ceiling()
                if dest_on and d is not None:
                    key, (lp, bp, cut, ceil) = self._native_dest()
                    p.dest_on, p.dest_key = 1, key
                    p.bass, p.comp, p.dest_mono = d.bass, d.comp, int(d.mono)
                    p.lp, p.bp, p.cut, p.ceil = lp, bp, cut, ceil
                p.duck_db = self.duck_db
                p.mono = int(self.send_mono)
        else:   # your sounds as you hear them (previews alone: their gains)
            p.sounds = 1.0


_LEVEL_TUNE = VoiceLeveler.tune_array()   # (the pump's leveler: the same)


class NativeCopy:
    """Setup -> Devices -> Also play on, played by the native engine: a lane of its own on
    that device (LANE_COPY + k) with nothing on it but what the send lane plays, handed
    over in C++ (Params.copies) into its RING_SENT, which follows the drift between the two
    clocks."""

    # (engine, lane) opening or closing right now, not to be picked for another copy: that one
    # would wait for its device, then take the lane from it
    _moving: ClassVar[set[tuple[int, int]]] = set()
    _pick = threading.Lock()

    def __init__(self, nat: nativeengine.NativeEngine, name: str, null: bool = False,
                 endpoint: str | None = None, only: bool = False):
        with self._pick:
            free = [k for k in range(nativeengine.LANE_COPY, nativeengine.NLANES)
                    if not nat.is_open(k) and (id(nat), k) not in self._moving]
            if not free:
                raise RuntimeError("no native lane left")
            self.nat, self.lane, self.name = nat, free[0], name
            self._moving.add((id(nat), self.lane))
        try:
            self._open(name, null, endpoint, only)
        finally:
            self._moving.discard((id(nat), self.lane))

    def _open(self, name: str, null: bool, endpoint: str | None, only: bool):
        nat = self.nat
        self.rate = nativeengine.RATE
        self._rs: StreamResampler | None = None
        self._down_since: float | None = None
        self._made = time.monotonic()
        if not nat.open(self.lane, name, null=null, endpoint=endpoint, only=only):
            raise openwhy.WontOpen(f"the native engine can't open {name!r}",
                                   *nat.open_why[self.lane])
        try:
            nat.params(self.lane, nativeengine.Params(sent=1.0, send=1.0, out=1.0))
            nat.active(self.lane, True)
        except BaseException:   # (not left open with no one to close it)
            nat.close(self.lane)
            raise

    @property
    def last_cb(self) -> float:
        """(for the watchdog) now while its stream plays, else when it first went down
        (0.0 once closed) or last asked for a block."""
        if not self.nat.is_open(self.lane):
            return 0.0
        now = time.monotonic()
        if self.nat.alive(self.lane):
            self._down_since = None
            quiet = self.nat.since(self.lane)
            if quiet > STALL_S:   # it says it plays, and nothing asks for blocks
                return now - quiet
            return self._made if quiet < 0 else now
        if self._down_since is None:
            self._down_since = now
        return self._down_since

    @property
    def playing(self) -> bool:
        """Its device says it plays (it may still ask for nothing: last_cb)."""
        return self.nat.alive(self.lane)

    def write(self, mix: np.ndarray, rate: int = 0):
        """(Python's send mix, at `rate`: the engine's main rate) into the lane's ring."""
        if rate and rate != nativeengine.RATE:
            rs = self._rs
            if rs is None or rs.src != rate:
                rs = self._rs = StreamResampler(rate, nativeengine.RATE)
            mix = rs(mix)
        self.nat.write(self.lane, nativeengine.RING_SENT, np.ascontiguousarray(mix, np.float32))

    def close(self):
        with self._pick:
            self._moving.add((id(self.nat), self.lane))
        try:
            self.nat.close(self.lane)
        finally:
            self._moving.discard((id(self.nat), self.lane))


class MicPumpLink:
    """What DirectMicStream needs of the engine for the native mic pump."""

    lane = LANES["main"]

    def __init__(self, eng: Any):   # (an Engine: the mixins see it as any of them)
        self._eng: EngineNative = eng
        engine = eng.native
        assert engine is not None
        self.engine = engine

    def ok(self, starting: bool) -> bool:
        return self._eng._native_pump_ok(starting)

    def flags(self) -> tuple[bool, bool]:
        return self._eng._native_pump_flags()

    def ended(self):
        self._eng._native_pump_ended()

    def track(self, frames: int, peak: float = -1.0) -> bool:
        return self._eng._native_pump_track(frames, peak)


__all__ = ["EngineNative", "LANES", "MicPumpLink", "NativeCopy"]
