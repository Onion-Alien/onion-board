"""A clip recorder for a live stream: a rolling replay buffer of the last few
seconds (instant replay), plus a manual recording spooled to disk (the Radio
tab's Record). Clips are added to the Sounds tab as ordinary pads."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np
import soundfile as sf

from engine.playback import mapped
from engine.playback.engine import SR, resample
from soundboard.sounds import library
from soundboard.sounds.library import MAX_SECONDS
from engine.dsp.sendfx import Ducker

log = logging.getLogger(__name__)

CLIP_S = 15            # "clip the last N seconds" length

_in_use: set[Path] = set()   # finished takes read from their file: a new one goes elsewhere


def _free_path(path: Path) -> Path:
    """`path`, or one like it while a finished take is still being read or saved from it."""
    first, n = path, 1
    while path in _in_use:
        n += 1
        path = first.with_name(first.name.replace(".", f"-{n}.", 1))
    return path


def _let_go(got: np.ndarray | None, path: Path):
    """Close `got` (what reads `path`, if anything does) and delete the file."""
    if got is not None:
        got.close()  # pyright: ignore[reportAttributeAccessIssue]  # (sounds.stream.Streamed)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.warning("couldn't remove a recording that's done with")
    _in_use.discard(path)


class Recorded:
    """A recording that ended, for whoever saves it (on a worker). Call it for its audio
    with the dead air at both ends cut off (nothing if it's under MIN_S): a long one is
    read from its file as it's used (library.open_long), as two hours in memory are
    2.6 GB. Its file stays until `let_go` says it's saved: a save that failed, with no
    memory or a full disk, can be tried again."""
    MIN_S = 0.2

    def __init__(self, path: Path | None, data: np.ndarray | None = None,
                 error: Exception | None = None, rest: list[np.ndarray] | None = None,
                 gone: Callable[[Path], object] = lambda _p: None):
        self.path, self._data, self._error, self._gone = path, data, error, gone
        self._rest = rest or []   # what came after its file couldn't take any more
        self._open: np.ndarray | None = None   # the long one, read from its file

    def __call__(self) -> np.ndarray:
        if self._error is not None:   # (it couldn't be read back while it recorded)
            raise self._error
        data = self._data
        if self.path is not None:
            data = self._open = library.open_long(self.path)
            if data is None:
                data = sf.read(str(self.path), dtype="float32", always_2d=True)[0]
            if self._rest:   # (the disk filled up while it recorded: all of it in memory, as
                #               there was no room for it in one file)
                data = np.concatenate([np.asarray(data), *self._rest])
        assert data is not None   # (one or the other)
        data = library.trim_silence(data)
        return data if len(data) >= int(self.MIN_S * SR) else data[:0]

    def let_go(self):
        """It's saved, or there was nothing in it: its file goes."""
        got, self._open, self._data, self._rest = self._open, None, None, []
        if self.path is not None:
            _let_go(got, self.path)
            self._gone(self.path)


class Recorder:
    """Keeps a rolling CLIP_S-second replay buffer, plus a manual recording.

    The manual recording is spooled to a 16-bit WAV on disk as it happens instead
    of being held in RAM: at the 15-minute cap that is 172 MB on disk versus
    345 MB of float32 chunks *plus* another 345 MB to concatenate them. If the
    spool file can't be opened it falls back to memory.

    The replay buffer itself is only made on the first push, and release_replay()
    gives it back: instant replay's 120 s one is ~46 MB."""

    def __init__(self, spool_path=None, seconds: int = CLIP_S):
        self._frames = max(0, int(seconds * SR))   # 0: no replay buffer, only recording
        self.replay: np.ndarray | None = None
        self.w = 0
        self.filled = 0
        # looked up now, not at import, so tests that re-point APP_DIR are honoured
        self.spool_path = spool_path or library.APP_DIR / "recording.tmp.wav"
        self._first_path = self.spool_path
        self._unread: set[Path] = set()   # spools take()'s readers haven't read yet
        self._spool: sf.SoundFile | None = None
        self._mem: list[np.ndarray] | None = None
        self._on_disk = False   # the spool failed part way: that much is in its file
        self.error: Exception | None = None   # why the last recording couldn't be read back
        self._recording = False
        self.rec_frames = 0
        self._lock = threading.RLock()   # push() runs on an audio thread

    def push(self, x: np.ndarray):
        with self._lock:
            self._push(x)

    def _push(self, x: np.ndarray):
        n = len(x)
        cap = self._frames
        if cap:
            if self.replay is None:
                self.replay = np.zeros((cap, 2), np.float32)
            r, m = (x[-cap:], cap) if n >= cap else (x, n)
            end = self.w + m
            if end <= cap:
                self.replay[self.w:end] = r
            else:
                k = cap - self.w
                self.replay[self.w:] = r[:k]
                self.replay[:m - k] = r[k:]
            self.w = end % cap
            self.filled = min(self.filled + m, cap)
        if self._recording and self.rec_frames < MAX_SECONDS * SR:
            if self._spool is not None:
                try:
                    self._spool.write(x)
                except Exception:  # noqa: BLE001 - disk full etc.: keep the rest in memory
                    log.warning("recording spool failed; continuing in memory", exc_info=True)
                    self._close_spool()
                    self._on_disk = True
                    self._mem = [x.copy()]
            else:
                assert self._mem is not None   # no spool: in memory
                self._mem.append(x.copy())
            self.rec_frames += n

    def last(self) -> np.ndarray:
        with self._lock:
            return self._last()

    def release_replay(self):
        """Forget the replay buffer and free its memory (the next push makes it again)."""
        with self._lock:
            self.replay = None
            self.w = self.filled = 0

    def _last(self) -> np.ndarray:
        if self.replay is None:
            return np.zeros((0, 2), np.float32)
        if self.filled < len(self.replay):
            return self.replay[:self.filled].copy()
        return np.concatenate([self.replay[self.w:], self.replay[:self.w]])

    def start(self):
        with self._lock:
            self._start()

    def _start(self):
        self._stop()
        self.error = None
        self.rec_frames = 0
        self._recording = True
        n = 1
        self.spool_path = self._first_path
        while self.spool_path in self._unread:   # still being saved from there
            n += 1
            self.spool_path = self._first_path.with_name(
                self._first_path.name.replace(".", f"-{n}.", 1))
        try:
            self.spool_path.parent.mkdir(parents=True, exist_ok=True)
            self._spool = sf.SoundFile(str(self.spool_path), "w", SR, 2, subtype="PCM_16")
        except Exception:  # noqa: BLE001
            log.warning("can't open recording spool %s; recording in memory", self.spool_path,
                        exc_info=True)
            self._spool = None
            self._mem = []

    def stop(self) -> np.ndarray:
        """End the recording and return it as (n, 2) float32 (empty if nothing recorded)."""
        with self._lock:
            return self._stop()

    def take(self) -> Recorded:
        """End the recording without reading it back: that's what the returned one does
        when it's called, for a worker (an hour takes most of a second, longer on a slow
        drive). It raises if it can't. The next recording can start meanwhile."""
        with self._lock:
            if self._spool is None and not self._on_disk:   # in memory, or nothing recorded
                return Recorded(None, self._stop(), self.error)
            self._recording = self._on_disk = False
            rest, self._mem = self._mem, None
            if self._spool is not None:
                self._close_spool()
            path = self.spool_path
            self._unread.add(path)
        return Recorded(path, rest=rest, gone=self._unread.discard)

    def _stop(self) -> np.ndarray:
        if not self._recording:
            return np.zeros((0, 2), np.float32)
        self._recording = False
        mem, self._mem = self._mem or [], None
        if self._spool is not None:
            self._close_spool()
            self._on_disk = True
        if self._on_disk:
            self._on_disk = False
            mem.insert(0, self._read_spool())
        if len(mem) == 1:
            return mem[0]
        return np.concatenate(mem) if mem else np.zeros((0, 2), np.float32)

    def _close_spool(self):
        try:
            assert self._spool is not None
            self._spool.close()
        except Exception:  # noqa: BLE001
            log.debug("closing the spool raised", exc_info=True)
        self._spool = None

    def _read_spool(self) -> np.ndarray:
        try:
            data, _ = sf.read(str(self.spool_path), dtype="float32", always_2d=True)
        except Exception as e:  # noqa: BLE001
            log.warning("can't read back the recording spool", exc_info=True)
            self.error = e
            data = np.zeros((0, 2), np.float32)
        try:
            self.spool_path.unlink(missing_ok=True)
        except OSError:
            pass
        return data

    @property
    def recording(self) -> bool:
        return self._recording


class ArmedRecorder:
    """A recording that waits for sound (the Apps tab's Record).

    Armed, it listens without keeping anything but a short pre-roll; the first
    chunk louder than TRIGGER starts the real recording, pre-roll included, so the
    attack of the sound isn't cut off. push() runs on the capture thread."""

    TRIGGER = 0.003        # peak (about -50 dBFS): above a program's idle hiss
    PREROLL_S = 0.25

    def __init__(self, spool_path):
        self._rec = Recorder(spool_path)
        self._pre: list[np.ndarray] = []
        self._pre_frames = 0
        self._lock = threading.Lock()
        self.triggered = False
        self._stopped = False

    def push(self, x: np.ndarray):
        with self._lock:
            if self._stopped:   # a chunk that raced stop(): must not start a new spool
                return
            if self.triggered:
                self._rec.push(x)
                return
            if len(x) and float(np.max(np.abs(x))) > self.TRIGGER:
                self.triggered = True
                self._rec.start()
                for chunk in self._pre:
                    self._rec.push(chunk)
                self._pre, self._pre_frames = [], 0
                self._rec.push(x)
                return
            self._pre.append(x.copy())
            self._pre_frames += len(x)
            while self._pre and self._pre_frames - len(self._pre[0]) >= self.PREROLL_S * SR:
                self._pre_frames -= len(self._pre.pop(0))

    @property
    def seconds(self) -> float:
        return self._rec.rec_frames / SR if self.triggered else 0.0

    @property
    def spool_path(self):
        return self._rec.spool_path

    def stop(self) -> np.ndarray:
        """End it and return what was recorded ((n, 2) float32; empty if the sound
        never started)."""
        with self._lock:
            self._stopped = True
            self._pre = []
            return self._rec.stop()

    def take(self) -> Recorded:
        """End it without reading it back (Recorder.take)."""
        with self._lock:
            self._stopped = True
            self._pre = []
            return self._rec.take()


class MicTake:
    """Record a sound with the mic (the Sounds tab's Record): the engine's take
    (Engine.start_mic_take) moved onto a 16-bit WAV on disk by pump() on the UI thread
    as it comes, so a long one doesn't sit in RAM; at the mic's own rate, capped at
    MAX_SECONDS. stop() gives it back as (n, 2) float32 at SR; let_go() deletes its file."""
    both = False   # (BothTake: your voice and what's playing)

    def __init__(self, engine, processed: bool = False, spool_path=None,
                 playing: bool = False):
        """`playing`: record what's playing (Engine.start_play_take) instead of the mic."""
        self.engine = engine
        self.playing = playing
        self.out = "mic"   # whose rate the blocks come at (what's playing: set below)
        # first: it says which output (and rate) what's playing comes from
        self._blocks = (engine.start_play_take() if playing
                        else engine.start_mic_take(processed))
        if playing:
            self.out = engine.play_take_out
        self.rate = int(engine.rates[self.out])
        self.frames = 0
        self.rate_changed = False   # the mic switched rate mid-take: it ends there
        self.spool_path = _free_path(spool_path or library.APP_DIR / "mictake.tmp.wav")
        self._mem: list[np.ndarray] | None = None
        self._on_disk = False   # its spool is closed, with some or all of the take in it
        self._open: np.ndarray | None = None   # a long one, read from there (stop)
        try:
            self.spool_path.parent.mkdir(parents=True, exist_ok=True)
            self._spool: sf.SoundFile | None = sf.SoundFile(
                str(self.spool_path), "w", self.rate, 2, subtype="PCM_16")
        except Exception:  # noqa: BLE001
            log.warning("can't open the mic take's spool %s; keeping it in memory",
                        self.spool_path, exc_info=True)
            self._spool, self._mem = None, []

    @property
    def seconds(self) -> float:
        return self.frames / self.rate

    @property
    def full(self) -> bool:
        return self.frames >= MAX_SECONDS * self.rate or self.rate_changed

    def pump(self) -> int:
        """Move what the mic sent since the last call to the spool; returns its frames."""
        blocks = self._blocks
        n = len(blocks)
        if not n or self.full:
            return 0
        if self.engine.rates[self.out] != self.rate:
            self.rate_changed = True
            return 0
        chunk = blocks[:n]
        del blocks[:n]          # the audio thread only appends: this can't lose a block
        x = np.concatenate(chunk)[:int(MAX_SECONDS * self.rate) - self.frames]
        self._write(x)
        self.frames += len(x)
        return len(x)

    def _end(self):
        """The engine stops adding to this take (and only this one)."""
        e = self.engine
        if self.playing:
            if e._play_take is self._blocks:
                e.stop_play_take()
        elif e._take is self._blocks:
            e.stop_mic_take()

    def _write(self, x: np.ndarray):
        if self._spool is not None:
            try:
                self._spool.write(x)
                return
            except Exception:  # noqa: BLE001 - disk full etc.: the rest in memory
                log.warning("mic take spool failed; continuing in memory", exc_info=True)
                self._close()
                self._mem = []
        assert self._mem is not None   # no spool: in memory
        self._mem.append(x)

    def _close(self):
        """What's in the spool so far stays on disk."""
        try:
            assert self._spool is not None
            self._spool.close()
        except Exception:  # noqa: BLE001
            log.debug("closing the mic take's spool raised", exc_info=True)
        self._spool, self._on_disk = None, True

    def _read_back(self) -> np.ndarray:
        """The spool, read in. With no memory for it: MemoryError, and it stays."""
        try:
            return sf.read(str(self.spool_path), dtype="float32", always_2d=True)[0]
        except MemoryError:
            raise
        except Exception:  # noqa: BLE001
            log.warning("can't read back the mic take", exc_info=True)
            return np.zeros((0, 2), np.float32)

    def stop(self) -> np.ndarray:
        """End it: (n, 2) float32 at SR (empty if the mic sent nothing). A long one is read
        from its file as it's used (library.open_long: two hours in memory are 2.6 GB), so
        call `let_go` when done with it. A MemoryError loses nothing: it can be asked again."""
        self._end()
        self.pump()
        if self._spool is not None:
            self._close()
        if self._on_disk and not self._mem:
            self._open = library.open_long(self.spool_path)
            if self._open is not None:
                _in_use.add(self.spool_path)
                return self._open
        mem = ([self._read_back()] if self._on_disk else []) + (self._mem or [])
        mem = mem or [np.zeros((0, 2), np.float32)]
        data = resample(mem[0] if len(mem) == 1 else np.concatenate(mem), self.rate, SR)
        self.let_go()
        return data

    def let_go(self):
        """Done with what stop() gave: its file goes."""
        self._mem = None
        if self._on_disk:
            self._on_disk = False
            _let_go(self._open, self.spool_path)
            self._open = None

    def cancel(self):
        """Throw it away."""
        self._end()
        self._blocks = []
        if self._spool is not None:
            self._close()
        self.let_go()


BOTH_DUCK_DB = -12.0   # what's playing goes down this much under your voice (ducking off)
BOTH_BLOCK = 1024
MIX_FRAMES = BOTH_BLOCK * 48   # ~1 s: mixed this much at a time
MIX_TOP = 0.99


class BothTake:
    """Record a sound with your voice and what's playing at once: a MicTake of each,
    spooled side by side, mixed at stop() with what's playing lowered while you talk
    (sendfx.Ducker, at the depth set for voice chat), so your voice isn't buried."""
    playing = False
    both = True

    def __init__(self, engine, processed: bool = False, spool_dir=None):
        d = spool_dir or library.APP_DIR
        self.engine = engine
        self.voice = MicTake(engine, processed, spool_path=d / "mictake.tmp.wav")
        self.sound = MicTake(engine, spool_path=d / "playtake.tmp.wav", playing=True)
        self._voice: np.ndarray | None = None   # read back (stop), and what's playing not yet
        self._sound: np.ndarray | None = None
        self._path = d / "bothtake.tmp.wav"   # a long one, mixed
        self._open: np.ndarray | None = None

    @property
    def seconds(self) -> float:
        return max(self.voice.seconds, self.sound.seconds)

    @property
    def full(self) -> bool:
        return self.voice.full or self.sound.full

    @property
    def rate_changed(self) -> bool:
        return self.voice.rate_changed or self.sound.rate_changed

    def pump(self) -> int:
        """Frames the mic sent since the last call (the mic always sends: what's playing
        may be silence, or nothing at all with no sound on)."""
        self.sound.pump()
        return self.voice.pump()

    def stop(self) -> np.ndarray:
        """As MicTake.stop: a long one is mixed into a file and read from there."""
        # (kept till they're mixed: with no memory for one, it can be asked again)
        self._voice = self.voice.stop() if self._voice is None else self._voice
        self._sound = self.sound.stop() if self._sound is None else self._sound
        depth = getattr(self.engine, "duck_db", 0.0) or BOTH_DUCK_DB
        if mapped.is_stream(self._voice) or mapped.is_stream(self._sound):
            out = self._mix_on_disk(self._voice, self._sound, depth)
        else:
            out = mix_voice(self._voice, self._sound, depth)
        self._voice = self._sound = None
        self.voice.let_go()
        self.sound.let_go()
        return out

    def _mix_on_disk(self, voice: np.ndarray, sound: np.ndarray, depth_db: float) -> np.ndarray:
        """mix_voice, into a file of the same float32 samples. Raises if it can't (a full
        disk), with nothing left behind but the two takes."""
        self._path = _free_path(self._path)
        try:
            with sf.SoundFile(str(self._path), "w", SR, 2, format="WAV", subtype="FLOAT") as f:
                peak = 0.0
                for x in _mixed(voice, sound, depth_db):
                    peak = max(peak, float(np.max(np.abs(x))))
                    f.write(x)
            if peak > MIX_TOP:
                with sf.SoundFile(str(self._path), "r+") as f:
                    for at in range(0, len(f), MIX_FRAMES):
                        f.seek(at)
                        x = f.read(MIX_FRAMES, dtype="float32", always_2d=True)
                        f.seek(at)
                        f.write(x * np.float32(MIX_TOP / peak))
            self._open = library.open_long(self._path)
            if self._open is None:
                raise OSError("the mixed recording can't be opened")
        except BaseException:
            _let_go(None, self._path)
            raise
        _in_use.add(self._path)
        return self._open

    def let_go(self):
        """Done with what stop() gave: its file goes."""
        if self._open is not None:
            _let_go(self._open, self._path)
            self._open = None

    def cancel(self):
        self.voice.cancel()
        self.sound.cancel()
        self.let_go()


def _mixed(voice: np.ndarray, sound: np.ndarray, depth_db: float) -> Iterator[np.ndarray]:
    """mix_voice before it's pulled back under full scale, MIX_FRAMES at a time."""
    duck = Ducker(SR)
    for at in range(0, max(len(voice), len(sound)), MIX_FRAMES):
        s = np.asarray(sound[at:at + MIX_FRAMES])
        v = np.asarray(voice[at:at + MIX_FRAMES])
        out = np.zeros((max(len(v), len(s)), 2), np.float32)
        out[:len(s)] = s
        for a in range(0, len(v), BOTH_BLOCK):
            x = v[a:a + BOTH_BLOCK]
            g = duck.process(x, len(x), min(0.0, depth_db))
            if isinstance(g, np.ndarray):   # (1.0: nothing to lower)
                out[a:a + len(x)] *= g
        out[:len(v)] += v
        yield out


def mix_voice(voice: np.ndarray, sound: np.ndarray, depth_db: float) -> np.ndarray:
    """Your voice over what's playing ((n, 2) float32 at SR each): the sound lowered by
    `depth_db` while you talk (the engine's own Ducker, so it sounds like a call), the
    two added, and pulled back under full scale."""
    n = max(len(voice), len(sound))
    out = np.zeros((n, 2), np.float32)
    at = 0
    for x in _mixed(voice, sound, depth_db):
        out[at:at + len(x)] = x
        at += len(x)
    peak = float(np.max(np.abs(out))) if n else 0.0
    if peak > MIX_TOP:
        out *= np.float32(MIX_TOP / peak)
    return out
