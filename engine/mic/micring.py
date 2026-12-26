"""The mic effect's ring: the shared file the board writes what others hear into and
the effect publishes the clean mic through (its layout is in directmic.py's
docstring), and DirectMicStream, the send output that runs on the mic's clock."""
from __future__ import annotations

import ctypes
import mmap
import os
import struct
import sys
import threading
import time
from typing import TYPE_CHECKING
from pathlib import Path

if TYPE_CHECKING:
    import numpy as np
else:
    try:
        import numpy as np
    except ImportError:   # the mic helper (engine/mic/michelper.py) ships without numpy:
        np = None         # it only runs the admin part, which never needs it

from soundboard.i18n import _
from engine.mic.micbase import log, ring_path


RATE = 48000
CAPACITY = 1 << 16          # ~1.4 s at 48 kHz
MIC_CAPACITY = 1 << 15      # ~0.7 s of clean mic
HEADER = 4096
SLOT_OFFSET, SLOTS = 256, 16
FILE_BYTES = HEADER + CAPACITY * 4 + MIC_CAPACITY * 8
MAGIC = 0x434D424F
VERSION = 2
MODE_ADD, MODE_REPLACE = 0, 1
LEAD_S = 0.03               # how far behind the board the effect reads (its added delay).
                            # It calls the board late unless two blocks wait when it reads.
                            # Mic blocks can come two at a time, so three: at 20 ms it was
                            # late, stepped up to 30, stepped back after 2 s of silence, and
                            # was late again, about once a second with nothing playing,
                            # and each one put the raw mic where the board sent silence
CUSHION_S = 0.11            # ...while something plays (the effect takes 0.12 at most): see
                            # Engine.cushion
BLOCK = 480                 # frames rendered per engine call (10 ms)
ALIVE_MS = 250              # effect heard from this recently: it's running
MIC_RATES = (8000, 384000)  # the clean mic's rates taken: the ring is shared, anything else
                            # in it is some other process's doing
MIC_LIVE_MS = 150           # the clean mic arrived this recently: the board runs on it
AHEAD_MS = 50               # a tick this far ahead of our clock is still fresh: the effect
                            # wrote it just after we read ours
POLL_S = 0.002              # how often the feed looks while a block is due (or overdue)
NAT_WAIT_S = 0.08           # with the native pump: the longest wait for its next block (or,
                            # quiet, its checks only: under GAP_NOTE_S and SENT_STALE_S)
EARLY_S = 0.002             # the feed itself takes the mic: it looks again this long before
                            # the next block is due (blocks come a bit early now and then)
BLOCK_S = BLOCK / RATE
MIC_NOTHING = 1e-8          # a mic peak under this is no sound: less than one 24-bit step. A mic
                            # muted in Windows, or at 0% there, comes as about 1e-10, not zeros
MIC_NEW_S = 1.0             # the clean mic gone this long (Windows' audio restarted): whether
                            # sound came from it is asked again
OTHER_BOARD_MS = 1000       # another board wrote this recently: it's still running
BATCH_S = 0.03              # with the cushion on, the clean mic is taken this much at a
                            # time, not every block: the effect reads CUSHION_S behind, so
                            # others hear no extra delay, and the board does a third of the
                            # Python calls per second. Each one is a point where a busy UI
                            # thread takes Python's lock (for a whole Qt call); every 10 ms,
                            # with everything on, a slower PC fell behind and the effect ran
                            # dry. (Batched work is cheaper too: a sound block of 30 ms costs
                            # about half per ms of one of 10.)
RENDER_MAX = 4 * BLOCK      # most frames rendered in one engine call (a batch)
SKIP_LOOK_S = 5.0           # how often the feed asks the native pump what it passed over
SKIP_SAID_S = 0.03          # ...and more than this of the mic is said in the log (less is
                            # the first block or two when the mic comes back)
NATIVE_RETRY_S = 1.0       # the native pump wouldn't start: not tried again for this long
BATCH_REST_S = 3.0          # the effect said the board was late: each block as it comes for
                            # this long. A batch uses 20 ms of the cushion, and while the UI
                            # thread is busy for 100 ms at a time (tab switches) the board
                            # needs all of it: batching through those, the effect ran dry
                            # more often, not less

