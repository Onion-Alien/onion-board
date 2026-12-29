"""Reading audio files (libsndfile, else ffmpeg; long ones streamed into the cache a
second at a time), loading a library sound as it plays, and writing the library's own
copies (FLAC or MP3)."""
from __future__ import annotations

import codecs
import contextlib
import itertools
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import numpy as np
import soundfile as sf
import soxr

from engine.playback import mapped
from engine.playback.engine import SR
from soundboard.i18n import _
from soundboard.sounds.storage import cachefiles
from soundboard.sounds import paths
from soundboard.sounds.storage.cachefiles import (_NPY_HEAD, _refused, cache_path, load_cached,
                                                  store_cached)
from soundboard.sounds.config import SoundMeta
from soundboard.sounds.decode.levels import (I16, _block_rms, _gain, _i16, import_limiter,
                                             level_gain, peaks, to_int16)
from soundboard.sounds.decode.sfread import SoundReader
from soundboard.win import winpath

log = logging.getLogger("soundboard.sounds.library")


MAX_SECONDS = 120 * 60
FFMPEG_TIMEOUT = 300


def _is_file(p: Path) -> bool:
    """Path.is_file, but False when Windows can't look at it: a WinGet link it can't
    follow raised OSError out of the FFmpeg check (2.2.0)."""
    try:
        return p.is_file()
    except OSError:
        return False


# The containers ffmpeg may open a sound or video in (-format_whitelist). It goes by
# what's in a file, not its name: without this a "sound.mp3" that is really a playlist
# (hls, concat...) makes ffmpeg open the files or shares it lists.
FORMATS = ("wav,w64,rf64,mp3,ogg,flac,aac,loas,ac3,eac3,dts,truehd,mov,mp4,m4a,asf,xwma,"
           "matroska,webm,avi,flv,mpeg,mpegts,aiff,caf,au,amr,ape,wv,tta,voc,dsf,"
           "mlp,shn,tak,mpc,mpc8,gsm")


_skipped: frozenset[str] = frozenset()   # copies ffmpegget's check found don't start


def skip_ffmpeg(paths: Iterable[str]) -> None:
    """_ffmpeg passes these over from now on, while there's another one."""
    global _skipped
    _skipped = frozenset(os.path.normcase(p) for p in paths)


def _ffmpeg() -> str | None:
    """The FFmpeg to use: the first there is that isn't one of skip_ffmpeg's. With
    nothing but those, the first of them: broken, not missing."""
    first = None
    for exe in _ffmpegs():
        if os.path.normcase(exe) not in _skipped:
            return exe
        first = first or exe
    return first


def _ffmpegs() -> Iterator[str]:
    """Where FFmpeg is, best first. The app's own (ffmpegget downloads it there when
    winget can't fix one), else ffmpeg on PATH, or where winget links it (the installer
    gets it through winget, and a process started before that doesn't see the new PATH
    yet). Without the right to make links (most PCs), winget makes no
    WinGet\\Links\\ffmpeg.exe: it puts the package's bin folder on the user's PATH
    instead, so that folder is looked in too (the app the installer opens would otherwise
    call a fine FFmpeg broken)."""
    own = paths.APP_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
    if os.name == "nt" and _is_file(own):
        yield str(own)
    found = shutil.which("ffmpeg")
    if found:
        yield found
    for env, sub in (("LOCALAPPDATA", "Microsoft/WinGet"),   # per-user install
                     ("ProgramFiles", "WinGet")):            # machine-wide install
        base = os.environ.get(env)
        if not base:
            continue
        link = Path(base) / sub / "Links" / "ffmpeg.exe"
        if _is_file(link):
            yield str(link)
        try:   # Packages\Gyan.FFmpeg.Essentials_<source>\ffmpeg-<version>-essentials_build\bin
            for exe in (Path(base) / sub / "Packages").glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"):
                if _is_file(exe):
                    yield str(exe)
        except OSError:
            pass


def _needs_ffmpeg() -> str:
    return _("This file needs FFmpeg to play. Get it in Settings > Updates.")


def _ffmpeg_words(stderr: str) -> str:
    """ffmpeg's error as words for people ("[out#0/f32le @ 0000…] Output file does not
    contain any stream" was shown as is); the original goes to the log."""
    s = stderr.lower()
    if (not s or "does not contain any stream" in s or "matches no streams" in s
            or "output file is empty" in s):
        return _("this file has no audio in it")
    if "invalid data found" in s or "could not find codec" in s or "unknown format" in s:
        return _("It isn't a sound file that can be read, or it's damaged.")
    return stderr


# A file is read a second at a time, whatever its length. A sound up to STREAM_S comes
# back whole (float32 in RAM, as it always did); a longer one never is: it's resampled,
# measured and written into its cache (and its converted copy) piece by piece, then
# played from the cache file (mapped). A two-hour import used to hold its float32 audio
# (2.8 GB) and a few copies of it at once; now it holds about a second of it.
STREAM_S = 15


class NeedsFFmpeg(RuntimeError):
    """The file needs FFmpeg to be read and there's none: not a download gone wrong."""
    dl_why = "no-ffmpeg"   # errors.download_reason
    ffmpeg = ""            # the copy that wouldn't start ("": there's none)


