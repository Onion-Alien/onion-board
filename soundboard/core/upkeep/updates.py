"""Is there a newer Onion Board, and installing it. The app asks the project's latest
GitHub release every hour (Settings → Updates; on unless unticked), plus a "Check
now" button.

A release whose notes have a line starting "Urgent:" ("Urgent: fixes sounds cutting
out") is an urgent fix: the app shows it as a banner across the window instead of only
the small Update pill, and "Skip this version" doesn't hide it. A copy that missed an
urgent fix gets the banner for whatever newer release it's offered (skipped_urgent),
and that installs the newer one.

Any other release settles for SETTLE_S (30 minutes) before the app offers it: a quick
fix that follows it replaces it, so people get one prompt instead of two. While the
newest one settles, nothing is offered (not an older one either: the newest comes a
few minutes later), and the app asks again once it has settled (recheck_s) instead of
waiting for its next hourly check. An urgent fix this copy missed isn't held back by
a newer release settling. "Check now" always offers the newest.

Found as the app starts (and *Install updates by themselves* is ticked, the default),
a newer version installs itself: behind the loading screen, which shows the download's
percentage, before the window opens (UpdateControl.update_at_start). A download too slow
to wait for carries on behind the window and installs at the next start. If that check
was too slow, in the window a few seconds later, unless a sound is playing. Started
into the tray, it installs with nothing on screen at the first quiet moment (no game, no
sound, nobody recording the mic: UpdateControl._install_hidden) and comes back there.
Found later, it's only announced, and nothing is downloaded until the user presses
*Update now*. Either way the release's OnionBoardSetup.exe is fetched from the
project's own GitHub release, checked against the SHA-256 GitHub lists for it, and run
silently over the installed copy (the app closes, the installer opens it again). A
copy running from source is never updated: it only says what's new.
The requests carry no data about the user beyond what any HTTPS request does (see
SECURITY.md)."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from soundboard import __version__
from soundboard.online.network import net, nethttp
from soundboard.sounds.library import APP_DIR
from soundboard.core.diagnostics import errors
from soundboard.i18n import _

log = logging.getLogger(__name__)

REPO = "Onion-Alien/onion-board"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases/latest"
RECENT = f"https://api.github.com/repos/{REPO}/releases?per_page=10"
ASSET = "OnionBoardSetup.exe"
# the same file uploaded a second time for *Update now* to fetch, so GitHub's download
# counts tell updates apart from downloads off the website; releases without it: ASSET
UPDATE_ASSET = "OnionBoardSetup-update.exe"
# the only place an installer is ever fetched from (GitHub then redirects to its CDN)
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
# ...or under the project's name before it was renamed (GitHub redirects the old one)
OLD_DOWNLOADS = "https://github.com/Onion-Alien/onionboard/releases/download/"
UPDATES_DIR = APP_DIR / "updates"
INSTALL_LOG = UPDATES_DIR / "install.log"
EVERY_S = 3600           # so a new version (or an urgent fix) reaches people within the hour
SETTLE_S = 30 * 60       # how long any other release is out before it's offered
LIMIT = 1 << 20          # the API's answer is a few KB
MAX_SIZE = 400 << 20     # the installer is ~180 MB
CHUNK = 1 << 20
PROGRESS_S = 0.1         # between two progress() calls: each one is work for the window
STUCK_S = 10             # a download with nothing new for this long is stuck
RETRY_DELAYS = (1, 2, 4)
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
# failure_reason()'s words for what may be gone a moment later: worth another try
PASSING = frozenset({"http-timeout", "incomplete-download", "range-invalid", "process-locked",
                     "access-denied", "proxy-error", "io-error", "dns", "refused", "reset",
                     "unreachable", "net-blocked", "tls",
                     *(f"http-{code}" for code in RETRYABLE_HTTP)})
HELD_WAIT_S = (0.5, 1, 2)   # between tries at a file or folder Windows says is in use
_PART_MAX_AGE = 7 * 86400
_transfer_locks = weakref.WeakValueDictionary()
_transfer_guard = threading.Lock()
SHA_RE = re.compile(r"[0-9a-f]{64}")
# its switch in Settings > Privacy & security (soundboard.online.network.net)
FEATURE = "app_update"
# set by check(): the newest release is still settling, ask again in this many seconds
# (the app's own timer only asks every EVERY_S); 0 = nothing to ask again for
recheck_s = 0.0


# our own add-ons' release files -> the name a failed one is counted under
OWN_ADDONS = {
    "OnionWatch-module.zip": "onion-watch",
    "AiVoices-module.zip": "ai-voices",
    "OnionPocket-module.zip": "onion-pocket",
    "PocketTts-module.zip": "pocket-tts",
    "VoiceTrainer-module.zip": "voice-trainer",
    "ClipVoices-module.zip": "clip-voices",
}


class UpdateError(Exception):
    """An update that couldn't be downloaded: the message is shown to the user as is."""
    expected = True   # (ui/kit/worker: a warning in the log, not an error)

    def __init__(self, message: str, reason: str = "unknown"):
        super().__init__(message)
        self.reason = reason


