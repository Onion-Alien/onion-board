"""Computer voices to download: Piper and Kokoro voices anyone may pass on, re-hosted
on this project's GitHub page (releases "piper-voices" and "kokoro-voices", built by
tools/buildtools/make_piper_voices.py and make_kokoro_voices.py).

The release holds catalog.json (every voice's name, language, quality, licence and its
two files' size and SHA-256) and, per voice, <asset>.zip (voice.onnx, its settings
voice.onnx.json and MODEL_CARD.txt, the licence and credits) and <asset>.mp3 (a few
seconds of it, for Hear it). catalog.json is kept only if it matches the SHA-256 GitHub
lists for it; every other file only if it matches catalog.json. Nothing is fetched
until the user opens the list, presses Hear it or Download.

A downloaded voice is a folder in %APPDATA%\\OnionBoard\\computer-voices\\piper\\<key>\\,
read by the AI voices add-on's reader.py like the languages' own voices
(soundboard.speech.voices.piper). Its id in the voice lists is `piper:voice/<key>`.

Kokoro's release is the same, but its voices are one model all of them share
(kokoro-model.zip: kokoro.onnx, its vocab.json and licence, ~90 MB) and, per voice,
<asset>.bin (a few hundred KB) and <asset>.mp3. Its catalog.json lists the model once;
the first Kokoro voice downloaded brings it, and removing the last one deletes it. A
Kokoro voice's key starts "kokoro-"; it lives in computer-voices\\kokoro\\<key>\\ (voice.bin
and about.json, which names the espeak-ng voice its words are read with), the model in
computer-voices\\kokoro\\model\\. The same reader.py reads it (a voice.bin, not a .onnx).

"Download voices and speech models" switched off in Settings > Privacy & security stops
it (net.FeatureOff), as it does the languages' voices.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from soundboard.core.upkeep import updates
from soundboard.i18n import _
from soundboard.sounds import library
from soundboard.speech.voices.tts import told

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
TAG = "piper-voices"
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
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

KOKORO_TAG = "kokoro-voices"
KOKORO_API = f"https://api.github.com/repos/{REPO}/releases/tags/{KOKORO_TAG}"
KOKORO_OWN = DOWNLOADS + KOKORO_TAG + "/"
KOKORO_CATALOG = "kokoro-catalog.json"   # its catalog.json, as kept on this PC
KOKORO = "kokoro-"                       # its voices' keys start so
KOKORO_MODEL = "kokoro-model.zip"
MODEL_FILES = ("kokoro.onnx", "vocab.json", "LICENSE.txt")
KOKORO_VOICE = "voice.bin"
MAX_MODEL = 200 << 20                    # it's ~90 MB
MAX_KOKORO_VOICE = 4 << 20               # ~0.5 MB
ESPEAK_RE = re.compile(r"[a-z]{2,3}(-[a-z0-9]+)*")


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
    engine: str = "piper"     # or "kokoro"
    espeak: str = ""          # Kokoro: the espeak-ng voice its words are read with
    model_size: int = 0       # Kokoro: the model all its voices share
    model_sha256: str = ""

    @property
    def id(self) -> str:
        return PREFIX + self.key

    @property
    def own(self) -> str:
        """Where its files are fetched from (and nothing else)."""
        return KOKORO_OWN if self.engine == "kokoro" else OWN


def base_dir() -> Path:
    return library.APP_DIR / "computer-voices" / "piper"


def cache_dir() -> Path:
    return library.APP_DIR / "computer-voices" / "cache"


def kokoro_dir() -> Path:
    return library.APP_DIR / "computer-voices" / "kokoro"


def model_dir() -> Path:
    return kokoro_dir() / "model"


def voice_dir(key: str) -> Path:
    return (kokoro_dir() if key.startswith(KOKORO) else base_dir()) / key


def model_ready() -> bool:
    return all((model_dir() / f).is_file() for f in MODEL_FILES[:2])


def download_size(v: Voice) -> int:
    """What downloading it fetches now: a first Kokoro voice brings the model too."""
    return v.size + (v.model_size if v.engine == "kokoro" and not model_ready() else 0)


def parse(data: dict, engine: str = "piper") -> list[Voice]:
    """catalog.json's voices the app can use (anything malformed is left out).
    `engine` is whose catalog it is: "piper" (a zip per voice) or "kokoro" (a .bin per
    voice and, listed once, the model they share)."""
    kokoro = engine == "kokoro"
    out = []
    try:
        m = data["model"] if kokoro else {"size": 0, "sha256": ""}
        model = (int(m["size"]), str(m["sha256"]).lower())
    except (KeyError, TypeError, ValueError):
        return out
    if kokoro and not updates.SHA_RE.fullmatch(model[1]):
        return out
    for v in data.get("voices") or []:
        try:
            z, s = v["file" if kokoro else "zip"], v["sample"]
            voice = Voice(
                str(v["key"]), str(v["asset"]), str(v["name"]), str(v["language"]),
                str(v.get("language_name") or v["language"]), str(v.get("country") or ""),
                str(v.get("quality") or "medium"), int(v.get("speakers") or 1),
                str(v["licence"]), int(z["size"]), str(z["sha256"]).lower(),
                int(s["size"]), str(s["sha256"]).lower(), engine,
                str(v.get("espeak") or "") if kokoro else "", *model)
        except (KeyError, TypeError, ValueError):
            continue
        if (updates.SHA_RE.fullmatch(voice.sha256) and updates.SHA_RE.fullmatch(voice.sample_sha256)
                and "/" not in voice.key and "\\" not in voice.key and voice.key not in (".", "..")
                and voice.key.startswith(KOKORO) == kokoro
                and (not kokoro or ESPEAK_RE.fullmatch(voice.espeak))
                and voice.asset.replace("-", "").replace("_", "").replace(".", "").isalnum()):
            out.append(voice)
    return out


def _ordered(voices: list[Voice]) -> list[Voice]:
    """Both lists as one: by language, then name."""
    return sorted(voices, key=lambda v: (v.language, v.name.casefold(), v.key))


def _catalog_asset(api: str, own: str, cancelled) -> tuple[str, str, int]:
    """catalog.json's (link, SHA-256, size) from GitHub: in the release's own answer,
    or (a release with hundreds of files) in its paged list of files."""
    data = updates._get(api, FEATURE, cancelled)
    found = updates.find_asset(data, CATALOG, (own,))
    page, rid = 1, data.get("id")
    pages = api[:api.index("/releases/")] + "/releases/{id}/assets?per_page=100&page={page}"
    while not found[0] and isinstance(rid, int) and page <= 10:
        files = updates._get(pages.format(id=rid, page=page), FEATURE, cancelled)
        if not isinstance(files, list) or not files:
            break
        found = updates.find_asset({"assets": files}, CATALOG, (own,))
        page += 1
    return found


def _fetch_one(api: str, own: str, kept: str, engine: str, cancelled) -> list[Voice]:
    url, sha, size = _catalog_asset(api, own, cancelled)
    if not url:
        raise told(updates.UpdateError,
                   lambda: _("there's no voice list here the app can check"))
    path = updates.fetch(url, sha, cache_dir() / kept, (own,), MAX_CATALOG, "list",
                         size, None, cancelled, FEATURE)
    return parse(json.loads(path.read_text(encoding="utf-8")), engine)


def fetch_catalog(cancelled: Callable[[], bool] | None = None) -> list[Voice]:
    """The voices there are to download, asked of GitHub (and kept for offline_catalog).
    Raises OSError / ValueError / updates.UpdateError when the Piper list can't be had;
    without Kokoro's, the Piper voices (and Kokoro's as last fetched) still come. Call
    off the UI thread."""
    voices = _fetch_one(API, OWN, CATALOG, "piper", cancelled)
    try:
        voices += _fetch_one(KOKORO_API, KOKORO_OWN, KOKORO_CATALOG, "kokoro", cancelled)
    except (OSError, ValueError, updates.UpdateError) as e:
        log.warning("couldn't get the Kokoro voices' list: %s", e)
        voices += _kept(KOKORO_CATALOG, "kokoro")
    return _ordered(voices)


def _kept(name: str, engine: str) -> list[Voice]:
    try:
        return parse(json.loads((cache_dir() / name).read_text(encoding="utf-8")), engine)
    except (OSError, ValueError, AttributeError):
        return []


def offline_catalog() -> list[Voice]:
    """The list as it was last fetched ([] if never): shown at once, and in Offline mode."""
    return _ordered(_kept(CATALOG, "piper") + _kept(KOKORO_CATALOG, "kokoro"))


def sample(v: Voice, cancelled: Callable[[], bool] | None = None) -> Path:
    """Its Hear it clip on this PC (fetched the first time). Raises updates.UpdateError."""
    return updates.fetch(v.own + v.asset + ".mp3", v.sample_sha256,
                         cache_dir() / "samples" / f"{v.asset}.mp3", (v.own,), MAX_SAMPLE,
                         "sample", v.sample_size, None, cancelled, FEATURE)


def is_downloaded(key: str) -> bool:
    d = voice_dir(key)
    if key.startswith(KOKORO):
        return (d / KOKORO_VOICE).is_file() and (d / ABOUT).is_file() and model_ready()
    return all((d / f).is_file() for f in FILES[:2])


def _about(v: Voice) -> dict:
    about = {"key": v.key, "name": v.name, "language": v.language,
             "language_name": v.language_name, "quality": v.quality, "licence": v.licence}
    if v.engine == "kokoro":
        about["espeak"] = v.espeak
    return about


def not_a_voice() -> updates.UpdateError:
    return told(updates.UpdateError, lambda: _("the download isn't a voice"))


def _take_out(zip_path: Path, into: Path, names: tuple[str, ...], optional: str) -> None:
    """Only `names` out of the zip, by their exact names: nothing else is taken out, so
    no path in the zip can land elsewhere."""
    try:
        with zipfile.ZipFile(zip_path) as z:
            for name in names:
                try:
                    with z.open(name) as src, open(into / name, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                except KeyError:
                    if name != optional:
                        raise not_a_voice() from None
    except (zipfile.BadZipFile, EOFError, NotImplementedError) as e:
        raise not_a_voice() from e


def download(v: Voice, progress: Callable[[int, int], object] | None = None,
             cancelled: Callable[[], bool] | None = None) -> Path:
    """Download the voice, check it and put it in its folder; returns its voice.onnx.
    Raises updates.UpdateError (with words for the user) or OSError. Off the UI thread."""
    if v.engine == "kokoro":
        return _download_kokoro(v, progress, cancelled)
    part = base_dir() / f"{v.asset}.zip"
    updates.fetch(OWN + v.asset + ".zip", v.sha256, part, (OWN,), MAX_VOICE, "voice",
                  v.size, progress, cancelled, FEATURE, resilient=True)
    dest = voice_dir(v.key)
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        _take_out(part, tmp, FILES, "MODEL_CARD.txt")
        (tmp / ABOUT).write_text(json.dumps(_about(v), ensure_ascii=False), encoding="utf-8")
        updates.swap_folder(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        part.unlink(missing_ok=True)
    log.info("computer voice %s downloaded", v.key)
    return dest / FILES[0]


def _download_kokoro(v: Voice, progress, cancelled) -> Path:
    """A Kokoro voice: the model first if it isn't here yet, then the voice."""
    first = 0 if model_ready() else v.model_size
    total = first + v.size

    def step(offset: int):
        if progress is None:
            return None
        return lambda done, _total: progress(offset + done, total)

    if first:
        part = kokoro_dir() / KOKORO_MODEL
        updates.fetch(KOKORO_OWN + KOKORO_MODEL, v.model_sha256, part, (KOKORO_OWN,),
                      MAX_MODEL, "voice", v.model_size, step(0), cancelled, FEATURE,
                      resilient=True)
        m = model_dir()
        tmp = m.with_name(m.name + ".new")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        try:
            _take_out(part, tmp, MODEL_FILES, "LICENSE.txt")
            updates.swap_folder(tmp, m)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            part.unlink(missing_ok=True)
        log.info("Kokoro model downloaded")
    dest = voice_dir(v.key)
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        got = updates.fetch(v.own + v.asset + ".bin", v.sha256, tmp / KOKORO_VOICE, (v.own,),
                            MAX_KOKORO_VOICE, "voice", v.size, step(first), cancelled, FEATURE)
        size = got.stat().st_size
        if not size or size % (256 * 4):    # rows of 256 float32s: anything else isn't one
            raise not_a_voice()
        (tmp / ABOUT).write_text(json.dumps(_about(v), ensure_ascii=False), encoding="utf-8")
        updates.swap_folder(tmp, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    log.info("computer voice %s downloaded", v.key)
    return dest / KOKORO_VOICE


def _kokoro_voices() -> list[Path]:
    try:
        return [d for d in kokoro_dir().iterdir() if d.is_dir() and d.name.startswith(KOKORO)
                and not d.name.endswith((".new", ".bak"))]
    except OSError:
        return []


def remove(key: str) -> None:
    """Delete a downloaded voice (and anything a cut-short download left); the last
    Kokoro voice takes the model it needed with it."""
    d = voice_dir(key)
    shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(d.with_name(d.name + ".new"), ignore_errors=True)
    shutil.rmtree(d.with_name(d.name + ".bak"), ignore_errors=True)
    if d.exists():
        raise told(OSError, lambda: _("couldn't delete {name}: it may be in use", name=d.name))
    if key.startswith(KOKORO) and not _kokoro_voices():
        model = model_dir()
        shutil.rmtree(model, ignore_errors=True)
        shutil.rmtree(model.with_name(model.name + ".bak"), ignore_errors=True)


def installed() -> dict[str, tuple[Path, str, str]]:
    """The downloaded voices: {"piper:voice/<key>": (voice.onnx or Kokoro's voice.bin,
    language, name)}, as
    customvoices.VoiceSet lists them. Reads the disk: off the UI thread."""
    from soundboard.core import langnames
    found = {}
    try:
        folders = sorted(d for d in base_dir().iterdir()
                         if d.is_dir() and not d.name.endswith((".new", ".bak")))
    except OSError:
        folders = []
    folders += sorted(_kokoro_voices())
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
        model = d / (KOKORO_VOICE if d.name.startswith(KOKORO) else FILES[0])
        if d.name.startswith(KOKORO):   # Piper has a "Siwis" too
            shown = f"{shown}, Kokoro"
        found[PREFIX + d.name] = (model, lang, f"{name} ({shown})")
    return found


def runtime_ready() -> bool:
    """Whether the AI voices add-on that reads these voices is installed and new
    enough (soundboard.speech.voices.piper.can_read)."""
    from soundboard.addons import modules as mods
    from soundboard.speech.voices import piper
    from soundboard.speech.ai.aivoice import MODULE_ID
    m = next((m for m in mods.discover() if m.id == MODULE_ID and not m.error), None)
    return m is not None and m.installed and piper.can_read(m)
