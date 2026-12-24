"""The voice trainer, the optional add-on behind the AI voices card's My trained voices:
its newest release, downloading it and installing it into
%APPDATA%\\OnionBoard\\modules\\voice-trainer.

The same path as AI voices (soundboard.addons.aiaddon): nothing runs until the user
presses *Get the voice trainer*. Its zip, taken only from the project's own
github.com/…/releases/download/ link over HTTPS and kept only if it matches the
SHA-256 GitHub lists for it, holds the add-on's code; its install then makes its own
Python environment with PyTorch for NVIDIA cards (about 3 GB, from PyPI and PyTorch's
own package index) and downloads the trainer's pretrained weights from the same
release (train.py --download, checked against trainer.json's SHA-256).

ONIONBOARD_VOICE_TRAINER_ZIP=<path to a VoiceTrainer-module.zip> uses that file
instead of GitHub, to try a build before it's released
(tools/buildtools/make_voice_trainer_zip.py makes one).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from soundboard.addons import aiaddon, modules
from soundboard.addons.modules import ModuleInfo
from soundboard.core.upkeep import updates

log = logging.getLogger(__name__)

REPO = aiaddon.REPO
PAGE = aiaddon.PAGE
TAG = "voice-trainer"
API = f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
RELEASES = f"{PAGE}/releases/tag/{TAG}"
DOWNLOADS = aiaddon.DOWNLOADS
ASSET = "VoiceTrainer-module.zip"
MODULE_ID = "voice-trainer"
KIND = "service"
MADE = ("beatrice-trainer",)   # what its install downloads into its folder (train.py)
LOCAL_ENV = "ONIONBOARD_VOICE_TRAINER_ZIP"
MAX_SIZE = 20 << 20      # the zip is code only (~100 KB); the weights come in its install
FEATURE = aiaddon.FEATURE


def local_zip() -> Path | None:
    return modules.env_zip(LOCAL_ENV)


def installed(dirs: list[Path] | None = None) -> ModuleInfo | None:
    return modules.find(MODULE_ID, dirs)


def latest(cancelled: Callable[[], bool] | None = None) -> aiaddon.Offer | None:
    """The newest voice trainer to install, or None when its release has no zip the
    app can check. Raises as aiaddon.latest. Call off the UI thread."""
    lz = local_zip()
    if lz is not None:
        return aiaddon.Offer(modules.zip_version(lz, MODULE_ID), page=str(lz), local=lz)
    data = updates._get(API, FEATURE, cancelled)
    ver = updates.parse_version(str(data.get("name") or ""))
    if ver is None:
        return None
    url, sha, size = updates.find_asset(data, ASSET, (DOWNLOADS,))
    if not url:
        return None
    page = updates.own_page(data, PAGE, RELEASES)
    return aiaddon.Offer(".".join(map(str, ver)), url, sha, size, page,
                         updates.summary(str(data.get("body") or "")))


def fetch(offer: aiaddon.Offer, progress: Callable[[int, int], None] | None = None,
          cancelled: Callable[[], bool] | None = None) -> Path:
    return updates.fetch_addon(offer, ASSET, DOWNLOADS, MAX_SIZE, LOCAL_ENV, progress, cancelled,
                               FEATURE)


def install(path: Path, base: Path | None = None) -> ModuleInfo:
    return modules.install_fetched(path, MODULE_ID, KIND, base, updates.UPDATES_DIR)


def removable(info: ModuleInfo, base: Path | None = None) -> bool:
    """Whether this copy is the one installed into `base` (downloaded, so it can be
    updated and removed), not one shipped with the app."""
    return modules.is_base_copy(info, MODULE_ID, base)


def can_remove(info: ModuleInfo, base: Path | None = None) -> bool:
    """Whether remove() has anything to delete. The add-on's code comes with the app, so
    it's found on PCs that never installed the trainer."""
    return modules.can_remove(info, MODULE_ID, MADE, base)


def remove(info: ModuleInfo, base: Path | None = None) -> None:
    """The downloaded add-on goes whole (its code, the trainer and its 3 GB Python
    environment); a copy that came with the app keeps its own files and loses the other
    two. Your trained voices stay: their models are in your own folder, not the add-on's."""
    log.info("voice trainer add-on: removing %s %s", info.id, info.version)
    if modules.is_base_copy(info, MODULE_ID, base):
        modules.uninstall(MODULE_ID, base)
    else:
        modules.remove_env(info, MADE)