def failure_reason(e: BaseException) -> str:
    """Why an update step failed, as one word from a fixed list: never the message,
    which can hold a path or a user name."""
    if isinstance(e, UpdateError):
        return e.reason
    code = getattr(e, "winerror", None)
    if code in (225, 226):
        return "av-blocked"
    if code in (577, 1260, 4551):   # Smart App Control, or the PC's own rules
        return "policy-blocked"
    if code == 1223:
        return "uac-cancelled"
    if code == 740:
        return "elevation-required"
    if code == 10013:   # a firewall or antivirus: a PermissionError, but not about a file
        return "net-blocked"
    if code in (10050, 10051, 10065):
        return "unreachable"
    if code in (32, 33) or getattr(e, "errno", None) == errno.EBUSY:
        return "process-locked"
    if code == 112 or getattr(e, "errno", None) == errno.ENOSPC:
        return "disk-full"
    if isinstance(e, PermissionError) or code == 5:
        return "access-denied"
    if isinstance(e, FileNotFoundError) or code in (2, 3):
        return "file-missing"
    if isinstance(e, urllib.error.HTTPError):
        return f"http-{e.code}"
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
        return failure_reason(e.reason)
    if isinstance(e, TimeoutError):
        return "http-timeout"
    if isinstance(e, http.client.IncompleteRead):
        return "incomplete-download"
    if isinstance(e, net.ProxyError):
        return "proxy-error"
    if isinstance(e, socket.gaierror):
        return "dns"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "cert"
    if isinstance(e, ssl.SSLError):
        return "tls"
    if isinstance(e, ConnectionRefusedError):
        return "refused"
    if isinstance(e, ConnectionError):
        return "reset"
    if isinstance(e, OSError):
        return "io-error"
    cause = getattr(e, "__cause__", None)
    if cause is not None:   # one of our own errors, made from what really happened
        return failure_reason(cause)
    return "unknown"


def when_free(move: Callable[[Path, Path], object], src: Path, to: Path) -> None:
    """move(src, to) (os.rename, os.replace), tried again for a few seconds while Windows
    says it's in use: a virus scan of files just written, a program that's closing."""
    for delay in (*HELD_WAIT_S, None):
        try:
            move(src, to)
            return
        except OSError as e:
            if delay is None or failure_reason(e) not in {"process-locked", "access-denied"}:
                raise
            log.info("%s is in use (%s): trying again", src.name, failure_reason(e))
            time.sleep(delay)


def install_failure() -> str:
    """Why the last update's installer left this version in place, from its log, as one
    word from a fixed list (start_install removes the log before each one)."""
    try:
        with INSTALL_LOG.open("rb") as f:
            f.seek(max(0, INSTALL_LOG.stat().st_size - (1 << 18)))
            text = f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return "installer-never-ran"
    except OSError:
        return "version-unchanged"
    if "Installation process succeeded" in text:
        return "installed-elsewhere"   # another copy of the app than this one
    if "is in use; stopping" in text:
        return "files-in-use"
    if "Rolling back changes" in text:
        return "rolled-back"
    return "installer-cut-off"


def report_failure(component: str, version: str, stage: str, reason: str) -> None:
    """Count a failed update of `component` (the app, an add-on, yt-dlp…): where it
    stopped and why, both fixed words (SECURITY.md, the usage count)."""
    from soundboard.core.reports import usage

    usage.note(usage.event("update.failure", component=component, target=version,
                           stage=stage, reason=reason))


def retry_delay(failures: int) -> int:
    """Seconds before a version that failed `failures` times is tried *by itself* again:
    the next start after the first, then 1 h, 2 h, 4 h… up to a day. A click never waits."""
    return 0 if failures < 2 else min(86400, 3600 * 2 ** min(failures - 2, 5))