if np is not None:
    HEAD = np.dtype({
        "names": ["magic", "version", "rate", "capacity", "write_pos", "board_tick", "enabled",
                  "mode", "gain", "mic_gain", "mic_capacity", "publisher", "mic_write_pos",
                  "mic_rate", "lead", "mic_tick", "effect_version", "board_pid", "sync_seq",
                  "sync_wp", "sync_mic", "only_mic"],
        "formats": ["<u4", "<u4", "<u4", "<u4", "<u8", "<u8", "<u4", "<u4", "<f4", "<f4", "<u4",
                    "<i4", "<u8", "<u4", "<u4", "<u8", "<u4", "<u4", "<u4", "<u8", "<u8", "<u4"],
        "offsets": [0, 4, 8, 12, 16, 24, 32, 36, 40, 44, 48, 52, 56, 64, 68, 72, 80, 84, 88, 96,
                    104, 112],
        "itemsize": SLOT_OFFSET})
    SLOT = np.dtype({
        "names": ["owner", "rate", "channels", "flags", "tick", "read_pos", "lead", "underruns",
                  "blocks"],
        "formats": ["<i4", "<u4", "<u4", "<u4", "<u8", "<u8", "<u4", "<u4", "<u8"],
        "offsets": [0, 4, 8, 12, 16, 24, 32, 36, 40],
        "itemsize": 64})
SLOT_REPLACING, SLOT_PUBLISHING = 1, 2


# ---------------------------------------------------------------------- the ring

if sys.platform == "win32":
    _GetTickCount64 = ctypes.windll.kernel32.GetTickCount64
    # without this ctypes reads the answer as a signed 32-bit int: negative after 24.8 days
    # of uptime, so the ring's u64 tick can't be written and the mic effect never opens
    _GetTickCount64.restype = ctypes.c_uint64
    _GetTickCount64.argtypes = []


def mic_hash(guid: str | None) -> int:
    """The ring's only_mic for the mic with endpoint GUID `guid` (obmic.cpp micHash:
    FNV-1a over its lower-case text, never 0); 0 for none: every mic with the effect."""
    if not guid:
        return 0
    h = 2166136261
    for c in guid.lower():
        h = ((h ^ (ord(c) & 0xFFFF)) * 16777619) & 0xFFFFFFFF
    return h or 1


def _rate_ok(rate: int) -> bool:
    return MIC_RATES[0] <= rate <= MIC_RATES[1]


def _tick() -> int:
    return int(_GetTickCount64()) if sys.platform == "win32" else int(time.monotonic() * 1000)


def _recent(age, within: int):
    """A tick `age` ms old is fresh. The ring file outlives a restart and the tick starts
    again from 0 at boot, so a tick written before it is ahead of the clock (a negative
    age): stale, never running (a dead effect read as running after every restart).
    Works on numpy arrays too."""
    return (age > -AHEAD_MS) & (age < within)


def new_ring_bytes() -> bytes:
    """A fresh ring file: header filled in, board off, no samples. (struct, not HEAD:
    the admin step makes it in the mic helper too, which has no numpy.)"""
    out = bytearray(FILE_BYTES)
    struct.pack_into("<4I", out, 0, MAGIC, VERSION, RATE, CAPACITY)   # magic .. capacity
    struct.pack_into("<I2fI", out, 36, MODE_REPLACE, 1.0, 1.0, MIC_CAPACITY)   # mode .. mic cap
    return bytes(out)


def effect_ran_lately(within_ms: int = 1000, path: Path | None = None) -> bool:
    """The effect ran a block on the mic in the last `within_ms`, read straight from the
    ring file's header (offset 72, its last block): true while it runs even when this
    board has no ring of its own open (its send stream being reopened, or sent
    elsewhere). Unbuffered, like make_ring_ok: a running board locks bytes further in."""
    try:
        with open(path or ring_path(), "rb", buffering=0) as f:
            raw = f.read(80)
        magic, = struct.unpack_from("<I", raw, 0)
        last, = struct.unpack_from("<Q", raw, 72)
    except (OSError, ValueError, struct.error):
        return False
    return magic == MAGIC and last != 0 and 0 <= _tick() - last < within_ms


def watch_mic(guid: str | None, path: Path | None = None):
    """The board sends elsewhere and waits for the effect to run on the mic with endpoint
    GUID `guid`: only that mic's effect marks its blocks then (effect_ran_lately). Without
    it, the effect running on any other mic looked like this one's. Not while a board (a
    second copy of the app) sends into a mic."""
    try:
        with open(path or ring_path(), "r+b", buffering=0) as f:
            raw = f.read(88)
            wrote, enabled = struct.unpack_from("<QI", raw, 24)   # board_tick, enabled
            if struct.unpack_from("<2I", raw, 0) == (MAGIC, VERSION) and not (
                    enabled and _recent(_tick() - wrote, OTHER_BOARD_MS)):
                f.seek(112)   # only_mic
                f.write(struct.pack("<I", mic_hash(guid)))
    except (OSError, struct.error):   # (not made yet: nothing runs either)
        log.debug("couldn't note which mic to watch", exc_info=True)


def effect_ever_ran(path: Path | None = None) -> bool:
    """The effect ran a block on some mic since the ring file was made (its last-block tick,
    as effect_ran_lately reads it, but however long ago)."""
    try:
        with open(path or ring_path(), "rb", buffering=0) as f:
            raw = f.read(80)
        magic, = struct.unpack_from("<I", raw, 0)
        last, = struct.unpack_from("<Q", raw, 72)
    except (OSError, ValueError, struct.error):
        return False
    return magic == MAGIC and last != 0


