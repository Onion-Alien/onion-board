"""Every saved change to each sound, so Edit sound's History can take one back.

One file per sound in %APPDATA%\\OnionBoard\\edit-history\\ (`<sound id>.jsonl`), a line
per change, oldest first:

    {"t": 1760000000.0, "s": {"name": "Airhorn", "volume": 1.0, "fx": {...}, ...}}

`s` is how the sound was from then on (FIELDS). The first line of a file has "first": true:
how it was before the first change that was logged. "file": true: the change also replaced
the sound's file (Save over the original, or a cut deleted from it for good), so the
versions before it don't fit the file any more and can't be brought back.

note() is called by the thread that writes config.json, with the settings as they were on
the disk and as they are now, so a change is logged wherever it was made (Edit sound, the
pad's menu, a rename) and never on the window's thread. A change that the next one followed
before it could be written is logged along with that one (replaced()). The files together
stay under MAX_BYTES: over it, the oldest changes of all the sounds go first. They never
leave this PC: no backup, sound pack or report has them.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from engine.dsp import soundfx
from soundboard.sounds import paths

log = logging.getLogger(__name__)

FOLDER = "edit-history"
MAX_BYTES = 50 * 1000 * 1000
KEEP_SHARE = 0.9   # over MAX_BYTES: cut down to this much of it, so it isn't done every save
FIELDS = ("name", "volume", "hotkey", "mode", "loop", "color", "fx", "fade_in", "fade_out",
          "volume_line", "hold", "only_them", "delay", "cooldown")

_lock = threading.RLock()
_size: dict[Path, int] = {}   # each folder's bytes, once counted
_cut: set[tuple[str, str]] = set()   # file_cut(): (sound id, fingerprint), not logged yet


@dataclass
class Version:
    when: float               # time.time() of the change
    state: dict = field(default_factory=dict)   # FIELDS, as they were from then on
    first: bool = False       # as it was before the first change logged
    file: bool = False        # the sound's file was replaced by this change


def folder() -> Path:
    return paths.APP_DIR / FOLDER


def _path(sid: str) -> Path | None:
    """The sound's file; None for an id that isn't a plain file name."""
    return folder() / f"{sid}.jsonl" if re.fullmatch(r"[\w-]{1,64}", sid or "") else None


def _defaults() -> dict:
    from soundboard.sounds.config import SoundMeta
    blank = SoundMeta(id="", name="", file="")
    return {k: getattr(blank, k) for k in FIELDS}


def _state(raw: dict, defaults: dict) -> dict:
    return {k: raw.get(k, defaults[k]) for k in FIELDS}


def _tidy_fx(fx) -> dict:
    """Effects in one spelling: {} and a neutral set are the same thing."""
    f = soundfx.clean(fx)
    return {} if soundfx.is_neutral(f) and not f["splices"] else f


# ------------------------------------------------------------------------- writing
def file_cut(sid: str, fingerprint: str) -> None:
    """The sound's file is a shorter one now (`fingerprint`): the next save that has it logs
    a replaced file, even when none of the sound's settings changed (the cut was a draft)."""
    _cut.add((sid, fingerprint))


def replaced(before: dict, after: dict) -> list[dict]:
    """The sounds in the settings `before` that are different in `after`: with `before` never
    written, this is all note() needs to log them."""
    new = {s["id"]: s for s in after.get("sounds") or []}
    return [s for s in before.get("sounds") or [] if (n := new.get(s["id"])) != s and (
        n is None or any(n.get(k) != s.get(k) for k in (*FIELDS, "fingerprint")))]


def note(was: dict, now: dict, skipped: Iterable[list[dict]] = ()) -> None:
    """The settings `was` (config.json as it was) became `now`: log every sound whose own
    settings changed. `skipped`: the replaced() of each settings in between that never got
    to the disk. Never raises: a log that can't be written mustn't stop a save."""
    try:
        for sounds in skipped:
            _note(was, {"sounds": sounds})
            theirs = {s["id"] for s in sounds}
            was = {"sounds": [*sounds, *(s for s in was.get("sounds") or []
                                         if isinstance(s, dict) and s.get("id") not in theirs)]}
        _note(was, now)
    except Exception:  # noqa: BLE001
        log.warning("couldn't log the changes to the sounds", exc_info=True)


