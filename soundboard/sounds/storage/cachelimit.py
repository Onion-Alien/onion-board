"""How much room the decoded-audio cache (cachefiles) may take.

Short sounds are kept unpacked in CACHE_DIR so a press starts them at once. Long sounds
(LONG_S and up) play straight from their own files (soundboard.sounds.decode.stream) and take
no room here, except one whose changes a stream can't make as it plays (effects,
keep-pitch speed, reverse, an AI voice, a file only FFmpeg reads): that one is rendered
into the cache. Those renders are kept to CAP_BYTES between them: the ones played least
lately are packed away again (their cache files deleted) and rendered again on their
next press.

Before long sounds played from their files, every sound was unpacked (about 44 MB for
a four-minute song; a library of 1,000 songs filled 37 GB) and Settings had three
modes for it ("fast", "lite", "off", with a pop-up once it passed 10 GB). Those went;
their settings (cache_mode, cache_cap_gb, cache_big_asked) are still read and kept in
config.json, so an older version given it back finds them as it left them.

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
from soundboard.sounds.storage.cachefiles import cache_path

log = logging.getLogger(__name__)

CAP_BYTES = 2 * 2**30   # what long sounds' renders may keep between them
# "long songs": its own number, not mapped.MAP_MIN_BYTES (that one moved to 10 s for
# RAM, and a 12 s clip isn't a song to wait a second for)
LONG_S = 30.0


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
    from engine.dsp import soundfx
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
    from engine.playback import sharestore   # (it imports the audio side)
    now = time.time()
    for p in _files(sid):
        with contextlib.suppress(OSError):
            before = p.stat()
            os.utime(p, (now, now))
            sharestore.retimed(p, before)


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
