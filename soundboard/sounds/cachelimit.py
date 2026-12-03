"""How much room the decoded-audio cache (cachefiles) may take.

Every sound is kept unpacked in CACHE_DIR so a press starts it at once: about 44 MB for
a four-minute song, ten times its MP3. A library of 1,000 songs filled 37 GB. So the
cache has three modes (Settings > General > Storage, and the "Your sounds take a lot of
space" pop-up once it passes BIG_BYTES):

- "fast" (the default): every sound stays unpacked, as before.
- "lite": long sounds (LONG_S and up) keep at most `cache_cap_gb` between them; the
  ones played least lately are packed away again (their cache files deleted) and come
  back on their next press, which waits while the file is read again (~0.5-2 s).
- "off": long sounds are only unpacked while they play.

Short sounds always stay unpacked: they're small, and they're the ones pressed fast.
The sound's own file is never touched; only the copy in the cache goes.
"""
from __future__ import annotations

import contextlib
import logging
import os
import time
from pathlib import Path

from soundboard.sounds import paths
from soundboard.sounds.cachefiles import cache_path

log = logging.getLogger(__name__)

MODES = ("fast", "lite", "off")
CAPS_GB = (1, 2, 5, 10)          # what Lite can keep (Settings' and the pop-up's sizes)
DEFAULT_CAP_GB = 2
BIG_BYTES = 10 * 2**30           # the pop-up comes once the cache passes this, in "fast"
# "long songs", as Settings and the pop-up say: its own number, not mapped.MAP_MIN_BYTES
# (that one moved to 10 s for RAM, and a 12 s clip isn't a song to wait a second for)
LONG_S = 30.0


def mode(cfg) -> str:
    m = getattr(cfg, "cache_mode", "fast")
    return m if m in MODES else "fast"


def cap_bytes(cfg) -> int | None:
    """What long sounds may keep between them, None for no limit ("fast")."""
    m = mode(cfg)
    if m == "fast":
        return None
    if m == "off":
        return 0
    gb = getattr(cfg, "cache_cap_gb", DEFAULT_CAP_GB)
    return int((gb if gb in CAPS_GB else DEFAULT_CAP_GB) * 2**30)


def is_long(meta) -> bool:
    return meta.duration >= LONG_S


def _files(sid: str) -> list[Path]:
    """A sound's cache files of audio (its original and effects versions): not its
    small waveform file, which keeps its pad's waveform drawn while it's packed away."""
    try:
        return [p for p in paths.CACHE_DIR.glob(f"{sid}*.npy")
                if (p.stem == sid or p.stem.startswith(sid + "."))
                and not p.name.endswith((".wave.npy", ".tmp.npy"))]
    except OSError:
        return []


def has_cache(meta) -> bool:
    """Is this sound's audio, effects included, unpacked already (a load is one read)?"""
    from soundboard.audio import soundfx
    return cache_path(meta.id, soundfx.key(meta.fx)).exists()


def size() -> int:
    """Bytes the cache folder takes now."""
    total = 0
    try:
        for p in paths.CACHE_DIR.iterdir():
            with contextlib.suppress(OSError):
                total += p.stat().st_size
    except OSError:
        pass
    return total


def touch(sid: str) -> None:
    """Mark a sound's cache as just used (its files' times): trim keeps it longest."""
    now = time.time()
    for p in _files(sid):
        with contextlib.suppress(OSError):
            os.utime(p, (now, now))


def usage(sids) -> dict[str, tuple[int, float]]:
    """{sid: (bytes, last used)} of the given sounds' cache files (ones with any): one
    look through the folder, not one per sound (a board of 1,000 songs)."""
    want = set(sids)
    out: dict[str, tuple[int, float]] = {}
    try:
        entries = list(os.scandir(paths.CACHE_DIR))
    except OSError:
        return out
    for e in entries:
        name = e.name
        if not name.endswith(".npy") or name.endswith((".wave.npy", ".tmp.npy")):
            continue
        sid = name.split(".")[0]
        if sid not in want:
            continue
        with contextlib.suppress(OSError):
            st = e.stat()
            n, t = out.get(sid, (0, 0.0))
            out[sid] = (n + st.st_size, max(t, st.st_mtime))
    return out


def to_drop(cap: int, use: dict[str, tuple[int, float]], keep: set[str]) -> list[str]:
    """The sounds to pack away so the rest fit in `cap` bytes: the ones used least
    lately first, never one in `keep` (playing, or open in Edit sound)."""
    total = sum(n for n, _t in use.values())
    out = []
    for sid, (n, _t) in sorted(use.items(), key=lambda kv: kv[1][1]):
        if total <= cap:
            break
        if sid in keep:
            continue
        out.append(sid)
        total -= n
    return out


def drop(sid: str) -> int:
    """Delete a sound's unpacked audio (not its waveform). Bytes freed. A file still
    mapped by audio on its way out can't go yet (Windows): the next trim takes it."""
    freed = 0
    for p in _files(sid):
        try:
            n = p.stat().st_size
            p.unlink()
            freed += n
        except OSError:
            log.debug("cache file %s is still in use; left for the next trim", p.name)
    return freed
