"""Export and import: your board (sounds, their settings, categories and, if you like,
the app's settings) as one plain .zip, to move to a new PC or share.

The format is meant to be easy to read, write and pick apart by hand or by other
tools (docs/BACKUP-FORMAT.md has the full description):

    onionboard.json                 what's inside: format, version, categories, pad order
    settings.json                   optional: the app's settings (no devices, no opt-ins)
    sounds/001 Airhorn/sound.json   one folder per sound: its name, volume, hotkey,
    sounds/001 Airhorn/Airhorn.mp3    effects, categories… plus the audio file as it was
    sounds/001 Airhorn/picture.jpg    imported and its pad picture

Every sound folder stands on its own: a zip (or a plain folder) holding just one
`sound.json` and its audio imports as a single sound, and a zip of several sound
folders with no `onionboard.json` is a sound pack. Nothing in the archive is ever
used as a path: files are found by the names the JSON gives and written under new
names of our own, with a limit on each file and on the whole import (checked against
the free space first), so a crafted archive can't write elsewhere or fill the disk.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import re
import shutil
import tempfile
import time
import uuid
import zipfile
import zlib
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, fields
from pathlib import Path, PurePosixPath

import soundfile as sf

from soundboard import __version__
from engine.dsp import voicefx
from soundboard.voices import savedvoices
from soundboard.sounds import library, paths
from soundboard.sounds.saving import _replace
from soundboard.sounds.soundfiles import sourceinfo
from soundboard.sounds.boards import videos
from soundboard.sounds.library import (AUDIO_EXTS, IMPORT_EXTS, Config, SoundMeta, clean_fade,
                                       clean_setting, clean_tags, clean_volume_line,
                                       fits_type)
from soundboard.sounds.decode.sfread import SoundReader
from soundboard.speech.realtime.live import clean_settings as clean_speech_settings
from soundboard.core.diagnostics import errors
from soundboard.i18n import _

log = logging.getLogger(__name__)

FORMAT = "onionboard-board"
FORMAT_VERSION = 1
MANIFEST = "onionboard.json"
SETTINGS = "settings.json"
SAVED_VOICES = "saved_voices"   # settings.json: the voice changer's saved voices
SOUND_JSON = "sound.json"
PICTURE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".jfif"}
MAX_FILE = 1 << 30          # 1 GiB for any one file in an archive
MAX_JSON = 4 << 20          # 4 MiB for a JSON file
MAX_PICTURE = 64 << 20      # 64 MiB for a pad picture
MAX_TOTAL = 8 << 30         # 8 GiB for everything one import writes
DISK_SPARE = 256 << 20      # free space an import must leave behind
# speech-to-text models the live voice may be told to load (ui.speechpanel.MODELS): any
# other name would make faster-whisper download that repo from Hugging Face
SPEECH_MODELS = ("base.en", "tiny.en", "small.en", "base", "small")
LANGUAGE_RE = re.compile(r"[a-z]{2,3}")
# compressing these again gains nothing
STORED = {".mp3", ".ogg", ".opus", ".m4a", ".aac", ".flac", ".wma", ".webm", ".mp4",
          ".mkv", ".mov", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".jfif"}
# settings that belong to this PC, or that must only ever be switched on by hand
# (they make the app go online / run downloaded code): never exported or imported
LOCAL_SETTINGS = {"version", "sounds", "categories", "category", "main_device", "mon_device",
                  "mic_device", "obs_device", "output_ids", "also_send", "route", "mic_first",
                  "cable_tip_done",
                  "lite_mode", "lite_hint_done", "light_voice", "cache_mode", "cache_cap_gb",
                  "cache_big_asked",
                  "duck_on", "duck_off", "mute_warning_off", "settings_advanced",
                  "setup_done", "use_mode", "tab", "apps", "apps_paths", "screen",
                  "window_maximized", "window_bounds",
                  "ytdlp_auto", "update_check", "update_checked", "update_skip",
                  "update_pending", "update_auto", "category_hotkeys",
                  "update_failures",
                  "voice_hotkeys",
                  "api_enabled", "api_port", "api_away",
                  "api_token", "twitch_token", "twitch_refresh", "twitch_login",
                  "twitch_user_id", "twitch_share", "remote_addons", "net_mode", "net_proxy",
                  "net_off", "net_offline", "tor_bridges", "data", "stats_id",
                  "stats_sent", "stats_heard", "stats_tabs", "stats_problems_seen",
                  "stats_started", "stats_steps", "stats_used", "stats_use_counts", "stats_events",
                  "stats_unsent",
                  "stats_plays", "stats_open_s",
                  "stats_downloads", "stats_launches", "stats_version", "stats_pending",
                  "tips_seen", "tip_day",
                  "enjoy_days", "enjoy_state", "enjoy_total", "enjoy_asks", "enjoy_at",
                  "enjoy_last", "enjoy_told", "achievements",
                  # this install's own: the store's vote id, the privacy switches, what
                  # was sent about it, and this PC's Discord as it was
                  "store_id", "netlog_keep", "app_log", "stats_ffmpeg_failed",
                  "discord_talk", "discord_restore", "discord_off", "hear_on", "mic_helper",
                  "mic_worked",
                  # who in Twitch chat may make it speak or post as you (and what): set
                  # here, by hand, never by a file
                  "hotkeys_share", "api_stream"}
# per-sound fields that are written to sound.json (the paths are replaced by names)
SOUND_FIELDS = ("name", "volume", "headphone_volume", "hotkey", "mode", "loop", "color",
                "level_gain", "duration", "fingerprint", "fx", "tags", "fade_in", "fade_out",
                "volume_line", "hold", "only_them", "delay", "cooldown")


class BackupError(Exception):
    """An archive that can't be read: the message is shown to the user as is."""
    expected = True   # (ui/kit/worker: a warning in the log, not an error)


# --------------------------------------------------------------------------- export