def make_ring_ok(path: Path) -> bool:
    """The ring file at `path` is there and this version's layout, at the board's rate
    (the effect plays the board's audio at the rate the file says)."""
    try:
        if not (path.is_file() and path.stat().st_size == FILE_BYTES):
            return False
        # unbuffered: a buffered read asks Windows for 8 KB, over the bytes a running
        # board keeps locked (RingWriter.claim), and failed: a board that was writing
        # made its own ring look "wiped", and an install tried to replace it
        with open(path, "rb", buffering=0) as f:
            raw = f.read(52)
        magic, version, rate, capacity = struct.unpack_from("<4I", raw, 0)
        mic_capacity, = struct.unpack_from("<I", raw, 48)
    except (OSError, ValueError, struct.error):
        return False
    return (magic, version, rate, capacity, mic_capacity) \
        == (MAGIC, VERSION, RATE, CAPACITY, MIC_CAPACITY)


def make_ring(path: Path | None = None) -> bool:
    """Create the ring file if it isn't there (or is another version's). The folder
    lets signed-in users write, so the board can do this without admin. True if it's
    usable now."""
    path = Path(path or ring_path())
    try:
        if make_ring_ok(path):
            return True
        # a name of its own: two boards starting at once mustn't write the same temp
        tmp = path.parent / f"ring2.{os.getpid()}-{int(time.monotonic() * 1000)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(new_ring_bytes())
            os.replace(tmp, path)   # replaces the entry itself, never a link's target
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except OSError as e:
        # status() asks every few seconds: the same failure is logged in full once, not
        # a traceback each time (a missing folder is the admin step's to make: a repair)
        key = (str(path), type(e).__name__, e.errno)
        if key in _ring_failed:
            log.debug("still can't make the mic effect's ring at %s: %s", path, e)
        else:
            _ring_failed.add(key)
            log.info("can't make the mic effect's ring at %s", path, exc_info=True)
        return False


_ring_failed: set = set()   # make_ring's failures logged in full already


