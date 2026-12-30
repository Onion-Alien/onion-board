"""The engine's plain parts: the stream resampler (what's pushed to the native engine, to
its rate), the sounds' Voice, the captured programs' AuxSource, the peak rounding, the
device thread, and the small sample helpers.

Moved out of engine.playback.engine as they were; that module still imports every name.
Nothing here opens a device or reads the device list (that's devicelist.py; tests swap
its names in engine). The rings between audio clocks live in the native lanes.
"""
from __future__ import annotations

import ctypes
import functools
import math
import logging
import queue
import sys
import threading
import time
from dataclasses import dataclass, field

import numpy as np
import soxr

from engine.playback.clock import awake_clock
from engine.mic import destination
from engine.playback import mapped
from soundboard.core.diagnostics import debugrun
from soundboard.core.runtime import pollthread

# the engine's logger, as before the move (log lines and filters keep their name)
log = logging.getLogger("engine.playback.engine")

SR = 48000  # library storage rate
CH = 2
I16_SCALE = np.float32(1 / 32767.0)   # int16 sound data -> float
STALL_S = 1.5   # a stream whose callback hasn't run for this long is dead: reopen it
# ...straight into the mic: no driver to wait out there (the board's own feed thread
# calls back every 10-30 ms), and others hear nothing while it's stopped, so it's
# reopened sooner. It has to stay well above the longest healthy wait on a busy, slower
# PC (the log's once-a-minute note, GAP_NOTE_S, says how long that was), or a reopen
# makes a gap of its own.
DIRECT_STALL_S = 0.5
SONG_WAIT_S = 0.1   # songs waited this long for their file in a minute: counted (usage)
GAP_NOTE_S = 0.1   # a stream that waited longer than this for its callback: noted, a minute at most
STALL_DUMP_MAX = 5   # thread dumps written at stalls per run (stream-stall.txt)
RETRY_S = 5.0   # how often to retry a device that failed to open
# after the mic effect's set-up (it restarts Windows' audio), streams stopping and
# devices not opening for this long are what the restart does, not a fault
RESTART_QUIET_S = 30.0
# a sound cut off by its outputs closing (a rescan, a stalled device) waits this long
# for one to reopen before it counts as finished (a slow driver can take seconds)
CUT_KEEP_S = 30.0
# What each Audio buffering choice asks PortAudio for, for the mic (the outputs are their
# lanes'): what's queued there is your voice's delay, so it stays short
MIC_BUFFER = {"low": "low", "high": 0.04}
# Lite mode's audio block (Engine.set_block): every stream calls back every 20 ms
# instead of the driver's 10, so the audio callbacks run half as often. Each call
# costs about the same at either size (it's mostly Python's per-call overhead), so
# that's most of what they cost with nothing playing. Your voice goes out ~20 ms later
# (the bigger block, and the mic rings' bigger cushion below).
LITE_BLOCK_S = 0.02
# ...and the mic rings at that block: their fill steps a whole block at a time, so they
# need a bigger cushion (at 15 or 20 ms a mic clock 0.2% off ran them dry now and
# then), a higher ceiling (at 80 ms a fast one skipped ahead before tracking started)
# and a longer clock fit (the step is twice the noise in it). (cushion, ceiling) s:
MIC_RING_S, MIC_RING_BIG_S = (0.015, 0.08), (0.025, 0.1)
# Hear what they hear (ring_sent): filled by _main, which with Straight into my mic runs
# on the mic effect's clock after voice effects, where clean mic blocks can arrive two at
# a time (~20 ms jitter). A fixed 15 ms cushion ran dry repeatedly; start at 25 ms and
# grow up to 60 ms on underrun (40 -> 80 ms in lite mode). (cushion, ceiling, grow_to) s:
SENT_RING_S, SENT_RING_BIG_S = (0.025, 0.14, 0.06), (0.04, 0.18, 0.08)
# the app's own playback: the test recording, cue beeps, the setup wizard's tune, the
# Pong game's sounds (ui/bun/games/bunpong.py), the mic check's probe (mic/micprobe.py: a
# pitch change would hide it). With
# previews ("<sid>:preview", "<sid>~fx:preview") they ignore the live speed / pitch
FIXED_SIDS = frozenset({"__test__", "__cue__", "__setup__", "__check__", "__pong__",
                        "__probe__"})