def export(dest: str | Path, sounds: list[SoundMeta], cfg: Config | None = None,
           categories: list[str] | None = None, skipped: list[str] | None = None) -> int:
    """Write `sounds` (in this order) to the zip `dest`; with `cfg`, the app's settings
    too. Written to a temp file first, so a failure never leaves half an archive.
    Returns how many sounds went in. A sound whose audio file is missing or can't be
    read (locked by another program, moved away mid-export) is left out, and its name
    added to `skipped`: one bad file never costs the whole backup."""
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".part")
    used_cats = {t for m in sounds for t in m.tags}
    cats = [c for c in (categories or []) if c in used_cats or cfg is not None]
    folders = []
    tried = 0   # a sound left out halfway may have files in its folder: never reused
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for m in sounds:
                tried += 1
                folder = f"sounds/{tried:03d} {_safe(m.name)}"
                try:
                    entry = _add_sound(z, m, folder)
                except _Unreadable:
                    log.warning("export: can't read %s's files; skipped", m.name,
                                exc_info=True)
                    if skipped is not None:
                        skipped.append(m.name)
                    continue
                z.writestr(f"{folder}/{SOUND_JSON}", json.dumps(entry, indent=2))
                folders.append(folder)
            if cfg is not None:
                z.writestr(SETTINGS, json.dumps(settings_of(cfg), indent=2))
            manifest = {"format": FORMAT, "format_version": FORMAT_VERSION,
                        "app_version": __version__,
                        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "categories": cats, "sounds": folders,
                        "settings": SETTINGS if cfg is not None else None}
            z.writestr(MANIFEST, json.dumps(manifest, indent=2))
        _replace(tmp, dest)   # a scanner can hold either one a moment
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return len(folders)


class _Unreadable(OSError):
    """A sound's own file can't be read: that sound is left out of the export. (An
    error writing the zip itself is not this one, and fails the export.) An OSError,
    so callers of _add_file that catch those (keep_pack) still do."""


def _add_sound(z: zipfile.ZipFile, m: SoundMeta, folder: str) -> dict:
    """Put one sound's audio (and picture) into `folder` and return its sound.json
    entry. Raises _Unreadable when its audio is missing or can't be read; a picture
    that can't be read is only left off."""
    audio = Path(m.file)
    if not audio.is_file():
        raise _Unreadable(f"no audio file ({audio})")
    entry = {k: getattr(m, k) for k in SOUND_FIELDS}
    entry["audio"] = _safe(_original_name(audio), keep_ext=True)
    if lib_folder := library._folder_of(audio):   # comes back in it: "YouTube"
        entry["folder"] = lib_folder
    entry["picture"] = ""
    if audio.suffix.lower() in AUDIO_EXTS and not videos.is_video(str(audio)):
        _add_file(z, audio, f"{folder}/{entry['audio']}")
    else:   # only AUDIO_EXTS are read back in: a .caf, .au… goes as a FLAC
        entry["audio"] = Path(entry["audio"]).stem + ".flac"
        _add_as_flac(z, audio, f"{folder}/{entry['audio']}")
    pic = Path(m.image) if m.image else None
    if pic and pic.is_file() and pic.suffix.lower() in PICTURE_EXTS:
        name = "picture" + pic.suffix.lower()
        try:
            _add_file(z, pic, f"{folder}/{name}")
            entry["picture"] = name
        except _Unreadable:
            log.warning("export: can't read %s's picture; left off", m.name, exc_info=True)
    return entry


def settings_of(cfg: Config) -> dict:
    """The app's settings as they're exported: everything except LOCAL_SETTINGS, plus
    the voice changer's saved voices (kept in a file of their own, savedvoices.py).
    Only settings this version knows: a newer version's that config.json keeps
    (Config._raw_extra) could be private to this PC, and a backup may be shared."""
    raw = cfg.to_raw()
    known = {f.name for f in fields(Config)}
    out = {k: v for k, v in raw.items() if k in known and k not in LOCAL_SETTINGS}
    if voices := savedvoices.saved():
        out[SAVED_VOICES] = voices
    return out


def _lib_folder(v) -> str:
    """The library folder a sound in a backup goes in: the one it was in when it was
    saved ("YouTube"), as one plain folder name; else My sounds."""
    if not isinstance(v, str) or not v.strip(" ."):
        return library.MY_SOUNDS
    return library.file_stem(v)   # no "/", "..", or anything Windows refuses


def _original_name(audio: Path) -> str:
    """The library stores files as '<id>_<original name>': give them back their name."""
    name = audio.name
    head, sep, rest = name.partition("_")
    if sep and len(head) == 10 and all(c in "0123456789abcdef" for c in head) and rest:
        return rest
    return name


def _safe(name: str, keep_ext: bool = False) -> str:
    """A name that's fine as a file / folder name in a zip and on Windows."""
    stem, ext = (Path(name).stem, Path(name).suffix.lower()) if keep_ext else (name, "")
    s = "".join(c if c.isalnum() or c in " -_()." else "_" for c in stem).strip(" .")[:60]
    return (s or "sound") + ext


def _add_file(z: zipfile.ZipFile, src: Path, arcname: str):
    """Copy `src` into the zip. Raises _Unreadable when `src` can't be opened or read;
    an error writing the zip itself goes up as it is."""
    try:
        info = zipfile.ZipInfo.from_file(src, arcname)
        f = open(src, "rb")   # a locked or vanished file fails here: nothing written yet
    except OSError as e:
        raise _Unreadable(str(src)) from e
    info.compress_type = (zipfile.ZIP_STORED if src.suffix.lower() in STORED
                          else zipfile.ZIP_DEFLATED)
    with f, z.open(info, "w") as out:
        while True:
            try:
                block = f.read(1 << 20)
            except OSError as e:
                raise _Unreadable(str(src)) from e
            if not block:
                break
            out.write(block)


