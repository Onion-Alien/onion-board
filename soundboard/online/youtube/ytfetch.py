"""Downloads for soundboard.online.youtube.ytdl: one link's audio (yt-dlp, in its helper
process, or a Myinstants file directly), looking a link up, yt-dlp's options and
its errors in plain words, and keeping the video."""
from __future__ import annotations

import contextlib
import gc
import html
import logging
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any
from pathlib import Path

from soundboard.online.youtube import jsengine, ytworker
from soundboard.online.network import net
from soundboard.sounds import library
from soundboard.sounds.soundfiles import sourceinfo
from soundboard.online.network import quality
from soundboard.sounds.library import MAX_SECONDS
from soundboard.core.diagnostics import errors
from soundboard.core.upkeep import updates
from soundboard.i18n import _
from soundboard.online.youtube.ytsites import (BROWSER_HEADERS, Cancelled, DownloadError, FEATURE,
                                               FetchError, IMAGE_EXTS, MAX_BYTES, MYINSTANTS,
                                               PROGRESS_EVERY_S, RETRY_CHECK_AFTER, RETRY_CLIENTS,
                                               RETRY_PAUSE_S, ROBOT_CHECK, ROBOT_PLAYER,
                                               Result, SwitchedOff,
                                               TorBlocked, robot_forget, robot_passed,
                                               robot_players,
                                               odd_answer,
                                               UPDATE_FEATURE, VIDEO_EXTS, VIDEO_MAX_BYTES,
                                               _TRY_AGAIN, _gate, _lock, _over_tor, _site_name,
                                               temp_folder)
from soundboard.online.youtube.ytupdate import (_pkg_dir, _purge, _save_state, _state, cache_dir,
                                                due, install, override_version, put_back, root,
                                                update)

log = logging.getLogger("soundboard.online.youtube.ytdl")


def _yt_quiet_logger() -> logging.Logger:
    """A disabled non-soundboard logger for in-process yt-dlp so third-party warnings
    don't emit unattributed soundboard.online.youtube.ytdl log records."""
    quiet = logging.getLogger("yt_dlp")
    quiet.disabled = True
    return quiet


# ---------------------------------------------------------------------- downloading

def downloadable(url: str) -> bool:
    """Worth offering "Add as sound" for: a video / track page, not a site's home
    page or a search. yt-dlp decides for real; this only greys the button out."""
    m = re.match(r"https?://(?:[\w-]+\.)*([\w-]+\.[a-z]+)(/[^?#]*)?(\?[^#]*)?", url, re.I)
    if not m:
        return False
    host, path, query = m.group(1).lower(), m.group(2) or "", m.group(3) or ""
    if host in ("youtube.com", "youtu.be"):
        return bool(re.search(r"[?&]v=[\w-]{6,}", query)) or \
            bool(re.match(r"/(shorts|live|embed)/[\w-]{6,}", path)) or \
            (host == "youtu.be" and len(path) > 6)
    return path.strip("/") != "" and not path.startswith(("/search", "/results"))


def as_link(text: str) -> str:
    """`text` as a web link if it is one ("www.…" gets https://), else "". Only
    http(s): a typed file:// or data: link is never handed to yt-dlp."""
    t = text.strip()
    if re.match(r"www\.[\w-]+\.", t, re.I):
        t = "https://" + t
    return t if re.fullmatch(r"https?://[\w.-]+\.[a-z]{2,}(:\d+)?([/?#]\S*)?", t, re.I) else ""


MAX_LINKS = 30    # links pasted at once that are looked up (the download queue's size)


def as_links(text: str) -> list[str]:
    """Two or more web links pasted together (on lines of their own, or with spaces or
    commas between), each once, at most MAX_LINKS; [] when it's one link, or any word
    in it isn't one (then it's a search)."""
    words = [w for w in text.replace(",", " ").split() if w]
    if len(words) < 2 or len(words) > 10 * MAX_LINKS:
        return []
    links = [as_link(w) for w in words]
    if not all(links):
        return []
    unique = list(dict.fromkeys(links))
    return unique[:MAX_LINKS] if len(unique) > 1 else []


TITLE_MAX = 300   # matches the sound name limit