def is_fixed(sid: str) -> bool:
    """True for voices the live speed / pitch must leave alone (see FIXED_SIDS)."""
    return sid in FIXED_SIDS or sid.endswith(":preview")


SLOW_WORK_S = 2.0   # a device job this long is logged


def slow_word(took: float) -> str:
    """How long a slow device job took, as a report says it."""
    return "under-5s" if took < 5 else "5-15s" if took < 15 else "15s-plus"


class DeviceWorker:
    """The one thread that does slow device work: closing, opening and re-scanning
    streams, asking Windows for its devices. A driver can take seconds to answer when
    a headset is unplugged, Bluetooth drops or the PC wakes from sleep, and on the UI
    thread that froze the window. Here it only holds up this thread.

    One recovery at a time: claim() first (False: one is running, try again on the
    next check), then run() its steps; whoever claimed calls release() when the last
    step is done. A step that hangs keeps the claim, so nothing piles up behind it.

    The thread stays for good once started. It used to end after 30 s without work and
    the next check (on the UI thread, about once a second) started a new one: starting
    a thread waits for it to run, and on a busy PC short of memory that held the window
    for seconds (freeze reports in run(), `threading.wait`)."""

    def __init__(self, name: str = "devices"):
        self.name = name
        self._q: queue.SimpleQueue = queue.SimpleQueue()   # (fn, done), None: end
        self._lock = threading.Lock()
        self._thread: pollthread.Started | None = None
        self._idle = threading.Event()
        self._idle.set()
        # the other devices opened beside this job's stuck one (reopens.Reopens.each)
        self.overtaken = False

    @property
    def busy(self) -> bool:
        return not self._idle.is_set()

    def claim(self) -> bool:
        with self._lock:
            if not self._idle.is_set():
                return False
            self._idle.clear()
            return True

    def release(self):
        self._idle.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Until nothing is claimed (tests, and quitting). False: still busy."""
        return self._idle.wait(timeout)

    def run(self, fn, done=None, what: str = "other"):
        """Call fn() on the device thread, then done(its result) there too (None if it
        raised). The caller holds the claim (a job that touches no device needs none).
        `what`: the job, for a slow one's report (one of usagelog's EXTRA words; "": none,
        it waits for another thread's)."""
        with self._lock:
            self._q.put((fn, done, what))
        self._ensure()

    def _ensure(self):
        try:
            with self._lock:
                if self._thread is None:   # (started without waiting for it: pollthread.start)
                    self._thread = pollthread.start(self._loop, self.name)
        except RuntimeError as e:   # no memory for a thread: the job stays queued
            pollthread.refused(e, self.name, self._ensure)

    def stop(self):
        """The thread ends after the jobs handed over so far (without waiting for it).
        The app never needs it, its one engine lasts as long as it does: the tests
        make hundreds."""
        with self._lock:
            self._q.put(None)

    def _loop(self):
        if sys.platform == "win32":
            # for all of this thread's life. Without it PortAudio opens a stream here and
            # then can't start it, so the first change after launch fell back to a re-scan
            # that stopped every stream for over a second.
            ctypes.windll.ole32.CoInitializeEx(None, 0)   # COINIT_MULTITHREADED
        awake = awake_clock()
        while True:
            job = self._q.get()
            if job is None:
                return
            fn, done, what = job
            t0 = awake()   # (time asleep isn't the driver's: it said 3,000 s after a night)
            result = None
            self.overtaken = False
            try:
                result = fn()
            except Exception:  # noqa: BLE001 - the next recovery must still be able to run
                log.exception("device work failed")
            took = awake() - t0
            if took > SLOW_WORK_S and what:
                # (a stopped stream opened again: a device just unplugged or starting up takes
                # a few seconds, and only this thread waits for it)
                usual = what == "reopen" and took < 5
                log.log(logging.INFO if usual else logging.WARNING,
                        "device work took %.1fs (a slow driver?): %s", took, what,
                        extra={"work": what, "took": slow_word(took),
                               **({"others": "playing"} if self.overtaken else {})})
            if done is not None:
                try:
                    done(result)
                except Exception:  # noqa: BLE001
                    log.exception("device work's hand-back failed")
                    self.release()