def _add_as_flac(z: zipfile.ZipFile, src: Path, arcname: str):
    """Add `src` to the zip re-encoded as FLAC (at its own rate and channels when
    libsndfile reads it, else as the app decodes it). Raises _Unreadable when neither
    can read it."""
    with tempfile.TemporaryDirectory(prefix="onionboard-export-") as td:
        tmp = Path(td) / "sound.flac"
        try:
            try:
                with SoundReader(src) as fin, sf.SoundFile(
                        tmp, "w", fin.samplerate, fin.channels, "PCM_16",
                        format="FLAC") as fout:
                    for block in fin.pieces(1 << 16):
                        fout.write(block)
            except Exception:  # noqa: BLE001 - too many channels for FLAC, an odd rate…
                log.debug("export: re-encoding %s as it plays", src, exc_info=True)
                sf.write(tmp, library.decode(str(src)), library.SR, subtype="PCM_16")
        except Exception as e:  # noqa: BLE001 - one odd file mustn't stop the rest
            raise _Unreadable(f"can't convert {src}") from e
        _add_file(z, tmp, arcname)


# --------------------------------------------------------------------------- reading

@dataclass
class PackedSound:
    folder: str                 # where it is in the archive ("" = the root)
    entry: dict                 # its sound.json
    audio: str                  # archive path of the audio file
    picture: str = ""           # archive path of the picture, or ""


@dataclass
class Package:
    path: Path
    sounds: list[PackedSound] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    settings: dict | None = None
    app_version: str = ""
    created: str = ""
    is_board: bool = False      # has an onionboard.json (else: a sound or a sound pack)
    pack_id: str = ""           # set by keep_pack(): its sounds remember where they came from
    restored: list = field(default_factory=list)   # reset_pack(): sounds already on the board
    # a free pack's sounds put on the board as they came, before it all landed: sound id
    # -> its folder here. The import skips them and makes them the pack's own
    came_first: dict = field(default_factory=dict)
    free_id: str = ""           # a free pack being added: its id in soundboard.sounds.boards.packs
    done: Callable[[], object] | None = None   # told once this import has ended, however

    @property
    def is_pack(self) -> bool:
        """A sound pack (several sounds, no settings: an exported category, or a zip of
        sound folders): kept, so it can be reset or removed in one go later. A free pack
        is one however few of its sounds came."""
        return bool(self.free_id) or (self.settings is None and len(self.sounds) >= 2)


# What a damaged / unreadable zip can raise while it's opened or read: a bad
# header, a broken deflate stream, a password (RuntimeError), a compression this
# Python can't do (NotImplementedError, e.g. Deflate64), a truncated file.
_ZIP_ERRORS = (OSError, zipfile.BadZipFile, zlib.error, RuntimeError,
               NotImplementedError, EOFError, ValueError)


def _unreadable(name: str) -> str:
    return _("{name} is damaged or uses a format Onion Board can't read. "
             "Export it again, or re-zip it with Windows (Send to → Compressed folder).",
             name=name)


def _files_in(folder: Path) -> list[Path]:
    """Every file under `folder`, without the entries Windows can't look at."""
    return [p for p in folder.rglob("*") if paths.readable_file(p)]


class _Source:
    """A zip or a folder, seen the same way: names use '/', relative to the root."""

    def __init__(self, path: Path):
        self.path = path
        self.zip = None
        if path.is_dir():
            self._names = {p.relative_to(path).as_posix(): p for p in _files_in(path)}
        else:
            try:
                self.zip = zipfile.ZipFile(path)
            except _ZIP_ERRORS as e:
                raise BackupError(_unreadable(path.name)) from e
            self._names = {i.filename: i for i in self.zip.infolist() if not i.is_dir()}

    def close(self):
        if self.zip is not None:
            self.zip.close()

    def names(self) -> list[str]:
        return list(self._names)

    def has(self, name: str) -> bool:
        return name in self._names

    def size(self, name: str) -> int:
        it = self._names[name]
        return it.file_size if isinstance(it, zipfile.ZipInfo) else it.stat().st_size

    def open(self, name: str):
        it = self._names[name]
        if isinstance(it, Path):
            return it.open("rb")
        assert self.zip is not None
        return self.zip.open(it)

    def json(self, name: str) -> dict:
        if self.size(name) > MAX_JSON:
            raise BackupError(_("{name} is too big to be a settings file.", name=name))
        try:
            with self.open(name) as f:
                data = json.loads(f.read(MAX_JSON + 1).decode("utf-8-sig"))
        except _ZIP_ERRORS as e:   # ValueError covers bad JSON and UnicodeDecodeError
            raise BackupError(_("{name} in the backup is damaged.", name=name)) from e
        if not isinstance(data, dict):
            raise BackupError(_("{name} in the backup is damaged.", name=name))
        return data


def _join(folder: str, name) -> str:
    """folder + a file name taken from JSON: only a plain name, never a path."""
    if not isinstance(name, str) or not name or PurePosixPath(name).name != name \
            or "\\" in name or name in (".", ".."):
        return ""
    return f"{folder}/{name}" if folder else name


def read(path: str | Path) -> Package:
    """What's in a backup / sound pack / single sound (zip or folder). Raises
    BackupError with a message for the user if it isn't one."""
    path = Path(path)
    src = _Source(path)
    try:
        return _read(src, path)
    except BackupError:
        raise
    except Exception as e:  # noqa: BLE001 - a damaged or odd file: say so, don't crash
        log.warning("import: can't read %s", path, exc_info=True)
        raise BackupError(_unreadable(path.name)) from e
    finally:
        src.close()