def clean_title(title: str) -> str:
    """A pad name from a video title: no "(Official Video)" / "[HD]" noise, no HTML
    entities (TikTok's come as "&amp;"), no " - Sound Button" (a Myinstants page's)."""
    # cut first, and bounded brackets: a site's title is any length, and an open bracket
    # with no end before a long run of words took minutes, holding the whole app
    title = html.unescape(title[:TITLE_MAX * 2])[:TITLE_MAX]
    t = re.sub(r"\s*[(\[][^)\]]{0,80}?\b(official|video|audio|lyrics?|hd|4k|visuali[sz]er)\b"
               r"[^)\]]{0,80}[)\]]", "", title, flags=re.I)
    t = re.sub(r"\s+[-|]\s+sound button\s*$", "", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip() or title.strip()


def download_audio(url: str, dest: Path | None = None,
                   progress: Callable[[float], None] | None = None,
                   auto_update: bool = True, direct: bool = False,
                   video: bool = False, thumbnail: bool = True) -> tuple[Path, str]:
    """Download the audio of `url` into `dest` (a new temp folder by default), at
    Settings > Data & quality's download quality; with `video`, the video with its
    sound in one file (save_video() keeps a copy, the pad is still decoded from it).

    Returns (file, title). `progress` gets 0..1 while it downloads. If yt-dlp fails
    and no update check ran in the last hour, it updates yt-dlp and tries once more.
    Raises DownloadError with a message fit to show the user (SwitchedOff when its
    site is switched off in Settings > Privacy & security, TorBlocked when the site
    turned Tor away). `direct` skips the Connection setting (not the switches) for
    this one download: only for the user's own "Try this one without Tor" click.
    `thumbnail` False skips the video's picture (Play once has no pad to show it on):
    yt-dlp tries the biggest sizes first and YouTube takes seconds to say each of
    those doesn't exist, ~12 s before the audio even starts."""
    feature = _gate(url)
    if url.startswith(MYINSTANTS + "/media/sounds/"):
        if direct:
            return _download_direct(url, dest, progress, direct=True)
        return _over_tor(lambda: _download_direct(url, dest, progress), url)

    extra: dict[str, Any] = {"video": True} if video else {}
    if not thumbnail:
        extra["thumbnail"] = False

    def fetch(again: tuple[str, ...] = ()):
        more = dict(extra, again=again) if again else extra
        if direct:
            return _download(url, dest, progress, feature, direct=True, **more)
        return _over_tor(lambda: _download(url, dest, progress, feature, **more), url)
    ahead = not direct and _wait_ahead(url)
    # YouTube's robot check was got past lately: straight to the player that did it
    # (the usual first try would only fail again, seconds later)
    remembered = _robot_players(feature)
    try:
        done = fetch(remembered)
        if ahead:
            _count_used("dl-ahead")
        return done
    except FetchError as first:
        e = first
    _drop_kept(url)
    if remembered and _worth_another_try(e):
        robot_forget()   # that player stopped working: the usual second try below
    elif remembered and not getattr(e, "proxy", False):
        # not every video plays in that player (its owner can switch embedding off): the
        # usual ones may have it. Robot-checked still? The first answer says more
        try:
            return fetch()
        except FetchError as usual:
            if not _robot_checked(usual) or _said_protected(e):
                e = usual
    if _worth_another_try(e):
        # most of these pass by themselves: try once more, YouTube with other players,
        # before the user sees an error (and gives up on the app)
        log.info("%s failed (%s); trying once more", _site_name(url), e)
        robot = _robot_checked(e)
        # an answer that couldn't be read: nothing was refused, so the same question again
        # (the other players call some ordinary videos copy-protected)
        tries: list[tuple[str, ...]] = [() if e.odd else RETRY_CLIENTS]
        if not robot:   # a pause doesn't get past the robot check: other players do
            time.sleep(RETRY_PAUSE_S)
        elif feature == f"{FEATURE}.youtube" and not remembered:
            tries.insert(0, ROBOT_PLAYER)   # the one that does, before asking all four
        for players in tries:
            try:
                done = fetch(players)
            except FetchError as second:
                if not (players and feature == f"{FEATURE}.youtube" and _said_protected(second)):
                    e = second   # (else the first answer is the real reason)
                continue
            _count_used("dl-retried-ok")
            if robot and feature == f"{FEATURE}.youtube" and _reusable(direct):
                robot_passed(_won_with())
            return done
    if (isinstance(e, TorBlocked) or getattr(e, "proxy", False) or not auto_update
            or not due(RETRY_CHECK_AFTER) or not net.allowed(UPDATE_FEATURE)):
        raise e
    before = override_version()
    try:
        msg = update()
    except Exception as ue:  # noqa: BLE001
        log.info("yt-dlp update after a failed download didn't work: %s", ue)
        raise e from None
    if override_version() != before:   # a newer copy came in (not "up to date")
        log.info("%s Retrying %s", msg, url)
        return fetch()
    raise e


def _robot_checked(e: FetchError) -> bool:
    """YouTube's "Sign in to confirm you're not a bot"."""
    return bool(ROBOT_CHECK.search(f"{getattr(e, 'raw', '')} {e}"))


def _said_protected(e: FetchError) -> bool:
    """"DRM protected" (copy-protected). YouTube's other players (RETRY_CLIENTS) say it of
    ordinary videos too: only its usual ones are believed."""
    return "drm protected" in getattr(e, "raw", "").lower()


def _worth_another_try(e: FetchError) -> bool:
    """A failure a second try often gets past (_TRY_AGAIN): not one over Tor (_over_tor
    has its own tries, with new identities) or the proxy's fault."""
    if isinstance(e, TorBlocked) or getattr(e, "proxy", False) or net.mode() == net.TOR:
        return False
    return (getattr(e, "odd", False)
            or bool(_TRY_AGAIN.search(f"{getattr(e, 'raw', '')} {e}")))


def _robot_players(feature: str) -> tuple[str, ...]:
    """robot_players() for a YouTube download or look-up, not over Tor (each try there
    leaves from another address: _over_tor)."""
    if feature != f"{FEATURE}.youtube" or net.mode() == net.TOR:
        return ()
    return robot_players()


_won = threading.local()   # the stream the last download on this thread got (_run_once)
# YouTube's stream addresses name the player that asked for them (`c=`); the players in
# RETRY_CLIENTS each name is (yt-dlp's INNERTUBE_CLIENTS clientName)
_PLAYER_NAMES = {"WEB_EMBEDDED_PLAYER": ("web_embedded",), "TVHTML5": ("tv", "tv_downgraded"),
                 "WEB": ("web_safari",)}
_PLAYER_IN_URL = re.compile(r"[?&]c=([A-Z0-9_]+)")


def _won_with() -> tuple[str, ...]:
    """The players that just got a download past YouTube's robot check, read from its
    stream's address; all of RETRY_CLIENTS when it doesn't say (an HLS playlist's)."""
    m = _PLAYER_IN_URL.search(getattr(_won, "url", ""))
    return _PLAYER_NAMES.get(m.group(1), RETRY_CLIENTS) if m else RETRY_CLIENTS


def _count_used(name: str) -> None:
    """usage.used(), imported here only (usage imports from this package)."""
    try:
        from soundboard.core.reports import usage
        usage.used(name)
    except Exception:  # noqa: BLE001 - counting never breaks a download
        log.debug("couldn't count %s", name, exc_info=True)


def probe(url: str, direct: bool = False) -> tuple[str, float]:
    """Look `url` up without downloading anything: (clean title, seconds or 0).
    Raises DownloadError like download_audio (but never updates yt-dlp)."""
    r = lookup(url, direct)
    return r.title, r.seconds


def lookup(url: str, direct: bool = False) -> Result:
    """A pasted link as a search hit: its title, channel, length, picture and counts,
    nothing downloaded (the search box shows it as a card to play or add). Raises
    DownloadError like probe."""
    feature = _gate(url)
    if url.startswith(MYINSTANTS + "/media/sounds/"):
        return Result(_direct_leaf(url), _direct_title(url), "Myinstants", 0.0,
                      source="link", link=url)

    def look():
        remembered = _robot_players(feature)
        try:
            return _check(_extract(url, _opts(feature=feature, direct=direct,
                                              again=remembered)))
        except FetchError as first:
            if not remembered or getattr(first, "proxy", False):
                raise
            try:   # a video that player can't show (download_audio)
                return _check(_extract(url, _opts(feature=feature, direct=direct)))
            except FetchError as usual:
                raise (first if _robot_checked(usual) else usual) from None
    return _as_result(url, look() if direct else _over_tor(look, url))


_CHANNEL_TAB = re.compile(r"https://www\.youtube\.com/[^?#]+/(?:videos|shorts|streams)")


class Playlist(list):
    """A pasted playlist's first videos (Results), with its name and how many it has
    in all (0 when the site didn't say)."""
    def __init__(self, title: str, hits, total: int = 0):
        super().__init__(hits)
        self.title, self.total = title, total


def lookup_all(url: str, direct: bool = False) -> Result | Playlist:
    """lookup(), but a playlist (YouTube, a SoundCloud set…) is no error: its first
    MAX_LINKS videos (the cards show them to add one by one or all at once). YouTube's
    come from its list in one request; other sites' are looked up one by one."""
    feature = _gate(url)
    if url.startswith(MYINSTANTS + "/media/sounds/"):
        return lookup(url, direct)
    opts: dict[str, object] = dict(_opts(feature=feature, direct=direct,
                                         again=_robot_players(feature)), playlistend=MAX_LINKS,
                                   ignoreerrors=True)   # a private or deleted one: left out
    if feature == f"{FEATURE}.youtube":   # YouTube lists each video's name and length;
        opts["extract_flat"] = "in_playlist"   # other sites (SoundCloud) only the link

    keep = _reusable(direct)

    def look():
        return _extract(url, opts, full=keep)
    got = look() if direct else _over_tor(look, url)
    info, full = got if keep and isinstance(got, tuple) else (got, None)
    if not info:   # ignoreerrors hid why: lookup() raises it, in plain words
        return lookup(url, direct)
    if info.get("_type") != "playlist":
        r = _as_result(url, _check(info))
        if full:   # Play / Add on its card start from it (_kept_info)
            _keep_info(url, direct, full)
        return r
    from soundboard.online.youtube.ytsearch import _soundcloud_hit, _youtube_hit
    hits: list[Result] = []
    entries = list(info.get("entries") or ())
    tab = next((str(e.get("url") or "") for e in entries if e), "")
    if _CHANNEL_TAB.fullmatch(tab):   # a channel's own page only lists its tabs
        return lookup_all(tab, direct)   # the first: its newest videos
    for e in entries:
        if (not e or e.get("live_status") == "is_live"
                or re.fullmatch(r"\[(Private|Deleted) video\]", str(e.get("title")))):
            continue   # YouTube's list names them, but they can't be downloaded
        ie = str(e.get("ie_key") or e.get("extractor_key") or "")
        if ie.startswith("Youtube"):
            hit = _youtube_hit(e)
        elif ie.startswith("Soundcloud"):
            hit = _soundcloud_hit(e)
        else:   # another site's list: its link, and the title if it gave one
            link = str(e.get("webpage_url") or e.get("url") or "")
            hit = (Result(str(e.get("id") or link), clean_title(str(e.get("title") or ""))
                          or _("Sound"), str(e.get("uploader") or ""),
                          float(e.get("duration") or 0), source="link", link=link)
                   if link.startswith(("https://", "http://")) else None)
        if hit and all(h.url != hit.url for h in hits):
            hits.append(hit)
    if not hits:
        e = DownloadError(_("That playlist is empty, or its videos are private."))
        e.dl_why = "gone"
        raise e
    total = info.get("playlist_count")
    return Playlist(clean_title(str(info.get("title") or "")),
                    hits[:MAX_LINKS], total if isinstance(total, int) else 0)


# A pasted link's look-up (its card) found everything a download needs: Play / Add on
# that card start from it instead of asking the site again (seconds on YouTube). Only
# without Tor: a site's stream addresses can be tied to the address that asked for
# them, and over Tor the download may leave by another route. Kept for KEEP_INFO_S,
# well inside the hours YouTube's addresses last; a download that fails from it is
# tried once more the usual way (ytworker.fetch).
KEEP_INFO_S = 600
KEEP_INFO_MAX = 8
_kept: dict[str, tuple[float, tuple, dict]] = {}
_kept_lock = threading.Lock()


def _reusable(direct: bool) -> bool:
    return direct or net.mode() != net.TOR


def _route(direct: bool) -> tuple:
    return (direct, net.mode(), net.generation())


def _keep_info(url: str, direct: bool, info: dict) -> None:
    with _kept_lock:
        _kept.pop(url, None)
        _kept[url] = (time.monotonic(), _route(direct), info)
        while len(_kept) > KEEP_INFO_MAX:
            _kept.pop(next(iter(_kept)))


def _kept_info(url: str, direct: bool) -> dict | None:
    """The card's look-up of `url`, if it's recent and went the same way (_keep_info)."""
    with _kept_lock:
        got = _kept.get(url)
    if got is None or not _reusable(direct):
        return None
    at, route, info = got
    if time.monotonic() - at > KEEP_INFO_S or route != _route(direct):
        return None
    return info


def _drop_kept(url: str) -> None:
    with _kept_lock:
        _kept.pop(url, None)


# A YouTube card's look-up made while the mouse rests on it (ytahead), so Play / Add
# start from it: YouTube takes ~5 s to say where a video's sound is, and won't send it
# before the ad it would have shown is over (~6 s more, which yt-dlp waits out).
# Both run while the card is being looked at instead of after the click. One at a time
# and AHEAD_MAX in AHEAD_WINDOW_S at most: each is a few requests to YouTube, which
# robot-checks addresses that ask for a lot. After one that failed, none for as long.
AHEAD_MAX = 6
AHEAD_WINDOW_S = 600
AHEAD_WAIT_S = 45   # a click waits at most this long for the one that's running
_ahead: dict[str, threading.Event] = {}   # running
_ahead_at: list[float] = []               # when the last ones started
_ahead_got: set[str] = set()              # kept, not used yet (counted once: dl-ahead)


def look_ahead(url: str) -> bool:
    """Look a YouTube video up before it's asked for (on a worker thread; never raises):
    True when a Play / Add of it can now start from what was found."""
    feature = f"{FEATURE}.youtube"
    if (quick_result(url) is None or not net.allowed(feature)
            or net.mode() == net.TOR or _kept_info(url, False) is not None):
        return False
    now = time.monotonic()
    with _kept_lock:
        _ahead_at[:] = [t for t in _ahead_at if now - t < AHEAD_WINDOW_S]
        if _ahead or len(_ahead_at) >= AHEAD_MAX:
            return False
        _ahead_at.append(now)
        running = _ahead[url] = threading.Event()
    try:
        def look(players):
            info, full = _extract(url, _opts(feature=feature, again=players), full=True)
            _check(info)
            return full
        remembered = _robot_players(feature)
        try:
            full = look(remembered)
        except FetchError as e:
            if remembered or not _robot_checked(e):
                raise
            full = look(ROBOT_PLAYER)
            robot_passed(ROBOT_PLAYER)
        if not full:
            return False
        _keep_info(url, False, full)
        with _kept_lock:
            _ahead_got.add(url)
        return True
    except Exception as e:  # noqa: BLE001 - nobody asked yet: a click looks it up and says why
        log.info("looking a card's video up ahead failed: %s", e)
        with _kept_lock:
            _ahead_at.extend([now] * AHEAD_MAX)
        return False
    finally:
        with _kept_lock:
            _ahead.pop(url, None)
        running.set()


def _wait_ahead(url: str) -> bool:
    """Wait for look_ahead(url) if it's running; True when it left something to start
    from (once: it's the download that uses it)."""
    with _kept_lock:
        running = _ahead.get(url)
    if running is not None:
        running.wait(AHEAD_WAIT_S)
    with _kept_lock:
        got = url in _ahead_got
        _ahead_got.discard(url)
    return got and _kept_info(url, False) is not None


_YT_ID = re.compile(r"[A-Za-z0-9_-]{11}")
OEMBED = "https://www.youtube.com/oembed"
OEMBED_TIMEOUT_S = 6
OEMBED_MAX_BYTES = 64_000


def quick_result(url: str) -> Result | None:
    """A pasted YouTube video link as a card straight away, before any look-up: its
    picture comes from the video's id, its name from quick_name, its length from the
    full look-up. None for other links (and playlists)."""
    key = sourceinfo.link_key(url)
    vid = key.removeprefix("youtube.com/watch?v=")
    if vid == key or not _YT_ID.fullmatch(vid):
        return None
    return Result(vid, "", "", 0.0, source="youtube", link=url)   # (no name yet)


def quick_name(url: str) -> tuple[str, str]:
    """A YouTube video's (name, channel) from YouTube's small oEmbed reply: a fraction
    of a second, where yt-dlp's full look-up takes seconds. ("", "") when that fails
    (the full look-up says why). The link's own site, under its switch and the
    Connection setting."""
    import json
    feature = _gate(url)
    req = urllib.request.Request(
        OEMBED + "?" + urllib.parse.urlencode({"format": "json", "url": url}),
        headers={"User-Agent": BROWSER_HEADERS["User-Agent"]})
    try:
        with net.urlopen(req, timeout=OEMBED_TIMEOUT_S, feature=feature) as r:
            data = json.loads(r.read(OEMBED_MAX_BYTES + 1)[:OEMBED_MAX_BYTES])
    except Exception as e:  # noqa: BLE001 - the full look-up says what's wrong
        log.info("quick name of %s failed: %s", url, e)
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return (clean_title(str(data.get("title") or "")),
            str(data.get("author_name") or "")[:200])


def _as_result(url: str, info: dict) -> Result:
    """A looked-up video's info as a search hit (lookup)."""
    def count(key):
        v = info.get(key)
        return int(v) if isinstance(v, (int, float)) else None
    return Result(str(info.get("id") or url), clean_title(info.get("title") or "") or _("Sound"),
                  str(info.get("uploader") or info.get("channel") or info.get("creator") or ""),
                  float(info.get("duration") or 0), source="link", link=url,
                  art=str(info.get("thumbnail") or ""), views=count("view_count"),
                  likes=count("like_count"), comments=count("comment_count"))


def _drop_broken(error: BaseException):
    """The downloaded copy doesn't import (it needs a newer Python, or a package this
    app doesn't have): delete it and never fetch that version again. The built-in
    copy is what imports next."""
    with _lock.exclusive():
        version = override_version()
        if not version:
            return   # dropped already (another thread, or the download helper)
        log.warning("downloaded yt-dlp %s doesn't import (%s)", version, error)
        bad = sorted(set(_state().get("bad") or ()) | {version})
        _save_state(bad=bad, version="")
        updates.report_failure("yt-dlp", version, "verify", "import-failed")
        gone = root() / f"bad-{time.time_ns()}"
        try:
            _pkg_dir().rename(gone)
            put_back()
        except OSError as e:
            updates.report_failure("yt-dlp", version, "rollback", updates.failure_reason(e))
            log.warning("couldn't restore a working yt-dlp override", exc_info=True)
        shutil.rmtree(gone, ignore_errors=True)
        _purge()


@contextlib.contextmanager
def _ydl():
    """The yt_dlp module, in shared use (an update never swaps it mid-use). A
    downloaded copy that fails to import is dropped for the built-in one."""
    install()
    for retry in (False, True):
        with _lock.shared():
            try:
                import yt_dlp
            except Exception as e:  # noqa: BLE001 - a broken copy can raise anything
                failed = e
            else:
                yield yt_dlp
                return
        if retry or not override_version():
            e = FetchError(_("The downloader (yt-dlp) isn't installed, "
                             "Settings → Updates → Helper programs → yt-dlp → "
                             "Reinstall."))
            e.dl_why = "no-downloader"
            raise e from failed
        _drop_broken(failed)


def _download(url, dest, progress, feature: str = FEATURE,
              direct: bool = False, video: bool = False,
              thumbnail: bool = True, again: tuple[str, ...] = ()) -> tuple[Path, str]:
    args = (url, dest, progress, feature, direct, video, thumbnail, again)
    if ytworker.enabled:
        # The helper has its own yt-dlp: imported here too, it was megabytes the app kept
        # until it closed. (The lock: an update still waits for the download.)
        with _lock.shared():
            done = _download_with(None, *args)
        if done is not None:
            return done
    with _ydl() as yt_dlp:
        done = _download_with(yt_dlp, *args)
    assert done is not None   # (only without yt_dlp)
    return done


def _download_with(yt_dlp, url, dest, progress, feature, direct, video, thumbnail,
                   again) -> tuple[Path, str] | None:
    """_download by `yt_dlp`, here, or with None by the helper process: None when there's
    no helper to do it."""
    if dest:
        return _run(yt_dlp, url, Path(dest), progress, feature, direct, video, thumbnail,
                    again)
    # Our own temp folder: the caller only learns it on success, so a failed
    # download (up to the size cap) must not be left behind in %TEMP%.
    tmp = temp_folder()
    try:
        done = _run(yt_dlp, url, tmp, progress, feature, direct, video, thumbnail, again)
        if done is None:
            _remove(tmp)
        return done
    except Cancelled:
        pass   # deleted below: while it's being handled, yt-dlp still holds its file
    except BaseException:
        _remove(tmp)
        raise
    gc.collect()   # yt-dlp's file is held in a reference cycle till it's collected
    _remove(tmp)
    raise Cancelled


def _remove(folder: Path, tries: int = 20) -> None:
    """Delete a failed or cancelled download's folder. A helper ended just now can hold
    its .part file a moment longer (run from source, the venv's python.exe ends before
    the Python it started), so it's tried again for up to a second."""
    for _try in range(tries):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.05)
    log.info("couldn't delete %s yet: it goes at the next launch", folder.name)


