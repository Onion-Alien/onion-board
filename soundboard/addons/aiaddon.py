"""AI voices, the optional add-on behind the Voice tab's AI voices card: its newest
release, downloading it and installing it into %APPDATA%\\OnionBoard\\modules\\ai-voices.

It isn't part of the app or its installer (it's ~40 MB of voice model plus a ~15 MB
runtime that most people never need). Nothing here runs until the user presses
*Get AI voices*. The zip is taken only from the project's own
github.com/…/releases/download/ link, over HTTPS, and kept only if it matches the
SHA-256 GitHub lists for it (updates.fetch). It holds the add-on's code and the voice
model; modules.install then makes its own Python environment (onnxruntime).

ONIONBOARD_AI_VOICES_ZIP=<path to an AiVoices-module.zip> uses that file instead of
GitHub, to try a build before it's released (tools/buildtools/make_ai_voices_zip.py makes one).

"Get and update add-ons" switched off in Settings > Privacy & security stops it
(net.FeatureOff).
"""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from soundboard.addons import modules
from soundboard.online.network import net
from soundboard.core.upkeep import updates
from soundboard.addons.modules import ModuleInfo
from soundboard.core.diagnostics import errors
from soundboard.i18n import _

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
PAGE = f"https://github.com/{REPO}"
TAG = "ai-voices"            # its own release, apart from the app's
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
RELEASES = f"{PAGE}/releases/tag/{TAG}"
DOWNLOADS = f"{PAGE}/releases/download/"     # the only place the add-on is fetched from
ASSET = "AiVoices-module.zip"
MODULE_ID = "ai-voices"
KIND = "service"
LOCAL_ENV = "ONIONBOARD_AI_VOICES_ZIP"
MAX_SIZE = 150 << 20     # the zip is ~40 MB, almost all voice model
FEATURE = "addons"  # its switch in Settings > Privacy & security (soundboard.online.network.net)


@dataclass
class Offer:
    """An AI voices add-on there is to install."""
    version: str
    url: str = ""          # its zip on GitHub
    sha256: str = ""       # ...and that file's SHA-256, as GitHub lists it
    size: int = 0
    page: str = RELEASES   # its release page
    notes: str = ""
    local: Path | None = None   # a zip on this PC instead (LOCAL_ENV)


def local_zip() -> Path | None:
    return modules.env_zip(LOCAL_ENV)


def installed(dirs: list[Path] | None = None) -> ModuleInfo | None:
    """The AI voices add-on as installed (anywhere modules are looked for), or None."""
    return modules.find(MODULE_ID, dirs)


def _zip_version(path: Path) -> str:
    return modules.zip_version(path, MODULE_ID)


def latest(cancelled: Callable[[], bool] | None = None) -> Offer | None:
    """The newest AI voices add-on to install, or None when its latest release has no
    zip the app can check. Raises OSError / ValueError when GitHub can't be asked
    (offline, rate-limited), UpdateError("cancelled") when `cancelled` turns true
    before a retry. Call off the UI thread."""
    lz = local_zip()
    if lz is not None:
        return Offer(_zip_version(lz), page=str(lz), local=lz)
    data = updates._get(API, FEATURE, cancelled)
    # the tag is just "ai-voices" (one release, its zip replaced on update): the
    # version is in its title, "AI voices 0.1.0"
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
    """The offer's zip on this PC: downloaded into the updates folder and checked
    against its SHA-256. Raises updates.UpdateError. Call off the UI thread."""
    return updates.fetch_addon(offer, ASSET, DOWNLOADS, MAX_SIZE, LOCAL_ENV, progress, cancelled,
                               FEATURE)


def install(path: Path, base: Path | None = None) -> ModuleInfo:
    """Install a fetched zip (modules.install_zip); a downloaded one is deleted
    afterwards, a local one is left where it is. Raises modules.ModuleError."""
    return modules.install_fetched(path, MODULE_ID, KIND, base, updates.UPDATES_DIR)


def removable(info: ModuleInfo, base: Path | None = None) -> bool:
    """Whether this copy is the one installed into `base` (the modules folder in
    %APPDATA%), which remove() can take out, rather than one shipped with the app."""
    return modules.is_base_copy(info, MODULE_ID, base)


def remove(info: ModuleInfo, base: Path | None = None) -> None:
    """Uninstall it: the downloaded copy goes whole (modules.uninstall: its code, voice
    model and Python environment); a copy that came with the app keeps its own files
    and loses what its install added (the Python environment and the voice model), so
    Install gets it back. The user's AI voice settings stay in the config. Raises
    modules.ModuleError."""
    log.info("AI voices add-on: removing %s %s", info.id, info.version)
    if removable(info, base):
        modules.uninstall(MODULE_ID, base)
        return
    modules.remove_env(info)
    model = info.path / "model"
    if model.exists():
        gone = info.path / f"model-old-{uuid.uuid4().hex[:8]}"
        try:
            os.rename(model, gone)
        except OSError as e:
            log.warning("AI voices add-on: its voice model couldn't be removed: %s", e)
            raise modules.ModuleError(
                _("it couldn't be removed ({error})", error=errors.plain(e))) from e
        shutil.rmtree(gone, ignore_errors=True)
        log.info("AI voices add-on: voice model removed (the copy that came with the app stays)")


def look_up() -> Offer | None:
    """latest() for a click on Get or Update: one that fails is counted with its reason
    (fetch and install count their own)."""
    try:
        return latest()
    except Exception as e:
        updates.report_failure(MODULE_ID, "", "lookup", updates.failure_reason(e))
        raise


def friendly(e: Exception) -> str:
    """An error from getting the add-on, as a sentence for the tab."""
    if updates.failure_reason(e) == "cert":   # not the internet connection: it answered
        return errors.web_blocked()
    text = errors.plain(e)
    if isinstance(e, net.FeatureOff):
        return text
    if getattr(e, "code", None) in (502, 503, 504):
        return _("GitHub's download check is temporarily unavailable (gateway error). "
                 "Try Get AI voices again in a moment.")
    if "404" in text:
        return _("AI voices aren't available to download yet (GitHub says it can't find "
                 "it). Try again later.")
    if isinstance(e, OSError):          # urllib's errors: offline, DNS, timeouts
        return _("Couldn't reach GitHub ({error}). Check your internet connection.",
                 error=errors.inside(text))
    return text[:1].upper() + text[1:]