def _read(src: _Source, path: Path) -> Package:
    pkg = Package(path)
    if src.has(MANIFEST):
        man = src.json(MANIFEST)
        if man.get("format") != FORMAT:
            raise BackupError(_("{name} isn't an Onion Board backup.", name=path.name))
        try:
            version = float(man.get("format_version", 0) or 0)
        except (TypeError, ValueError):
            raise BackupError(_unreadable(path.name)) from None
        if version > FORMAT_VERSION:
            raise BackupError(_("{name} was made by a newer Onion Board "
                                "({version}). Update the app to import it.",
                                name=path.name, version=man.get("app_version", "?")))
        pkg.is_board = True
        pkg.app_version = str(man.get("app_version", ""))
        pkg.created = str(man.get("created", ""))
        pkg.categories = clean_tags(man.get("categories"))
        order = man.get("sounds")
        order = [f for f in order if isinstance(f, str)] if isinstance(order, list) else []
        order = list(dict.fromkeys(order))   # a folder listed twice is still one sound
        sname = man.get("settings")
        if isinstance(sname, str) and src.has(sname):
            pkg.settings = src.json(sname)
    else:
        order = []
    # every folder with a sound.json, in the manifest's order, then any others
    found = sorted(n[:-len(SOUND_JSON)].rstrip("/") for n in src.names()
                   if n == SOUND_JSON or n.endswith("/" + SOUND_JSON))
    folders = [f for f in order if f in found] + [f for f in found if f not in order]
    for folder in folders:
        try:
            entry = src.json(_join(folder, SOUND_JSON))
        except BackupError:
            log.warning("import: %s/%s is damaged; skipped", folder, SOUND_JSON)
            continue
        audio = _join(folder, entry.get("audio"))
        if not audio or not src.has(audio) or Path(audio).suffix.lower() not in AUDIO_EXTS:
            log.warning("import: %s has no usable audio file; skipped", folder)
            continue
        pic = _join(folder, entry.get("picture"))
        if not pic or not src.has(pic) or Path(pic).suffix.lower() not in PICTURE_EXTS:
            pic = ""
        pkg.sounds.append(PackedSound(folder, entry, audio, pic))
    if not pkg.sounds and pkg.settings is None:
        if pkg.is_board:
            raise BackupError(_("{name} has no sounds or settings in it.", name=path.name))
        raise BackupError(_("{name} has no sound files in it, and isn't an Onion Board "
                            "backup or sound pack.", name=path.name))
    return pkg


# ----------------------------------------------------------------- a plain zip of sounds

def _is_junk(name: str) -> bool:
    """macOS resource forks and the like that ride along in zips made on a Mac."""
    p = PurePosixPath(name)
    return p.parts[0] == "__MACOSX" or p.name.startswith("._")


def loose_audio(path: str | Path) -> list[str]:
    """The audio files in a plain zip of sounds (one with no onionboard.json or
    sound.json), in name order. [] for a backup or sound pack, a zip with no audio,
    or one that can't be read: those go to read(), which says what's wrong."""
    path = Path(path)
    if path.is_dir() or path.suffix.lower() != ".zip":
        return []
    try:
        src = _Source(path)
    except BackupError:
        return []
    try:
        names = src.names()
        if any(n == MANIFEST or n == SOUND_JSON or n.endswith("/" + SOUND_JSON)
               for n in names):
            return []
        return sorted((n for n in names if PurePosixPath(n).suffix.lower() in IMPORT_EXTS
                       and not _is_junk(n)), key=str.lower)
    finally:
        src.close()


def extract_loose(path: str | Path, names: list[str], dest_dir: Path
                  ) -> list[tuple[str, Path | None, str]]:
    """Unpack `names` (from loose_audio) into `dest_dir` to be imported like dropped
    files: (name, where it went or None, why not). Each lands in a folder of its own
    under a safe name that keeps its own stem, since that becomes the sound's name.
    Raises BackupError (before anything is written) if the zip is too big or the disk
    too full."""
    path = Path(path)
    src = _Source(path)
    out = []
    try:
        total = sum(min(src.size(n), MAX_FILE + 1) for n in names if src.has(n))
        if total > MAX_TOTAL:
            raise BackupError(_("{name} holds {size} of sounds, more than the "
                                "{limit} one import can take. Import it in parts.",
                                name=path.name, size=_size(total), limit=_size(MAX_TOTAL)))
        dest_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest_dir).free
        if 2 * total + DISK_SPARE > free:   # unpacked here, then copied into the library
            raise BackupError(_("There isn't enough free disk space to import {name}: "
                                "it needs {needed} and {free} is free.", name=path.name,
                                needed=_size(2 * total + DISK_SPARE), free=_size(free)))
        budget = _Budget(total)
        for i, n in enumerate(names):
            shown = PurePosixPath(n).name
            if not src.has(n):
                out.append((n, None, _("{name}: not in the zip", name=shown)))
                continue
            dest = dest_dir / f"{i:04d}" / _safe(shown, keep_ext=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                _extract(src, n, dest, budget=budget)
            except (BackupError, *_ZIP_ERRORS) as e:
                log.warning("import: can't unpack %s from %s", n, path.name, exc_info=True)
                if isinstance(e, BackupError):
                    why = _("{name}: {error}", name=shown, error=str(e))
                else:
                    why = _("{name}: damaged in the zip", name=shown)
                out.append((n, None, why))
                continue
            out.append((n, dest, ""))
    finally:
        src.close()
    return out


# --------------------------------------------------------------------------- import

@dataclass
class Imported:
    sounds: list[SoundMeta] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)   # names already in the library
    failed: list[str] = field(default_factory=list)    # "name: why"