def _direct_leaf(url: str) -> str:
    """The file name of a direct link, safe to put in our folder: only the last path
    segment (never the query), decoded, with separators / `..` / odd characters gone."""
    leaf = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    leaf = re.sub(r"[^\w .()-]", "_", leaf).strip(" .")
    # a long name is cut before its ending: without its .mp3 it was refused as no sound
    stem, dot, ext = leaf.rpartition(".")
    return f"{stem[:75]}.{ext[:4]}" if dot and len(leaf) > 80 else leaf[:80]


def _direct_title(url: str) -> str:
    stem = _direct_leaf(url).rsplit(".", 1)[0]
    return re.sub(r"[-_]+", " ", stem).strip().capitalize() or _("Sound")


def _download_direct(url, dest, progress, direct: bool = False) -> tuple[Path, str]:
    """A plain audio file yt-dlp can't fetch (Myinstants' Cloudflare blocks it)."""
    parts = urllib.parse.urlsplit(url)
    leaf = _direct_leaf(url)
    # the URL comes from a paste: a query / fragment / odd name could steer the file
    # out of our folder (Windows resolves `\..` inside the name)
    if (parts.netloc != urllib.parse.urlsplit(MYINSTANTS).netloc or parts.query
            or parts.fragment or not leaf.lower().endswith(".mp3")):
        raise _unsupported(_("That isn't a Myinstants sound link."))
    tmp = Path(dest) if dest else temp_folder()
    path = tmp / leaf
    if path.resolve().parent != tmp.resolve():
        if not dest:
            shutil.rmtree(tmp, ignore_errors=True)
        raise _unsupported(_("That isn't a Myinstants sound link."))
    def drop():   # nothing half-downloaded is left behind
        if dest:
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    try:
        req = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with (net.urlopen(req, timeout=30, feature=f"{FEATURE}.myinstants",
                          direct=direct) as r,
              open(path, "wb") as f):
            total, got = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(64 * 1024):
                got += len(chunk)
                if got > MAX_BYTES:
                    raise _too_big(MAX_BYTES)
                f.write(chunk)
                if progress and total:
                    progress(min(got / total, 1.0))
            if total and got != total:   # a dropped connection just ends read()
                e = DownloadError(_("Download failed ({error})",
                                    error=_("The connection was dropped.")))
                e.dl_why = "cut-off"
                raise e
        with open(path, "rb") as f:   # a page or anything else under an .mp3 name isn't kept
            head = f.read(4)
        frame = len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
        if not (head[:3] == b"ID3" or frame):
            raise _unsupported(_("That isn't a Myinstants sound link."))
    except DownloadError:
        drop()
        raise
    except net.FeatureOff as e:
        drop()
        raise SwitchedOff(str(e)) from None
    except Exception as e:  # noqa: BLE001 - network: show why
        drop()
        if _led_home(e):
            raise blocked_on_the_way(e) from e
        out = DownloadError(_("Download failed ({error})", error=errors.plain(e)))
        out.raw = str(e)   # errors.download_reason: the words above are translated
        raise out from e
    except BaseException:   # Cancelled from `progress`: nothing half-downloaded kept
        drop()
        raise
    title = _direct_title(url)
    sourceinfo.save_for(tmp, {"title": title}, url)   # the pad menu's Open on Myinstants
    return path, title