# Held while streams are opened or closed and while PortAudio is re-scanned (torn down
# and started again), which happen on the device thread (DeviceWorker). The device
# lists (engine.list_devices...) never wait for it: during a re-scan PortAudio's list
# is being freed, so they answer from the last list they read instead.
DEVICES = threading.RLock()


def _holding_devices(fn):
    """Engine methods that open or close streams hold DEVICES, so two threads never
    do it at the same time. Call them on the device thread (DeviceWorker; a device
    picked in the window goes through DeviceControl._device_job), not the UI thread: a
    recovery stuck holding DEVICES there would freeze the window."""
    @functools.wraps(fn)
    def run(*a, **k):
        with DEVICES:
            return fn(*a, **k)
    return run


def close_quietly(s, what):
    try:
        s.close()
    except Exception:  # noqa: BLE001
        log.debug("closing %s raised", what, exc_info=True)

# --------------------------------------------------------------------------- helpers

# A loop's end is crossfaded into its start over this long, so a loop not cut at a zero
# crossing doesn't tick on every pass. After the first pass it plays [xf, n): the
# blended end leads straight on from the start's xf-th frame, no gap and no jump.
LOOP_XF_S = 0.005


def loop_xf(n: int, rate: int) -> int:
    """The loop crossfade, in frames, for a sound of n frames (0: too short for one)."""
    xf = int(LOOP_XF_S * rate)
    return xf if n > 4 * xf else 0


def frames_of(data, a: int, b: int) -> np.ndarray:
    """Frames a..b of a sound (0 <= a <= b <= len): a slice of an array, or what a
    long sound playing from its file (sounds.stream.Streamed) has decoded there, never
    waiting for the rest. The audio thread reads every sound through this or span."""
    if type(data) is np.ndarray:
        return data[a:b]
    return data.frames(a, b)


def _span_stream(data, k0: int, k1: int, loop: bool, xf: int) -> np.ndarray:
    """span() of a Streamed: the same frames, read a run at a time (frames() reads
    only what's decoded; a gather across the whole sound would copy all of it)."""
    n = len(data)
    if not loop:
        return data.frames(k0, k1)   # (silence outside the sound)
    head = n - xf
    if 0 <= k0 and k1 <= head:
        return data.frames(k0, k1)
    k = np.arange(k0, k1)
    r = np.where(k < xf, k, xf + (k - xf) % head)
    out = np.empty((k1 - k0, 2), np.float32)
    cut = np.flatnonzero(np.diff(r) != 1) + 1   # where the read jumps (a wrap)
    for a, b in zip(np.r_[0, cut], np.r_[cut, len(r)]):
        lo = int(r[a])
        out[a:b] = data.frames(lo, lo + int(b - a))
    if xf:
        m = r >= head
        if m.any():
            blend = r[m] - head   # the start's frames the end fades into (a run of them)
            lo = int(blend.min())
            src = data.frames(lo, int(blend.max()) + 1)[blend - lo]
            a_ = ((r[m] - head) / xf).astype(np.float32)[:, None]
            out[m] += (src - out[m]) * a_
    out[k < 0] = 0
    return out