def install(pkg: Package, known_fingerprints: AbstractSet[str] | Mapping[str, AbstractSet[str]],
            color_for=None,
            on_board: AbstractSet[tuple[str, str]] = frozenset()) -> Imported:
    """Copy the package's sounds into the library, as new sounds with ids of their own.
    Sounds whose fingerprint is already in the library are skipped (importing the same
    backup twice adds nothing); copies inside the package are all kept, since "Save as
    new sound" makes pads that share their audio. So are ones `on_board` has as
    (pack id, pack folder). `known_fingerprints` may map each fingerprint to the names
    (lower case) of the sounds here with it: then only a sound with one of those names
    is skipped, and a removed pad that shared its audio with one still here comes back.
    The audio is decoded later, by the normal loader."""
    out = Imported()
    names: Mapping[str, AbstractSet[str]] = (
        known_fingerprints if isinstance(known_fingerprints, Mapping) else {})
    known = set(known_fingerprints)
    src = _Source(pkg.path)
    try:
        budget = _Budget(_check_room(src, pkg))
        for i, ps in enumerate(pkg.sounds):
            name = str(ps.entry.get("name") or Path(ps.audio).stem)[:library.SOUND_NAME_MAX]
            fp = ps.entry.get("fingerprint")
            if (pkg.pack_id, ps.folder) in on_board:
                out.skipped.append(name)
                continue
            if isinstance(fp, str) and fp and fp in known and (
                    fp not in names or name.lower() in names[fp]):
                out.skipped.append(name)
                continue
            try:
                meta = _install_one(src, ps, name, color_for(i) if color_for else None,
                                    budget)
                if pkg.pack_id:
                    meta.pack, meta.pack_item = pkg.pack_id, ps.folder
            except (OSError, BackupError, zipfile.BadZipFile) as e:
                log.warning("import of %s failed", ps.folder, exc_info=True)
                out.failed.append(_("{name}: {error}", name=name, error=errors.plain(e)))
                continue
            except Exception:  # noqa: BLE001 - one odd sound mustn't stop the rest
                log.warning("import of %s failed", ps.folder, exc_info=True)
                out.failed.append(_("{name}: it's damaged or in a format Onion Board "
                                    "can't read", name=name))
                continue
            out.sounds.append(meta)
    finally:
        src.close()
    return out


def _check_room(src: _Source, pkg: Package) -> int:
    """The bytes this import may write: what the archive says its sounds and pictures
    take, once it's known that is under MAX_TOTAL and fits on the disk with room to
    spare. Raises BackupError (before anything is written) if not."""
    total = 0
    for ps in pkg.sounds:
        for name, limit in ((ps.audio, MAX_FILE), (ps.picture, MAX_PICTURE)):
            if name and src.has(name):
                total += min(src.size(name), limit + 1)
    if total > MAX_TOTAL:
        raise BackupError(_("{name} holds {size} of sounds, more than the "
                            "{limit} one import can take. Import it in parts.",
                            name=pkg.path.name, size=_size(total), limit=_size(MAX_TOTAL)))
    library.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(library.SOUNDS_DIR).free
    if total + DISK_SPARE > free:
        raise BackupError(_("There isn't enough free disk space to import {name}: "
                            "it needs {needed} and {free} is free.", name=pkg.path.name,
                            needed=_size(total + DISK_SPARE), free=_size(free)))
    return total


def _size(n: int) -> str:
    return f"{n / (1 << 30):.1f} GB" if n >= 1 << 30 else f"{max(n >> 20, 1)} MB"


def _install_one(src: _Source, ps: PackedSound, name: str, color: str | None,
                 budget: _Budget | None = None) -> SoundMeta:
    sid = uuid.uuid4().hex[:10]
    ext = PurePosixPath(_safe(PurePosixPath(ps.audio).name, keep_ext=True)).suffix
    dest = library.new_file(name, ext, library.home(_lib_folder(ps.entry.get("folder"))))
    try:
        _extract(src, ps.audio, dest, budget=budget)
        return _fill_meta(src, ps, sid, name, color, dest, budget)
    except BaseException:
        library.discard(dest)   # don't leave an orphan audio file behind
        raise


def _fill_meta(src: _Source, ps: PackedSound, sid: str, name: str, color: str | None,
               dest: Path, budget: _Budget | None = None) -> SoundMeta:
    meta = SoundMeta(id=sid, name=name, file=str(dest), added=time.time())
    _apply_entry(meta, ps.entry, color)
    if not meta.fingerprint:
        meta.fingerprint = library.fingerprint(str(dest))
    meta.source = sourceinfo.from_file(dest)
    _put_picture(src, ps, meta, budget)
    return meta


_MEASURED = ("level_gain", "duration", "fingerprint")


# keys pressed while typing or playing (letters, digits, space, Enter, arrows…): as a
# global hotkey with no Ctrl / Alt / Win they'd fire, and be lost to every other app
_TYPING_VKS = {0x08, 0x09, 0x0D, 0x1B, 0x20, 0x25, 0x26, 0x27, 0x28, *range(0x30, 0x3A),
               *range(0x41, 0x5B), *range(0xBA, 0xC1), *range(0xDB, 0xE0)}


def _typing_key(combo: str) -> bool:
    """`combo` is one other apps use all the time: Ctrl+C, Alt+Tab, Alt+F4, or a typing
    key with no Ctrl / Alt / Win (Shift alone doesn't count)."""
    from soundboard.control.hotkeys import winkeys
    if winkeys.everyday(combo):
        return True
    got = winkeys.parse(combo)
    return got is not None and not got[0] & ~winkeys.MOD_SHIFT and got[1] in _TYPING_VKS


def _apply_entry(meta: SoundMeta, entry: dict, color: str | None):
    """The settings a sound.json gives (checked, like the config's) onto `meta`; ones
    it leaves out or gets wrong are the defaults."""
    blank = SoundMeta(id="", name="", file="")
    defaults = {f.name: getattr(blank, f.name) for f in fields(SoundMeta)}
    for k in SOUND_FIELDS:
        if k == "name":
            continue   # cut to size by the caller
        v = entry.get(k)
        if v is not None and _accept(defaults[k], v):
            v = float(v) if isinstance(defaults[k], float) else v
        elif k in _MEASURED:
            continue   # left as measured from the audio
        else:
            v = defaults[k]
        setattr(meta, k, v.copy() if isinstance(v, (dict, list)) else v)
    meta.tags = clean_tags(meta.tags)
    meta.hotkey = library.clean_hotkey(meta.hotkey, meta.name)
    if meta.hotkey and _typing_key(meta.hotkey):
        meta.hotkey = ""   # a pack (no prompt) taking a key every app uses: set by hand only
    meta.volume = min(max(meta.volume, 0.0), 2.0)
    meta.headphone_volume = (min(max(meta.headphone_volume, 0.0), 2.0)
                             if "headphone_volume" in entry else meta.volume)
    meta.level_gain = min(max(meta.level_gain, 0.1), 6.0)
    meta.fade_in, meta.fade_out = clean_fade(meta.fade_in), clean_fade(meta.fade_out)
    meta.volume_line = clean_volume_line(
        {"volume_line": meta.volume_line, "fade_levels": entry.get("fade_levels"),
         "fade_in": meta.fade_in, "fade_out": meta.fade_out})
    meta.delay = library.clean_wait(meta.delay, "delay")
    meta.cooldown = library.clean_wait(meta.cooldown, "cooldown")
    if meta.mode not in library.MODES:
        meta.mode = "restart"
    if not (meta.color.startswith("#") and len(meta.color) in (4, 7)):
        meta.color = color or library.PAD_COLORS[0]


