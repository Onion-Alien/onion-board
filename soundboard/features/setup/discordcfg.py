"""Discord's own voice settings, read from its files: which ones are wiping out sounds.

Discord keeps its voice settings in its web storage (a LevelDB folder under
%APPDATA%\\discord\\Local Storage\\leveldb), as JSON under the key "MediaEngineStore".
Measured on a real Discord (2026-10-07, What Is Love through Straight into my mic,
recorded from Discord's own Mic Test playback):

  Studio profile           Discord opens the mic around every Windows audio effect:
                           Straight into my mic never reaches it (nothing at all).
  Voice Isolation / Krisp  music lasts about a second, then it's wiped out.
  Echo cancellation        the level dips and pumps; 0.62 vs 0.85 on the sound match.
  Custom, all of it off    the song comes through (0.93 of the original, sounds at 100%).

Echo cancellation is still what keeps the speakers out of the mic: on laptop speakers
the built-in mic hears everything the PC plays, and with it off all of that goes into
the call. So it only counts as a problem for someone on headphones (config hear_on).

With the virtual cable Studio is the clean choice (the cable has no effects to skip),
so what counts as a problem depends on the route.

read() is a scan for the JSON, not a LevelDB reader: Discord writes the store to the
.log file as plain text and only rewrites it into tables now and then (`_unframed` first
takes out the log's block headers: a store across a block's edge has one in the middle). A
store that can't be found or parsed is None ("don't know"), never a guess. Discord writes
the store some seconds to a minute after a change, so a check can lag behind it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from soundboard.core.diagnostics import exitwatch

log = logging.getLogger(__name__)

# the desktop clients, each with its own settings: (folder under %APPDATA%, name)
CLIENTS = (("discord", "Discord"), ("discordptb", "Discord PTB"),
           ("discordcanary", "Discord Canary"), ("discorddevelopment", "Discord Development"))
MAX_JSON = 400_000   # the store is ~10 kB; per-user volumes can grow it
LOG_BLOCK, LOG_HEADER = 32768, 7   # a LevelDB log's blocks and each fragment's header (_unframed)
STEPS = 256          # how many steps of a decoding loop go by between looks at the clock (_breathe)
WORK_S, PAUSE_MAX_S = 0.001, 0.01   # it pauses after this much work, for as long as that took
# this thread's reads pause for the window; off for the one on quit: no window left to
# keep smooth, and quitting waits for it (AlertControl.discord_quit)
PAUSES: ContextVar[bool] = ContextVar("discord_read_pauses", default=True)

# what's wrong, in the order it matters: the first ones wipe sounds out completely
STUDIO = "studio"            # Studio profile, on the mic: Discord skips Onion Board
BYPASS = "bypass"            # "Bypass System Audio Input Processing", on the mic: same
ISOLATION = "isolation"      # Voice Isolation profile: Krisp is always on
KRISP = "krisp"              # Noise Suppression: Krisp
SUPPRESSION = "suppression"  # Noise Suppression: Standard
ECHO = "echo"                # Echo Cancellation
AGC = "agc"                  # Automatic Gain Control
VAD = "vad"                  # Advanced Voice Activity: Krisp decides when you talk
AUTO = "auto"                # "Automatically determine input sensitivity" (Voice Activity)
ORDER = (STUDIO, BYPASS, VAD, AUTO, ISOLATION, KRISP, SUPPRESSION, ECHO, AGC)
WIPES = (STUDIO, BYPASS, VAD, AUTO, ISOLATION, KRISP, SUPPRESSION)   # the ones that remove sounds


@dataclass(frozen=True)
class Settings:
    client: str                # "Discord", "Discord Canary", ...
    profile: str               # "CUSTOM", "STUDIO", "VOICE_ISOLATION", "" (older Discord)
    krisp: bool
    suppression: bool
    echo: bool
    agc: bool
    bypass: bool
    vad: bool                  # Voice Activity mode with Advanced Voice Activity (Krisp)
    input_device: str          # Windows endpoint id, or "default"
    stamp: float               # when the file it came from was written
    auto: bool = False         # Voice Activity with its sensitivity set automatically
    ptt: bool = False          # Input Mode: Push to Talk

    def problems(self, on_mic: bool, headphones: bool = False) -> list[str]:
        """What in these settings changes or removes sounds, ORDER first-worst.
        `on_mic`: Straight into my mic (Studio and Bypass skip it); on the virtual
        cable they're the clean choice. `headphones`: echo cancellation counts too
        (on speakers it's what keeps the PC's sound out of the call)."""
        p = self.profile.upper()
        out = []
        if p == "STUDIO":
            return [STUDIO] if on_mic else []
        if self.bypass and on_mic:
            out.append(BYPASS)
        if self.vad:   # a real call (not the Mic Test): ~90% of a song cut, measured
            out.append(VAD)
        elif self.auto:   # a real call: 8-32% of a song cut in bursts, measured
            out.append(AUTO)
        if p and p not in ("CUSTOM", "STUDIO"):   # Voice Isolation, or a newer preset
            out.append(ISOLATION)
            return out
        if self.krisp:
            out.append(KRISP)
        if self.suppression:
            out.append(SUPPRESSION)
        if self.echo and headphones:
            out.append(ECHO)
        if self.agc:
            out.append(AGC)
        return out


def _appdata() -> Path | None:
    a = os.environ.get("APPDATA")
    return Path(a) if a else None


def _folder(client_dir: str, appdata: Path | None = None) -> Path | None:
    base = appdata or _appdata()
    return base / client_dir / "Local Storage" / "leveldb" if base else None


def _files(folder: Path) -> list[Path]:
    """The folder's data files, newest first: .log before the tables (it holds the
    latest writes), then by LevelDB's file number."""
    try:
        files = [p for p in folder.iterdir() if p.suffix in (".log", ".ldb")]
    except OSError:
        return []

    def rank(p: Path):
        num = int(re.sub(r"\D", "", p.stem) or 0)
        return (p.suffix == ".log", num)
    return sorted(files, key=rank, reverse=True)