def _sendable(opts: dict) -> dict:
    """yt-dlp's options for the helper process: its own hooks and logger go there."""
    return {k: v for k, v in opts.items() if k not in ("progress_hooks", "logger")}


def _remote(e: ytworker.RemoteError) -> Exception:
    """yt-dlp's error from the helper as one of its own class name, for _readable."""
    if e.kind == "builtins.MemoryError":
        return MemoryError(str(e))
    module, _dot, name = e.kind.rpartition(".")
    out = type(name or "Error", (Exception,), {"__module__": module or "yt_dlp"})(str(e))
    cause = getattr(e, "cause", "")
    if cause and cause.isidentifier():   # what it wraps, as yt-dlp's DownloadError has it
        inner = type(cause, (Exception,), {"__module__": "yt_dlp"})()
        setattr(out, "exc_info", (type(inner), inner, None))  # noqa: B010 - made-up class
    setattr(out, "yt_place", getattr(e, "place", ""))  # noqa: B010 - made-up class
    return out


# yt-dlp checks a site's certificate against its own list (certifi), the rest of the
# app against Windows' (nethttp). Antivirus web protection and school or work networks
# read secure connections by adding their own certificate to Windows' list only: there
# every search and download through yt-dlp failed ("certificate verify failed") while
# the rest of the app worked. After one such failure yt-dlp uses Windows' list too, for
# the rest of the run, as a browser does.
_windows_certs = False
WINDOWS_CERTS = {"compat_opts": ["no-certifi"]}   # yt-dlp's option for that