def _note(was: dict, now: dict) -> None:
    old = {s["id"]: s for s in was.get("sounds") or []
           if isinstance(s, dict) and isinstance(s.get("id"), str)}
    defaults = None
    for s in now.get("sounds") or []:
        o = old.get(s["id"])
        cut = (s["id"], s.get("fingerprint", ""))
        shorter = cut in _cut
        _cut.discard(cut)
        if o is None or not shorter and all(o.get(k) == s.get(k) for k in FIELDS):
            continue
        defaults = defaults or _defaults()
        a, b = _state(o, defaults), _state(s, defaults)
        if a["fx"] != b["fx"]:
            a["fx"], b["fx"] = _tidy_fx(a["fx"]), _tidy_fx(b["fx"])
        if a == b and not shorter:
            continue
        # (both at once: its edit went into its file. The file alone, made smaller, keeps
        # its length: every version still fits)
        prints = o.get("fingerprint"), s.get("fingerprint")
        _add(s["id"], a, b, shorter or (all(prints) and prints[0] != prints[1]
                                        and a["fx"] != b["fx"]))


def _add(sid: str, before: dict, after: dict, new_file: bool = False) -> None:
    path = _path(sid)
    if path is None:
        return
    t = time.time()
    with _lock:
        lines = []
        if not path.exists():
            lines.append({"t": t - 0.001, "first": True, "s": before})
        lines.append({"t": t, **({"file": True} if new_file else {}), "s": after})
        data = "".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n"
                       for x in lines).encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        had = _total()
        with path.open("ab") as f:
            f.write(data)
        _size[path.parent] = had + len(data)
        if _size[path.parent] > MAX_BYTES:
            _cut_down()


def _files() -> list[Path]:
    try:
        return [Path(e.path) for e in os.scandir(folder()) if e.name.endswith(".jsonl")]
    except FileNotFoundError:
        return []


def _total() -> int:
    d = folder()
    if d not in _size:
        _size[d] = sum(p.stat().st_size for p in _files())
    return _size[d]


def _cut_down() -> None:
    """Over MAX_BYTES: the oldest lines of all the files go, whatever sound they're of."""
    room = int(MAX_BYTES * KEEP_SHARE)
    kept: dict[Path, list[bytes]] = {}
    every: list[tuple[float, int, Path]] = []
    for p in _files():
        kept[p] = p.read_bytes().splitlines(keepends=True)
        every += [(_when(line), len(line), p) for line in kept[p]]
    total = sum(n for _t, n, _p in every)
    drop: dict[Path, int] = {}
    for _t, n, p in sorted(every, key=lambda x: x[0]):
        if total <= room:
            break
        total -= n
        drop[p] = drop.get(p, 0) + 1
    for p, n in drop.items():   # (each file is oldest first: its first n lines)
        left = kept[p][n:]
        if left:
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(b"".join(left))
            tmp.replace(p)
        else:
            p.unlink(missing_ok=True)
    _size[folder()] = total
    log.info("the sounds' change log was full: %d old changes dropped", sum(drop.values()))


def _when(line: bytes) -> float:
    try:
        return float(json.loads(line)["t"])
    except (ValueError, KeyError, TypeError):
        return 0.0   # a damaged line goes first


# ------------------------------------------------------------------------- reading
def read(sid: str) -> list[Version]:
    """The sound's versions, oldest first (a damaged line is left out). Off the UI thread."""
    path = _path(sid)
    if path is None:
        return []
    with _lock:
        try:
            lines = path.read_bytes().splitlines()
        except FileNotFoundError:
            return []
    defaults, out = _defaults(), []
    for line in lines:
        try:
            d = json.loads(line)
            out.append(Version(float(d["t"]), _checked(d["s"], defaults),
                               bool(d.get("first")), bool(d.get("file"))))
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("left out a damaged line of %s", path.name)
    return out


def _checked(raw: dict, defaults: dict) -> dict:
    """A line's settings, each of the right type (a hand-edited file gets the default)."""
    s = _state(raw, defaults)
    for k, want in defaults.items():
        v = s[k]
        if isinstance(want, float) and isinstance(v, (int, float)) and not isinstance(v, bool):
            s[k] = float(v)
        elif type(v) is not type(want):
            s[k] = want
    return s


def usable(versions: list[Version]) -> list[bool]:
    """Which of them can be brought back: not the ones from before its file was replaced."""
    last = max((i for i, v in enumerate(versions) if v.file), default=0)
    return [i >= last for i in range(len(versions))]


def tidy(keep: Iterable[str]) -> None:
    """The logs of sounds that are gone for good (not in `keep`: ids) are deleted."""
    ids = set(keep)
    with _lock:
        for p in _files():
            if p.stem not in ids:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    log.warning("couldn't delete %s", p.name, exc_info=True)
        _size.pop(folder(), None)