class RingWriter:
    """The board's end of the ring file."""

    def __init__(self, path: Path | None = None):
        path = Path(path or ring_path())
        self._claimed = False
        self._f = open(path, "r+b")
        try:
            self._mm = mmap.mmap(self._f.fileno(), FILE_BYTES)
        except (OSError, ValueError):
            self._f.close()
            raise
        self.h = np.ndarray((1,), HEAD, buffer=self._mm)
        h = self.h[0]
        if h["magic"] != MAGIC or h["version"] != VERSION or h["capacity"] != CAPACITY \
                or h["mic_capacity"] != MIC_CAPACITY:
            self.close()
            raise RuntimeError("the mic effect's ring file is from another version")
        self.slots = np.ndarray((SLOTS,), SLOT, buffer=self._mm, offset=SLOT_OFFSET)
        self.data = np.ndarray((CAPACITY,), np.float32, buffer=self._mm, offset=HEADER)
        self.mic = np.ndarray((MIC_CAPACITY, 2), np.float32, buffer=self._mm,
                              offset=HEADER + CAPACITY * 4)
        # one view per field: building them on every access costs more than the access
        f = {name: self.h[name] for name in HEAD.names or ()}
        self._wp, self._btick, self._mwp, self._mtick = (
            f["write_pos"], f["board_tick"], f["mic_write_pos"], f["mic_tick"])
        self._f_fields = f

    def _get(self, name: str):
        return self._f_fields[name][0]

    def address(self) -> int:
        """Where the file is mapped (the native mic pump writes it there too)."""
        return int(self.h.ctypes.data)

    def _set(self, name: str, value):
        self._f_fields[name][0] = value

    @property
    def write_pos(self) -> int:
        return int(self._wp[0])

    @property
    def mic_write_pos(self) -> int:
        return int(self._mwp[0])

    @property
    def mic_rate(self) -> int:
        return int(self._get("mic_rate"))

    @property
    def effect_version(self) -> int:
        return int(self._get("effect_version"))

    def live_slots(self, now: int | None = None) -> np.ndarray:
        """The slots of instances that ran a block in the last ALIVE_MS."""
        now = _tick() if now is None else now
        s = self.slots.copy()
        return s[(s["owner"] != 0) & _recent(now - s["tick"].astype(np.int64), ALIVE_MS)]

    @property
    def read_pos(self) -> int:
        """The freshest instance's read position (0 without one)."""
        s = self.live_slots()
        return int(s["read_pos"][s["tick"].argmax()]) if len(s) else 0

    def effect_alive(self, now: int | None = None) -> bool:
        """The effect ran a block lately: something is recording the mic."""
        now = _tick() if now is None else now
        return len(self.live_slots(now)) > 0 or bool(_recent(now - int(self._mtick[0]), ALIVE_MS))

    def mic_live(self, now: int | None = None) -> bool:
        """The clean mic is arriving."""
        now = _tick() if now is None else now
        return (bool(_recent(now - int(self._mtick[0]), MIC_LIVE_MS))
                and _rate_ok(self.mic_rate))

    def apps(self) -> int:
        """How many apps' streams the effect runs on right now (the board's own too)."""
        return len(self.live_slots())

    def late(self) -> int:
        """Times, summed over the running instances, the board was late for them."""
        return int(self.live_slots()["underruns"].sum())

    def claim(self):
        """This board writes the ring from now on. Another board still writing it (a
        second copy of the app on its own profile) keeps it: two writing at once would
        put both mixes, chopped up, on the mic."""
        if self._claimed:
            return
        if sys.platform == "win32":
            import msvcrt

            # Held for this writer's lifetime, including startup and stalled callbacks.
            # A process crash closes the handle and releases it. Never on the APO thread.
            self._f.seek(84)
            try:
                msvcrt.locking(self._f.fileno(), msvcrt.LK_NBLCK, 4)
            except OSError:
                raise RuntimeError(_("Another Onion Board is already sending into your mic. "
                                     "Close it, and this one takes over.")) from None
        pid, me = int(self._get("board_pid")), os.getpid()
        if pid and pid != me and self._get("enabled") \
                and _recent(_tick() - int(self._btick[0]), OTHER_BOARD_MS) and _pid_alive(pid):
            raise RuntimeError(_("Another Onion Board is already sending into your mic. "
                                 "Close it, and this one takes over."))
        self._set("board_pid", me)
        self._claimed = True

    def set_enabled(self, on: bool):
        self._set("enabled", 1 if on else 0)
        self.heartbeat()

    def set_mode(self, mode: int):
        self._set("mode", mode)

    def set_only_mic(self, guid: str | None):
        """Send only into the mic with endpoint GUID `guid` (None: every mic with the
        effect). The effect stays on each mic it was set up on; the others get the mic
        as it is."""
        self._set("only_mic", mic_hash(guid))

    def set_mic_gain(self, g: float):
        self._set("mic_gain", np.float32(g))

    def set_lead(self, seconds: float):
        self._set("lead", int(seconds * RATE))

    def heartbeat(self):
        self._btick[0] = _tick()

    def set_sync(self, wp: int, mic: int):
        """Ring frame `wp` is the board's audio for clean-mic frame `mic`: a board late
        with a block, the effect fills in with the mic from the same moment (no skip or
        repeat in the voice). Odd sync_seq while it changes: the effect reads it then."""
        seq = int(self._get("sync_seq")) | 1
        self._set("sync_seq", seq)
        self._set("sync_wp", wp)
        self._set("sync_mic", mic)
        self._set("sync_seq", (seq + 1) & 0xFFFFFFFE)

    def clear_sync(self):
        seq = int(self._get("sync_seq")) | 1
        self._set("sync_seq", seq)
        self._set("sync_wp", 0)
        self._set("sync_mic", 0)
        self._set("sync_seq", (seq + 1) & 0xFFFFFFFE)

    def jump(self, pos: int):
        """Start writing at `pos`."""
        self._wp[0] = pos

    def write(self, mono: np.ndarray):
        """Append mono float32 samples; the position moves on only after the data is in."""
        n = len(mono)
        if not n:
            return
        if n > CAPACITY:
            mono, n = mono[-CAPACITY:], CAPACITY
        pos = self.write_pos
        if pos > 1 << 52:   # junk (the effect ignores it): start counting over
            pos = 0
        i = pos & (CAPACITY - 1)
        first = min(n, CAPACITY - i)
        self.data[i:i + first] = mono[:first]
        if first < n:
            self.data[:n - first] = mono[first:]
        self._wp[0] = pos + n
        self.heartbeat()

    def read_mic(self, pos: int, n: int) -> np.ndarray:
        """n frames of clean mic from frame `pos`, (n, 2)."""
        n = min(n, MIC_CAPACITY)
        i = pos & (MIC_CAPACITY - 1)
        first = min(n, MIC_CAPACITY - i)
        if first == n:
            return self.mic[i:i + n].copy()
        return np.concatenate([self.mic[i:], self.mic[:n - first]])

    def close(self, owner: bool = True):
        """`owner`: this board was writing the ring (switch it off on the way out)."""
        try:
            if owner and int(self._get("board_pid")) in (0, os.getpid()):
                self._set("enabled", 0)
                self._set("only_mic", 0)   # (an older board doesn't know the field)
                self._set("board_pid", 0)
        except (ValueError, TypeError, AttributeError, KeyError):
            pass
        for name in ("h", "slots", "data", "mic", "_wp", "_btick", "_mwp", "_mtick",
                     "_f_fields"):
            self.__dict__.pop(name, None)   # views pin the map: drop them first
        try:
            self._mm.close()
        except (BufferError, ValueError):
            log.debug("ring map still in use", exc_info=True)
        self._f.close()