@dataclass
class Release:
    version: str      # "1.0.1"
    url: str          # its page on GitHub
    notes: str = ""   # the first lines of its description
    asset_url: str = ""   # its OnionBoardSetup.exe; "" = nothing to install
    sha256: str = ""      # that file's SHA-256 (lowercase hex), as GitHub lists it
    size: int = 0
    urgent: str = ""      # why it's an urgent fix (its "Urgent: …" line); "" = it isn't
    published: float = 0.0   # when it came out (epoch seconds); 0 = unknown


def parse_version(text: str) -> tuple[int, ...] | None:
    """'v1.0.1' / '1.0.1' / 'Onion Board 1.2' -> (1, 0, 1); None if there's no version."""
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", text or "")
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


def newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return a is not None and b is not None and a > b


def _get(url: str, feature: str = FEATURE,
         cancelled: Callable[[], bool] | None = None) -> dict:
    """A GitHub API answer, for `feature` (this update check, or the add-ons'). A
    `cancelled` that turns true while a gateway error waits for its retry stops it
    there (UpdateError("cancelled"), as download() does)."""
    headers = {
        "User-Agent": "OnionBoard (update check)",   # no version: GitHub needs a name only
        "Accept": "application/vnd.github+json"}
    # A gateway can cache a failed release lookup. Retry once with a distinct URL,
    # through the same connection and feature gate, before giving up.
    for attempt in range(2):
        target = url if attempt == 0 else url + ("&" if "?" in url else "?") + "retry=1"
        req = urllib.request.Request(target, headers=headers)
        try:
            with net.urlopen(req, timeout=15, feature=feature) as r:
                return json.loads(r.read(LIMIT).decode("utf-8"))
        except urllib.error.HTTPError as e:
            e.close()
            if attempt or e.code not in (502, 503, 504):
                raise
            if cancelled is not None and cancelled():
                raise UpdateError(_("cancelled"), "cancelled") from e
    raise AssertionError("release lookup exhausted without a result")


def _installer(data: dict) -> tuple[str, str, int]:
    """The release's installer for *Update now* (UPDATE_ASSET, else its
    OnionBoardSetup.exe): (download link, SHA-256, size), or blanks when it has none
    from this project, or no checksum to hold it to."""
    return (find_asset(data, UPDATE_ASSET, (DOWNLOADS, OLD_DOWNLOADS))
            if any(isinstance(a, dict) and a.get("name") == UPDATE_ASSET
                   for a in data.get("assets") or [])
            else find_asset(data, ASSET, (DOWNLOADS, OLD_DOWNLOADS)))


def find_asset(data: dict, name: str, trusted: tuple[str, ...]) -> tuple[str, str, int]:
    """A GitHub release's file called `name`: (download link, SHA-256, size), or
    blanks when its link isn't under one of the `trusted` prefixes, or it has no
    checksum to hold it to. The checksum is GitHub's own `digest` for the file;
    releases made before GitHub listed one carry it in their notes ("SHA-256: `…`")."""
    for a in data.get("assets") or []:
        if not isinstance(a, dict) or a.get("name") != name:
            continue
        url = str(a.get("browser_download_url") or "")
        if not url.startswith(trusted):
            return "", "", 0
        digest = str(a.get("digest") or "").lower()
        sha = digest.removeprefix("sha256:") if digest.startswith("sha256:") else ""
        if not SHA_RE.fullmatch(sha):
            m = re.search(r"SHA-256:\W*([0-9a-fA-F]{64})\b", str(data.get("body") or ""))
            sha = m.group(1).lower() if m else ""
        if not sha:
            return "", "", 0
        size = a.get("size")
        return url, sha, size if isinstance(size, int) and size > 0 else 0
    return "", "", 0


def own_page(data: dict, page: str, fallback: str) -> str:
    """A release's html_url, only if it's under `page` (the project's own); else `fallback`."""
    p = str(data.get("html_url") or fallback)
    return p if p.startswith(page + "/") else fallback


# "Urgent: …" at the start of a line, also as **Urgent:**, "> Urgent -", "- Urgent:"
URGENT_RE = re.compile(r"^[\s>*_#-]*urgent[*_]*\s*[:\-–—]\s*(.+)$",
                       re.IGNORECASE | re.MULTILINE)


