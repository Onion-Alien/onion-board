"""Voice from a clip, the optional add-on behind the AI voices card's *Voice from a clip*
section: its newest release, downloading it and installing it into
%APPDATA%\\OnionBoard\\modules\\clip-voices.

The same path as AI voices (aiaddon.py): nothing runs until *Get voice from a clip* is
pressed; the zip (the add-on's code and pack.json) comes only from the project's own
github.com/…/releases/download/ link, over HTTPS, and is kept only if it matches the
SHA-256 GitHub lists for it. Its install then fetches the voice model (~820 MB) from
the same release in chunks, each checked against pack.json (addons/clip-voices).

ONIONBOARD_CLIP_VOICES_ZIP=<path to a ClipVoices-module.zip> uses that file instead of
GitHub (tools/buildtools/make_clip_voices_zip.py makes one). "Get and update add-ons"
switched off in Settings > Privacy & security stops it (net.FeatureOff).
"""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

from soundboard.addons import modules
from soundboard.addons.aiaddon import Offer, friendly as _friendly
from soundboard.addons.modules import ModuleInfo
from soundboard.core.diagnostics import errors
from soundboard.core.upkeep import updates
from soundboard.i18n import _

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
PAGE = f"https://github.com/{REPO}"
TAG = "clip-voices"
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
RELEASES = f"{PAGE}/releases/tag/{TAG}"
DOWNLOADS = f"{PAGE}/releases/download/"     # the only place the add-on is fetched from
ASSET = "ClipVoices-module.zip"
MODULE_ID = "clip-voices"
KIND = "service"
MADE = ("model", ".download", "model.new")   # what its install downloads into its folder
LOCAL_ENV = "ONIONBOARD_CLIP_VOICES_ZIP"
MAX_SIZE = 5 << 20       # the zip is code only (~60 KB); the model comes in its install
FEATURE = "addons"


def installed(dirs: list[Path] | None = None) -> ModuleInfo | None:
    return modules.find(MODULE_ID, dirs)


def latest(cancelled: Callable[[], bool] | None = None) -> Offer | None:
    """The newest add-on to install, or None when its release has no zip the app can
    check. Raises OSError / ValueError / UpdateError like aiaddon.latest. Off the UI
    thread."""
    lz = modules.env_zip(LOCAL_ENV)
    if lz is not None:
        return Offer(modules.zip_version(lz, MODULE_ID), page=str(lz), local=lz)
    data = updates._get(API, FEATURE, cancelled)
    ver = updates.parse_version(str(data.get("name") or ""))    # "Voice from a clip 0.1.0"
    if ver is None:
        return None
    url, sha, size = updates.find_asset(data, ASSET, (DOWNLOADS,))
    if not url:
        return None
    return Offer(".".join(map(str, ver)), url, sha, size,
                 updates.own_page(data, PAGE, RELEASES),
                 updates.summary(str(data.get("body") or "")))


def fetch(offer: Offer, progress: Callable[[int, int], None] | None = None,
          cancelled: Callable[[], bool] | None = None) -> Path:
    return updates.fetch_addon(offer, ASSET, DOWNLOADS, MAX_SIZE, LOCAL_ENV, progress,
                               cancelled, FEATURE)


def install(path: Path, base: Path | None = None) -> ModuleInfo:
    return modules.install_fetched(path, MODULE_ID, KIND, base, updates.UPDATES_DIR)


def can_remove(info: ModuleInfo, base: Path | None = None) -> bool:
    """Whether remove() has anything to delete."""
    return modules.can_remove(info, MODULE_ID, MADE, base)


def remove(info: ModuleInfo, base: Path | None = None) -> None:
    """Uninstall it: the downloaded copy goes whole (its code, Python environment and
    voice model); a copy that came with the app keeps its own files and loses what its
    install added (the environment, the model, its self-test). Your clips stay (they're
    in your own folder, speech/ai/clipvoices.py). Raises modules.ModuleError."""
    log.info("Voice from a clip add-on: removing %s %s", info.id, info.version)
    if modules.is_base_copy(info, MODULE_ID, base):
        modules.uninstall(MODULE_ID, base)
        return
    modules.remove_env(info)
    for name in MADE:
        d = info.path / name
        if d.exists():
            gone = info.path / f"{name.strip('.')}-old-{uuid.uuid4().hex[:8]}"
            try:
                os.rename(d, gone)
            except OSError as e:
                log.warning("Voice from a clip add-on: its %s couldn't be removed: %s", name, e)
                raise modules.ModuleError(
                    _("it couldn't be removed ({error})", error=errors.plain(e))) from e
            shutil.rmtree(gone, ignore_errors=True)
    (info.path / "selftest.json").unlink(missing_ok=True)


def friendly(e: Exception) -> str:
    """An error from getting it, as a sentence for the card."""
    if getattr(e, "code", None) in (502, 503, 504):
        return _("GitHub's download check is temporarily unavailable (gateway error). "
                 "Try again in a moment.")
    if "404" in str(e):
        return _("Voice from a clip isn't available to download yet (GitHub says it can't "
                 "find it). Try again later.")
    return _friendly(e)