def _to_windows_certs(e: BaseException) -> bool:
    """True when `e` is yt-dlp refusing a site's certificate and it wasn't using
    Windows' list yet: it does from now on, so try again."""
    global _windows_certs
    if _windows_certs or "CERTIFICATE_VERIFY_FAILED" not in f"{getattr(e, 'raw', '')} {e}":
        return False
    _windows_certs = True
    log.info("yt-dlp didn't trust the site's certificate; using Windows' certificates")
    return True


def _extract(target: str, opts: dict, keep: bool = False, full: bool = False) -> Any:
    """yt-dlp's look-up of `target` (nothing downloaded), in the helper process when
    the app has one (ytworker: it never holds up the sound), else here. `keep`: a
    YouTube search may reuse YouTube's settings from the last one (ytworker.extract).
    `full`: (that info, the whole of it, for a download to start from: _keep_info)."""
    more = {"full": True} if full else {}
    try:
        return _extract_once(target, opts, keep, **more)
    except FetchError as e:
        if not _to_windows_certs(e):
            raise
    return _extract_once(target, {**opts, **WINDOWS_CERTS}, keep, **more)


def _extract_once(target: str, opts: dict, keep: bool = False, full: bool = False) -> Any:
    began = time.monotonic()
    if ytworker.enabled:
        try:
            more = [keep, True] if full else [True] if keep else []
            return ytworker.run("lookup", target, _sendable(opts), *more)
        except ytworker.RemoteError as e:
            if _went_nowhere(target, str(e)):
                raise _gone() from None
            raise _readable(_remote(e), began) from None
        except TimeoutError as e:
            log.info("lookup helper timed out: %s", e)
            out = FetchError(_("The site took too long to answer. Try again."))
            out.kind = "helper-timeout"
            out.dl_why = "timeout"
            raise out from e
        except ytworker.Unavailable as e:
            log.info("%s; looking it up here", e)
    with _ydl() as yt_dlp:
        try:
            info = ytworker.extract(yt_dlp, target, opts, keep)
            return (info, ytworker.full_info(yt_dlp, info)) if full else info
        except DownloadError:
            raise
        except Exception as e:  # noqa: BLE001 - yt-dlp raises many kinds; show its message
            if _went_nowhere(target, str(e)):
                raise _gone() from e
            raise _readable(e, began) from e