def urgent(body: str) -> str:
    """The reason in a release's "Urgent: …" line, as plain text (Markdown marks taken
    out, at most 160 characters), or "" when it has none: not an urgent fix."""
    m = URGENT_RE.search(body.replace("\r\n", "\n"))
    if not m:
        return ""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1))
    text = re.sub(r"\*\*|__|`", "", text).strip(" *_")
    return text if len(text) <= 160 else text[:159].rsplit(" ", 1)[0] + "…"


def summary(body: str, limit: int = 420) -> str:
    """The start of a release's notes as plain text for the dialog: Markdown marks
    (**bold**, `code`, [links](…)) taken out, and whole paragraphs only, as many as
    fit in `limit` characters (at least the first, cut at a sentence if it's long).
    The "⬇ Download …" line for people on the release page is left out: it's for
    installing, and the dialog is already updating."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", body.replace("\r\n", "\n"))
    text = re.sub(r"\*\*|__|`", "", text)
    paras = [" ".join(line.strip() for line in p.splitlines())
             for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    paras = [p for p in paras if not p.startswith("⬇")
             and not URGENT_RE.match(p)]   # the banner says that one
    out: list[str] = []
    for p in paras:
        if out and len("\n\n".join(out + [p])) > limit:
            break
        out.append(p)
    first = out[0] if out else ""
    if len(first) > limit:   # one long paragraph: end it at a sentence
        cut = first[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        out[0] = cut[:end + 1] if end > 0 else cut.rsplit(" ", 1)[0] + "…"
    return "\n\n".join(out)


def _published(data: dict) -> float:
    """A release's published_at ("2026-10-06T20:39:15Z") as epoch seconds; 0 if none."""
    try:
        return datetime.fromisoformat(
            str(data.get("published_at") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def settled(rel: Release, now: float | None = None) -> bool:
    """Out long enough to offer: urgent fixes and releases of unknown age right away."""
    return (bool(rel.urgent) or not rel.published
            or (time.time() if now is None else now) - rel.published >= SETTLE_S)


def settle_left(rel: Release, now: float | None = None) -> float:
    """Seconds until `rel` has settled (0 once it has), plus a minute's margin so the
    next check doesn't land just before it."""
    if settled(rel, now):
        return 0.0
    return rel.published + SETTLE_S - (time.time() if now is None else now) + 60.0


def latest() -> Release | None:
    """The newest published release (drafts and pre-releases aren't 'latest')."""
    return _release(_get(API))


def _release(data: dict) -> Release | None:
    tag = str(data.get("tag_name") or data.get("name") or "")
    ver = parse_version(tag)
    if ver is None:
        return None
    url = str(data.get("html_url") or RELEASES)
    if not url.startswith("https://github.com/"):
        url = RELEASES   # only ever open the project's own page
    body = str(data.get("body") or "")
    return Release(".".join(map(str, ver)), url, summary(body), *_installer(data),
                   urgent=urgent(body), published=_published(data))


def skipped_urgent(rel: Release) -> str:
    """The "Urgent: …" reason of a release between this copy and `rel` (from the last
    few), so an urgent fix still gets its banner when a normal release came out after
    it; "" when none of them is urgent or GitHub can't be asked."""
    try:
        data = _get(RECENT)
    except Exception as e:  # noqa: BLE001 - offline, rate-limited, GitHub down…
        log.info("looking for a skipped urgent fix failed: %s", e)
        return ""
    for d in data if isinstance(data, list) else []:
        if (isinstance(d, dict) and not d.get("draft") and not d.get("prerelease")
                and (r := _release(d)) is not None and r.urgent and newer(r.version, __version__)
                and not newer(r.version, rel.version)):
            return r.urgent
    return ""


def check(cfg, force: bool = False, launch: bool = False) -> Release | None:
    """A newer release than this one, or None. Without `force` it only asks if the
    box is ticked, at most every EVERY_S (`launch`: the check as the app starts,
    which always asks), and stays quiet about a version they
    skipped (unless it's an urgent fix), or about one still settling (SETTLE_S).
    Network errors are logged and read as 'nothing new'. Switched off in Settings >
    Privacy & security, the daily check skips itself silently (a forced one raises
    net.FeatureOff). Call off the UI thread."""
    if not force and (not cfg.update_check or not net.allowed(FEATURE)
                      or (not launch and time.time() - cfg.update_checked < EVERY_S)):
        return None
    global recheck_s
    recheck_s = 0.0
    try:
        rel = latest()
        if not force and rel is not None and newer(rel.version) and not settled(rel):
            # an urgent fix this copy missed isn't held back by the newer one settling
            rel.urgent = skipped_urgent(rel)
            if not rel.urgent:
                recheck_s = settle_left(rel)
                log.info("%s is still settling: asking again in %.0f s", rel.version,
                         recheck_s)
                return None
    except Exception as e:  # noqa: BLE001 - offline, rate-limited, GitHub down…
        log.info("update check failed: %s", e)
        if force:
            raise
        return None
    cfg.update_checked = time.time()
    if rel is None or not newer(rel.version):
        return None
    if not rel.urgent:
        rel.urgent = skipped_urgent(rel)
    if not force and rel.version == cfg.update_skip and not rel.urgent:
        return None
    log.info("a newer version is out: %s", rel.version)
    return rel


# --------------------------------------------------------------------------- installing

def can_install() -> bool:
    """Only the installed (frozen) app updates itself; from source it's `git pull`."""
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


def installer_path(rel: Release) -> Path:
    return UPDATES_DIR / f"OnionBoardSetup-{rel.version}.exe"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _open(url: str, feature: str = FEATURE, offset: int = 0):
    headers = {"User-Agent": "OnionBoard (update download)"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = urllib.request.Request(url, headers=headers)
    return net.urlopen(req, timeout=30, feature=feature)


def download(rel: Release, progress: Callable[[int, int], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> Path:
    """Fetch the release's installer into UPDATES_DIR and prove it's the file GitHub
    lists (SHA-256); its path. `progress(done, total)` is called as it arrives. Raises
    UpdateError with a message for the user. Call off the UI thread."""
    if not rel.asset_url.startswith((DOWNLOADS, OLD_DOWNLOADS)) or not SHA_RE.fullmatch(rel.sha256):
        raise UpdateError(_("this release has no installer the app can check, "
                            "so it can only be downloaded from its page"))
    dest = fetch(rel.asset_url, rel.sha256, installer_path(rel), (DOWNLOADS, OLD_DOWNLOADS),
                 MAX_SIZE, "installer", rel.size, progress, cancelled, resilient=True)
    log.info("downloaded update %s (SHA-256 checked)", rel.version)
    return dest


def fetch(url: str, sha256: str, dest: Path, trusted: tuple[str, ...], max_size: int,
          what: str, size: int = 0, progress: Callable[[int, int], object] | None = None,
          cancelled: Callable[[], bool] | None = None, feature: str = FEATURE,
          *, resilient: bool = False) -> Path:
    """Download a release file to `dest` (via dest + ".part", so a failed download
    never leaves a half file under its name) and prove it's the one GitHub lists
    (`sha256`); returns `dest`. Only from a link under `trusted`, only over HTTPS,
    and never more than `max_size` bytes (`what` it is, for the message: "installer",
    "add-on", or anything else for a plain file). A file
    already there with the right checksum isn't fetched again. `feature` is whose
    download it is (soundboard.online.network.net). Raises UpdateError with a message for the user.
    `resilient`: a dropped connection is retried a few times, carrying on where it
    stopped (HTTP Range); in UPDATES_DIR, which is swept, the half file also stays for
    the next try. Call off the UI thread."""
    if what == "installer":
        no_file = _("there's no installer here the app can check")
        too_big = _("the download is far bigger than an installer")
    elif what == "add-on":
        no_file = _("there's no add-on here the app can check")
        too_big = _("the download is far bigger than an add-on")
    else:
        no_file = _("there's no file here the app can check")
        too_big = _("the download is far bigger than it should be")
    if not url.startswith(trusted) or not SHA_RE.fullmatch(sha256):
        raise UpdateError(no_file, "missing-digest")

    def check():
        if cancelled is not None and cancelled():
            raise UpdateError(_("cancelled"), "cancelled")
        if not net.allowed(feature):
            raise UpdateError(net.off_message(feature), "disabled")

    with _transfer_guard:
        lock = _transfer_locks.setdefault(dest.resolve(), threading.Lock())
    while not lock.acquire(timeout=0.2):
        check()
    part = dest.with_name(dest.name + ".part")
    keep = resilient and dest.parent == UPDATES_DIR
    try:
        check()
        if dest.is_file() and _sha256(dest) == sha256:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        if size > max_size:
            raise net.TooBig(size)
        delays = iter(RETRY_DELAYS if resilient else ())
        while True:
            check()
            try:
                _fetch_part(url, feature, part, sha256, size, max_size, resilient, progress, check)
                break
            except (OSError, http.client.HTTPException, UpdateError) as e:
                reason = failure_reason(e)
                delay = next(delays, None) if reason in PASSING else None
                if isinstance(e, urllib.error.HTTPError):
                    hint = e.headers.get("Retry-After", "") if e.headers else ""
                    e.close()
                    if delay is not None and hint.isdecimal() and len(hint) <= 5:
                        delay = max(delay, int(hint)) if int(hint) <= 30 else None
                if delay is None:
                    raise
                end = time.monotonic() + delay
                while (remaining := end - time.monotonic()) > 0:
                    check()
                    time.sleep(min(remaining, 0.2))
        check()
        when_free(os.replace, part, dest)   # (a virus scanner may still be reading it)
        return dest
    except net.TooBig:
        _discard(part)
        raise UpdateError(too_big, "size-limit") from None
    except UpdateError as e:   # (a bad file is gone already: _fetch_part)
        if not keep or e.reason == "unsafe-redirect":
            _discard(part)
        raise
    except net.ProxyError as e:   # its message already says why, in the user's words
        if not keep:
            _discard(part)
        raise UpdateError(str(e), "proxy-error") from e
    except (OSError, http.client.HTTPException) as e:   # offline, disk full, dropped…
        reason = failure_reason(e)
        if not keep or reason == "disk-full":
            _discard(part)
        raise UpdateError(_("the download failed ({error})", error=errors.plain(e)), reason) from e
    finally:
        lock.release()


def _discard(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _fetch_part(url: str, feature: str, part: Path, sha256: str, size: int, limit: int,
                resume: bool, progress, check: Callable[[], object]) -> None:
    """One try at filling `part` (from where it stopped, with `resume`) and proving it's
    the right file. A part that can't become it is deleted, so the next try starts over."""
    offset = part.stat().st_size if resume and part.is_file() else 0
    if offset and (offset > limit or size and offset > size):
        _discard(part)
        offset = 0
    if offset and (not size or offset == size) and _sha256(part) == sha256:
        return
    if size and offset >= size:
        _discard(part)
        offset = 0
    try:
        response = _open(url, feature, offset) if offset else _open(url, feature)
    except urllib.error.HTTPError as e:
        if offset and e.code == 416:
            _discard(part)
            e.close()
            raise UpdateError(_("the download failed ({error})", error="HTTP 416"),
                              "range-invalid") from e
        raise
    with response as r:
        if not r.geturl().startswith("https://"):
            raise UpdateError(_("the download was redirected off HTTPS"), "unsafe-redirect")
        content_length = nethttp.content_length(r.headers)
        status = getattr(r, "status", 200)
        total = content_length or size
        if status == 206:
            first = last = -1
            match = re.fullmatch(r"bytes (\d{1,16})-(\d{1,16})/(\d{1,16})",
                                 r.headers.get("Content-Range", ""))
            if match:
                first, last, total = map(int, match.groups())
            if (not match or not offset or first != offset or last != total - 1
                    or last < first or size and size != total
                    or content_length and content_length != total - first):
                _discard(part)
                raise UpdateError(_("the download failed ({error})", error="HTTP 206"),
                                  "range-invalid")
        else:
            # A server ignoring Range returned the complete file. Restart it in place.
            offset = 0
        if total > limit:
            raise net.TooBig(total)
        if total and shutil.disk_usage(part.parent).free < total - offset:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        done, shown = offset, float("-inf")
        with part.open("ab" if offset else "wb") as f:
            while True:
                check()
                # what has arrived, not a whole CHUNK: on a slow line that was half a
                # minute with no progress and a Cancel nobody listened to
                data = r.read1(CHUNK)
                check()
                if not data:
                    break
                done += len(data)
                if done > limit:
                    raise net.TooBig()
                f.write(data)
                now = time.monotonic()
                if progress is not None and (now - shown >= PROGRESS_S or done == total):
                    shown = now
                    progress(done, total)
    if done < total:
        raise http.client.IncompleteRead(b"", total - done)
    if _sha256(part) != sha256 or size and done != size:
        _discard(part)
        reason = "range-invalid" if offset else "hash-mismatch"
        raise UpdateError(_("the downloaded file isn't the one GitHub lists "
                            "(its checksum doesn't match), so it wasn't kept"), reason)


def swap_folder(staged: Path, dest: Path) -> None:
    """Put `staged` in `dest`'s place. The old folder waits next to it as .bak until that
    worked: back it goes if it didn't, or at the next swap if this one was cut off."""
    old = dest.with_name(dest.name + ".bak")
    if old.exists() and not dest.exists():
        os.replace(old, dest)
    if dest.exists():
        if old.exists():
            shutil.rmtree(old)
        when_free(os.replace, dest, old)
    try:
        when_free(os.replace, staged, dest)
    except OSError:
        if old.exists() and not dest.exists():
            when_free(os.replace, old, dest)
        raise
    shutil.rmtree(old, ignore_errors=True)


def fetch_addon(offer, asset: str, downloads: str, max_size: int, local_env: str,
                progress: Callable[[int, int], object] | None = None,
                cancelled: Callable[[], bool] | None = None, feature: str = "addons") -> Path:
    """An add-on offer's zip on this PC: its local zip (local_env), or downloaded into
    UPDATES_DIR and checked against its SHA-256. Raises UpdateError; one that stopped is
    counted with its reason, also when it was cancelled (`cancelled-stuck`: nothing had
    arrived for STUCK_S, so the connection was why). Call off the UI thread."""
    if offer.local is not None:
        if not offer.local.is_file():
            log.warning("add-on %s: the local zip from %s isn't there", asset, local_env)
            raise UpdateError(f"{offer.local} isn't there ({local_env})")
        log.info("add-on %s %s: using the local zip (%s)", asset, offer.version, local_env)
        return offer.local
    dest = UPDATES_DIR / f"{asset.removesuffix('.zip')}-{offer.version}.zip"
    log.info("add-on %s %s: downloading (%s bytes)", asset, offer.version, offer.size or "?")
    heard = time.monotonic()

    def arrived(done: int, total: int) -> None:
        nonlocal heard
        heard = time.monotonic()
        if progress is not None:
            progress(done, total)
    try:
        return fetch(offer.url, offer.sha256, dest, (downloads,), max_size, "add-on",
                     offer.size, arrived, cancelled, feature, resilient=True)
    except UpdateError as e:
        stuck = e.reason == "cancelled" and time.monotonic() - heard >= STUCK_S
        reason = "cancelled-stuck" if stuck else e.reason
        report_failure(OWN_ADDONS.get(asset, "add-on"), offer.version, "download", reason)
        if e.reason in {"cancelled", "disabled"}:   # the user's choice: nothing went wrong
            log.info("add-on %s %s: download stopped (%s)", asset, offer.version, reason)
        else:
            log.warning("add-on %s %s: download failed: %s", asset, offer.version, e)
        raise


def installer_args(path: Path, hidden: bool = False) -> list[str]:
    """Run the installer over this copy with no questions, keeping the user's
    shortcut choice but never the one-off extras (the virtual cable would ask Windows
    for permission, live voice downloads ~300 MB; FFmpeg is skipped on /RELAUNCH), then
    open the app again (/RELAUNCH, see tools/packaging/installer/OnionBoard.iss).
    `hidden`: without the installer's progress window."""
    return [str(path), "/VERYSILENT" if hidden else "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            "/CLOSEAPPLICATIONS", "/MERGETASKS=!vbcable,!livevoice", "/RELAUNCH=1",
            f"/LOG={INSTALL_LOG}"]


def installer_env(env: dict[str, str] | None = None,
                  bundle: str | None = None) -> dict[str, str]:
    """This process's environment minus what the frozen app set up for itself:
    PyInstaller's _PYI_* / _MEIPASS2 bookkeeping, and PATH / QT_PLUGIN_PATH /
    QML2_IMPORT_PATH pointing into its own _internal folder (the PySide6 hook). The
    installer passes its environment on to the app it reopens, and a new version
    started with the old one's crashed on start. PYINSTALLER_RESET_ENVIRONMENT makes
    any frozen program started from it begin afresh as well."""
    env = dict(os.environ if env is None else env)
    bundle = bundle if bundle is not None else getattr(sys, "_MEIPASS", None)
    for k in list(env):
        if k.upper().startswith("_PYI_") or k.upper() == "_MEIPASS2":
            del env[k]
    if bundle:
        root = os.path.normcase(os.path.abspath(bundle))

        def inside(p: str) -> bool:
            p = os.path.normcase(os.path.abspath(p.strip('"'))) if p.strip() else ""
            return bool(p) and (p == root or p.startswith(root + os.sep))
        for k in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
            if k in env and inside(env[k].split(os.pathsep)[0]):
                del env[k]
        path_key = next((k for k in env if k.upper() == "PATH"), None)
        if path_key:
            env[path_key] = os.pathsep.join(
                p for p in env[path_key].split(os.pathsep) if not inside(p))
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # the app's relay (soundboard.online.network.net) closes with it: the user's own proxy settings
    return net.own_env(env)


def start_install(path: Path, sha256: str, version: str = "", hidden: bool = False) -> None:
    """Start the installer on its own; the caller then quits the app so it can
    replace the files. The file is checked against `sha256` once more first; one held by
    a virus scanner gets a few tries. `hidden`: the app is in the tray, so nothing shows
    and the new version starts there. Raises OSError, or UpdateError if it isn't the
    right file any more."""
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    from soundboard.core.startup import bootmark

    with contextlib.suppress(OSError):
        INSTALL_LOG.unlink(missing_ok=True)   # what's there afterwards is this one's
    for attempt in range(4):
        armed = False
        try:
            if not SHA_RE.fullmatch(sha256) or _sha256(path) != sha256:
                raise UpdateError(_("the downloaded file isn't the one GitHub lists "
                                    "(its checksum doesn't match), so it wasn't kept"),
                                  "hash-mismatch")
            if version and can_install():
                try:
                    bootmark.arm_update(APP_DIR, version, _("The update didn't finish"),
                                        _("Open the download page"), hidden)
                    armed = True
                except OSError:
                    report_failure("board", version, "startup", "health-marker-unavailable")
            p = subprocess.Popen(installer_args(path, hidden), creationflags=flags, close_fds=True,
                             cwd=str(path.parent), env=installer_env())
            if armed:
                with contextlib.suppress(OSError):
                    bootmark.setup_started(APP_DIR, p.pid)
            break
        except OSError as e:
            if armed:
                bootmark.disarm_update(APP_DIR)
            if attempt == 3 or failure_reason(e) not in {"process-locked", "access-denied"}:
                raise
            time.sleep(0.5 * (2 ** attempt))
    log.info("started the installer for the update: %s", path.name)


def finished(pending: str, current: str = __version__) -> bool:
    """After an update was started for version `pending`: did it land?"""
    a, b = parse_version(pending), parse_version(current)
    return a is not None and b is not None and b >= a


def cleanup() -> None:
    """Remove downloaded installers and add-on zips (and half-downloads), so updates
    never pile up on the disk. An add-on zip is normally deleted once it's installed;
    this catches one cut off by a crash or a closed app. One still running or still
    being written is locked: it goes next time. install.log stays."""
    _remove(_leftovers())


def cleanup_later() -> None:
    """cleanup() at start, without holding up the window: deleting a big installer
    can wait 10-30 s on a virus scanner. The files are listed now, so an update
    downloaded later in this run is never caught by it."""
    found = [p for p in _leftovers() if not (_resumable(p) or _waiting(p))]
    if found:
        threading.Thread(target=_remove, args=(found,), daemon=True,
                         name="update-cleanup").start()


def _resumable(p: Path) -> bool:
    """A half download from the last week: the next try carries on from it."""
    try:
        return p.suffix == ".part" and time.time() - p.stat().st_mtime < _PART_MAX_AGE
    except OSError:
        return False


def _waiting(p: Path) -> bool:
    """A newer version's installer from the last week that isn't installed yet: it's for
    the next start, which may not have GitHub's answer in time (never fetched twice)."""
    try:
        return (p.suffix == ".exe" and newer(p.stem.removeprefix("OnionBoardSetup-"))
                and time.time() - p.stat().st_mtime < _PART_MAX_AGE)
    except OSError:
        return False


def _leftovers() -> list[Path]:
    return [p for pattern in ("OnionBoardSetup-*", "*-module-*.zip", "*-module-*.zip.part")
            for p in UPDATES_DIR.glob(pattern)]


def _remove(paths: list[Path]) -> None:
    for p in paths:
        try:
            p.unlink()
        except OSError:
            pass