class DirectMicStream:
    """Stands in for sounddevice's OutputStream when what others hear goes to the mic
    effect. What others hear is made and written into the ring by the native mic pump
    (obengine.cpp, through `native`: enginenative.MicPumpLink), on its own thread, so a busy
    Python never makes holes: it takes the clean mic the effect publishes, mixes the send
    lane and writes the ring, or keeps time itself while no clean mic comes. This thread
    takes each block it took, runs `mic_callback` on it (the voice effects, the meter, mic
    check, recordings) and hands the voice back as an insert, used if it's in time, and
    moves every sound on over the same stretch with `callback` (the engine's: it only keeps
    their place). `pump()` is also called from the board's own mic callback, right after the
    effect ran on its block.

    Python never writes the ring. Before the pump is on (it's tried at once, and again every
    NATIVE_RETRY_S while it refuses), or with no native engine at all, the effect finds
    nothing new in it and fills in with your plain mic, as it does for any block the board
    is late with: others hear your plain voice and no sounds, said once in the log. This
    thread still takes the clean mic then, for `mic_callback`, and keeps time."""

    samplerate = RATE

    def __init__(self, callback, path: Path | None = None, mic_callback=None,
                 mode: int = MODE_REPLACE, lead_s: float = LEAD_S,
                 mic_stopped=None, batch_ok=None, native=None):
        self._callback = callback
        self._mic_callback = mic_callback
        # () called (under `lock`) when the clean mic stops coming, or the stream closes
        # while it came: the board's mic is back on its own device and rate
        self._mic_stopped = mic_stopped
        # () -> whether the clean mic may come BATCH_S at a time (see _batch): not while
        # it also goes somewhere with a small cushion of its own (Engine._direct_batch_ok);
        # None = it may
        self._batch_ok = batch_ok
        # the native mic pump (see the class docstring); None = none (no native engine)
        self._native = native
        self._nat_on = False         # it runs the steady state now
        self._nat_retry = 0.0        # perf_counter: no new try before this
        self._nat_buf = np.zeros((BLOCK, 2), np.float32)
        self._skip_look = 0.0        # perf_counter: when it's asked what it passed over
        self._skipped = 0            # clean-mic frames it had passed over when last asked
        self._late_seen: int | None = None   # the effect's late count, all instances
        self._rest_until = 0.0      # perf_counter: no batches before this (BATCH_REST_S)
        if path is None:
            make_ring()
        self._ring = RingWriter(path)
        try:
            self._ring.claim()
        except RuntimeError:
            self._ring.close(owner=False)
            raise
        self._ring.set_mode(mode)
        self._ring.set_lead(lead_s)
        self.mode = mode
        self.latency = lead_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.lock = self._lock   # held while a block is taken: see Engine._cb_mic
        self.active = False
        self.mic_live = False       # the board is running on the effect's clean mic
        self.mic_rate = 0
        self._mic_pos = 0
        self._publisher = 0
        self._acc = 0.0
        self._start = time.perf_counter()
        self._made = 0
        self._buf = np.zeros((RENDER_MAX, 2), np.float32)
        # when the thread looks next (see _wait): the last clean mic taken (perf_counter),
        # how long a block of it lasts, and whether the thread took it (or the mic
        # callback did); on its own clock, when the next whole block is due
        self._fed_at: float | None = None
        self._fed_period = BLOCK_S
        self._fed_here = True
        self._due_at: float | None = None
        # since when (perf_counter) the clean mic has been nothing but silence (MIC_NOTHING)
        self._zeros_since: float | None = None
        self._only: str | None = None   # only_mic's mic
        self._heard = False          # sound came from it since it was picked, or came back
        self._gone_at: float | None = None   # perf_counter: when it stopped coming
        # what has failed on the feed's thread and been logged: once each, not every block
        self._logged: set[str] = set()

    def only_mic(self, guid: str | None):
        """RingWriter.set_only_mic: the board sends into this mic (endpoint GUID) only."""
        if guid != self._only:   # (another mic: not heard yet)
            self._only, self._heard, self._zeros_since = guid, False, None
        self._ring.set_only_mic(guid)

    def start(self):
        self._ring.set_enabled(True)
        self.active = True
        self._start, self._made = time.perf_counter(), 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="direct-mic")
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(1.0)
        self.active = False
        with self._lock:   # (before the ring goes: the native pump writes into it)
            if self._nat_on:
                self._native_end(drain=False)

    def close(self):
        self.stop()
        with self._lock:
            if self.mic_live:
                self.mic_live = False
                self._stopped()
            self._ring.close()

    def _stopped(self):
        if self._mic_stopped is not None:
            try:
                self._mic_stopped()
            except Exception:  # noqa: BLE001 - the feed goes on regardless
                log.exception("mic stopped callback")

    def set_mode(self, mode: int):
        self.mode = mode
        self._ring.set_mode(mode)

    def set_lead(self, seconds: float):
        """How far behind the board the effect reads from now on."""
        try:
            self._ring.set_lead(seconds)
        except (ValueError, KeyError, AttributeError):   # closed
            return
        self.latency = seconds

    def set_mic_gain(self, g: float):
        """Add mode: the effect's own level for the mic (0 = muted)."""
        try:
            self._ring.set_mic_gain(g)
        except (ValueError, KeyError, AttributeError):   # closed
            pass

    def effect_alive(self) -> bool:
        try:
            return self._ring.effect_alive()
        except (ValueError, KeyError, AttributeError):   # closed
            return False

    def apps(self) -> int:
        try:
            return self._ring.apps()
        except (ValueError, KeyError, AttributeError):
            return 0

    def late(self) -> int:
        try:
            return self._ring.late()
        except (ValueError, KeyError, AttributeError):
            return 0

    def mic_silent_s(self) -> float:
        """How long the clean mic has been nothing but silence (MIC_NOTHING): muted, switched
        off, stuck that way after an audio restart, or its noise removal shutting it until
        you talk (see mic_heard). 0 at the first real sample, and without any clean mic
        (nobody records the mic: nothing to tell)."""
        since = self._zeros_since
        return 0.0 if since is None or not self.mic_live else time.perf_counter() - since

    def mic_heard(self) -> bool:
        """Sound has come from this mic since it was picked or Windows' audio restarted: it
        works. Silent again after that says nothing about it: a headset's noise removal
        sends exact zeros between words, for as long as nobody talks."""
        return self._heard and self.mic_live

    def _mic_level(self, peak: float):
        """The clean mic's next stretch peaked at `peak`."""
        if peak >= MIC_NOTHING:
            self._zeros_since, self._heard = None, True
        elif self._zeros_since is None:
            self._zeros_since = time.perf_counter()

    def _mic_came(self):
        """The clean mic comes (again), or from another of the effect's streams."""
        gone, self._gone_at = self._gone_at, None
        if gone is not None and time.perf_counter() - gone >= MIC_NEW_S:
            self._heard = False
        self._zeros_since = None

    def _mic_went(self):
        self._gone_at, self._zeros_since = time.perf_counter(), None

    def pump(self) -> bool:
        """Take whatever clean mic came in and send the same stretch out. Safe from any
        thread; False if another thread is at it (it'll take this block too)."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self.active:
                self._pump()
            return True
        finally:
            self._lock.release()

    def _render(self, n: int, most: int = BLOCK):
        """n frames gone by: every sound moves on over them (the pump's MicPumpLink.track,
        or the engine's callback, which only keeps their place too). Nothing is mixed."""
        buf = self._buf
        while n > 0:
            k = min(n, most)
            n -= k
            if not (self._nat_on and self._native_track(k)):
                self._callback(buf[:k], k, None, None)

    def _batch(self, rate: int) -> int:
        """Clean-mic frames to wait for before taking them: BATCH_S's worth while the
        cushion is on, every instance of the effect reads at least that far behind (one
        still at the short lead, or an older effect that doesn't say, gets each block as
        it comes) and none has found the board late for BATCH_REST_S; otherwise any."""
        if self.latency < CUSHION_S:
            return 1
        if self._batch_ok is not None:
            try:
                if not self._batch_ok():
                    return 1
            except Exception:  # noqa: BLE001 - then each block as it comes, as before
                self._log_once("batch check")
                return 1
        slots = self._ring.live_slots()
        if not len(slots) or int(slots["lead"].min()) < int(CUSHION_S * RATE):
            return 1
        late, now = int(slots["underruns"].sum()), time.perf_counter()
        if late != self._late_seen:   # (or an instance came or went: the same caution)
            if self._late_seen is not None:
                self._rest_until = now + BATCH_REST_S
            self._late_seen = late
        if now < self._rest_until:
            return 1
        return int(rate * (BATCH_S - 0.005))

    # ------------------------------------------------------------ the native pump
    def _native_try(self):
        """Start the native pump, if it's off and can: on the clean mic, or keeping time
        itself until it comes."""
        link = self._native
        if link is None:
            if "no pump" not in self._logged:
                self._logged.add("no pump")
                log.warning("no native mic pump: only your plain voice goes into the mic")
            return
        if self._nat_on or time.perf_counter() < self._nat_retry:
            return
        r = None
        try:
            if not link.ok(True):   # (the lane set up from scratch, the voices where we are)
                self._nat_retry = time.perf_counter() + NATIVE_RETRY_S / 4
                return
            link.engine.mic_flags(*link.flags())
            self._skipped = self._native_skipped()
            # (-1: no clean mic, the pump keeps time itself until it comes)
            r = link.engine.mic_start(link.lane, self._ring.address(),
                                      self._mic_pos if self.mic_live else -1)
        except Exception:  # noqa: BLE001 - tried again; only your plain voice meanwhile
            self._log_once("native pump start")
        if r == 0:
            self._nat_on = True
            self._skip_look = 0.0
            if "native pump on" not in self._logged:
                self._logged.add("native pump on")
                log.info("native mic pump runs what's sent")
            return
        if r is not None and "start refused" not in self._logged:
            self._logged.add("start refused")
            log.warning("native mic pump didn't start (%s): only your plain voice goes out "
                        "until it does", r)
        self._nat_retry = time.perf_counter() + NATIVE_RETRY_S
        self._native_ended()

    def _link(self):
        link = self._native
        assert link is not None   # (only called while it's on: _nat_on)
        return link

    def _native_track(self, k: int) -> bool:
        try:
            return self._link().track(k)
        except Exception:  # noqa: BLE001 - the engine's callback keeps their place
            self._log_once("native pump track")
            return False

    def _native_ended(self):
        try:
            self._link().ended()
        except Exception:  # noqa: BLE001
            self._log_once("native pump end")

    def _native_step(self) -> bool:
        """With the native pump on: take what it took (inserts, the mirror). True while it
        goes on; False once it stopped (its lane went: it's started again)."""
        link = self._link()
        nat = link.engine
        self._native_drain(insert=True)
        self._native_live(nat.mic_live())
        self._native_skips()
        ok = nat.mic_state() == 1   # nativeengine.MIC_RUNNING
        if ok:
            try:
                ok = link.ok(False)
                if ok:
                    nat.mic_flags(*link.flags())
            except Exception:  # noqa: BLE001
                self._log_once("native pump check")
                ok = False
        if ok:
            return True
        self._native_end()
        return False

    def _native_skipped(self) -> int:
        return int(self._link().engine.counters().get("mic_skipped", 0))

    def _native_skips(self):
        """Say in the log when the pump passed over some of the mic: held up for more than
        half the ring, it goes on from the newest (the effect sent your plain voice
        meanwhile, with no sounds), and nothing else showed it."""
        now = time.perf_counter()
        if now < self._skip_look:
            return
        self._skip_look = now + SKIP_LOOK_S
        n, was = self._native_skipped(), self._skipped
        self._skipped = n
        secs = (n - was) / (self.mic_rate or RATE)
        if secs > SKIP_SAID_S:
            log.info("the native mic pump was held up: it passed over %.0f ms of the mic",
                     secs * 1000)

    def _native_live(self, rate: int):
        """The native pump takes the clean mic at `rate`, or (0) it stopped coming and the
        pump keeps time itself: what _pump does when that happens, here too (the board's
        mic goes back to its own device, or comes off it)."""
        if rate:
            if not self.mic_live or rate != self.mic_rate:   # (it started over on the mic)
                self.mic_live, self.mic_rate = True, rate
                self._publisher = int(self._ring._get("publisher"))
                self._mic_came()
        elif self.mic_live:
            self.mic_live = False
            self._mic_went()
            self._fed_at = None
            self._stopped()

    def _native_drain(self, insert: bool):
        nat = self._link().engine
        buf = self._nat_buf
        while True:
            n, seq, end, live = nat.mic_take(buf)
            if n <= 0:
                break
            if not live:   # (its own clock: nothing of the mic in it, only time going on)
                self._render(n, BLOCK)
                continue
            x = buf[:n].copy()
            self._mic_level(float(np.abs(x).max()))
            self._fed_at, self._fed_period = time.perf_counter(), BLOCK_S
            y = None
            if self._mic_callback is not None:
                try:
                    y = self._mic_callback(x, RATE)
                except Exception:  # noqa: BLE001 - that block keeps the plain voice
                    self._log_once("mic callback")
            if insert and isinstance(y, np.ndarray) and y.shape == x.shape:
                nat.mic_insert(seq, y)
            self._render(n, BLOCK)
            self._mic_pos = end
        pk, n = nat.mic_quiet_take()   # (none handed over, quiet: only how far it went)
        if n:
            if pk >= 0:
                self._mic_level(pk)
            self._link().track(n, pk)

    def _native_end(self, drain: bool = True):
        """The native pump stopped: what it took is taken (`drain`), then this goes on from
        the clean-mic frame it stopped at, until it starts again."""
        nat = self._link().engine
        pos = nat.mic_stop()
        if drain:
            self._native_drain(insert=False)
        self._nat_on = False
        if pos >= 0:
            self._mic_pos = pos
        self._native_ended()
        self._start, self._made = time.perf_counter(), 0

    def _pump(self):
        if self._nat_on and self._native_step():
            return
        self._native_try()
        if self._nat_on:
            return
        ring = self._ring
        now = _tick()
        # the rate read once, and that value checked and used: the ring is shared, so
        # reading it again could get a value that never passed the check
        rate = ring.mic_rate
        if ring.mic_live(now) and _rate_ok(rate):
            wp = ring.mic_write_pos
            publisher = int(ring._get("publisher"))
            gap = wp - self._mic_pos
            # A new effect can take over before the old mic's heartbeat expires.
            # Its recorders read on during that gap, so restore our lead here too.
            if (not self.mic_live or publisher != self._publisher or rate != self.mic_rate
                    or gap < 0 or gap > MIC_CAPACITY // 2):
                self._publisher = publisher
                self._mic_pos, self.mic_rate, self._acc = wp, rate, 0.0   # (re)start here
                self.mic_live = True
                self._mic_came()
                ring.heartbeat()
                return
            if gap == 0:
                ring.heartbeat()
                return
            batch = self._batch(rate)
            if gap < batch:   # the rest of the batch is a block or two away
                self._fed_at, self._fed_period = time.perf_counter(), BLOCK_S
                self._fed_here = threading.current_thread() is self._thread
                ring.heartbeat()
                return
            x = ring.read_mic(self._mic_pos, gap)
            self._mic_pos = wp
            self._mic_level(float(np.abs(x).max()))
            # (never counted as more than a block: after a hiccup two can come at once,
            # and the next one is still only a block away)
            self._fed_at, self._fed_period = time.perf_counter(), min(gap / rate, BLOCK_S)
            self._fed_here = threading.current_thread() is self._thread
            if self._mic_callback is not None:
                # guarded per block: one bad block must not end the feed (the engine's
                # own guard counts it in cb_errors; this is for any other callback)
                try:
                    self._mic_callback(x, rate)
                except Exception:  # noqa: BLE001 - that block of the mic is lost, no more
                    self._log_once("mic callback")
            self._acc += gap * RATE / rate
            k = int(self._acc)
            self._acc -= k
            if k > CAPACITY // 2:   # (gap and rate are checked: never, but never rendered)
                k, self._acc = CAPACITY // 2, 0.0
            self._render(k, RENDER_MAX)
            ring.heartbeat()
            self._start, self._made = time.perf_counter(), 0
            return
        if self.mic_live:   # the mic stopped: keep time from here on our own
            self.mic_live = False
            self._mic_went()
            self._fed_at = None
            ring.clear_sync()
            self._stopped()
            self._start, self._made = time.perf_counter(), 0
        due = int((time.perf_counter() - self._start) * RATE)
        if due - self._made > RATE // 5:   # stalled (sleep, a hang): don't catch up
            self._made = due - BLOCK
        need = due - self._made
        # whole blocks as they come due, and sleep between
        need -= need % BLOCK
        self._due_at = self._start + (self._made + need + BLOCK) / RATE
        if need > 0:
            self._made += need
            self._render(need)
        ring.heartbeat()

    def _wait(self) -> float:
        """How long the thread sleeps before it looks again."""
        now = time.perf_counter()
        if self._nat_on:   # the native pump keeps time: take its blocks as they come
            return POLL_S
        if self.mic_live:
            if self._fed_at is None:
                return POLL_S
            # the thread takes the mic: look from just before the next block is due.
            # The mic callback does: step in only if it's late with the next one.
            nxt = self._fed_at + self._fed_period + (-EARLY_S if self._fed_here else POLL_S)
        elif self._due_at is not None:
            nxt = self._due_at
        else:
            return POLL_S
        return min(max(nxt - now, POLL_S if self.mic_live else 0.0005), BLOCK_S + POLL_S)

    def _log_once(self, what: str):
        if what not in self._logged:
            self._logged.add(what)
            log.exception("mic effect feed: %s failed", what)

    def _run(self):
        # the try is inside the loop: one exception skips that block, and the feed goes
        # on (outside it, one stopped the thread for good, and nothing reported it)
        while not self._stop.is_set():
            try:
                self.pump()
                wait = self._wait()
                # the native pump hands its blocks over every 10 ms: wait for the next one
                # (or a bit longer) instead of looking every POLL_S
                if self._nat_on and self._link().engine.mic_wait(NAT_WAIT_S):
                    continue
            except Exception:  # noqa: BLE001 - logged once; the next block is tried as usual
                self._log_once("pump")
                wait = POLL_S
            try:
                time.sleep(wait)
            except OSError:   # Windows' high-resolution timer can fail: a coarser wait
                self._log_once("sleep")
                self._stop.wait(wait)


def _pid_alive(pid: int) -> bool:
    """A process with this id is running (one we may not look into counts as running)."""
    if sys.platform != "win32":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5   # access denied: someone else's, running
    try:
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        return bool(k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))) \
            and code.value == 259   # STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))