def _unsupported(msg: str) -> DownloadError:
    """A link we intentionally refuse (playlist, live stream, non-audio page)."""
    e = DownloadError(msg)
    e.dl_why = "unsupported"   # errors.download_reason: the words are translated
    return e


def _stalled() -> FetchError:
    """A download that stopped making progress."""
    e = FetchError(_("The download stopped moving. Try again."))
    e.dl_why = "stalled"   # errors.download_reason: the words are translated
    return e


def _check(info: dict) -> dict:
    """Refuse what isn't one sound."""
    if info.get("_type") == "playlist":
        raise _unsupported(_("That's a playlist: open one video and try again."))
    if info.get("is_live"):
        raise _unsupported(_("Can't add a live stream, use Record instead."))
    return info


def _went_nowhere(url: str, msg: str) -> bool:
    """yt-dlp's "Unsupported URL" for a page `url` only redirected to: a share link
    (tiktok.com/t/…, vm.tiktok.com/…) of a deleted or private video lands on the site's
    home page. The site is fine; the video is gone."""
    m = re.search(r"Unsupported URL: (\S+)", msg)
    if not m:
        return False
    to = urllib.parse.urlsplit(m.group(1))
    return m.group(1).rstrip("/") != url.rstrip("/") and to.path.strip("/") == ""


def _gone() -> FetchError:
    """The error for a link that _went_nowhere. Its words are translated, so the usage
    count gets the reason from `.dl_why` (errors.download_reason)."""
    e = FetchError(_("That video isn't available any more."))
    e.dl_why = "gone"
    return e


def _not_live(e: Exception) -> bool:
    """yt-dlp's UserNotLive: a channel's live page (tiktok.com/@name/live, a Twitch
    channel) while nobody is streaming. Its words ("The channel is not currently live")
    matched none of errors' patterns, so it showed as a problem to report."""
    inner = getattr(e, "exc_info", None)
    cause = inner[1] if isinstance(inner, tuple) and len(inner) > 1 else None
    return "UserNotLive" in (type(e).__name__, type(cause).__name__)


def _live_link(e: Exception) -> FetchError:
    """The error for a _not_live link: a live stream can't be added, live or not."""
    out = FetchError(_("Can't add a live stream, use Record instead."))
    out.dl_why = "unsupported"   # errors.download_reason: the words are translated
    out.raw = str(e)
    out.kind = "UserNotLive"
    return out


# the relay's own refusal as yt-dlp passes it on (its OpenSSL and its curl words)
_RELAY_SAID_NO = re.compile(r"tunnel connection failed: 403|connect tunnel failed, response 403",
                            re.I)
# ... and for an http:// address, where nothing in the words says whose answer it was
_PLAIN_NO = re.compile(r"http error 403", re.I)


def _led_home(e: BaseException, since: float | None = None) -> bool:
    """The site's name leads to this PC or the home network (a web filter's or an ad
    blocker's answer), so the app itself refused the connection: the relay with a 403
    that read as the site's own, net.urlopen with LeadsHome. `since`: when the request
    that failed through the relay began (time.monotonic()), so a refusal of an earlier one
    isn't blamed for a site's own 403 (None: only what `e` itself says)."""
    reason = getattr(e, "reason", None)   # urllib's URLError around it
    if isinstance(e, net.LeadsHome) or isinstance(reason, net.LeadsHome):
        return True
    ours = _RELAY_SAID_NO.search(str(e))
    if since is None or (not ours and not _PLAIN_NO.search(str(e))):
        return False
    said = net.relay_failure(FEATURE, since)
    # (a 403 that could be the site's is only the relay's if it refused an http:// one)
    return said is not None and said.kind == "home" and (bool(ours) or said.plain)


def blocked_on_the_way(e: BaseException) -> FetchError:
    """The error for a site that _led_home. Nothing to try again or report, and no newer
    yt-dlp fixes it (.proxy)."""
    out = FetchError(_(
        "Something blocked the secure connection to the site, often antivirus web "
        "protection, a school or work network, or a Wi-Fi sign-in page."))
    out.problem = errors.Problem(str(out), errors.describe(e, downloader=True).detail)
    out.raw = str(e)
    out.dl_why = "home"   # errors.download_reason: the words are translated
    out.proxy = True
    return out