def _put_picture(src: _Source, ps: PackedSound, meta: SoundMeta,
                 budget: _Budget | None = None):
    from soundboard.sounds.boards import thumbs
    if not ps.picture:
        return
    with tempfile.TemporaryDirectory(prefix="onionboard-import-") as td:
        tmp = Path(td) / ("picture" + Path(ps.picture).suffix.lower())
        try:
            _extract(src, ps.picture, tmp, limit=MAX_PICTURE, budget=budget)
            meta.image = thumbs.store(tmp, meta.id)   # re-encoded: only a real picture gets in
        except (BackupError, *_ZIP_ERRORS):
            log.debug("import: the picture of %s didn't come across", meta.name, exc_info=True)


# --------------------------------------------------------------------------- sound packs
# An imported sound pack is kept (a copy of its zip in APP_DIR/packs, with a .json
# naming it), and its sounds remember it (SoundMeta.pack / pack_item), so the whole
# pack can be removed, or put back how it came after its pads were changed or removed.

PACK_ID_RE = re.compile(r"[0-9a-f]{12}")   # a kept pack's id: _pack_id()


def packs_dir() -> Path:
    return library.APP_DIR / "packs"


def _pack_id(src: Path) -> str:
    """A kept pack's id: from what's in it, not when it was zipped (the same pack
    re-zipped, or as a folder, is one pack)."""
    import hashlib
    import zlib
    h = hashlib.sha1()
    if src.is_dir():
        for p in sorted(_files_in(src), key=lambda p: p.relative_to(src).as_posix()):
            crc, size = 0, 0
            with p.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    crc = zlib.crc32(chunk, crc)
                    size += len(chunk)
            # Same identity as a ZIP containing these paths and contents;
            # existing ZIP pack memberships remain valid.
            h.update(f"{p.relative_to(src).as_posix()}\0{crc}\0{size}\0".encode())
    else:
        with zipfile.ZipFile(src) as z:
            for i in sorted(z.infolist(), key=lambda i: i.filename):
                if not i.is_dir():
                    h.update(f"{i.filename}\0{i.CRC}\0{i.file_size}\0".encode())
    return h.hexdigest()[:12]


def _is_free_download(src: Path) -> bool:
    """A free pack's download (soundboard.sounds.boards.packs saves it as packs/<its id>.zip), not a
    pack kept under its content id."""
    d = packs_dir()
    return (src.is_file() and src.suffix.lower() == ".zip" and src.parent.resolve() ==
            d.resolve() and not PACK_ID_RE.fullmatch(src.stem))


def _kept_same(content_id: str) -> str:
    """The kept pack with this content (_pack_id), under whichever id it's kept; "" if
    none is: the same pack is one pack however it got here."""
    d = packs_dir()
    if (d / f"{content_id}.zip").is_file():
        return content_id
    for z in sorted(d.glob("*.zip")):
        try:
            if PACK_ID_RE.fullmatch(z.stem) and _pack_id(z) == content_id:
                return z.stem
        except _ZIP_ERRORS:
            log.warning("couldn't read the kept sound pack %s", z.name, exc_info=True)
    return ""


def keep_pack(pkg: Package) -> str:
    """Keep a copy of the sound pack `pkg` and return its id (the same pack imported
    twice gets the same id and is kept once). "" if it couldn't be kept. A free pack's
    download is moved in, not copied (and pkg.path follows it): kept once, not twice."""
    src = Path(pkg.path)
    try:
        d = packs_dir()
        d.mkdir(parents=True, exist_ok=True)
        if src.parent.resolve() == d.resolve() and PACK_ID_RE.fullmatch(src.stem):
            # a kept pack imported again (its id stays, whatever is in it by now)
            if not (d / f"{src.stem}.json").is_file():
                _write_info(src.stem, {"name": src.stem})
            pkg.pack_id = src.stem
            return src.stem
        if _is_free_download(src):
            # what came can differ from last time (more of its sounds, a new upload):
            # it's still this one pack, or every sound of it goes on the board again
            pid = free_pack_id(src.stem)
            if not _free_infos(src.stem) and not pkg.came_first:
                # already here from a file of it, imported by hand: that's this pack
                same = _kept_same(_pack_id(src))
                pid = same if same and not free_id_of(same) else pid
            dest = d / f"{pid}.zip"
            # the info first: without a zip it lists nothing, but a zip without it was
            # kept and never listed
            _write_info(pid, {**_read_info(pid), "name": _free_pack_name(src.stem),
                              "free": src.stem})
            _replace(src, dest)
            pkg.path = dest
            pkg.pack_id = pid
            return pid
        pid = _pack_id(src)
        pid = _kept_same(pid) or pid   # (a free pack is kept under an id of its own)
        dest = d / f"{pid}.zip"
        new = not dest.is_file()
        if new:
            size = (sum(f.stat().st_size for f in _files_in(src))
                    if src.is_dir() else src.stat().st_size)
            if size > MAX_TOTAL or size + DISK_SPARE > shutil.disk_usage(d).free:
                log.warning("not keeping a copy of the sound pack %s: %d bytes", src.name,
                            size)
                return ""   # the import itself says why (install's _check_room)
            tmp = dest.with_name(dest.name + ".part")
            try:
                if src.is_dir():
                    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                        for p in sorted(_files_in(src)):
                            _add_file(z, p, p.relative_to(src).as_posix())
                else:
                    shutil.copyfile(src, tmp)
                _replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        if not free_id_of(pid):   # (a free pack keeps its name, and stays that pack)
            name = src.stem if not src.is_dir() else src.name
            try:
                _write_info(pid, {"name": name[:60]})
            except OSError:
                if new:
                    dest.unlink(missing_ok=True)   # (kept, but never listed)
                raise
    except _ZIP_ERRORS:   # OSError, or a zip that changed since it was read
        log.warning("couldn't keep a copy of the sound pack %s", src.name, exc_info=True)
        return ""
    pkg.pack_id = pid
    return pid


