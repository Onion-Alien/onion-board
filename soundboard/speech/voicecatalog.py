"""Computer voices to download: Piper voices anyone may pass on, re-hosted on this
project's GitHub page (release "piper-voices", built by
scripts/buildtools/make_piper_voices.py).

The release holds catalog.json (every voice's name, language, quality, licence and its
two files' size and SHA-256) and, per voice, <asset>.zip (voice.onnx, its settings
voice.onnx.json and MODEL_CARD.txt, the licence and credits) and <asset>.mp3 (a few
seconds of it, for Hear it). catalog.json is kept only if it matches the SHA-256 GitHub
lists for it; every other file only if it matches catalog.json. Nothing is fetched
until the user opens the list, presses Hear it or Download.

A downloaded voice is a folder in %APPDATA%\\OnionBoard\\computer-voices\\piper\\<key>\\,
read by the AI voices add-on's reader.py like the languages' own voices
(soundboard.speech.piper). Its id in the voice lists is `piper:voice/<key>`.

"Download voices and speech models" switched off in Settings > Privacy & security stops
it (net.FeatureOff), as it does the languages' voices.
"""
from __future__ import annotations

import json
import logging
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from soundboard.core import updates
from soundboard.sounds import library

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
TAG = "piper-voices"
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
ASSETS = API.replace(f"/tags/{TAG}", "/{id}/assets?per_page=100&page={page}")
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
OWN = DOWNLOADS + TAG + "/"    # the only place a voice is fetched from
CATALOG = "catalog.json"
FEATURE = "voices"
PREFIX = "piper:voice/"  # under piper.PREFIX: the voice lists take it as a Piper voice
MAX_VOICE = 200 << 20       # the biggest (high quality) is ~115 MB
MAX_SAMPLE = 2 << 20
MAX_CATALOG = 2 << 20
FILES = ("voice.onnx", "voice.onnx.json", "MODEL_CARD.txt")
ABOUT = "about.json"        # what the list said about it, written beside it on download
QUALITY = {"x_low": 0, "low": 1, "medium": 2, "high": 3}


@dataclass(frozen=True)
class Voice:
    """A voice there is to download."""
    key: str             # "en_GB-alba-medium"
    asset: str           # its files' name on GitHub (the key in plain ASCII)
    name: str            # "Alba"
    language: str        # "en-GB"
    language_name: str   # "English" (the app shows it in the user's own language)
    country: str
    quality: str         # x_low / low / medium / high
    speakers: int
    licence: str         # "CC0", "CC BY", "CC BY-SA", "MIT", "Apache 2.0", "CMU"
    size: int            # its zip, bytes
    sha256: str
    sample_size: int
    sample_sha256: str

    @property
    def id(self) -> str:
        return PREFIX + self.key


def base_dir() -> Path:
    return library.APP_DIR / "computer-voices" / "piper"


def cache_dir() -> Path:
    return library.APP_DIR / "computer-voices" / "cache"


def voice_dir(key: str) -> Path:
    return base_dir() / key


def parse(data: dict) -> list[Voice]:
    """catalog.json's voices the app can use (anything malformed is left out)."""
    out = []
    for v in data.get("voices") or []:
        try:
            z, s = v["zip"], v["sample"]
            voice = Voice(
                str(v["key"]), str(v["asset"]), str(v["name"]), str(v["language"]),
                str(v.get("language_name") or v["language"]), str(v.get("country") or ""),
                str(v.get("quality") or "medium"), int(v.get("speakers") or 1),
                str(v["licence"]), int(z["size"]), str(z["sha256"]).lower(),
                int(s["size"]), str(s["sha256"]).lower())
        except (KeyError, TypeError, ValueError):
            continue
        if (updates.SHA_RE.fullmatch(voice.sha256) and updates.SHA_RE.fullmatch(voice.sample_sha256)
                and "/" not in voice.key and "\\" not in voice.key and voice.key not in (".", "..")
                and voice.asset.replace("-", "").replace("_", "").replace(".", "").isalnum()):
            out.append(voice)
    return out


def _catalog_asset(cancelled) -> tuple[str, str, int]:
    """catalog.json's (link, SHA-256, size) from GitHub: in the release's own answer,
    or (a release with hundreds of files) in its paged list of files."""
    data = updates._get(API, FEATURE, cancelled)
    found = updates.find_asset(data, CATALOG, (OWN,))
    page, rid = 1, data.get("id")
    while not found[0] and isinstance(rid, int) and page <= 10:
        files = updates._get(ASSETS.format(id=rid, page=page), FEATURE, cancelled)
        if not isinstance(files, list) or not files:
            break
        found = updates.find_asset({"assets": files}, CATALOG, (OWN,))
        page += 1
    return found