def _readable(e: Exception, since: float | None = None) -> FetchError:
    """yt-dlp's error in plain words (errors.describe): no "[youtube] id:" prefix,
    command-line tips or "report this on yt-dlp's GitHub"; one we can't explain is
    marked for reporting to us. The original text stays in `.raw`. `since`: when the
    request that failed began (_led_home)."""
    if _not_live(e):
        return _live_link(e)
    if _led_home(e, since):
        return blocked_on_the_way(e)
    p = errors.describe(e, downloader=True)
    text = p.text
    # through a proxy / Tor, "check your internet" was wrong when it's the proxy that
    # didn't answer: say what net.py saw ("Couldn't reach the proxy at ..."). yt-dlp
    # goes through the app's relay, which answers 502 when the proxy didn't, so "the
    # site is having trouble" was just as wrong
    if net.mode() != net.DIRECT and text in (
            _("Couldn't reach the site. Check your internet connection."),
            _("The site is having trouble right now. Try again later."),
            _("The connection timed out. Check your internet and try again.")):
        failure = net.last_failure(time.monotonic() - 60)
        # (an address that isn't usable already says where it is)
        if failure and net.mode() == net.PROXY and net.proxy() is not None:
            failure += " " + _("You can change the proxy in Settings > Connection.")
        text = failure or text
    # yt-dlp's class (_remote names it the same); its DownloadError keeps the one it wraps
    inner = getattr(e, "exc_info", None)
    cause = inner[1] if isinstance(inner, tuple) and len(inner) > 1 else None
    kind = type(cause if isinstance(cause, BaseException) else e).__name__
    # an error with no plain words of its own (p.reportable) after an answer yt-dlp
    # couldn't read: "An extractor error has occurred. (caused by KeyError('…'))" helped
    # nobody. Still one to report: a site that changed gives the same
    odd = p.reportable and odd_answer(kind, str(e))
    if odd:
        text = _("The site sent an answer that couldn't be read. Try again in a minute. If it "
                 "keeps happening, a VPN, a proxy or a web filter may be changing it.")
        p = errors.Problem(text, p.detail, True, site=True)
    out = FetchError(text)
    # the words shown are the problem's (errors.describe reads .problem back)
    out.problem = p if text == p.text else errors.Problem(text, p.detail)
    out.raw = str(e)
    out.kind = kind
    out.odd = odd
    if odd:
        out.dl_why = "other"   # errors.download_reason: its words name a proxy
    out.place = getattr(e, "yt_place", "") or ytworker.yt_place(e)
    out.proxy = text != p.text   # the proxy / Tor's fault: no newer yt-dlp fixes that
    return out


def _opts(dest: Path | None = None, progress=None, thumbnail: bool = False,
          feature: str = FEATURE, direct: bool = False, video: bool = False,
          again: tuple[str, ...] = ()) -> dict:
    """yt-dlp's options. `again`: YouTube's players to ask (download_audio's second
    try, or the ones that got past its robot check lately)."""
    last = [-1.0]
    stalled = ytworker.stall_guard(cap=VIDEO_MAX_BYTES if video else MAX_BYTES)

    def hook(d):
        if d.get("status") == "downloading":
            stalled(d.get("downloaded_bytes") or 0)
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                # yt-dlp calls this for every block (hundreds a second on a fast
                # line), each a signal to the UI thread: PROGRESS_EVERY_S is plenty
                f = min(d.get("downloaded_bytes", 0) / total, 1.0)
                now = time.monotonic()
                if f < 1.0 and now - last[0] < PROGRESS_EVERY_S:
                    return
                last[0] = now
                progress(f)

    opts = {
        "format": quality.current.audio_format(),   # Settings > Data & quality
        "outtmpl": str((dest or Path(tempfile.gettempdir())) / "%(id)s.%(ext)s"),
        "noplaylist": True,            # a video in a playlist: just that video
        "writethumbnail": thumbnail,   # the pad's picture (soundboard.sounds.boards.thumbs)
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "max_filesize": MAX_BYTES,
        "cachedir": str(cache_dir()),  # ours, so Reinstall can clear it
        "js_runtimes": jsengine.runtimes(),   # YouTube's player challenge; works without
        "progress_hooks": [hook],
        "logger": _yt_quiet_logger(),
    }
    # the relay, as this site: Settings > Connection and Privacy & security;
    # `direct` is the user's "Try this one without Tor" (the switches still hold)
    opts["proxy"] = net.ytdlp_proxy(feature, direct=direct)
    if _windows_certs:
        opts.update(WINDOWS_CERTS)
    if again:   # YouTube's other players (download_audio's second try)
        opts["extractor_args"] = {"youtube": {"player_client": list(again)}}
        # the one that gets past YouTube's robot check (web_embedded) has no audio-only
        # streams, and "best" was its 720p60 video: ~90 MB for a 3.5-minute song, in
        # 39 pieces one after another (45 s on a home line). A 360p one has the same
        # sound (AAC) in an eighth of that: one file (18), else HLS (93) in 4 at once
        opts["format"] = _small_video_fallback(opts["format"])
        opts["concurrent_fragment_downloads"] = RETRY_FRAGMENTS_AT_ONCE
        # Play once needs only the sound: without the video's own page (a second or
        # more) the date it was put up isn't known, which only a pad's details show
        if dest and not thumbnail and not video and tuple(again) == ROBOT_PLAYER:
            opts["extractor_args"]["youtube"]["player_skip"] = ["webpage", "initial_data"]
    if video:
        ff = library._ffmpeg()
        fmt = quality.current.video_format()
        if ff:   # yt-dlp merges the best video and audio streams with it
            opts.update(ffmpeg_location=ff, merge_output_format="mp4")
        else:    # no merging: only files that already hold both
            fmt = fmt.split("/", 2)[2]
        # no video to be had (SoundCloud has none; YouTube has no single files with
        # both any more, so without ffmpeg none of it fits): the sound alone, as Add
        # without the video would get it. Else yt-dlp says "Requested format is not
        # available" and the whole Add failed.
        fmt += "/" + quality.current.audio_format()
        opts.update(format=fmt, max_filesize=VIDEO_MAX_BYTES)
    return opts