def _free_pack_name(free_id: str) -> str:
    """A free pack's name as the list of packs has it ("Streamer pack"), not its
    file's ("streamer")."""
    from soundboard.sounds.boards import packs as free  # it imports this module
    return (free.name_of(free_id) or free_id)[:60]


def _read_info(pid: str) -> dict:
    """What's noted about a kept pack (packs/<id>.json): {} when nothing can be read."""
    try:
        meta = json.loads((packs_dir() / f"{pid}.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _write_info(pid: str, meta: dict):
    """Note `meta` about a kept pack. Off the UI thread: it waits a moment while something
    (the packs list, a virus scanner) has the file open. Raises OSError after that, with
    the old one still there."""
    d = packs_dir()
    d.mkdir(parents=True, exist_ok=True)
    part = d / f"{pid}.json.part"   # (never half a file, whatever stops it)
    try:
        part.write_text(json.dumps(meta), "utf-8")
        _replace(part, d / f"{pid}.json")
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        raise


def _free_infos(free_id: str) -> list[Path]:
    """Every packs/<id>.json of the free pack `free_id`, the ones with a zip first."""
    found = []
    for j in sorted(packs_dir().glob("*.json")) if packs_dir().is_dir() else []:
        if _read_info(j.stem).get("free") == free_id:
            found.append(j)
    return sorted(found, key=lambda j: not j.with_suffix(".zip").is_file())


def free_pack_id(free_id: str) -> str:
    """The id a free pack's sounds have here (SoundMeta.pack), the same from its first
    sound on and through every try: the one it's kept under, else one made from its name."""
    import hashlib
    found = _free_infos(free_id)
    return found[0].stem if found else hashlib.sha1(
        f"free:{free_id}".encode()).hexdigest()[:12]


def free_id_of(pid: str) -> str:
    """Which free pack the kept pack `pid` is; "" for any other."""
    free = _read_info(pid).get("free")
    return free if isinstance(free, str) else ""


def free_links(free_id: str) -> tuple[list[str], list[str]]:
    """A free links pack's links that failed on the last try, and those gone for good."""
    meta = _read_info(free_pack_id(free_id))
    return ([u for u in meta.get("missing") or [] if isinstance(u, str)],
            [u for u in meta.get("gone") or [] if isinstance(u, str)])


def note_free_links(free_id: str, name: str, missing: list[str], gone: list[str]):
    """Write down how a free links pack's last try went, for its Add button (and after a
    restart). Noted before it's kept too: a pack none of whose sounds came has no zip."""
    pid = free_pack_id(free_id)
    meta = _read_info(pid)
    _write_info(pid, {**meta, "name": meta.get("name") or name[:60], "free": free_id,
                      "missing": missing, "gone": gone})


def merge_free_copies() -> dict[str, str]:
    """Older versions kept a free pack again under a new id whenever what came differed.
    Keep the fullest copy, stop keeping the others; {each id let go: the id kept}, so
    their sounds can follow. Run off the UI thread."""
    moved: dict[str, str] = {}
    by_free: dict[str, list[str]] = {}
    for j in sorted(packs_dir().glob("*.json")) if packs_dir().is_dir() else []:
        free = free_id_of(j.stem)
        if free and j.with_suffix(".zip").is_file():
            by_free.setdefault(free, []).append(j.stem)
    for pids in by_free.values():
        keep = max(pids, key=lambda p: (packs_dir() / f"{p}.zip").stat().st_size)
        for pid in pids:
            if pid != keep:
                moved[pid] = keep
                forget_pack(pid)
    return moved


def kept_free_pack(free_id: str) -> Path | None:
    """The kept copy of the free pack `free_id` (soundboard.sounds.boards.packs), if it's kept."""
    for j in _free_infos(free_id):
        if j.with_suffix(".zip").is_file():
            return j.with_suffix(".zip")
    return None


def drop_duplicate_packs() -> int:
    """Free packs used to be stored twice: the download (packs/<id>.zip) and the copy
    keep_pack made of it (packs/<content id>.zip). Delete a download whose pack is kept,
    and remember which free pack the kept copy is. Returns how many went. Run off the UI
    thread."""
    d, gone = packs_dir(), 0
    for z in sorted(d.glob("*.zip")) if d.is_dir() else []:
        if not _is_free_download(z):
            continue
        try:
            if kept_free_pack(z.stem) is not None:   # (kept under its lasting id)
                z.unlink()
                gone += 1
                continue
            pid = _pack_id(z)
            if not (d / f"{pid}.zip").is_file():
                continue   # downloaded, never imported: Add again reuses it
            info = d / f"{pid}.json"
            try:
                meta = json.loads(info.read_text("utf-8"))
            except (OSError, ValueError):
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            meta.setdefault("name", z.stem[:60])
            meta["free"] = z.stem
            info.write_text(json.dumps(meta), "utf-8")
            z.unlink()
            gone += 1
        except _ZIP_ERRORS:
            log.warning("couldn't check the sound pack %s for a duplicate", z.name,
                        exc_info=True)
    if gone:
        log.info("removed %d duplicate free pack download(s)", gone)
    return gone


def packs() -> dict[str, str]:
    """The sound packs kept: {id: name}, by name."""
    out = {}
    for j in packs_dir().glob("*.json") if packs_dir().is_dir() else []:
        if not (j.with_suffix(".zip")).is_file():
            continue
        try:
            meta = json.loads(j.read_text("utf-8"))
            name, free_id = meta.get("name"), meta.get("free")
        except (OSError, ValueError, AttributeError):
            name = free_id = None
        if isinstance(free_id, str) and free_id and name == free_id[:60]:
            name = _free_pack_name(free_id)   # kept by an older version under its file name
        out[j.stem] = name if isinstance(name, str) and name else j.stem
    return dict(sorted(out.items(), key=lambda kv: kv[1].lower()))


def read_pack(pid: str) -> Package:
    """A kept sound pack, read again (BackupError if it's gone or damaged)."""
    if pid not in packs():
        raise BackupError(_("That sound pack isn't kept any more. Import it again."))
    pkg = read(packs_dir() / f"{pid}.zip")
    pkg.pack_id, pkg.free_id = pid, free_id_of(pid)
    return pkg


def forget_pack(pid: str):
    """Stop keeping a sound pack (its sounds were removed)."""
    for ext in (".zip", ".json"):
        try:
            (packs_dir() / f"{pid}{ext}").unlink(missing_ok=True)
        except OSError:
            log.warning("couldn't remove the kept sound pack %s", pid, exc_info=True)


def reset_sounds(pkg: Package, on_board: dict[str, SoundMeta]) -> list[SoundMeta]:
    """Put the sounds of a kept pack that are still on the board ({pack folder: meta})
    back how the pack has them: name, hotkey, volume, effects, categories, picture…
    Their audio file and id stay. Returns the ones changed back."""
    out = []
    src = _Source(pkg.path)
    try:
        for ps in pkg.sounds:
            m = on_board.get(ps.folder)
            if m is None:
                continue
            m.name = str(ps.entry.get("name") or Path(ps.audio).stem)[:library.SOUND_NAME_MAX]
            _apply_entry(m, ps.entry, m.color)
            m.image = ""
            _put_picture(src, ps, m)
            out.append(m)
    finally:
        src.close()
    return out


class _Budget:
    """How many more bytes one import may write, across all its files."""

    def __init__(self, left: int):
        self.left = left


def _extract(src: _Source, name: str, dest: Path, limit: int | None = None,
             budget: _Budget | None = None):
    limit = MAX_FILE if limit is None else limit
    if src.size(name) > limit:
        raise BackupError(_("{name} is too big", name=PurePosixPath(name).name))
    tmp = dest.with_name(dest.name + ".part")
    n = 0
    try:
        with src.open(name) as fin, open(tmp, "wb") as fout:
            while chunk := fin.read(1 << 20):
                n += len(chunk)
                if n > limit:   # the zip's header lied about the size
                    raise BackupError(_("{name} is too big", name=PurePosixPath(name).name))
                if budget is not None and n > budget.left:   # so did the whole archive
                    raise BackupError(_("{name} doesn't fit: the backup holds more than it "
                                        "says", name=PurePosixPath(name).name))
                fout.write(chunk)
        _replace(tmp, dest)   # a scanner can hold either one a moment
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        if budget is not None:
            budget.left -= n


def apply_settings(cfg: Config, raw: dict) -> list[str]:
    """Put exported settings onto `cfg`. Only known settings of the right type are
    taken, and never the LOCAL_SETTINGS. Returns the names that changed."""
    defaults = Config()
    changed = []
    for k, v in raw.items():
        if k in LOCAL_SETTINGS or k not in library.field_names(Config):
            continue
        want = getattr(defaults, k)
        if want is None:
            ok = v is None or isinstance(v, str)
        else:
            ok = _accept(want, v)
        if not ok:
            continue
        if isinstance(want, float):
            v = float(v)   # pyright: ignore[reportArgumentType]  # _accept: a number
        if v is not None:
            v = clean_setting(k, v)   # into its control's range (None: unusable)
            if v is None:
                continue
            if k.endswith("_hotkey") and isinstance(v, str) and v and _typing_key(v):
                continue   # a key every app uses, as a sound's from a pack: by hand only
        if k == "speech":
            v = _clean_speech(clean_speech_settings(v))
        elif k == "voice_fx":
            v = voicefx.clean_spec(v)
        elif k == "radio" and isinstance(v, dict):   # always, after _accept
            v = _clean_radio(v)
        if getattr(cfg, k) != v:
            setattr(cfg, k, v)
            changed.append(k)
    return changed


def _finite(v) -> bool:
    """No NaN or Infinity anywhere in `v` (Python's json reads them; one in a volume or
    an effect setting would poison the audio mix)."""
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, dict):
        return all(_finite(x) for x in v.values())
    if isinstance(v, list):
        return all(_finite(x) for x in v)
    return True


def _accept(default, v) -> bool:
    """Is `v`, read from an archive, usable for a field whose default is `default`:
    the right type, with no non-finite number in it, however deep."""
    return fits_type(default, v) and _finite(v)


def _clean_speech(raw: dict) -> dict:
    """Imported speech settings, minus a model or language the live voice mustn't be
    handed (an unknown model name makes faster-whisper download it from Hugging Face)."""
    out = dict(raw)
    if out.get("model") not in SPEECH_MODELS:
        out.pop("model", None)
    lang = out.get("language")
    if not (isinstance(lang, str) and (lang == "auto" or LANGUAGE_RE.fullmatch(lang))):
        out.pop("language", None)
    lang = out.get("spoken")
    if not (isinstance(lang, str) and (lang in ("", "auto") or LANGUAGE_RE.fullmatch(lang))):
        out.pop("spoken", None)
    return out


def _clean_radio(raw: dict) -> dict:
    """Imported Radio tab settings: only its known fields, each of the right shape
    (stations are checked again by radio.Station.from_saved when they're used)."""
    out = {}
    vol = raw.get("vol")
    if isinstance(vol, (int, float)) and not isinstance(vol, bool) and math.isfinite(vol):
        out["vol"] = min(max(float(vol), 0.0), 10.0)
    if isinstance(raw.get("monitor"), bool):
        out["monitor"] = raw["monitor"]
    for k in ("favorites", "recent"):
        if isinstance(raw.get(k), list):
            out[k] = [s for s in raw[k] if isinstance(s, dict)]
    if isinstance(raw.get("last"), dict):
        out["last"] = raw["last"]
    return out