def fetch_catalog(cancelled: Callable[[], bool] | None = None) -> list[Voice]:
    """The voices there are to download, asked of GitHub (and kept for offline_catalog).
    Raises OSError / ValueError / updates.UpdateError. Call off the UI thread."""
    url, sha, size = _catalog_asset(cancelled)
    if not url:
        raise updates.UpdateError("there's no voice list here the app can check")
    path = updates.fetch(url, sha, cache_dir() / CATALOG, (OWN,), MAX_CATALOG, "list",
                         size, None, cancelled, FEATURE)
    return parse(json.loads(path.read_text(encoding="utf-8")))


def offline_catalog() -> list[Voice]:
    """The list as it was last fetched ([] if never): shown at once, and in Offline mode."""
    try:
        return parse(json.loads((cache_dir() / CATALOG).read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError):
        return []


def sample(v: Voice, cancelled: Callable[[], bool] | None = None) -> Path:
    """Its Hear it clip on this PC (fetched the first time). Raises updates.UpdateError."""
    return updates.fetch(OWN + v.asset + ".mp3", v.sample_sha256,
                         cache_dir() / "samples" / f"{v.asset}.mp3", (OWN,), MAX_SAMPLE,
                         "sample", v.sample_size, None, cancelled, FEATURE)


def is_downloaded(key: str) -> bool:
    d = voice_dir(key)
    return all((d / f).is_file() for f in FILES[:2])


def download(v: Voice, progress: Callable[[int, int], object] | None = None,
             cancelled: Callable[[], bool] | None = None) -> Path:
    """Download the voice, check it and put it in its folder; returns its voice.onnx.
    Raises updates.UpdateError (with words for the user) or OSError. Off the UI thread."""
    part = base_dir() / f"{v.asset}.zip"
    updates.fetch(OWN + v.asset + ".zip", v.sha256, part, (OWN,), MAX_VOICE, "voice",
                  v.size, progress, cancelled, FEATURE)
    dest = voice_dir(v.key)
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with zipfile.ZipFile(part) as z:
            for name in FILES:   # only these three, by their exact names: nothing else is
                try:             # taken out, so no path in the zip can land elsewhere
                    with z.open(name) as src, open(tmp / name, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                except KeyError:
                    if name != "MODEL_CARD.txt":
                        raise updates.UpdateError("the download isn't a voice") from None
        about = {"key": v.key, "name": v.name, "language": v.language,
                 "language_name": v.language_name, "quality": v.quality, "licence": v.licence}
        (tmp / ABOUT).write_text(json.dumps(about, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
    except (zipfile.BadZipFile, EOFError, NotImplementedError) as e:
        raise updates.UpdateError("the download isn't a voice") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        part.unlink(missing_ok=True)
    log.info("computer voice %s downloaded", v.key)
    return dest / FILES[0]


def remove(key: str) -> None:
    """Delete a downloaded voice (and anything a cut-short download left)."""
    d = voice_dir(key)
    shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(d.with_name(d.name + ".new"), ignore_errors=True)
    if d.exists():
        raise OSError(f"couldn't delete {d.name}: it may be in use")


def installed() -> dict[str, tuple[Path, str, str]]:
    """The downloaded voices: {"piper:voice/<key>": (voice.onnx, language, name)}, as
    customvoices.VoiceSet lists them. Reads the disk: off the UI thread."""
    from soundboard.core import langnames
    found = {}
    try:
        folders = sorted(d for d in base_dir().iterdir()
                         if d.is_dir() and not d.name.endswith(".new"))
    except OSError:
        return found
    for d in folders:
        if not is_downloaded(d.name):
            continue
        try:
            about = json.loads((d / ABOUT).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            about = {}
        if not isinstance(about, dict):
            about = {}
        lang = str(about.get("language") or d.name.split("-")[0].replace("_", "-"))
        name = str(about.get("name") or d.name)
        shown = langnames.name(lang, str(about.get("language_name") or lang))
        found[PREFIX + d.name] = (d / FILES[0], lang, f"{name} ({shown})")
    return found


def runtime_ready() -> bool:
    """Whether the AI voices add-on that reads these voices is installed and new
    enough (soundboard.speech.piper.can_read)."""
    from soundboard.addons import modules as mods
    from soundboard.speech import piper
    from soundboard.speech.aivoice import MODULE_ID
    m = next((m for m in mods.discover() if m.id == MODULE_ID and not m.error), None)
    return m is not None and m.installed and piper.can_read(m)