RETRY_FRAGMENTS_AT_ONCE = 4   # an HLS stream's pieces fetched at once (yt-dlp's -N)


def _small_video_fallback(fmt: str) -> str:
    """An audio format choice ("bestaudio/best") whose last resort, a site's best video,
    is a 360p video (or smaller) first when there is one: the sound is all that's kept.
    `?`: a stream that doesn't say its height (audio, other sites) still counts."""
    head, sep, last = fmt.rpartition("/")
    if not sep or last != "best":
        return fmt
    return f"{head}/best[height<=?{SMALL_VIDEO_HEIGHT}]/best"


SMALL_VIDEO_HEIGHT = 360


def save_video(path: Path, title: str) -> Path | None:
    """Keep a downloaded video in Settings > Data & quality's videos folder, under its
    title. None when `path` isn't a video (a download that fell back to audio)."""
    path = Path(path)
    if path.suffix.lower() not in VIDEO_EXTS:
        return None
    folder = quality.current.videos()
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:80] or "Video"
    out = folder / f"{stem}{path.suffix.lower()}"
    n = 2
    while out.exists():
        out = folder / f"{stem} ({n}){path.suffix.lower()}"
        n += 1
    shutil.copy2(path, out)
    return out


def _run(yt_dlp, url: str, dest: Path, progress, feature: str = FEATURE,
         direct: bool = False, video: bool = False, thumbnail: bool = True,
         again: tuple[str, ...] = ()) -> tuple[Path, str] | None:
    args = (yt_dlp, url, dest, progress, feature, direct, video, thumbnail, again)
    try:
        return _run_once(*args)
    except FetchError as e:
        if not _to_windows_certs(e):   # else again, with Windows' certificates (_opts)
            raise
    return _run_once(*args)


def _run_once(yt_dlp, url: str, dest: Path, progress, feature: str = FEATURE,
              direct: bool = False, video: bool = False, thumbnail: bool = True,
              again: tuple[str, ...] = ()) -> tuple[Path, str] | None:
    _won.url = ""
    began = time.monotonic()
    try:
        opts = _opts(dest, progress, thumbnail=thumbnail, feature=feature, direct=direct,
                     video=video, again=again)
        # a playlist's entries left unresolved: one private or deleted video in it
        # must not hide that it's a playlist (_check says so). A video isn't affected.
        opts["extract_flat"] = "in_playlist"
        # its card's look-up; not on the second try (it may be what failed)
        kept = None if tuple(again) == RETRY_CLIENTS else _kept_info(url, direct)
        if yt_dlp is None:
            done = _run_helper(url, opts, progress, kept, video)
            if done is None:
                return None
            info, path = done
            _won.url = str(info.get("url") or "")
            return _found(url, dest, path, info)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = _check(kept or ydl.extract_info(url, download=False))
            dur = info.get("duration") or 0
            if dur > MAX_SECONDS:
                log.info("%s is %ds; only the first %ds will be kept", url, dur, MAX_SECONDS)
            ytworker.guard_requests(ydl)
            info = ytworker.fetch(yt_dlp, ydl, url, info, kept is not None,
                                  0 if video else MAX_SECONDS)
            path = Path(ydl.prepare_filename(info))
            _won.url = str(info.get("url") or "")
    except DownloadError:
        raise
    except ytworker.Stalled as e:
        raise _stalled() from e
    except ytworker.TooBig as e:
        raise _too_big(VIDEO_MAX_BYTES if video else MAX_BYTES) from e
    except Exception as e:  # noqa: BLE001 - yt-dlp raises many kinds; show its message
        if _went_nowhere(url, str(e)):
            raise _gone() from e
        raise _readable(e, began) from e
    return _found(url, dest, path, info)


def _too_big(cap: int) -> DownloadError:
    e = DownloadError(_("It's over {mb} MB.", mb=cap // 2**20))
    e.dl_why = "too-big"   # errors.download_reason: the words are translated
    return e


DOWNLOAD_QUIET_S = 300   # a helper download that says nothing for this long is stuck


def _run_helper(url: str, opts: dict, progress, kept: dict | None = None,
                video: bool = False) -> tuple[dict, Path] | None:
    """_run's yt-dlp part in the helper process (ytworker); None: no helper. `kept`:
    its card's look-up (_kept_info), so it isn't looked up a second time."""
    began = time.monotonic()
    try:
        info, name = ytworker.run("download", url, _sendable(opts),
                                  0 if video else MAX_SECONDS,   # (a video is kept whole)
                                  *([kept] if kept else []),
                                  timeout=DOWNLOAD_QUIET_S, progress=progress)
    except ytworker.RemoteError as e:
        if e.kind.endswith(".Stalled"):
            raise _stalled() from None
        if e.kind.endswith(".TooBig"):
            raise _too_big(opts.get("max_filesize") or MAX_BYTES) from None
        if _went_nowhere(url, str(e)):
            raise _gone() from None
        raise _readable(_remote(e), began) from None
    except TimeoutError as e:
        log.info("download helper timed out for %s: %s", url, e)
        raise _stalled() from e
    except ytworker.Unavailable as e:
        log.info("%s; downloading here", e)
        return None
    info = _check(info)
    if (info.get("duration") or 0) > MAX_SECONDS:
        log.info("%s is %ds; only the first %ds will be kept", url, info["duration"],
                 MAX_SECONDS)
    return info, Path(name)


def _found(url: str, dest: Path, path: Path, info: dict) -> tuple[Path, str]:
    """The file a download made, and its title."""
    if not path.is_file():   # skipped (too big) or the extension changed
        found = [p for p in dest.iterdir() if p.is_file() and not p.name.endswith(".part")
                 and p.suffix.lower() not in IMAGE_EXTS]
        if not found:
            e = DownloadError(_("Nothing was downloaded (the file may be over {mb} MB).",
                                mb=MAX_BYTES // 2**20))
            e.dl_why = "too-big"   # yt-dlp skips a file over max_filesize
            raise e
        path = found[0]
    sourceinfo.save_for(path.parent, info, url)   # the pad menu's Open on YouTube
    return path, clean_title(info.get("title") or path.stem)