def span(data: np.ndarray, k0: int, k1: int, loop: bool, xf: int = 0) -> np.ndarray:
    """Frames k0..k1 of `data` as float32 (not scaled), counted along the sound as it
    plays: a one-shot is silent before its start and after its end; a loop wraps, with
    its end crossfaded into its start over `xf` frames (see LOOP_XF_S)."""
    if type(data) is not np.ndarray:
        return _span_stream(data, k0, k1, loop, xf)
    n = len(data)
    if not loop:
        out = np.zeros((k1 - k0,) + data.shape[1:], np.float32)
        a, b = max(k0, 0), min(k1, n)
        if a < b:
            out[a - k0:b - k0] = data[a:b]
        return out
    head = n - xf   # where the blend into the start begins
    if 0 <= k0 and k1 <= head:
        return data[k0:k1].astype(np.float32)
    k = np.arange(k0, k1)
    r = np.where(k < xf, k, xf + (k - xf) % head)
    out = data[np.maximum(r, 0)].astype(np.float32)
    if xf:
        m = r >= head
        if m.any():
            a = ((r[m] - head) / xf).astype(np.float32)[:, None]
            out[m] += (data[r[m] - head].astype(np.float32) - out[m]) * a
    out[k < 0] = 0
    return out


# Speeding a sound up reads it faster than it was made: anything above the output's
# Nyquist / speed would fold back down as metallic hash (cymbals, "s" sounds). A
# windowed-sinc lowpass takes it out first. Linear phase, centred: no delay, and
# stateless, so seeks, loops and speed changes need nothing special.
AA_DB = 70.0


def _aa_taps(speed: float) -> np.ndarray:
    """Lowpass for reading at `speed` (> 1): flat to 0.4 / speed (19 kHz heard at
    48 kHz), AA_DB down from 0.6 / speed (what would fold back under ~19 kHz)."""
    key = round(speed, 3)
    h = _AA_CACHE.get(key)
    if h is None:
        width = 0.2 / key                                  # cycles per source frame
        beta = 0.1102 * (AA_DB - 8.7)
        taps = int(np.ceil((AA_DB - 8) / (2.285 * 2 * np.pi * width))) | 1
        t = np.arange(taps) - taps // 2
        h = (np.sinc(t / key) / key * np.kaiser(taps, beta)).astype(np.float32)
        h /= h.sum()
        if len(_AA_CACHE) > 64:
            _AA_CACHE.clear()
        _AA_CACHE[key] = h
    return h


_AA_CACHE: dict[float, np.ndarray] = {}

# A sound that starts away from zero (a clip trimmed mid-waveform, a start position
# part-way in) would jump from silence to that level: a pop. It rises over this instead,
# too short to soften a drum hit.
START_FADE_S = 0.002


def _hard_start(data: np.ndarray) -> bool:
    """True if `data` begins far enough from zero to pop (about -34 dBFS)."""
    if not len(data):
        return False
    if type(data) is not np.ndarray:   # a stream: its first frame if it's decoded (never waits)
        return bool(np.max(np.abs(frames_of(data, 0, 1))) > 0.02)
    lim = 650 if data.dtype == np.int16 else 0.02
    return bool(np.max(np.abs(data[0].astype(np.float32))) > lim)


class StreamResampler:
    """Chunk-by-chunk resampler for live mic audio (identity when rates match)."""

    def __init__(self, src: int, dst: int):
        self.same = src == dst
        self.src, self.dst = src, dst
        self.rs = None if self.same else soxr.ResampleStream(src, dst, CH, dtype="float32",
                                                              quality="HQ")
        self.fed = self.made = 0   # frames in (at src) and out (at dst) so far

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self.same:
            return x
        assert self.rs is not None   # made unless the rates match
        y = self.rs.resample_chunk(x)
        self.fed += len(x)
        self.made += len(y)
        return y

    def held(self) -> float:
        """Frames (at dst) it has taken in but not given out yet: its delay."""
        return 0.0 if self.same else max(0.0, self.fed * self.dst / self.src - self.made)