class DecodeError(RuntimeError):
    """FFmpeg couldn't decode the file; carries dl_why when the cause is known
    (no audio stream, unreadable/damaged file, decode timeout) so a downloaded file
    with no audio isn't counted as an unknown download failure."""
    ffmpeg: str | None = None   # the copy that said so (None: FFmpeg wasn't asked)

    def __init__(self, msg: str, dl_why: str = "", kind: str = ""):
        super().__init__(msg)
        if dl_why:
            self.dl_why = dl_why
        if kind:
            self.kind = kind


class Gone(RuntimeError):
    """The sound's file isn't there: moved, deleted, or (`no_drive`) on a drive that isn't."""

    def __init__(self, path: str):
        root = os.path.splitdrive(path)[0]
        self.no_drive = bool(root) and not os.path.exists(root + os.sep)
        super().__init__(
            _("the drive it's on isn't connected (it was at {path})", path=path)
            if self.no_drive else _("its file is gone (it was at {path})", path=path))


# how files that never hold a sound start: pictures, programs, MIDI notes, zips
_NOT_SOUND = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"MZ", b"MThd", b"PK\x03\x04", b"%PDF",
              b"Rar!", b"7z\xbc\xaf")


def not_a_sound(path: str) -> bool:
    """Plainly not sound or video, by how it starts: a picture, a program, or only text (a
    web page saved as "song.mp3", a playlist). FFmpeg wouldn't help with one."""
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except OSError:
        return False
    if head.startswith(_NOT_SOUND) or not head.strip(b"\0"):
        return True
    text = head.removeprefix(b"\xef\xbb\xbf")
    if not all(b >= 32 or b in b"\t\r\n" for b in text):
        return False
    if text.lstrip()[:1] in b"<#[{":   # in an older encoding too
        return True
    try:   # (not `final`: the last letter may be cut in half)
        codecs.getincrementaldecoder("utf-8")().decode(text)
        return True
    except UnicodeDecodeError:
        return False


def _is_aac(path: str) -> bool:
    """Bare AAC, whatever its name: libsndfile takes it for a broken MP3 and gives a bit of
    it. Its header is an MP3's but for the layer, which is 0."""
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            if head[:3] == b"ID3" and len(head) == 10:   # tags first: past them
                a, b, c, d = head[6:]
                f.seek(10 + (a << 21 | b << 14 | c << 7 | d))
                head = f.read(2)
    except OSError:
        return False
    return len(head) >= 2 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0


WHOLE = 1 << 22   # the biggest piece FFmpeg takes of a WAV at once


def _loose_aac(path: str) -> int:
    """How many bytes of AAC a WAV holds with nothing between its frames that says where one
    ends (`ffmpeg -c:a copy sound.wav`), else 0. Cut into pieces, as FFmpeg reads a WAV,
    nearly every frame is broken; in one piece it finds them all."""
    try:
        with open(path, "rb") as f:
            if (head := f.read(12))[:4] != b"RIFF" or head[8:] != b"WAVE":
                return 0
            tag = 0
            while len(chunk := f.read(8)) == 8:
                name, size = chunk[:4], int.from_bytes(chunk[4:], "little")
                if name == b"data":
                    start = f.tell()
                    first = f.read(2)
                    framed = len(first) < 2 or first[0] == 0xFF and first[1] & 0xF6 == 0xF0
                    return 0 if framed or tag != 0xFF else min(
                        size, os.path.getsize(path) - start)
                skip = size + size % 2
                if name == b"fmt ":
                    tag = int.from_bytes(f.read(2), "little")
                    skip -= 2
                f.seek(skip, os.SEEK_CUR)
    except OSError:
        pass
    return 0


class _SourceError(Exception):
    """libsndfile couldn't open or read the file: ffmpeg gets a go (m4a/aac/video etc.)."""


def _stereo(x: np.ndarray) -> np.ndarray:
    if x.shape[1] == 1:
        return np.repeat(x, 2, axis=1)
    return x[:, :2] if x.shape[1] > 2 else x


def _sf_pieces(f, left: int):
    while left > 0:
        try:
            x = f.read(frames=min(f.samplerate, left), dtype="float32", always_2d=True)
        except Exception as e:  # noqa: BLE001 - libsndfile opened it but can't decode it
            raise _SourceError(e) from e
        if not len(x):
            return
        left -= len(x)
        yield x


@contextlib.contextmanager
def _sf_source(path: str):
    """(rate, pieces) of the file's first MAX_SECONDS, by libsndfile."""
    if _is_aac(path):
        raise _SourceError from ValueError("AAC")
    try:
        f = SoundReader(path)
    except Exception as e:  # noqa: BLE001
        raise _SourceError(e) from e
    with f:
        yield f.samplerate, _sf_pieces(f, int(MAX_SECONDS * f.samplerate))


