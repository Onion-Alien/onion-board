"""Pocket TTS, the optional add-on behind AI voices → Computer voices' clip voices: its
newest release, downloading it and installing it into
%APPDATA%\\OnionBoard\\modules\\pocket-tts.

It isn't part of the app or its installer (a ~90 MB zip, 165 MB unpacked, plus its own
Python environment). Nothing here runs until the user presses *Get Pocket TTS*. The
zip is taken only from the project's own github.com/…/releases/download/ link, over
HTTPS, and kept only if it matches the SHA-256 GitHub lists for it (updates.fetch). It
holds the add-on's code and the model; modules.install then makes its own Python
environment (onnxruntime, sentencepiece).

ONIONBOARD_POCKET_TTS_ZIP=<path to a PocketTts-module.zip> uses that file instead of
GitHub, to try a build before it's released (scripts/buildtools/make_pocket_tts_zip.py
makes one). "Get and update add-ons" switched off in Settings > Privacy & security stops
it (net.FeatureOff).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from soundboard.addons import modules
from soundboard.addons.modules import ModuleInfo
from soundboard.core.diagnostics import errors
from soundboard.core.upkeep import updates
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.sounds import library

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
PAGE = f"https://github.com/{REPO}"
TAG = "pocket-tts"           # its own release, apart from the app's
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
RELEASES = f"{PAGE}/releases/tag/{TAG}"
DOWNLOADS = f"{PAGE}/releases/download/"     # the only place the add-on is fetched from
ASSET = "PocketTts-module.zip"
MODULE_ID = "pocket-tts"
KIND = "service"
LOCAL_ENV = "ONIONBOARD_POCKET_TTS_ZIP"
MAX_SIZE = 200 << 20     # the zip is ~90 MB, almost all model
FEATURE = "addons"       # its switch in Settings > Privacy & security (soundboard.online.network.net)


@dataclass
class Offer:
    """A Pocket TTS add-on there is to install."""
    version: str
    url: str = ""          # its zip on GitHub
    sha256: str = ""       # ...and that file's SHA-256, as GitHub lists it
    size: int = 0
    page: str = RELEASES   # its release page
    notes: str = ""
    local: Path | None = None   # a zip on this PC instead (LOCAL_ENV)


def local_zip() -> Path | None:
    return modules.env_zip(LOCAL_ENV)


def addon_dir() -> Path:
    """Where it's installed: %APPDATA%\\OnionBoard\\modules. It never ships with the app,
    and the copy in the source tree's modules/ (no model) isn't one."""
    return library.APP_DIR / "modules"


def installed(dirs: list[Path] | None = None) -> ModuleInfo | None:
    """The add-on as installed, or None."""
    m = modules.find(MODULE_ID, dirs if dirs is not None else [addon_dir()])
    return m if m is not None and not m.error else None


def latest(cancelled: Callable[[], bool] | None = None) -> Offer | None:
    """The newest add-on to install, or None when its release has no zip the app can
    check. Raises OSError / ValueError when GitHub can't be asked, UpdateError when
    `cancelled` turns true before a retry. Call off the UI thread."""
    lz = local_zip()
    if lz is not None:
        return Offer(modules.zip_version(lz, MODULE_ID), page=str(lz), local=lz)
    data = updates._get(API, FEATURE, cancelled)
    # one release, its zip replaced on update: the version is in its title
    ver = updates.parse_version(str(data.get("name") or ""))
    if ver is None:
        return None
    url, sha, size = updates.find_asset(data, ASSET, (DOWNLOADS,))
    if not url:
        return None
    page = updates.own_page(data, PAGE, RELEASES)   # only ever open the project's own page
    return Offer(".".join(map(str, ver)), url, sha, size, page,
                 updates.summary(str(data.get("body") or "")))


def fetch(offer: Offer, progress: Callable[[int, int], None] | None = None,
          cancelled: Callable[[], bool] | None = None) -> Path:
    """The offer's zip on this PC, checked against its SHA-256. Raises
    updates.UpdateError. Call off the UI thread."""
    return updates.fetch_addon(offer, ASSET, DOWNLOADS, MAX_SIZE, LOCAL_ENV, progress, cancelled,
                               FEATURE)


def install(path: Path, base: Path | None = None) -> ModuleInfo:
    """Install a fetched zip; a downloaded one is deleted afterwards. Raises
    modules.ModuleError."""
    return modules.install_fetched(path, MODULE_ID, KIND, base, updates.UPDATES_DIR)


def remove(base: Path | None = None) -> None:
    """Uninstall it whole: code, model and Python environment. The voices made with it
    stay (they're the user's, in the voices folder). Raises modules.ModuleError."""
    log.info("Pocket TTS add-on: removing it")
    modules.uninstall(MODULE_ID, base)


def friendly(e: Exception) -> str:
    """An error from getting the add-on, as a sentence for the card."""
    text = errors.plain(e)
    if isinstance(e, net.FeatureOff):
        return text
    if getattr(e, "code", None) in (502, 503, 504):
        return _("GitHub's download check is temporarily unavailable (gateway error). "
                 "Try again in a moment.")
    if "404" in text:
        return _("Pocket TTS isn't available to download yet (GitHub says it can't find "
                 "it). Try again later.")
    if isinstance(e, OSError):          # urllib's errors: offline, DNS, timeouts
        return _("Couldn't reach GitHub ({error}). Check your internet connection.",
                 error=errors.inside(text))
    return text[:1].upper() + text[1:]