def soft_limit(x: np.ndarray, knee: float = 0.89) -> np.ndarray:
    """Transparent below the knee, smoothly saturates above so nothing hard-clips."""
    a = np.abs(x)
    m = a > knee
    if m.any():
        head = 1.0 - knee
        x[m] = np.sign(x[m]) * (knee + head * np.tanh((a[m] - knee) / head))
    return x


def loud_boost(x: np.ndarray, vol: float, ceiling: float = 1.0) -> np.ndarray:
    """A volume over 100 %: the extra comes from rounding the peaks off (soft_limit,
    scaled to the `ceiling` of the limiter that follows), so a song gets louder. The
    limiter alone turned the whole song down at each peak: 300 % and 1000 % came out
    the same. At 100 % and below the path stays clean (in place)."""
    if vol <= 1.0:
        return x
    if ceiling == 1.0:
        return soft_limit(x)
    c = np.float32(ceiling)
    x /= c
    soft_limit(x)
    x *= c
    return x


def peak(x: np.ndarray) -> float:
    return float(np.abs(x).max()) if len(x) else 0.0


def finite(x: np.ndarray) -> np.ndarray:
    """`x` with any NaN / Inf sample made silent (in place). One such sample would stay
    in the send chain's filters for good: the call would hear nothing until a restart."""
    finite_peak(x)
    return x


