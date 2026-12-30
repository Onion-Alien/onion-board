"""Real-time audio engine.

Three WASAPI streams, each opened at its device's *native* rate (Windows'
built-in resampler, auto_convert, audibly garbles audio — measured ~70% junk on
VB-Cable — so all rate conversion is done here with soxr instead):

  mic  (input)  -> streaming resampler -> ring buffers -> main / monitor
  radio   (48 kHz, pushed from the UI thread) -> resampler -> ring buffers -> main / monitor
  aux     (48 kHz, pushed from a capture thread: one per captured program, Apps tab)
          -> the same path again, each with its own rings, volume and switches
  main (output) = sounds + radio / programs (when live) + mic -> the send device: a virtual
                  cable or any other output you picked (what others hear)
  mon  (output) = sounds + radio / programs [+ mic in test mode] -> your headphones
  obs  (output, optional) = sounds + radio / programs (when live) [+ mic] -> a device
       OBS captures: what others get, without the voice chat shaping, as its own track

Every one of those mixes is made by the native playback engine (engine/native/engine/obengine.cpp,
engine.playback.enginenative): one lane per output on the same device. The Python streams
keep running, silent, as the clocks Python keeps each sound's place by; nothing is mixed
in Python.

Sounds are stored at SR and resampled (cached) to each output's rate. Every
playing Voice keeps its own position per output, so the two output devices
run on independent clocks without drift or glitches.

Live speed / pitch (the ⏩ controls): sounds play at `sound_speed` by reading
their data at a fractional rate (like a tape), and a pitch shifter on the sounds
bus corrects the pitch back (`sound_keep_pitch`) and adds `sound_pitch`. The
app's own playback (test recording, cue beeps, the setup tune, previews) is
`fixed`: played at speed 1 and mixed in after the pitch shifter. The live
effects (`sound_fx`: bass, reverb, echo…, the C++ twins of engine.dsp.liveknobs)
come after the pitch. Per-sound effects are baked in ahead of time instead
(engine.dsp.soundfx).
"""
from __future__ import annotations

import collections
import logging
import sys
import threading
import time
import types
import weakref
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import numpy as np

from soundboard.core.diagnostics import debugrun
from soundboard.core.runtime import pollthread
from engine.playback.clock import awake_clock
from engine.mic import directmic
from engine.dsp import liveknobs, volumeline
from engine.playback import mapped
from engine.dsp.howl import HowlGuard
from engine.dsp.sendfx import VoiceLeveler
from engine.playback.enginedevices import EngineDevices
from engine.playback.enginenative import EngineNative, NativeCopy
from engine.playback.enginetakes import EngineTakes
from engine.playback.soundcache import SoundCache
# moved with the cache, still imported from here elsewhere
from engine.playback.soundcache import CACHE_BUDGET, resample  # noqa: F401
from engine.playback.engineparts import (SR, CH, is_fixed, DeviceWorker, START_FADE_S, _hard_start,
                                         peak, AuxSource, Voice)
from engine.playback.reopens import Reopens
# not used here any more, still imported from here elsewhere
from engine.playback.engineparts import (STALL_S, RETRY_S, _holding_devices, close_quietly,  # noqa: F401
                                         FIXED_SIDS, LOOP_XF_S, AA_DB, soft_limit, _AA_CACHE,
                                         loud_boost, I16_SCALE, frames_of, loop_xf)
from engine.dsp.sendfx import Ducker, Limiter, SafetyLimiter, SmartMono  # noqa: F401

# its parts; all they have is reached through this module too (engine.find_device,
# engine.find_device, ...): see _Parts
from engine.playback import devicelist, enginebus, nativeengine
from engine.playback.devicelist import *  # noqa: F403
from engine.playback.enginebus import *  # noqa: F403
from engine.playback.enginebus import EngineBus

log = logging.getLogger(__name__)

JOIN_MIN_S = 0.1     # fade_into(): less than this left isn't worth a fade
JOIN_AHEAD_S = 10.0  # the next song is read in this long before the fade, if it's asleep
JOIN_SHARE = 1 / 3   # ...and it takes at most this much of either song
SWAP_FADE_S = 0.04   # swap(): the crossfade from a playing sound to it with new effects
SEEK_LOOK_S = 1.0    # a debug run: how long after a seek it looks where the sound really is
# a sound on disk longer than this is never copied at another device's rate: it plays
# read at that rate (Voice.step). A 2-hour song's copy took 17 s, 1.2 GB of RAM and
# held the GIL for seconds at a time (the app froze, the audio cut out)
NO_COPY_S = 20 * 60
CALM_S = 3.0      # nothing played this long, mic quiet: the effect's cushion goes
CALM_MIC = 0.02   # the clean mic's peak under this counts as quiet (no word cut)
READ_AHEAD_EVERY_S = 1.0               # how often the minutes ahead of a long sound are asked for
AHEAD_PARK_S = 30.0                    # parked, it looks this often whether its engine is gone

# --------------------------------------------------------------------------- engine

def _sound_of(sid: str) -> str:
    """The sound a voice plays: "ab12:preview", "ab12~fx:preview", "ab12:ring:…" -> "ab12"."""
    return sid.partition(":")[0].partition("~")[0]