def _breathe(since: float) -> float:
    """Called now and then by the decoding loops, with when they last paused: after WORK_S
    of work, a pause as long as the work took. A loop in Python takes its lock straight
    back each time the window gets a turn, so the window waited again after every small
    step: 3.5x slower while a 10 MB table was read, for seconds on a slow PC. Half the
    time is the window's this way, on a fast PC and a slow one. Returns the new start."""
    worked = time.perf_counter() - since
    if worked < WORK_S or not PAUSES.get():
        return since
    time.sleep(min(worked, PAUSE_MAX_S))
    return time.perf_counter()


def _unframed(data: bytes) -> bytes:
    """A LevelDB log without its framing: 32 kB blocks of fragments, each with a 7-byte
    header (crc 4, length 2, type 1), so a record can be cut in two by a header. Anything
    that doesn't read as that: the bytes as they are, for the scan to do what it can."""
    out, i = bytearray(), 0
    step, since = 0, time.perf_counter()
    while i + LOG_HEADER <= len(data):
        step += 1
        if not step % STEPS:
            since = _breathe(since)
        left = LOG_BLOCK - i % LOG_BLOCK
        if left < LOG_HEADER:   # too small for a header: padding up to the next block
            i += left
            continue
        length, kind = int.from_bytes(data[i + 4:i + 6], "little"), data[i + 6]
        if not length and not kind:   # zeros to the end of the block
            i += left
            continue
        if not 1 <= kind <= 4 or length > left - LOG_HEADER:
            return data
        out += data[i + LOG_HEADER:i + LOG_HEADER + length]
        i += LOG_HEADER + length
    return bytes(out)