class _Stopwatch:
    """Kills ffmpeg once it has been waited on for FFMPEG_TIMEOUT in all: only the time
    spent waiting for its audio counts, not the import's own work on each piece."""

    def __init__(self, p: subprocess.Popen, out):
        self.p, self.out, self.spent, self.since, self.fired = p, out, 0.0, None, False
        self.done = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="ffmpeg-timeout").start()

    def _run(self):
        while not self.done.wait(0.25):
            since = self.since
            if since is not None and self.spent + time.monotonic() - since > FFMPEG_TIMEOUT:
                self.fired = True
                self.p.kill()
                return

    def read(self, n: int) -> bytes:
        self.since = time.monotonic()
        try:
            return self.out.read(n)
        finally:
            self.spent += time.monotonic() - self.since
            self.since = None


def _ffmpeg_pieces(path: str, p: subprocess.Popen, err, watch: _Stopwatch):
    got = 0
    while True:
        b = watch.read(SR * 8)   # a second of f32le stereo
        if not b:
            break
        n = len(b) // 8 * 8
        got += n
        if n:
            yield np.frombuffer(b, np.float32, count=n // 4).reshape(-1, 2)
    code = p.wait()
    if watch.fired:
        raise DecodeError(_("ffmpeg took longer than {seconds}s", seconds=FFMPEG_TIMEOUT),
                          dl_why="timeout")
    if code != 0 or not got:
        err.seek(0)
        msg = err.read().decode(errors="ignore").strip()
        log.info("ffmpeg couldn't decode %s (rc=%s, got=%d): %s", path, code, got, msg)
        s = msg.lower()
        if ("does not contain any stream" in s or "matches no streams" in s
                or "output file is empty" in s or (code == 0 and not got)):
            dl_why, kind = "no-formats", ""
        elif ("invalid data found" in s or "could not find codec" in s
                or "unknown format" in s):
            dl_why, kind = "unsupported", ""
        elif code != 0 and not s:
            # ffmpeg exited non-zero with no stderr (e.g. missing DLL or killed by AV)
            dl_why, kind = "", f"ffmpeg-exit-{code & 0xFFFFFFFF}"
        else:
            dl_why, kind = "", ""
        # (one that ends with no word of why is itself broken or blocked)
        words = _needs_ffmpeg() if kind else _ffmpeg_words(msg)
        raise DecodeError(words, dl_why=dl_why, kind=kind)


@contextlib.contextmanager
def _ffmpeg_source(path: str, cause: BaseException | None = None):
    """(SR, pieces) of the file's first MAX_SECONDS, by ffmpeg (streamed, never all of
    its output at once). The process is gone when this ends, however it ends."""
    ff = _ffmpeg()
    if not ff:
        if not_a_sound(path):
            raise DecodeError(_("It isn't a sound file that can be read, or it's damaged."),
                              dl_why="unsupported") from cause
        from soundboard.core.reports import usage  # the name only, never the file
        usage.used_once("needs-ffmpeg")   # once a run: every pad and file asks again
        raise NeedsFFmpeg(_needs_ffmpeg()) from cause
    whole = []
    if loose := _loose_aac(path):
        if loose > WHOLE - 65536:   # (it rounds down to the WAV's block size, 2 bytes long)
            raise DecodeError(_("It isn't a sound file that can be read, or it's damaged."),
                              dl_why="unsupported") from cause
        whole = ["-fflags", "+noparse", "-max_size", str(WHOLE)]
    with tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen([ff, "-v", "error", "-format_whitelist", FORMATS, *whole,
                                  "-i", path, "-vn", "-t", str(MAX_SECONDS),
                                  "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:   # a broken ffmpeg: about the file's format, not the disk
            log.warning("FFmpeg wouldn't start: %s", e)
            broken = NeedsFFmpeg(_needs_ffmpeg())
            broken.ffmpeg = ff
            raise broken from e
        out = p.stdout
        assert out is not None   # stdout=PIPE
        watch = _Stopwatch(p, out)
        try:
            yield SR, _ffmpeg_pieces(path, p, err, watch)
        except DecodeError as e:
            e.ffmpeg = ff
            raise
        finally:
            watch.done.set()
            if p.poll() is None:
                p.kill()
            out.close()
            p.wait()


_UNSET = object()


class _Long(NamedTuple):
    """A sound over STREAM_S, imported straight into its cache (_read), or with no cache
    at all when it will play from its file (sounds.stream): audio None then."""
    audio: np.ndarray | None   # (n, 2) int16, mapped from the cache file
    gain: float          # level_gain() of it
    frames: int
    via_ffmpeg: bool


def _read(path: str, sid: str | None = None,
          store: Callable[[bool], Path | None] | None = None,
          stream_ok: bool = False) -> tuple[np.ndarray, bool] | _Long:
    """(audio as (n, 2) float32 at SR, decoded-by-ffmpeg?), or with `sid`, for a sound
    over STREAM_S: a _Long, its audio already in sid's cache and, when store(via_ffmpeg)
    names a file, saved there as it was decoded (write_stored's format).

    Only the first MAX_SECONDS are ever read: libsndfile is asked for that many
    frames and ffmpeg is given -t.
    stream_ok (an import): a sound of LONG_S and up that will play from its file
    (sounds.stream) gets no cache: a _Long with audio None."""
    if not os.path.exists(path):   # moved or deleted: ffmpeg's own words were shown
        raise Gone(path)
    try:
        return _read_from(path, sid, store, None, stream_ok)
    except _SourceError as e:
        log.debug("libsndfile can't read %s (%s); trying ffmpeg", path, e.__cause__)
        return _read_from(path, sid, store, e.__cause__, stream_ok)


def _read_from(path, sid, store, ffmpeg_cause, stream_ok=False):
    via_ffmpeg = ffmpeg_cause is not None
    src = _ffmpeg_source(path, ffmpeg_cause) if via_ffmpeg else _sf_source(path)
    from soundboard.sounds.storage.cachelimit import LONG_S
    with src as (rate, pieces):
        head, n = [], 0
        out: Path | None | object = _UNSET
        cache = True
        for x in pieces:
            head.append(_stereo(x))
            n += len(x)
            if sid is not None and n > STREAM_S * rate:
                if out is _UNSET:
                    out = store(via_ffmpeg) if store else None
                    # a long sound plays from its file (sounds.stream) when libsndfile
                    # can read that: the copy made here, or the file itself. Then no
                    # cache (a link played before it's added keeps one: its file is
                    # temporary). Only from LONG_S: a shorter one keeps its cache
                    cache = not stream_ok or (out is None and via_ffmpeg)
                if cache or n >= LONG_S * rate:
                    rest = (_stereo(x) for x in pieces)
                    return _stream(itertools.chain(head, rest), rate, sid,
                                   out, via_ffmpeg, cache=cache)  # pyright: ignore[reportArgumentType]
        if out is not _UNSET:   # between STREAM_S and LONG_S: into its cache, as before
            return _stream(iter(head), rate, sid, out, via_ffmpeg)  # pyright: ignore[reportArgumentType]
        data = np.concatenate(head) if head else np.zeros((0, 2), np.float32)
    del head
    if rate != SR:
        data = soxr.resample(data, rate, SR, quality="VHQ").astype(np.float32, copy=False)
    return np.ascontiguousarray(data, dtype=np.float32), via_ffmpeg


def _decode(path: str) -> tuple[np.ndarray, bool]:
    """(audio as (n, 2) float32 at SR, decoded-by-ffmpeg?), whole."""
    got = _read(path)
    assert not isinstance(got, _Long)   # only with a sid
    return got


def decode(path: str) -> np.ndarray:
    """Decode any audio file to (n, 2) float32 at SR with high-quality resampling."""
    return _decode(path)[0]


def _stream(pieces, rate: int, sid: str, store: Path | None, via_ffmpeg: bool,
            cache: bool = True) -> _Long:
    """The streamed half of _read: resample, then a second at a time measure the level
    and write the stored copy and the int16 cache. Exactly what decode → write_stored →
    level_gain → store_cached make of the whole thing: to_int16 turns a sound that
    goes over full scale down with the limiter (_under_full_scale, run a second at a
    time from the start), else only rounds it. The two are the same up to the first
    sample over the limiter's ceiling, so its copy starts there, and the rounded one
    stops at the first over full scale: two whole copies of a long song (1.4 GB each
    for two hours) are written only when it stays between the two.
    cache=False: a sound that will play from its file (sounds.stream): no cache, only
    its level, the stored copy and its waveform file (wave_path)."""
    if not cache:
        return _measure(pieces, rate, sid, store, via_ffmpeg)
    rs = soxr.ResampleStream(rate, SR, 2, dtype="float32", quality="VHQ") if rate != SR else None
    paths.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dest = cache_path(sid)
    tag = uuid.uuid4().hex[:8]   # unique: another thread may be writing this sound's cache
    tmp = {False: dest.with_name(f"{sid}.{tag}.tmp.npy"),
           True: dest.with_name(f"{sid}.{tag}.lim.tmp.npy")}
    lim = import_limiter()
    st = {"n": 0, "lim_n": 0, "skip": lim.la, "peak": 0.0}
    rms: list[np.ndarray] = []
    try:
        with contextlib.ExitStack() as stack:
            files = {False: stack.enter_context(open(tmp[False], "wb"))}
            files[False].write(bytes(_NPY_HEAD))
            out = stack.enter_context(_stored_writer(store)) if store is not None else None

            def limited(y):
                d = min(st["skip"], len(y))   # the limiter's first `la` frames are its delay
                y, st["skip"] = y[d:], st["skip"] - d
                y = y[:st["n"] - st["lim_n"]]
                if len(y):
                    if True in files:
                        files[True].write(_i16(y).tobytes())
                    st["lim_n"] += len(y)

            def start_limited():
                f = files[True] = stack.enter_context(open(tmp[True], "wb"))
                files[False].flush()
                left = _NPY_HEAD + st["lim_n"] * 4
                with open(tmp[False], "rb") as same:
                    while left:
                        left -= f.write(same.read(min(left, 1 << 22)))

            def second(x):
                st["peak"] = max(st["peak"], float(np.max(np.abs(x))))
                if True not in files and st["peak"] > 0.999 * lim.ceiling:
                    start_limited()
                if False in files and st["peak"] > 1.0:
                    files.pop(False).close()
                    tmp[False].unlink(missing_ok=True)
                rms.append(_block_rms(x))
                if out is not None:
                    out.write(x)
                if False in files:
                    files[False].write(_i16(x).tobytes())
                st["n"] += len(x)
                limited(lim.process(x))

            buf = np.zeros((0, 2), np.float32)

            def feed(y):
                nonlocal buf
                buf = np.concatenate([buf, y]) if len(buf) else y
                while len(buf) >= SR:
                    second(np.ascontiguousarray(buf[:SR], np.float32))
                    buf = buf[SR:]

            for x in pieces:
                feed(rs.resample_chunk(x) if rs is not None else x)
            if rs is not None:
                feed(rs.resample_chunk(np.zeros((0, 2), np.float32), last=True))
            if len(buf):
                second(np.ascontiguousarray(buf, np.float32))
            limited(lim.process(np.zeros((lim.la, 2), np.float32)))   # push the delay out
            for f in files.values():
                cachefiles._npy_header(f, st["n"])
        keep = tmp[st["peak"] > 1.0]
        try:
            keep.replace(dest)
            _refused.discard(dest)   # a new file there: in use again, not a leftover
        except OSError:   # dest mapped by audio still in use: play the new file where it is
            log.warning("couldn't put the cache of %s in place", sid, exc_info=True)
            dest = keep
        audio = mapped.load(dest)
        if dest == cache_path(sid) and len(audio) > WAVE_LONG:
            try:   # its waveform now, while the file is fresh in memory: a second's read
                wave_peaks(sid, dest, len(audio))
            except Exception:  # noqa: BLE001 - Edit sound makes it when it's opened
                log.debug("couldn't keep the waveform of %s", sid, exc_info=True)
    finally:
        for p in tmp.values():
            if p != dest:
                p.unlink(missing_ok=True)
    gain = _gain(float(st["peak"]), np.concatenate(rms) if rms else np.zeros(0, np.float32))
    return _Long(audio, gain, st["n"], via_ffmpeg)


def _measure(pieces, rate: int, sid: str, store: Path | None, via_ffmpeg: bool) -> _Long:
    """_stream without the cache: the level, the stored copy, the waveform file."""
    rs = soxr.ResampleStream(rate, SR, 2, dtype="float32", quality="VHQ") if rate != SR else None
    peak, n = 0.0, 0
    rms: list[np.ndarray] = []
    tops: list[np.ndarray] = []   # loudest |sample| of every WAVE_BLOCK frames
    buf = np.zeros((0, 2), np.float32)
    with contextlib.ExitStack() as stack:
        out = stack.enter_context(_stored_writer(store)) if store is not None else None

        def second(x):
            nonlocal peak, n
            a = np.abs(x).max(axis=1)
            peak = max(peak, float(a.max()) if len(a) else 0.0)
            rms.append(_block_rms(x))
            k = len(a) // WAVE_BLOCK * WAVE_BLOCK
            if k:
                tops.append(a[:k].reshape(-1, WAVE_BLOCK).max(axis=1))
            if k < len(a):
                tops.append(a[k:].max(keepdims=True))
            if out is not None:
                out.write(x)
            n += len(x)

        def feed(y):
            nonlocal buf
            buf = np.concatenate([buf, y]) if len(buf) else y
            while len(buf) >= SR:
                second(np.ascontiguousarray(buf[:SR], np.float32))
                buf = buf[SR:]

        for x in pieces:
            feed(rs.resample_chunk(x) if rs is not None else x)
        if rs is not None:
            feed(rs.resample_chunk(np.zeros((0, 2), np.float32), last=True))
        if len(buf):
            second(np.ascontiguousarray(buf, np.float32))
    if n > WAVE_LONG and tops:
        _save_wave(sid, _wave_of(np.concatenate(tops), n))
    gain = _gain(peak, np.concatenate(rms) if rms else np.zeros(0, np.float32))
    return _Long(None, gain, n, via_ffmpeg)


def load_original(meta: SoundMeta) -> np.ndarray:
    """int16 audio of the sound as imported (no effects): cache, else decode. A long
    sound whose file libsndfile can read is read from that file (sounds.stream) as
    float32 instead, nothing kept in the cache."""
    from soundboard.sounds.decode import stream
    if stream.long_enough(meta):
        got = stream.open_stream(meta, original=True)
        if got is not None:
            return got  # pyright: ignore[reportReturnType]  # stands in for the array
    data = load_cached(meta.id)
    if data is None:
        if os.path.exists(meta.file):
            # held, refused or only in the cloud: what Windows says. The decoders say it
            # isn't a sound, or to get FFmpeg
            winpath.check_readable(meta.file)
        got = _read(meta.file, meta.id)   # a long one goes straight into the cache
        data = got.audio if isinstance(got, _Long) else store_cached(meta.id, got[0])
    assert data is not None   # (only an import's read leaves a long one uncached)
    return data


def decode_int16(path: str) -> tuple[np.ndarray, float]:
    """(int16 audio, level_gain) of a file that isn't a sound of the library (a link
    played before it's added). A long one is streamed into a cache file of its own,
    like an import, and the file is deleted while it's mapped: its room (11 MB a minute)
    is free again once nothing plays it, or the app is gone. They used to stay until the
    library was next loaded. One that can't go yet is left for prune_cache."""
    sid = f"play-{uuid.uuid4().hex[:10]}"
    got = _read(path, sid)
    if isinstance(got, _Long):
        assert got.audio is not None   # (only an import's read leaves a long one uncached)
        cachefiles.unlink_cache(sid)
        return got.audio, got.gain
    return to_int16(got[0]), level_gain(got[0])


def load_sound(meta: SoundMeta, cancel: Callable[[], bool] | None = None,
               progress: Callable[[float], None] | None = None) -> np.ndarray:
    """int16 audio for a library sound as it plays, effects included. The first
    load after its effects change renders them (slow for long sounds); after that
    it is one file read. cancel, progress: see render_cached."""
    from engine.dsp import soundfx
    from soundboard.sounds.decode import stream
    if stream.can_stream(meta):   # played from its file, its changes made as it plays
        got = stream.open_stream(meta)
        if got is not None:
            return got  # pyright: ignore[reportReturnType]  # stands in for the array
    key = soundfx.key(meta.fx)
    if not key:
        return load_original(meta)
    data = load_cached(meta.id, key)
    if data is None:
        data = cachefiles.render_cached(meta.id, load_original(meta), meta.fx, cancel, progress)
    return data


def original_frames(meta: SoundMeta) -> int:
    """Length of a sound as imported (before effects or trim), in frames at SR:
    from the cache's header when it's there (no audio is read), else the file's."""
    p = cache_path(meta.id)
    try:
        if p.exists():
            return int(np.load(p, mmap_mode="r").shape[0])
    except Exception:  # noqa: BLE001
        log.debug("couldn't read the cache header of %s", meta.id, exc_info=True)
    from soundboard.sounds.decode import stream
    got = stream.file_info(meta.file)
    if got is not None:   # what a stream of it, or a decode, gives (soxr's count)
        return stream.out_len(got[1], got[0])
    try:
        info = sf.info(meta.file)
        return int(min(info.frames / info.samplerate, MAX_SECONDS) * SR)
    except Exception:  # noqa: BLE001 - m4a/video etc.: decode it
        return len(load_original(meta))


PEAK_READS = 4      # _sampled_peaks: short reads per waveform column of a long sound...
PEAK_CHUNK = 1024   # ...of this many frames (4 KB of int16 stereo: one page each)

WAVE_PEAKS = 2400        # the waveform kept beside a long sound's cache (<id>.wave.npy)
WAVE_LONG = 1 << 20      # frames (~22 s): longer than this, original_peaks uses it
WAVE_CHUNK = 1 << 20     # frames per read while making it (4 MB of int16 stereo)
WAVE_REST_S = 0.004      # between those reads: the disk stays free for what's playing
_wave_locks: dict[str, threading.Lock] = {}   # one read of a sound at a time
_wave_locks_lock = threading.Lock()


def original_peaks(meta: SoundMeta, n: int = 400) -> tuple[np.ndarray, float]:
    """(waveform peaks, length in seconds) of a sound as imported, for the trim
    control. Call it on a worker. A long sound's come from its waveform file
    (wave_peaks: read through once, then kept), never from scattered reads of its
    cache: on a file Windows hadn't read lately those took up to half a minute for
    a long song, flooding the disk the sound playing reads from. No cache yet: no
    peaks, the length from the file."""
    p = cache_path(meta.id)
    try:
        if not p.exists():
            got = _stream_peaks(meta, n)   # a long sound played from its file
            if got is not None:
                return got
        if p.exists():
            data = np.load(p, mmap_mode="r")
            frames = len(data)
            if n <= 0 or frames <= WAVE_LONG:
                return peaks(np.asarray(data), n), frames / SR
            del data   # (the map: wave_peaks reads the file itself)
            wave = wave_peaks(meta.id, p, frames)
            if wave is not None and n <= len(wave):
                return pool_peaks(wave, n), frames / SR
            return _sampled_peaks(np.load(p, mmap_mode="r"), n), frames / SR
    except Exception:  # noqa: BLE001
        log.debug("couldn't read the cache of %s for its waveform", meta.id, exc_info=True)
    return np.zeros(0, np.float32), original_length(meta)


WAVE_BLOCK = 1024   # frames per peak while a long sound's waveform is made from its file


def _wave_of(tops: np.ndarray, frames: int) -> np.ndarray:
    """WAVE_PEAKS peaks from the loudest sample of every WAVE_BLOCK frames."""
    edges = (np.linspace(0, frames, WAVE_PEAKS + 1)[:-1] // WAVE_BLOCK).astype(np.int64)
    edges = np.minimum(edges, len(tops) - 1)
    return np.clip(np.maximum.reduceat(tops.astype(np.float32), edges), 0.0, 1.0)


def _save_wave(sid: str, wave: np.ndarray) -> None:
    w = wave_path(sid)
    tmp = w.with_name(f"{w.stem}.{uuid.uuid4().hex[:8]}.tmp.npy")
    try:
        paths.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.save(tmp, wave.astype(np.float32))
        os.replace(tmp, w)
    except OSError:   # (read-only, full: it's made again next time)
        log.debug("couldn't keep the waveform of %s", sid, exc_info=True)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _stream_peaks(meta: SoundMeta, n: int) -> tuple[np.ndarray, float] | None:
    """original_peaks of a long sound played from its file (sounds.stream): its waveform
    file, made once by reading the file through (on this worker, resting between
    pieces so the disk and the decoder stay free for what's playing). None: not one."""
    from soundboard.sounds.decode import stream
    if not stream.long_enough(meta):
        return None
    src = stream.open_stream(meta, original=True)
    if src is None:
        return None
    frames = len(src)
    if n <= 0:
        return np.zeros(0, np.float32), frames / SR
    with _wave_locks_lock:
        lock = _wave_locks.setdefault(meta.id, threading.Lock())
    with lock:
        w = wave_path(meta.id)
        wave = None
        try:
            if w.stat().st_mtime >= os.stat(meta.file).st_mtime:
                kept = np.load(w)
                if kept.shape == (WAVE_PEAKS,) and kept.dtype == np.float32:
                    wave = kept
        except (OSError, ValueError):
            pass   # none yet, or damaged: made again
        if wave is None:
            tops = []
            for a in range(0, frames, WAVE_CHUNK):
                x = np.abs(src.read(a, min(frames, a + WAVE_CHUNK))).max(axis=1)
                k = len(x) // WAVE_BLOCK * WAVE_BLOCK
                if k:
                    tops.append(x[:k].reshape(-1, WAVE_BLOCK).max(axis=1))
                if k < len(x):
                    tops.append(x[k:].max(keepdims=True))
                time.sleep(WAVE_REST_S)
            if not tops:
                return np.zeros(0, np.float32), frames / SR
            wave = _wave_of(np.concatenate(tops), frames)
            _save_wave(meta.id, wave)
    return pool_peaks(wave, n), frames / SR


def pool_peaks(wave: np.ndarray, n: int) -> np.ndarray:
    """`wave`'s peaks in n equal slices (the loudest of each): a smaller waveform."""
    if n >= len(wave):
        return np.asarray(wave, np.float32)
    at = np.linspace(0, len(wave), n + 1).astype(np.int64)[:-1]
    return np.maximum.reduceat(np.asarray(wave, np.float32), at)


def wave_path(sid: str) -> Path:
    """The waveform file kept beside a sound's cache (unlink_cache deletes it with it)."""
    return cache_path(sid).with_name(f"{sid}.wave.npy")


def wave_peaks(sid: str, cache: Path, frames: int) -> np.ndarray | None:
    """WAVE_PEAKS peaks of a sound's cache, from its waveform file, or made once by
    reading the cache through in order and saved there. None: the cache couldn't be
    read that way (an odd one: the caller samples it instead)."""
    with _wave_locks_lock:
        lock = _wave_locks.setdefault(sid, threading.Lock())
    with lock:   # (Edit's small and big waveform ask at once: one reads, one waits)
        w = wave_path(sid)
        try:
            if w.stat().st_mtime >= cache.stat().st_mtime:
                kept = np.load(w)
                if kept.shape == (WAVE_PEAKS,) and kept.dtype == np.float32:
                    return kept
        except (OSError, ValueError):
            pass   # none yet, or damaged: made again
        wave = _read_wave(cache, frames)
        if wave is None:
            return None
        tmp = w.with_name(f"{w.stem}.{uuid.uuid4().hex[:8]}.tmp.npy")
        try:
            np.save(tmp, wave)
            os.replace(tmp, w)
        except OSError:   # (read-only, full: it's made again next time)
            log.debug("couldn't keep the waveform of %s", sid, exc_info=True)
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        return wave


def _read_wave(cache: Path, frames: int) -> np.ndarray | None:
    """WAVE_PEAKS peaks of an int16 cache file, read from start to end WAVE_CHUNK
    frames at a time (the GIL is free while each read waits for the disk)."""
    data = np.load(cache, mmap_mode="r")
    if data.dtype != np.int16 or data.ndim != 2 or not data.flags.c_contiguous:
        return None
    ch, offset = data.shape[1], data.offset
    del data
    edges = np.linspace(0, frames, WAVE_PEAKS + 1).astype(np.int64)
    hi = np.zeros(WAVE_PEAKS, np.int32)   # loudest |sample| per column, int16 units
    buf = np.empty((min(WAVE_CHUNK, frames), ch), np.int16)
    with open(cache, "rb", buffering=0) as f:
        f.seek(offset)
        a = 0
        while a < frames:
            k = min(len(buf), frames - a)
            view = buf[:k]
            raw = memoryview(view).cast("B")
            got = 0
            while got < len(raw):
                r = f.readinto(raw[got:])
                if not r:
                    return None   # shorter than its header says
                got += r
            # the columns this chunk touches: the one open at `a`, and those starting in it
            c0 = int(np.searchsorted(edges, a, "right")) - 1
            c1 = int(np.searchsorted(edges, a + k, "left"))
            at = np.clip(edges[c0:c1] - a, 0, k - 1)
            at[0] = 0
            top = np.zeros(len(at), np.int32)
            for c in range(ch):   # max and -min: abs of -32768 is still -32768 in int16
                col = view[:, c]
                top = np.maximum(top, np.maximum.reduceat(col, at).astype(np.int32))
                top = np.maximum(top, -np.minimum.reduceat(col, at).astype(np.int32))
            hi[c0:c1] = np.maximum(hi[c0:c1], top)
            a += k
            if a < frames:
                time.sleep(WAVE_REST_S)
    return np.clip(hi.astype(np.float32) * np.float32(1 / I16), 0.0, 1.0)


def original_length(meta: SoundMeta) -> float:
    """original_peaks()'s length without its peaks: the cache's header, no audio read
    (the Edit dialog opens with this and gets the peaks from a worker)."""
    try:
        return original_frames(meta) / SR
    except Exception:  # noqa: BLE001 - the file is gone: nothing to trim
        return 0.0


def _sampled_peaks(data: np.ndarray, n: int) -> np.ndarray:
    """peaks() of a memory-mapped (m, 2) array, touching only PEAK_READS chunks of
    PEAK_CHUNK frames per column (every frame of a short one). A plain stride over
    the whole file would still read every page of it."""
    if n <= 0 or len(data) <= n * PEAK_READS * PEAK_CHUNK:
        return peaks(np.asarray(data), n)
    edges = np.linspace(0, len(data), n + 1)
    width = edges[1] - edges[0]
    offsets = (np.arange(PEAK_READS) + 0.5) * (width / PEAK_READS) - PEAK_CHUNK / 2
    starts = np.clip((edges[:-1, None] + offsets).astype(np.int64), 0, len(data) - PEAK_CHUNK)
    picked = np.asarray(data[(starts[..., None] + np.arange(PEAK_CHUNK)).ravel()])
    return peaks(picked, n)   # n equal slices of it = each column's own chunks


# Audio the library makes itself (a download, a recording) is kept as Settings > Data
# & quality's Sound quality says (quality.SAVE_FORMATS). MP3 by default: it plays in
# anything, and is
# ~a quarter of a FLAC that holds no more than the compressed download did. ~V2 VBR
# (~190 kbps on music). libsndfile's MP3 starts on time and keeps the length (no
# encoder gap before a pad's hit). FLAC where it can't write MP3 (an old system
# libsndfile). Only the saved file: a sound plays from its cache, made at import from
# the audio as it came.
# The MP3's size is the Sound quality choice (quality.MP3_QUALITIES; "high", the default,
# is the ~V2 every MP3 was saved at before there was a choice).
_CAN_MP3 = "MP3" in sf.available_formats()
MP3_QUALITY = 0.2   # libsndfile's compression_level at "high": 0 best .. 1 smallest
SHRINK_OVER = 1.25  # a file from the PC is re-saved only when it's this much bigger than
#                     the picked quality would make it (a 128k MP3 stays one at "good")


def stored_ext() -> str:
    from soundboard.online.network import quality
    return ".mp3" if quality.current.save_format == "mp3" and _CAN_MP3 else ".flac"


def _mp3_setting() -> tuple[float, str, int]:
    from soundboard.online.network import quality
    return quality.MP3_QUALITIES.get(quality.current.mp3_quality,
                                     quality.MP3_QUALITIES["high"])


def shrinks(path: str | Path) -> bool:
    """A plain audio file added from the PC that the picked Sound quality would save
    smaller: only below "high" (there, as before, a file from the PC stays as it is),
    and only when it would come out SHRINK_OVER times smaller or more. Reads the file's
    header for its length; a file it can't read that way stays as it is."""
    from soundboard.online.network import quality
    q = quality.current
    if q.save_format != "mp3" or q.mp3_quality == "high" or not _CAN_MP3:
        return False
    try:
        secs = sf.info(str(path)).duration
        size = Path(path).stat().st_size
    except Exception:  # noqa: BLE001  (not one libsndfile reads: kept as it is)
        return False
    if secs <= 0:
        return False
    return size * 8 / secs / 1000 > _mp3_setting()[2] * SHRINK_OVER


def _stored_writer(dest: Path) -> sf.SoundFile:
    """An open writer for library audio ((n, 2) at SR), in the format `dest`'s extension says."""
    if dest.suffix.lower() == ".mp3":
        level, mode, _kbps = _mp3_setting()
        return sf.SoundFile(dest, "w", SR, 2, format="MP3", compression_level=level,
                            bitrate_mode=mode)
    return sf.SoundFile(dest, "w", SR, 2, subtype="PCM_16")


def open_long(path: str | Path) -> np.ndarray | None:
    """The audio of a long file of the app's own (a saved clip, a recording), read from it
    as it's used (sounds.stream) instead of held in memory: two hours are 2.6 GB. None for
    a short one, or one that can't be: read it in."""
    from soundboard.sounds.decode import stream
    return stream.open_file(str(path))  # pyright: ignore[reportReturnType]  # stands in for the array


def write_stored(dest: Path, data: np.ndarray) -> None:
    """Write library audio ((n, 2) at SR) to `dest`, as its extension says."""
    with _stored_writer(dest) as f:
        f.write(data)