def finite_peak(x: np.ndarray) -> float:
    """finite(x), then peak(x): one pass over |x| for both, unless it had to clean."""
    if not len(x):
        return 0.0
    pk = float(np.abs(x).max())
    if not math.isfinite(pk):
        np.nan_to_num(x, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
        pk = peak(x)
    return pk


def is_xrun(status) -> bool:
    """True if a callback status reports a real drop-out (not just output priming)."""
    if not status:
        return False
    return bool(status.output_underflow or status.output_overflow
                or status.input_underflow or status.input_overflow)


# --------------------------------------------------------------------------- voices

class AuxSource:
    """A pushed 48 kHz stereo source with its volume and switches: one per program
    captured by the Apps tab. Pushed from the capture's own thread into the native
    lanes' rings (enginenative._native_aux). Comes and goes at runtime: Engine.aux is
    a tuple replaced under the lock, like the voices."""

    MAKEUP_WINDOW_S = 4.0   # how much of its recent audio the make-up is measured on
    MAKEUP_EVERY_S = 2.0    # ...and how often

    def __init__(self, key, rates: dict | None = None):
        self.key = key
        self.vol = 1.0
        self.live = True        # -> others (the whole point of capturing a program)
        self.stream = True      # -> the stream output (Apps tab: Call + stream / Stream only)
        self.monitor = False    # -> your headphones (the program already plays there)
        self.level = 0.0
        self._heard = 0.0
        # the power each destination low cut takes from it (destination.cut_shares),
        # measured on its last few seconds now and then: its make-up gain, as a
        # sound's (Voice.makeup), so a bass-heavy song isn't quieter sent this way
        self.cut_share: dict = {}
        self._hist = np.zeros((int(SR * self.MAKEUP_WINDOW_S), CH), np.float32)
        self._hist_w = self._hist_n = self._since = 0
        self._gain: dict = {}   # out -> the make-up gain it's gliding at

    def feed(self, x: np.ndarray, main: bool, mon: bool, obs: bool = False) -> np.ndarray:
        """(the capture's thread) Its meter and make-up measure; `x` as the lanes get it
        (a broken block made silent)."""
        lvl = peak(x)
        if not np.isfinite(lvl):   # a program's capture can hand over a broken block
            x = finite(np.array(x, dtype=np.float32))
            lvl = peak(x)
        self.level = max(lvl * self.vol, self.level)
        if lvl > 0.003:
            self._heard = time.monotonic()
        if main:
            self._measure(x)
        return x

    def on_air(self) -> bool:
        return self.live and self.vol > 0 and time.monotonic() - self._heard < 0.5

    def _measure(self, x: np.ndarray):
        """Keep its recent audio and, every MAKEUP_EVERY_S, re-measure cut_share
        (capture thread: a few ms, never on an audio callback)."""
        h, n = self._hist, len(x)
        if n >= len(h):
            x, n = x[-len(h):], len(h)
        end = self._hist_w + n
        if end <= len(h):
            h[self._hist_w:end] = x
        else:
            k = len(h) - self._hist_w
            h[self._hist_w:] = x[:k]
            h[:n - k] = x[k:]
        self._hist_w = end % len(h)
        self._hist_n = min(self._hist_n + n, len(h))
        self._since += n
        if self._since < SR * self.MAKEUP_EVERY_S or self._hist_n < SR:
            return
        self._since = 0
        # the last _hist_n frames, read from the ring in place (np.roll copied all
        # 1.5 MB of it every time)
        new = destination.cut_shares(h, SR, at=(self._hist_w - self._hist_n) % len(h),
                                     length=self._hist_n)
        if new:   # silence measures nothing: keep what it had
            old = self.cut_share
            self.cut_share = {c: 0.5 * old.get(c, v) + 0.5 * v for c, v in new.items()}

    def gain(self, out: str, lowcut: int) -> float:
        """Its volume times the make-up for `lowcut` (0: none), gliding to a new
        value over a few blocks so a re-measure never steps (audio callback)."""
        want = self.vol * (destination.makeup(self.cut_share.get(lowcut, 0.0)) if lowcut else 1.0)
        g = self._gain.get(out, want)
        g += (want - g) * 0.1
        self._gain[out] = g
        return g


@dataclass(eq=False)
class Voice:
    sid: str
    data: dict                 # out -> (n, 2) int16 or float32 at that output's rate
    gain: float
    loop: bool
    preview: bool = False
    pos: dict = field(default_factory=dict)
    done: set = field(default_factory=set)
    stopping: bool = False
    paused: bool = False
    gate: dict = field(default_factory=dict)   # out -> current fade gain (0..1)
    started: float = field(default_factory=time.monotonic)
    fade_in: float = 0.0       # seconds: rises from silence when it starts
    fade_out: float = 0.0      # seconds: falls to silence when stopped, and before its end
    fading: set = field(default_factory=set)   # outs still on their way up from the start
    # a one-shot's volume line instead of its fades (SoundMeta.volume_line, see
    # volumeline), read by where it is; None: the plain fades
    line: tuple | None = None
    # out -> requested position (0..1). seek() only posts it; the audio callback
    # applies it at the start of its next block, since it writes `pos` and `gate`
    # back at the end of every block and would otherwise undo a seek made meanwhile
    seek_to: dict = field(default_factory=dict)
    # a debug run only (debugrun.ON): out -> the last seek the audio thread took there,
    # (frac, how many it has taken), for Engine's look a second after a seek
    seek_took: dict | None = None
    rates: dict = field(default_factory=dict)   # out -> the rate its data was made at
    fixed: bool = False        # the app's own playback: no live speed / pitch (is_fixed)
    # power share each destination low cut takes from this sound (destination.cut_shares):
    # its make-up gain while a mode with that cut is on
    cut_share: dict = field(default_factory=dict)
    # out -> source frames per output frame: 1 when `data` was made at that output's
    # rate; otherwise the source is read at this rate (the resampled copy wasn't
    # ready when it started, and playing must never wait for one: see Engine.play)
    step: dict = field(default_factory=dict)
    # outs whose stream closed under it mid-play (a rescan, a stalled device): done
    # there for now, but a reopen at the same rate resumes it from its own position
    cut: set = field(default_factory=set)
    cut_at: float = 0.0        # when an output was last cut (see CUT_KEEP_S)
    # out -> the gain its last block ended at (_render glides from there to a new one)
    gnow: dict = field(default_factory=dict)
    # Edit sound's changes heard at once (a liveknobs.Stage, Engine.set_sound_live; None:
    # none): its speed multiplies the live speed, the rest runs per output in `stage`
    # (out -> obengine.cpp's Staged). `ring`: out -> frames played on past its end, while
    # its echo / reverb dies away
    live: tuple | None = None
    stage: dict = field(default_factory=dict)
    ring: dict = field(default_factory=dict)
    # a mapped.Warming still reading its sound in from disk (Engine.play / seek): held
    # silent where it is until that's done, so the audio thread never waits on the disk
    warm: mapped.Warming | None = None
    # the native playback engine's lanes playing it too (enginenative): out -> its handle
    # there, and the lane's epoch it was started in (a reopened lane has none of it);
    # nat_src: the array they play, at nat_rate (48 kHz, or a step below it); nat_wait:
    # held paused there until `warm` is done
    nat: dict = field(default_factory=dict)
    nat_epoch: dict = field(default_factory=dict)
    nat_src: np.ndarray | None = None
    nat_rate: int = 48000
    mon_gain: float | None = None  # None shares the send gain
    nat_wait: bool = False
    nat_line: dict = field(default_factory=dict)   # out -> the volume line its lane has
    # a fade from one song into the next (Engine.play's `after`). The one ending: the sid
    # that took over; it plays its last seconds out, counts as stopped, and pauses and stops
    # with that one. The one coming in: how far through its rise ends (0: none, or over),
    # and the line it has after that
    into: str | None = None
    rise: float = 0.0
    own_line: tuple | None = None
    nat_refused: dict = field(default_factory=dict)   # out -> when its lane first refused it

    def __post_init__(self):
        self.pos = {o: 0 for o in self.data}
        start = 0.0 if self.fade_in > 0 else 1.0
        self.gate = {o: start for o in self.data}
        self.fading = set(self.data) if self.fade_in > 0 else set()

    @property
    def outs(self) -> set:
        return set(self.data)

    def makeup(self, lowcut: int) -> float:
        """The gain that gives this sound back what `lowcut` takes from it."""
        return destination.makeup(self.cut_share.get(lowcut, 0.0))

    @property
    def silent(self) -> bool:
        """No output plays it now (a cut one may still resume: see finished)."""
        return self.done >= self.outs

    @property
    def finished(self) -> bool:
        # cut off everywhere by a rescan isn't finished: the UI's poll would drop it
        # before the outputs reopen, and nothing would be left to resume
        return self.silent and (
            not self.cut or self.stopping or time.monotonic() - self.cut_at > CUT_KEEP_S)

    def seek(self, frac: float):
        """Ask for a new position (applied by the audio callback: see seek_to)."""
        frac = min(max(frac, 0.0), 0.999)
        self.seek_to = {o: frac for o in self.data}   # one atomic swap

    def _apply_seek(self, out: str):
        """Audio thread (or before the voice is shared): take a pending seek."""
        frac = self.seek_to.pop(out, None)
        if frac is not None:
            self.pos[out] = int(frac * len(self.data[out]))
            self.gate[out] = 0.0   # fade in from the new spot (no click)
            if debugrun.ON:   # a note only: the audio thread never logs
                took = self.seek_took if self.seek_took is not None else {}
                took[out] = (frac, took.get(out, (0.0, 0))[1] + 1)
                self.seek_took = took

    def progress(self) -> float:
        # an output that's done stops moving (and never takes its seek): read a live one
        live = [o for o in self.data if o not in self.done]
        for o in live + [o for o in self.data if o in self.done]:
            d = self.data[o]
            if len(d):
                frac = self.seek_to.get(o)   # a seek the callback hasn't taken yet
                if frac is not None:
                    return frac
                p = self.pos[o]   # (a one-shot's echo tail goes on at its end)
                return (p % len(d) if self.loop else min(p, len(d))) / len(d)
        return 1.0
