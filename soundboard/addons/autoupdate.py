"""Add-ons kept up to date by themselves, alongside the app's own update.

With *Install updates by themselves* ticked in Settings > Updates (and the update check
on, an installed copy, add-ons allowed online), the check as the app starts also brings
the add-ons that came from GitHub up to date:

- Onion Watch and Onion Pocket: the newer zip is downloaded and installed; the copy
  already running keeps running, and the new one loads the next time it starts
  (Onion Watch's Triggers tab says so). A failure leaves the old one, and Onion
  Watch's tab offers its Update button instead.
- AI voices: its newer zip is fetched and its set-up runs (the panel's own Update),
  only while no AI voice is on.
- The voice trainer: the same, through its section's own install, only while no voice
  is training. Its Python environment carries over, so only its code is downloaded.
- A downloaded language that has no voice of its own yet gets it (once AI voices can
  read it), as its *Download the voice* button would.

Copies shipped with the app (not removable) are left alone: the app's update brings
those. Everything that goes online runs off the UI thread; `check()` raises nothing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from soundboard.addons import aiaddon, modules, pocketaddon, traineraddon
from soundboard.core.upkeep import updates
from soundboard.online.network import net

log = logging.getLogger(__name__)

FEATURE = "addons"   # "Get and update add-ons" in Settings > Privacy & security


@dataclass
class Found:
    """What `check()` found newer than what's installed (None: nothing to do)."""
    pocket: pocketaddon.Offer | None = None
    ai: aiaddon.Offer | None = None
    trainer: aiaddon.Offer | None = None
    # ids of the downloaded languages that have no voice of their own yet
    voiceless: frozenset[str] = frozenset()


def wanted(cfg) -> bool:
    """Whether downloaded add-ons (AI voices, the voice trainer, Onion Pocket) install
    their updates by themselves: updates checked + auto-update ticked, and add-ons
    allowed online. Works
    from source too, because git never carries the downloaded voice models (source-tree
    copies are skipped by `removable`)."""
    return bool(cfg.update_auto and cfg.update_check and net.allowed(FEATURE))


def wanted_watch(cfg) -> bool:
    """Whether Onion Watch installs its updates by itself: only on an installed copy, so
    running from source never replaces a linked local Watch checkout."""
    return bool(wanted(cfg) and updates.can_install())


def _newer_ai() -> aiaddon.Offer | None:
    info = aiaddon.installed()
    if info is None or not info.installed or not aiaddon.removable(info):
        return None
    try:
        offer = aiaddon.latest()
    except Exception as e:  # noqa: BLE001 - offline, rate-limited, switched off…
        log.info("AI voices update check failed: %s", e)
        return None
    if offer is not None and updates.newer(offer.version, info.version):
        log.info("a newer AI voices add-on is out: %s", offer.version)
        return offer
    return None


def _newer_trainer() -> aiaddon.Offer | None:
    info = traineraddon.installed()
    if info is None or not info.installed or not traineraddon.removable(info):
        return None
    try:
        offer = traineraddon.latest()
    except Exception as e:  # noqa: BLE001 - offline, rate-limited, switched off…
        log.info("voice trainer update check failed: %s", e)
        return None
    if offer is not None and updates.newer(offer.version, info.version):
        log.info("a newer voice trainer is out: %s", offer.version)
        return offer
    return None


def _newer_pocket() -> pocketaddon.Offer | None:
    info = pocketaddon.installed()
    if info is None or not pocketaddon.removable(info):
        return None
    return pocketaddon.check_update(info)


def _voiceless() -> frozenset[str]:
    from soundboard.speech.realtime import translation
    return frozenset(m.id for m in modules.discover()
                     if m.kind == "translation" and m.voice and translation.is_downloaded(m)
                     and not translation.voice_ready(m))


def check() -> Found:
    """The add-ons with a newer release than the one installed, and the languages missing
    their voice. Call off the UI thread (it looks at files, which a busy disk or a virus
    scan can hold up for half a minute); errors are logged, never raised."""
    found = Found()
    for name, ask in (("pocket", _newer_pocket), ("ai", _newer_ai),
                      ("trainer", _newer_trainer), ("voiceless", _voiceless)):
        try:
            setattr(found, name, ask())
        except Exception:  # noqa: BLE001 - one add-on can't stop the others
            log.exception("checking the add-ons for an update failed (%s)", name)
    return found


def install_pocket(offer: pocketaddon.Offer) -> bool:
    """Download and install the newer Onion Pocket; it runs from the next start (the
    running copy is left alone, so a phone using it isn't cut off). Off the UI
    thread; True when it's in."""
    info = pocketaddon.get(offer=offer)
    if info is not None:
        log.info("Onion Pocket %s was installed by itself", info.version)
    return info is not None