class Engine(EngineBus, EngineTakes, EngineDevices, EngineNative, SoundCache):
    def __init__(self):
        # `voices` is an immutable tuple that is *replaced* (never mutated) under
        # `lock`. The audio callbacks read the current tuple without locking, so they
        # can never block on the UI thread (which would be a priority inversion: the
        # audio thread stalls while a lower-priority thread holds the lock).
        self.lock = threading.Lock()
        self.voices: tuple[Voice, ...] = ()
        self._init_cache()
        self._ahead_lock = threading.Lock()
        self._ahead_on = False   # the read-ahead thread is running (_read_ahead)...
        self._ahead_idle = False  # ...parked: nothing on disk plays
        self._ahead_wake = threading.Event()   # wakes it (_follow)

        self.latency = "low"      # sounddevice latency: 'low' or 'high' (safer)
        self.block_s = 0.0        # every stream's block (set_block); 0: the driver's own
        keys: list[str] = ["main", "mon", "mic", "obs"]
        self.names = dict.fromkeys(keys)          # device names for reopening
        self._last_cb = dict.fromkeys(keys, 0.0)  # monotonic time of last callback
        self._last_try = dict.fromkeys(keys, 0.0)   # last (re)open attempt
        self.xruns = dict.fromkeys(keys, 0)       # drop-outs reported by PortAudio
        self.cb_errors = dict.fromkeys(keys, 0)   # exceptions inside a callback
        self._cb_err_base = dict.fromkeys(keys, 0)   # cb_errors when the stream opened
        self._cb_err_seen = dict.fromkeys(keys, 0)   # cb_errors at the last check_streams
        self.stalls = 0                                       # streams reopened by the watchdog
        self.cb_gap_max = dict.fromkeys(keys, 0.0)   # longest wait between callbacks (_note_gaps)
        self._stall_mark: dict[str, float] = {}   # _last_cb right after a stall's reopen
        self._no_block: dict[str, float] = {}     # ...and as it opened, till its first callback
        self._lane_down: dict[str, float] = {}    # since when its native lane has stopped
        # an output whose device another app has to itself -> Windows' default one, which plays
        # in its place till then (enginedevices._look_back)
        self.stand_ins: dict[str, str] = {}
        # outputs that stopped: which opening (its _last_try) Windows was asked about, and which
        # one another app had taken (enginedevices._look_taken)
        self._asked: dict[str, float] = {}
        self._taken: dict[str, float] = {}
        self._fresh: set[str] = set()   # outputs opened that haven't called back yet
        self._gaps_noted = time.monotonic()          # ...since then
        # called (device thread) for a minute songs waited SONG_WAIT_S or more: the app counts it
        self.song_waited: Callable[[], object] = lambda: None
        self._waits_noted = 0    # frames songs waited for their file, already logged
        self._direct_seen = 0.0    # check_direct last ran (monotonic)
        self._direct_grace = 0.0   # ...and the feed's stall clock starts no earlier than this
        self._tick_seen: float | None = None   # the last tick (_note_tick), and what the
        self._tick_awake = 0.0                 # awake clock said then
        self._awake = awake_clock()
        self._held_at = 0.0     # the app last ran again after a hold (the PC slept, or stood
        self._held_why = ""     # still): every stream's stall clock starts no earlier
        # outputs and the mic that stopped, until they play again: (since, lane's word, why,
        # "at-once" or "later": a reopen failed in between, its device name)
        self._gone: dict[str, list] = {}
        # told how many seconds one was gone (and lane, why, back): the window counts it
        self.device_back: Callable[..., object] = lambda seconds, **words: None
        self._stall_dumps = 0      # thread dumps written at stalls (STALL_DUMP_MAX)
        # until when (monotonic) Windows' audio may be restarting for the mic effect's
        # set-up (note_audio_restart): stalls and failed opens are expected then
        self._restart_until = 0.0

        # live settings (read by audio callbacks; plain attribute writes are atomic)
        self.sound_vol = 1.0      # sounds -> others
        self.mic_vol = 1.0        # mic    -> others
        self.mon_vol = 0.7        # everything -> your headphones
        self.obs_vol = 1.0        # everything -> the stream output (OBS)
        self.obs_voice = True     # your mic goes to the stream output too (when sent)
        self.mic_enabled = True   # pass your mic through to the send device
        self.sending = True       # master switch: False sends silence to others
        self.mic_muted = False
        self.monitor_sounds = True
        self.eq_gains: list[float] | None = None   # None = EQ off
        self.eq_target = "voice"                   # 'voice' | 'sounds' | 'all'
        self.dest = None                           # destination.Dest shaping the sounds bus
        self.mic_check = False    # headphones also get your mic (= exactly what others hear)
        self.mon_voice_only = False   # ...but only your (changed) voice: the Voice tab's
        # Test voice: your changed voice in your headphones only, your mic silent for others
        self.voice_test = False
        self._howl: HowlGuard | None = None   # listens for a squeal while mic_check is on
        self.howl_stopped = False  # it squealed: mic_check was switched off (the UI tells)
        self.voice_chain = None   # voicefx.VoiceChain: voice changer / live speech tap on the mic
        # the send stage (engine.dsp.sendfx): what makes the mix survive voice chat
        self.send_mono = True     # phase-aware mono into the send device (every voice chat is mono)
        self.duck_db = 0.0        # lower the sounds this much while you talk (0 = off)
        self.mic_gate = False     # mute your mic while a sound plays (only the sounds go out)
        self.voice_level = False  # keep your voice at one volume (sendfx.VoiceLeveler)
        self._leveler: VoiceLeveler | None = None   # made for the mic's rate, on first use
        self._gate: dict[str, float] = {}   # output -> the mic's current gate gain
        self.limiter_on = True    # hold the send device's peaks at sendfx.CEILING_DB
        self._send: dict[tuple[str, str], Any] = {}   # (out, kind) -> its sendfx stage
        self._quiet: dict[str, int] = {}   # out -> frames of silence on its sounds bus
        self.sound_speed = 1.0        # live playback speed of every sound (0.25..4)
        self.sound_pitch = 0.0        # live pitch of every sound, semitones
        self.sound_keep_pitch = True  # speed changes leave the pitch alone
        self.sound_fx: dict = {}      # live effects on every sound (liveknobs), {} = none
        self._locked: frozenset[str] = frozenset()   # sounds that don't play (lock_sounds)
        self.sound_live: dict[str, tuple] = {}   # sid -> its own liveknobs.Stage (set_sound_live)
        self._fx_gen: dict[str, int] = {}   # bus -> flushes asked for (stop_all, stop_radio)
        # the same live pitch / effects on the radio and on the Apps tab's programs
        # (one setting for all of them): no speed, they're live streams
        self.radio_pitch = 0.0
        self.radio_fx: dict = {}
        self.apps_pitch = 0.0
        self.apps_fx: dict = {}
        # a voice setup from Live controls (soundboard.voices.livesetup): its voice changer
        # live on the sounds (one chain per output), the whole setup where the radio and
        # each captured program come in (one StreamVoice each)
        self.sound_voice: dict = {}   # a VoiceChain spec, {} = none
        self._sound_voice_gen = 0
        self.radio_voice: Any = None   # livesetup.StreamVoice, or None
        self._apps_setup: tuple = (None, None, None, None)   # (setup, AI module, voice, lang)
        self._aux_voice: dict = {}   # aux key -> livesetup.StreamVoice

        self.main_stream = self.mon_stream = self.mic_stream = self.obs_stream = None
        # "straight into my mic" (engine.mic.directmic): what others hear goes into the
        # real mic inside Windows. The board's mic is then the clean mic the effect hands
        # over (never its own sounds coming back), and the send mix runs on its clock.
        self.main_direct = False
        self.direct_mode = directmic.MODE_REPLACE   # the send mix replaces the mic
        self.direct_lead_s = directmic.LEAD_S
        self._cushioned = False   # the mic effect reads CUSHION_S behind (cushion)
        self._calm_since = 0.0    # since the longer buffer was last needed
        self._mic_loud_at = 0.0
        # Setup -> Devices -> Also play on: a copy of what others hear into each of these
        # (set_copy_devices). A new tuple each change: the audio thread reads it once.
        self.copies: tuple[NativeCopy, ...] = ()
        self.copy_names: tuple[str, ...] = ()
        self._copy_try: dict[str, float] = {}
        # cable / copy devices already logged as failing to open: retried every RETRY_S,
        # but warned about once until they open again (a log line every 5 s, on the UI
        # thread, for hours while a cable is missing)
        self._open_warned: dict[str, dict[str, int]] = {}   # tag -> why -> level said at
        self.rates = {"main": SR, "mon": SR, "mic": SR, "obs": SR}
        # the mic device's own rate: rates["mic"] is the mic effect's while its clean
        # mic feeds the board, and goes back to this when that stops
        self._mic_dev_rate = SR
        self.errors: dict[str, str] = {}
        self.whys: dict[str, str] = {}   # output -> why it didn't open (openwhy)
        # the watchdog's reopens run here (check_streams), and so do the window's
        # re-scans: one at a time, never on the UI thread
        self.devices = DeviceWorker()
        self.reopens = Reopens(self.devices)   # (a stuck one never holds up the others)
        self._copies_lock = threading.Lock()   # `copies` changing: two may reopen at once
        self._touched: list[str] = []   # keys the device thread's last reopens touched
        self._touched_lock = threading.Lock()
        self._shut = False   # shutdown() ran: the watchdog never reopens a device again

        # internet radio (Radio tab): decoded by Qt Multimedia on the system clock,
        # which isn't the output devices' clock (up to ~1.5% apart): the native lanes'
        # radio rings track drift and grow their cushion. Its own volume and switches.
        self.radio_vol = 1.0
        self.radio_live = False       # radio -> others
        self.radio_monitor = True     # radio -> your headphones
        self._radio_heard = 0.0
        self.aux: tuple[AuxSource, ...] = ()   # captured programs (Apps tab), see AuxSource

        self.level_main = 0.0
        self.level_mic = 0.0
        self.level_mon = 0.0
        self.level_obs = 0.0
        self.level_radio = 0.0
        # what the radio played lately, chunk by chunk, while the UI wants it (a dancing
        # mascot: TickControl sets a deque here and empties it each tick)
        self.radio_tap: collections.deque | None = None
        # anything playing — sounds, the radio, captured programs — wherever it goes
        # (to others or only to your headphones), without your mic: the logo's cue
        self.level_play = 0.0

        self._rec_buf: list[np.ndarray] | None = None
        self._rec_frames_left = 0
        self._rec_done: tuple[list | np.ndarray, int] | None = None   # see rec_done
        # each mic channel's recent power and the channel found dead, if one is (the mic's
        # way in: nativeengine.mic_in, kept here between blocks)
        self._mic_pow = np.zeros(2, np.float64)
        self._mic_dead_a = np.full(1, -1, np.int32)
        self._mic_pick = np.zeros(nativeengine.MIC_PICK, np.int32)   # (anew at each opening)
        self._mon_fed = False        # the mic fed the headphones' lane last block (mic check)
        # Hear what they hear: the headphones play the send mix itself, as the send lane
        # made it (its RING_SENT), instead of mixing it all over again
        self._sent_want = False      # the headphones' lane reads it (or is about to)
        self._sent_since = 0.0       # since when it's wanted
        self._mic_rec: list[np.ndarray] | None = None          # mic during a test (see _mic)
        # Record a sound: the mic's blocks while set to a list (start_mic_take); the UI
        # thread moves them to disk as they come. Separate from the test's _mic_rec
        self._take: list[np.ndarray] | None = None
        self._take_fx = False        # the take is the mic after the voice changer
        # Record a sound from what's playing: the sounds bus plus the radio, before your
        # mic is added, at the main output's rate (start_play_take)
        self._play_take: list[np.ndarray] | None = None
        self.play_take_out = "main"   # ...taken from this output ("mon": no send device)
        # a copy of every block sent to the send device while set to a list (the voice chat
        # check compares it with what Discord plays back); None = off
        self.main_tap: list[np.ndarray] | None = None
        self._native_init()   # the native playback engine (enginenative)
        if not self._can_play():
            log.error("no native playback engine (%s): sounds, the radio and programs "
                      "won't play", nativeengine.failed())

    def _can_play(self) -> bool:
        """A sound can be heard: the native engine plays them all."""
        return self.native is not None

    # ----------------------------------------------------------------- direct mic
    # (called on the direct-mic stream every block: opening it is in enginedevices.py)
    def _direct_batch_ok(self) -> bool:
        """The mic effect's feed may take the clean mic a few blocks at a time
        (micring.BATCH_S): only while your voice goes nowhere else live. Mic check and
        your voice on the stream output keep a cushion of 15 ms (MIC_RING_S), which a
        30 ms stretch at once runs dry."""
        heard = (self.mic_check or self.voice_test) and self.mon_stream is not None
        streamed = self.obs_voice and self.obs_stream is not None
        return not (heard or streamed)

    def direct_stream(self):
        s = self.main_stream
        return s if self.main_direct and isinstance(s, directmic.DirectMicStream) else None

    def _mic_direct(self, x: np.ndarray, rate: int) -> np.ndarray | None:
        """A block of the clean mic, from the mic effect (its stream's thread). Guarded
        like the device mic's callback (_cb_mic): a failing block is counted and logged
        once, and the feed goes on."""
        try:
            if rate != self.rates["mic"]:
                log.info("mic rate %d -> %d (the mic effect's)", self.rates["mic"], rate)
                self.rates["mic"] = rate
            self._last_cb["mic"] = time.monotonic()
            return self._mic(x, direct=True)
        except Exception as e:  # noqa: BLE001
            self._guard("mic", e)
            return None

    def _mic_direct_stopped(self):
        """The mic effect's clean mic stopped (its stream's thread, under its lock):
        the mic device's blocks come at the device's rate again. Left at the effect's,
        mic check, voice effects and recordings played them at the wrong pitch."""
        rate = self._mic_dev_rate
        if rate != self.rates["mic"]:
            log.info("mic rate %d -> %d (the mic's own)", self.rates["mic"], rate)
            self.rates["mic"] = rate

    # ----------------------------------------------------------------- radio input
    def feed_radio(self, x: np.ndarray):
        """Push a chunk of radio audio ((n, 2) float32 at SR). Called from one thread at
        a time (the radio's decoding thread), like feed_aux."""
        lvl = peak(x)
        self.level_radio = max(lvl * self.radio_vol, self.level_radio)
        sv = self.radio_voice
        if sv is not None:
            x = sv.process(x, SR)
        tap = self.radio_tap
        if tap is not None:
            tap.append(np.array(x, np.float32))   # (a copy: the decoder may reuse x)
        if lvl > 0.003:
            self._radio_heard = time.monotonic()
        self._native_radio(x, (self.main_stream is not None, self.mon_stream is not None,
                               self.obs_stream is not None))

    def radio_on_air(self) -> bool:
        """True while the radio is audibly going out to others."""
        return (self.radio_live and self.radio_vol > 0
                and time.monotonic() - self._radio_heard < 0.5)

    # ----------------------------------------------------------------- cushion
    def _note_mic_peak(self, peak: float):
        # The meter fades at the UI tick rate, which slows down in the background.
        if peak > CALM_MIC:
            self._mic_loud_at = self._last_cb["mic"]

    def _needs_cushion(self) -> bool:
        """The native pump plays pads and native voice effects through UI stalls.
        Only audio Python feeds to the call needs extra time during playback."""
        if not self.sending:
            return False
        if self.radio_on_air() or self.aux_on_air():
            return True
        chain = self.voice_chain
        return (chain is not None and chain.active and not self._nat_voice
                and any("main" in v.data and "main" not in v.done and not v.paused
                        for v in self.voices))

    def cushion(self, on: bool = True):
        """Give Python-fed audio room for a long Qt call on the UI thread."""
        s = self.direct_stream()
        if s is None or on == self._cushioned:
            return
        self._cushioned = on
        self._calm_since = 0.0
        s.set_lead(directmic.CUSHION_S if on else self.direct_lead_s)
        log.info("mic effect lead %.0f ms", s.latency * 1000)

    def _check_cushion(self, now: float):
        """Return to LEAD_S after CALM_S of quiet so the jump skips no words."""
        if self._needs_cushion():
            self.cushion(True)
            self._calm_since = 0.0
        elif self._cushioned:
            if not self._calm_since:
                self._calm_since = now
            elif now - max(self._calm_since, self._mic_loud_at) >= CALM_S:
                self.cushion(False)

    # ----------------------------------------------------------------- aux sources
    def add_aux(self, key) -> AuxSource:
        """A new pushed source (a captured program). Feed it with feed_aux from any
        one thread; remove_aux when done."""
        src = AuxSource(key, self.rates)
        with self.lock:
            self.aux = tuple(a for a in self.aux if a.key != key) + (src,)
        self._aux_setup(key)
        return src

    def remove_aux(self, key):
        with self.lock:
            self.aux = tuple(a for a in self.aux if a.key != key)
        self._native_aux_gone(key)
        sv = self._aux_voice.pop(key, None)
        if sv is not None:
            sv.shutdown()

    def set_sound_voice(self, spec: dict):
        """(UI thread) A voice changer spec live on every sound ({} = none)."""
        self.sound_voice = dict(spec or {})
        self._sound_voice_gen += 1

    def set_apps_setup(self, setup: dict | None, module=None,
                       voice: Callable[[], Any] | None = None, lang=None):
        """(UI thread) A voice setup on every captured program, now and from now on
        (`voice` makes the livesetup.StreamVoice that runs it on one of them, `lang`: its
        language, livesetup.Lang). Raises RuntimeError when an AI voice's or a language's
        helper can't start."""
        self._apps_setup = (setup, module, voice, lang)
        for a in self.aux:
            self._aux_setup(a.key)

    def apps_starting(self) -> str:
        """What a captured program waits for: "ai", "lang" (StreamVoice.starting) or ""."""
        return next((w for sv in list(self._aux_voice.values()) if (w := sv.starting)), "")

    def _aux_setup(self, key):
        setup, module, voice, lang = self._apps_setup
        sv = self._aux_voice.get(key)
        if not setup:
            if sv is not None:
                sv.stop()
            return
        if sv is None:
            sv = self._aux_voice[key] = voice()
        sv.set_setup(setup, module, lang)

    def feed_aux(self, src: AuxSource, x: np.ndarray):
        """Push a chunk ((n, 2) float32 at SR) of a captured program's audio."""
        sv = self._aux_voice.get(src.key)
        if sv is not None:
            x = sv.process(x, SR)
        outs = (self.main_stream is not None, self.mon_stream is not None,
                self.obs_stream is not None)
        x = src.feed(x, *outs)
        self._native_aux(src, x, outs)

    def aux_on_air(self) -> bool:
        """True while any captured program is audibly going out to others."""
        return any(a.on_air() for a in self.aux)

    # ----------------------------------------------------------------- playback
    def play(self, sid: str, data: np.ndarray, gain: float, loop=False, mode="restart",
             preview=False, src_rate: int = SR, start: float = 0.0,
             fade_in: float = 0.0, fade_out: float = 0.0,
             only: str | tuple[str, ...] | None = None,
             line: Sequence | None = None, mon_gain: float | None = None,
             after: tuple[str, float] | None = None) -> Voice | None:
        """mode: 'restart' (stop previous instance), 'overlap', 'toggle' (stop if playing),
        'solo' (stop every other sound, then restart this one), 'toggle-solo' (stop if
        playing, else stop every other sound and play).
        fade_in / fade_out (seconds): a rise from silence at the start; a fall to silence
        when it's stopped and, for a one-shot, over its last fade_out seconds.
        line: a one-shot's volume line (SoundMeta.volume_line, see volumeline) in place
        of those rises and falls; a stop still fades over fade_out. A loop keeps its
        fades. Given with fade_in (swap: a playing one's, going on), that's only its
        crossfade.
        only: 'main' or 'mon' plays on that output alone (the voice chat check); a tuple
        of outputs plays on those ('main', 'obs': others hear it, you don't).
        after: (sid, seconds): that song is this close to its end (fade_into()); it fades
        out over what's left of it while this one fades in."""
        if self._locked and _sound_of(sid) in self._locked:
            log.debug("play %s: not played (its file is being changed)", sid)
            return None
        if data.ndim == 1:   # mono (the mic check's probe): the mix is CH channels wide
            data = np.repeat(data[:, None], CH, axis=1)
        outs = self.active_outputs()
        if only is not None:
            outs &= {only} if isinstance(only, str) else set(only)
        if preview:
            # previews are for your ears only; with no headphone device open they must
            # not fall through to the send device (everyone in the call would hear them)
            outs = {"mon"} if "mon" in outs else set()
        if not outs or not self._can_play():
            log.debug("play %s: not played (outputs %s)", sid, sorted(outs))
            return None   # (no native engine: nothing would be heard; said at start)
        with self.lock:
            old = self._current(after[0]) if after is not None else None
            existing = [v for v in self.voices
                        if v.sid == sid and not v.stopping and v is not old]
            if mode in ("restart", "toggle", "solo", "toggle-solo"):
                for v in existing:
                    v.stopping = True
                    self._native_stop(v)
                if mode in ("toggle", "toggle-solo") and any(v.into is None for v in existing):
                    log.debug("play %s (toggle): stopped %d playing", sid, len(existing))
                    return None
            if mode in ("solo", "toggle-solo"):   # other pads only: not previews, cues,
                # TTS or checks, and not a loop: that's a background (rain, a tavern) the one-shots
                # play over; its own press or Stop ends it
                for v in self.voices:
                    if (v.sid != sid and v is not old and not v.preview
                            and not v.sid.startswith("__")
                            and not is_fixed(v.sid) and not v.loop):
                        v.stopping = True
                        self._native_stop(v)
        rates_used = {o: self.rates[o] for o in outs}
        # this runs on the UI thread (or a hotkey's): resampling a song for a 44.1 kHz
        # device takes up to a second, so a copy that isn't ready yet is made on a
        # thread for next time and this press reads the source at the output's rate
        per_out, step = {}, {}
        for o in outs:
            d = self._cached(sid, data, rates_used[o], src_rate)
            if d is None:
                if not (mapped.is_stream(data) or not self.copy_plays(rates_used[o])
                        or (mapped.is_mapped(data) and len(data) > NO_COPY_S * src_rate)):
                    self._resample_soon(sid, data, rates_used[o], src_rate)
                d, step[o] = data, src_rate / rates_used[o]
            per_out[o] = d
        # what the lanes play it from: one of those, or a 48 kHz copy of its own
        nat_src = self._native_source(sid, data, src_rate, per_out)
        warm = {id(d): d for d in per_out.values()}
        if nat_src is not None:
            warm.setdefault(id(nat_src[0]), nat_src[0])
        # a long sound on disk: its first second is read in first, on a worker (a slow
        # disk froze the window here); past a short wait it starts once that's in
        warming = mapped.warm_soon([(d, int(start * len(d))) for d in warm.values()])
        line = tuple(tuple(p) for p in line) if line and not loop else None
        own_line, rise = line, 0.0
        if old is not None and after is not None:
            secs = after[1] * self._speed_of(self.sound_live.get(sid))   # (of the song itself)
            length = len(data) / src_rate
            if loop:   # (a loop has no line: its fade in is a plain one)
                fade_in = max(fade_in, after[1])
            elif line or fade_in < secs:   # (its own longer fade in is enough)
                line = volumeline.joined(line or volumeline.from_fades(0.0, fade_out), length,
                                         min(secs, length), True)
                fade_in, rise = 0.0, min(secs / length, 1.0)
        if fade_in <= 0 and (start > 0 or _hard_start(data)):
            fade_in = START_FADE_S   # starts mid-waveform: a tiny rise instead of a pop
        v = Voice(sid, per_out, gain, loop, preview=preview, rates=rates_used, line=line,
                  mon_gain=mon_gain,
                  fade_in=max(0.0, float(fade_in)), fade_out=max(0.0, float(fade_out)),
                  fixed=is_fixed(sid), cut_share=self.cut_shares(sid, data, src_rate),
                  step=step, live=None if preview else self.sound_live.get(sid),
                  rise=rise, own_line=own_line)
        v.warm = warming
        if start > 0:
            v.seek(start)
            for o in v.data:     # not shared yet: apply it now, so progress() is right
                v._apply_seek(o)
        if nat_src is not None and self._native_fits(v, *nat_src):
            self._native_start(v, nat_src[0], start, nat_src[1])
        with self.lock:
            # an output closed or reopened at another rate while we resampled: its
            # data is useless, and a voice waiting on it would never finish
            live = self.active_outputs()
            for o in v.data:
                if o not in live or self.rates[o] != rates_used[o]:
                    v.done.add(o)
            if v.finished:
                self._native_stop(v, 0.0)
                log.debug("play %s: its outputs closed meanwhile", sid)
                return None
            self.voices = self.voices + (v,)
            if old is not None:
                self._leave(old, sid)
        if debugrun.ON:
            log.debug("play %s: voice %x mode=%s loop=%s preview=%s start=%.4f frames=%d "
                      "rate=%d outs=%s native=%s warming=%s", sid, id(v), mode, loop, preview,
                      start, len(data), src_rate, sorted(v.data), v.nat, warming is not None)
        if "main" in v.data and self._needs_cushion():
            self.cushion(True)
        if any(mapped.on_disk(d) for d, _ in self._ahead_items(v)):
            self._follow()
        return v

    def _speed_of(self, live: tuple | None) -> float:
        """How fast a sound with this live stage plays now (1: as it is)."""
        return max(self.sound_speed * (live[0] if live is not None else 1.0), 0.01)

    def time_left(self, sid: str) -> float | None:
        """Seconds until `sid` ends by itself, at the speed it plays now. None: it doesn't
        play, is paused, loops, or its sound is still being read in."""
        with self.lock:
            v = self._current(sid)
        if (v is None or v.paused or v.loop or v.preview or v.nat_src is None or v.nat_wait
                or v.seek_to):
            return None
        length = len(v.nat_src) / v.nat_rate
        return (1.0 - v.progress()) * length / self._speed_of(v.live)

    def fade_into(self, sid: str, want: float, data, src_rate: int = SR) -> float:
        """How long `sid`'s fade into `data` lasts if `data` starts now (play's `after`):
        what's left of it, once that's `want` seconds or less, or a third of either song.
        0: not now."""
        left = self.time_left(sid)
        if left is None or not JOIN_MIN_S <= left <= want:
            return 0.0
        with self.lock:
            v = self._current(sid)
        if v is None or v.nat_src is None:
            return 0.0
        whole = min(len(v.nat_src) / v.nat_rate, len(data) / src_rate)
        return left if left <= whole / self._speed_of(v.live) * JOIN_SHARE else 0.0

    def _leave(self, old: Voice, sid: str):
        """(under the lock) `old` fades out over what's left of it: `sid` took over."""
        for w in self.voices:   # one still fading into `old` goes with the new one
            if w.into == old.sid and w is not old:
                w.into = sid
        old.into = sid
        if old.nat_src is None or not len(old.nat_src):
            return
        length = len(old.nat_src) / old.nat_rate
        left = (1.0 - old.progress()) * length
        if not old.line and old.fade_out * self._speed_of(old.live) >= left:
            return   # (its own fade out is under way already)
        old.line = volumeline.joined(old.line, length, left, False)
        self._native_reline(old)

    def _follow(self):
        """Wake the read-ahead thread, starting it the first time. It's kept, parked
        while nothing on disk plays: a press runs on the UI or hotkey thread, and
        Thread.start waits there until the new thread runs (core.pollthread)."""
        with self._ahead_lock:
            self._ahead_wake.set()
            if self._ahead_on:
                return
            self._ahead_on = True
        ref, wake = weakref.ref(self), self._ahead_wake
        pollthread.start(lambda: Engine._read_ahead(ref, wake), "read-ahead")

    @staticmethod
    def _read_ahead(ref: weakref.ref, wake: threading.Event):
        """While sounds on disk play, keep the next mapped.AHEAD_S of each asked for
        (play and seek warm only that much, so a long song's later minutes would
        otherwise be read by the audio thread itself: a cut-out on a slow drive).
        A long sound read from its file (sounds.stream) is told where each voice
        plays it instead: its decoder keeps the seconds ahead of there decoded.
        Parked on `wake` while none play; ends with the engine (gone or shut down).
        Holds neither the engine nor any audio between rounds."""
        asked: dict[tuple[object, int], tuple[int, int]] = {}   # (voice, data) -> frames asked for
        told: dict[tuple[object, int], weakref.ref] = {}   # (voice, stream) -> the stream told
        span = int(mapped.AHEAD_S * SR)
        while True:
            eng = ref()
            if eng is None:
                return
            eng.native_places()   # (where the lanes have them now)
            with eng._ahead_lock:
                if eng._shut:
                    eng._ahead_on = eng._ahead_idle = False
                    Engine._untell(told, set())
                    return
                live = [v for v in eng.voices if not v.finished
                        and any(mapped.on_disk(d) for d, _ in Engine._ahead_items(v))]
                eng._ahead_idle = not live
                if not live:
                    wake.clear()   # (a press's _follow sets it again, under this lock)
            if not live:
                asked.clear()
                Engine._untell(told, set())
                eng = live = None
                wake.wait(AHEAD_PARK_S)   # woken by a press, or a look whether it's gone
                continue
            keys = set()
            for v in live:
                for i, (d, at) in enumerate(Engine._ahead_items(v)):
                    key: tuple[object, int] = (id(v), id(d))
                    if not len(d):
                        continue
                    if mapped.is_stream(d):   # (each output's own place: one may stand still)
                        if key in keys:
                            key = ((id(v), i), id(d))
                        keys.add(key)
                        told[key] = weakref.ref(d)
                        d.want(key[0], int(at) % len(d), v.loop)
                        continue
                    if key in keys:
                        continue
                    if not mapped.is_mapped(d):
                        continue
                    keys.add(key)
                    p = int(at) % len(d)
                    lo, hi = asked.get(key, (-1, -1))
                    if not (lo <= p and hi - p > span // 2):   # behind, past half, or a seek
                        mapped.prefetch(d, p, wrap=v.loop)
                        asked[key] = (p, p + span)
                    # the next few seconds read in here, every round: Windows may have
                    # taken back what the prefetch read (mapped.touch)
                    mapped.touch(d, p, wrap=v.loop)
            asked = {k: asked[k] for k in keys if k in asked}
            Engine._untell(told, keys)
            eng = live = v = d = None   # (let go of them while it sleeps)
            try:
                time.sleep(READ_AHEAD_EVERY_S)
            except OSError:   # Windows' high-resolution timer can fail: a coarser wait
                threading.Event().wait(READ_AHEAD_EVERY_S)

    @staticmethod
    def _ahead_items(v) -> list:
        """(array, frame) for each array `v` is played from: its outputs', and the lanes'
        own when that's another (a 48 kHz sound on disk while every output runs at
        another rate), at the same share of the way through."""
        items = [(d, v.pos.get(o, 0)) for o, d in list(v.data.items())]
        src = v.nat_src
        if src is not None and items and not any(d is src for d, _ in items):
            d0, p0 = items[0]
            items.append((src, p0 / len(d0) * len(src) if len(d0) else 0))
        return items

    @staticmethod
    def _untell(told: dict, keep: set):
        """Streams told about a voice that's gone: forget it (their decoder stops
        reading ahead for it)."""
        for key in [k for k in told if k not in keep]:
            d = told.pop(key)()
            if d is not None:
                d.done(key[0])

    def lock_sounds(self, sids: Iterable[str]):
        """These sounds don't play from now on, nor their previews and alarms: their
        files are being changed. What plays of them stops."""
        self._locked = frozenset(sids)
        for sid in {v.sid for v in self.voices}:
            if _sound_of(sid) in self._locked:
                self.stop(sid)

    def stop(self, sid: str):
        with self.lock:
            n = 0
            for v in self.voices:
                if v.sid == sid or v.into == sid:   # (the song it's fading in from too)
                    v.stopping = True
                    self._native_stop(v, None if v.into is None else SWAP_FADE_S)
                    n += 1
        log.debug("stop %s: %d voice(s)", sid, n)

    def swap(self, sid: str, data: np.ndarray, at=None, loop: bool | None = None) -> bool:
        """The sound playing as `sid` goes on with `data` (it with other effects) from
        the same share of the way through, on the same outputs, paused or not: a quick
        crossfade, not a restart. `at(frac)`: where in `data` to go on from instead,
        for how far through the old one is (a trim moved). `loop`: it loops from now
        on (True) or ends at its end (False); None keeps what it did. False: it isn't
        playing."""
        with self.lock:
            v = self._current(sid)
            if v is None or v.preview:
                return False
            frac, paused, outs = v.progress(), v.paused, tuple(v.data)
            if at is not None:
                frac = at(frac)
            gain, fade_out, line = v.gain, v.fade_out, v.line
            if v.rise and frac >= v.rise:
                line = v.own_line
            rise, own_line = v.rise, v.own_line
            fade_in = SWAP_FADE_S
            if loop and frac < rise and v.nat_src is not None:   # still fading in, and a loop
                fade_in = max(fade_in, (rise - frac) * len(v.nat_src) / v.nat_rate   # has no
                              / self._speed_of(v.live))                              # line
            loop = v.loop if loop is None else loop
            for old in self.voices:
                if old.sid == sid and not old.stopping and old.into is None:
                    old.fade_out = SWAP_FADE_S   # not the sound's own (long) fade-out
        new = self.play(sid, data, gain, loop=loop, only=outs, start=min(frac, 0.999),
                        fade_in=fade_in, fade_out=fade_out, line=line, mon_gain=v.mon_gain)
        if new is None:
            return False
        with self.lock:
            if line is not own_line and not loop:   # (its fade in goes on)
                new.rise, new.own_line = rise, own_line
            new.paused = paused
            if paused:
                self._native_pause(new, True)
        return True

    def set_sound_live(self, sid: str, stage: tuple | None, now: bool = True):
        """`sid` plays with its own live stage (liveknobs.Stage: Edit sound's speed, pitch,
        Live controls stages and boost, heard at once instead of baked in first), None
        for none. It's kept for its next press too. `now`: the copies playing take it
        at once (one taken off fades out: NO_STAGE); else only the next ones, so a
        render that bakes it in can swap in under the old one (Save)."""
        if stage is None:
            self.sound_live.pop(sid, None)
        else:
            self.sound_live[sid] = stage
        if not now:
            return
        with self.lock:
            for v in self.voices:
                if v.sid == sid and not v.preview and not v.stopping:
                    v.live = stage if stage is not None else (
                        liveknobs.NO_STAGE if v.live is not None else None)

    def stop_all(self, keep: str = ""):
        """Stop everything now: the panic button skips the sounds' own fade-outs, and
        the live echo / reverb tails fade out at once too (liveknobs FADE). `keep`: the
        one sid that plays on (Stop all sounds leaves the computer voice's line)."""
        log.debug("stop all: %d voice(s), but %r", len(self.voices), keep)
        with self.lock:
            kept = False
            for v in self.voices:
                if keep and v.sid == keep:
                    kept = kept or not (v.stopping or v.finished)
                    continue
                v.fade_out = 0.0
                v.stopping = True
                if keep:
                    self._native_stop(v, 0.0)
            if self.native is not None and not keep:
                self.native.stop_all(0.0)
            if not kept:   # (the line's own tail is in there too)
                self._flush_fx("sounds")

    def ring_counts(self) -> dict[str, tuple[int, int]]:
        """(times it ran dry, times it skipped ahead) of the native lanes' radio rings (the
        send device's and the headphones') and the send lane's mic ring, for the log."""
        nat = self.native
        out = {"radio": (0, 0), "mic": (0, 0)}
        if nat is None:
            return out
        dry = skip = 0
        for o in ("main", "mon"):
            d, s, _ = nat.ring_stats(nativeengine.LANES[o], nativeengine.RING_RADIO)
            dry, skip = dry + d, skip + s
        out["radio"] = (dry, skip)
        out["mic"] = nat.ring_stats(nativeengine.LANES["main"], nativeengine.RING_MIC)[:2]
        return out

    def stop_radio(self):
        """The radio stopped: what's still queued for it fades out over a few ms
        instead of playing on, and so do its live effects' tails."""
        self._native_radio_end()
        self._flush_fx("radio")

    def _flush_fx(self, bus: str):
        # a count the audio thread compares (_fx): it alone touches the BusFx
        self._fx_gen[bus] = self._fx_gen.get(bus, 0) + 1

    def _current(self, sid: str) -> Voice | None:
        cur = [v for v in self.voices if v.sid == sid and not v.stopping and not v.finished
               and v.into is None]
        return cur[-1] if cur else None

    def set_paused(self, sid: str, paused: bool):
        with self.lock:
            n = 0
            for v in self.voices:
                if (v.sid == sid and v.into is None or v.into == sid) and not v.stopping:
                    v.paused = paused
                    self._native_pause(v, paused)
                    n += 1
        log.debug("%s %s: %d voice(s)", "pause" if paused else "resume", sid, n)

    def seek(self, sid: str, frac: float) -> bool:
        with self.lock:
            v = self._current(sid)
        if v is None:
            if debugrun.ON:
                log.debug("seek %s to %.4f: no voice playing it (playing: %s)", sid, frac,
                          [(x.sid, x.stopping, x.finished) for x in self.voices])
            return False
        for d in {id(d): d for d in v.data.values()}.values():
            if mapped.is_stream(d) and len(d):   # its decoder goes there now, not at the
                d.want(id(v), min(int(frac * len(d)), len(d) - 1), v.loop)   # next look
        # before the audio thread jumps there, on a worker (see play): past a short
        # wait it holds silent until that's in
        warming = mapped.warm_soon([(d, int(frac * len(d)))
                                    for d in {id(d): d for d in v.data.values()}.values()])
        dropped = self._native_dropped(v) if debugrun.ON else None
        with self.lock:
            if warming is not None:
                v.warm = warming
            was = v.progress() if dropped is not None else 0.0
            v.seek(frac)
            lanes = self._native_seek(v, frac)
        if dropped is not None:
            log.debug("seek %s to %.4f: voice %x was at %.4f, frames %s, warming %s, "
                      "native lanes (handle, took it) %s, paused %s", sid, frac, id(v), was,
                      {o: len(d) for o, d in v.data.items()}, warming is not None, lanes,
                      v.paused)
            debugrun.later(SEEK_LOOK_S, self._seek_look, v, frac, dropped)
        return True

    def _seek_look(self, v: Voice, frac: float, dropped: dict):
        """(a debug run, SEEK_LOOK_S after a seek) Where the voice really is: did the
        audio thread take the seek (Voice.seek_took), is it still pending (seek_to), held
        while its sound is read in (warm), or did a native lane drop the command?"""
        w = v.warm
        outs = {}
        for o, d in list(v.data.items()):
            n = len(d)
            p = v.pos.get(o, 0)
            outs[o] = (f"at {p / n if n else 0.0:.4f}", f"pending {v.seek_to.get(o)}",
                       f"took {(v.seek_took or {}).get(o)}", "done" if o in v.done else "live")
        log.debug("seek look %x (asked %.4f %.0f s ago): progress %.4f, per output %s, "
                  "warm %s, native %s wait=%s, lane drops %s -> %s, paused %s stopping %s "
                  "finished %s", id(v), frac, SEEK_LOOK_S, v.progress(), outs,
                  "none" if w is None else ("done" if w.done else "still reading"),
                  dict(v.nat), v.nat_wait, dropped, self._native_dropped(v), v.paused,
                  v.stopping, v.finished)

    def state(self, sid: str) -> tuple[float, bool] | None:
        """(progress 0..1, paused) of the newest live voice for sid, or None."""
        with self.lock:
            v = self._current(sid)
            return (v.progress(), v.paused) if v else None

    def pause_all(self, on: bool | None = None) -> bool:
        """Pause everything playing, or resume if everything is already paused.
        on=True / False pauses / resumes everything instead of flipping. Returns whether
        anything is paused now: with nothing playing, nothing is."""
        with self.lock:
            live = [v for v in self.voices if not v.stopping and not v.finished and not v.preview]
            resume = (bool(live) and all(v.paused for v in live)) if on is None else not on
            for v in live:
                v.paused = not resume
                self._native_pause(v, not resume)
            log.debug("%s all: %d voice(s)", "resume" if resume else "pause", len(live))
            return bool(live) and not resume

    def set_gain(self, sid: str, gain: float, *, mon_gain: float | None = None):
        with self.lock:
            for v in self.voices:
                if v.sid == sid:
                    v.gain = gain
                    if mon_gain is not None:
                        v.mon_gain = mon_gain
                    self._native_regain(v)

    def set_line(self, sid: str, line: Sequence | None):
        """The playing copies of `sid` follow this volume line (SoundMeta.volume_line;
        None or []: the plain fades) from where they are: Edit sound's line, heard while
        it's dragged. A loop keeps its fades, as play() does."""
        line = tuple(tuple(p) for p in line) if line else None
        with self.lock:
            for v in self.voices:
                if v.sid == sid and v.into is None and not v.preview and not v.loop:
                    v.line, v.rise = line, 0.0

    def playing(self) -> dict[str, tuple[float, bool]]:
        """sid -> (progress 0..1, paused) of the newest voice for that sound."""
        res = {}
        self._sweep()   # the UI polls this: a finished preview's audio goes here
        self.native_places()   # (where the lanes have the sounds now)
        with self.lock:
            self.voices = tuple(v for v in self.voices if not v.finished)
            for v in self.voices:
                if v.rise and v.progress() >= v.rise:   # in: its own line from now on
                    v.line, v.rise = v.own_line, 0.0
                if not v.stopping and v.into is None:
                    res[v.sid] = (v.progress(), v.paused)
        return res

    def any_playing(self) -> bool:
        """True while a sound is going out to others."""
        with self.lock:
            # a stopped sound still fading out is still being heard
            return any(not v.silent and not v.preview and not v.paused
                       and not (v.stopping and not v.nat and not any(v.gate.values()))
                       for v in self.voices)

    def quiet(self) -> bool:
        """Nothing is playing: no sound or sample, no captured program, no radio heard
        in the last second (when uigc's deep sweep can pause the UI thread unheard)."""
        return (not any(not v.silent for v in self.voices) and not self.aux
                and time.monotonic() - self._radio_heard > 1.0)


# ---------------------------------------------------------------------- one module

# engine was one module, and the app, the tests and the scripts still use it as one:
# what a part has is read here (engine.<name>, the private names too), and a name set
# here (a test's monkeypatch) is set in every part that has the same thing, so it
# reaches the code that uses it wherever that code now lives.
_PARTS = (devicelist, enginebus)
_UNSET = object()


def __getattr__(name: str) -> Any:
    for part in _PARTS:
        if name in vars(part):
            return vars(part)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _Parts(types.ModuleType):
    def __setattr__(self, name: str, value):
        old = getattr(self, name, _UNSET)
        if old is not _UNSET:
            for part in _PARTS:
                if vars(part).get(name, _UNSET) is old:
                    setattr(part, name, value)
        if name in vars(self) or not any(name in vars(part) for part in _PARTS):
            super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Parts