def _varint(b: bytes | bytearray, i: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if c < 0x80:
            return v, i
        shift += 7


def unsnappy(b: bytes) -> bytearray:
    """Snappy decompression (the format LevelDB packs table blocks with). The size is
    known up front, so it fills one buffer: grown copy by copy, a big table's buffer was
    copied again and again, each time with Python's lock held (the window waited on it,
    for seconds on a PC short of memory). That buffer is the answer: a last copy of it
    into bytes was one more."""
    n, i = _varint(b, 0)
    end = len(b)
    if n > 32 * end + 32:   # more than any Snappy data packs into: a broken length
        raise ValueError("bad snappy length")
    out = bytearray(n)
    o = 0
    step, since = 0, time.perf_counter()
    while i < end:
        step += 1
        if not step % STEPS:
            since = _breathe(since)
        tag = b[i]
        i += 1
        kind = tag & 3
        if kind == 0:   # literal
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(b[i:i + nb], "little")
                i += nb
            ln += 1
            if i + ln > end or o + ln > n:
                raise ValueError("bad snappy literal")
            out[o:o + ln] = b[i:i + ln]
            o += ln
            i += ln
            continue
        if kind == 1:
            ln, off = ((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | b[i]
            i += 1
        elif kind == 2:
            ln, off = (tag >> 2) + 1, int.from_bytes(b[i:i + 2], "little")
            i += 2
        else:
            ln, off = (tag >> 2) + 1, int.from_bytes(b[i:i + 4], "little")
            i += 4
        if off <= 0 or off > o or o + ln > n:
            raise ValueError("bad snappy copy")
        start = o - off
        if off >= ln:
            out[o:o + ln] = out[start:start + ln]
        else:   # an overlapping copy repeats the last `off` bytes
            out[o:o + ln] = (out[start:o] * (ln // off + 1))[:ln]
        o += ln
    if o != n:
        raise ValueError("bad snappy length")
    return out


def _block(data: bytes, off: int, size: int) -> bytes | bytearray:
    raw = data[off:off + size]
    kind = data[off + size] if off + size < len(data) else 0
    return unsnappy(raw) if kind == 1 else raw


def table_blocks(data: bytes) -> list[bytes | bytearray]:
    """A LevelDB table (.ldb)'s data blocks, uncompressed: the footer points at the
    index block, whose values point at the data blocks."""
    if len(data) < 48 or data[-8:] != bytes.fromhex("57fb808b247547db"):
        return []
    foot = data[-48:]
    _meta_off, i = _varint(foot, 0)
    _meta_size, i = _varint(foot, i)
    idx_off, i = _varint(foot, i)
    idx_size, i = _varint(foot, i)
    idx = _block(data, idx_off, idx_size)
    nrest = int.from_bytes(idx[-4:], "little")
    end = len(idx) - 4 - 4 * nrest
    out, i = [], 0
    since = time.perf_counter()
    while i < end:
        since = _breathe(since)   # many small blocks, each too short for a pause of its own
        _shared, i = _varint(idx, i)
        nonshared, i = _varint(idx, i)
        vlen, i = _varint(idx, i)
        i += nonshared
        off, j = _varint(idx, i)
        size, _ = _varint(idx, j)
        i += vlen
        out.append(_block(data, off, size))
    return out


STORE_START = b'{"default":{'


def _newest_store(blocks: list[bytes | bytearray]) -> dict | None:
    """The store written last in a table's blocks. A table is sorted by key, and one key's
    versions newest first (LevelDB's InternalKeyComparator): the other way round from a
    log. So only a key's first entry counts, also when its older ones run on into the
    next block, and a key whose first entry is a deletion has no store. The same store
    under several keys (another site address): the one with the highest sequence number."""
    found, newest, last = None, -1, None
    step, since = 0, time.perf_counter()
    for blk in blocks:
        end = len(blk) - 4 - 4 * int.from_bytes(blk[-4:], "little")
        i, key = 0, b""
        while i < end:
            step += 1
            if not step % STEPS:
                since = _breathe(since)
            shared, i = _varint(blk, i)
            nonshared, i = _varint(blk, i)
            size, i = _varint(blk, i)
            # (a key is stored as what differs from the one before)
            key = key[:shared] + bytes(blk[i:i + nonshared])
            at = i + nonshared
            i = at + size
            # a key ends in 8 bytes: its type (0: deleted), then its sequence number
            user, mark = key[:-8], int.from_bytes(key[-8:], "little")
            if user == last:
                continue   # an older version
            last = user
            if mark & 0xFF and mark >> 8 > newest and blk.find(STORE_START, at, i) >= 0:
                store = _latest_store(blk[at:i])
                if store is not None:
                    found, newest = store, mark >> 8
    return found


# the parsed store per table file: tables never change once written
_TABLES: dict[tuple, dict | None] = {}


def _table_store(f: Path, data: bytes, st) -> dict | None:
    key = (str(f), st.st_size, st.st_mtime)
    if key not in _TABLES:
        found = None
        exitwatch.reading_table(len(data))
        try:
            found = _newest_store(table_blocks(data))
        except (ValueError, IndexError):
            exitwatch.bad_table()
            log.debug("couldn't read %s", f, exc_info=True)
        _TABLES[key] = found
    return _TABLES[key]


VOICE_KEYS = ("echoCancellation", "modeOptions", "activeInputProfile", "noiseCancellation")


def _latest_store(data: bytes | bytearray) -> dict | None:
    """The last MediaEngineStore JSON in some bytes that parses: found by its value
    ({"default": {... voice settings ...}}), since a table may store the key cut short."""
    dec = json.JSONDecoder()
    pos = len(data)
    while True:
        j = data.rfind(STORE_START, 0, pos)
        if j < 0:
            return None
        pos = j
        try:
            obj, _ = dec.raw_decode(data[j:j + MAX_JSON].decode("utf-8", "replace"))
        except ValueError:   # cut off
            continue
        d = obj.get("default") if isinstance(obj, dict) else None
        if isinstance(d, dict) and any(k in d for k in VOICE_KEYS):
            return obj


def parse(store: dict, client: str = "Discord", stamp: float = 0.0) -> Settings:
    d = store.get("default", {})

    def flag(k: str, default: bool) -> bool:
        v = d.get(k, default)
        return v if isinstance(v, bool) else default
    # Discord's own defaults, for a key it hasn't written yet
    return Settings(client=client, profile=str(d.get("activeInputProfile") or ""),
                    krisp=flag("noiseCancellation", True),
                    suppression=flag("noiseSuppression", False),
                    echo=flag("echoCancellation", True),
                    agc=flag("automaticGainControl", True),
                    bypass=flag("bypassSystemInputProcessing", False),
                    vad=str(d.get("mode", "VOICE_ACTIVITY")) == "VOICE_ACTIVITY"
                    and (d.get("modeOptions") or {}).get("vadUseKrisp", True) is not False,
                    input_device=str(d.get("inputDeviceId") or "default"),
                    stamp=stamp,
                    auto=str(d.get("mode", "VOICE_ACTIVITY")) == "VOICE_ACTIVITY"
                    and (d.get("modeOptions") or {}).get("autoThreshold", True) is not False,
                    ptt=str(d.get("mode", "VOICE_ACTIVITY")) == "PUSH_TO_TALK")


def file_store(f: Path) -> tuple[dict | None, float]:
    """One data file's newest store (None: none in it, or it can't be read) and the
    file's time. A table read before isn't read again: tables never change once
    written, and a check reading every one each time read megabytes to find nothing new."""
    try:
        st = f.stat()
        if f.suffix == ".log":
            return _latest_store(_unframed(f.read_bytes())), st.st_mtime
        key = (str(f), st.st_size, st.st_mtime)
        if key in _TABLES:
            return _TABLES[key], st.st_mtime
        return _table_store(f, f.read_bytes(), st), st.st_mtime
    except OSError:   # Discord holds the LOCK file only; a table can vanish mid-scan
        return None, 0.0


def read_client(client_dir: str, name: str, appdata: Path | None = None) -> Settings | None:
    folder = _folder(client_dir, appdata)
    if folder is None or not folder.is_dir():
        return None
    for f in _files(folder):
        store, stamp = file_store(f)
        if store is not None:
            return parse(store, name, stamp)
    return None


def read(appdata: Path | None = None) -> list[Settings]:
    """Every installed Discord client's voice settings that could be read, the most
    recently changed first."""
    out = []
    for d, name in CLIENTS:
        try:
            s = read_client(d, name, appdata)
        except Exception:  # noqa: BLE001 - never let a strange file break the board
            log.debug("reading %s's settings failed", name, exc_info=True)
            s = None
        if s is not None:
            out.append(s)
    return sorted(out, key=lambda s: -s.stamp)


def signature(appdata: Path | None = None) -> tuple:
    """Cheap: the clients' newest file sizes and times, to re-read only on change."""
    sig = []
    for d, _name in CLIENTS:
        folder = _folder(d, appdata)
        if folder is None or not folder.is_dir():
            continue
        for f in _files(folder)[:2]:
            try:
                st = f.stat()
                sig.append((str(f), st.st_size, st.st_mtime))
            except OSError:
                pass
    return tuple(sig)
