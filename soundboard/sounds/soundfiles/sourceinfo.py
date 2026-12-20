"""Where a downloaded sound came from: the video's link, channel, upload date, length
and views, so the user can find it again (the pad menu's *Open on YouTube*, *Copy
link* and *Details*).

For any sound added from a web link (YouTube, TikTok, SoundCloud, Instagram, X…;
not files, recordings or packs). It is picked out of the reply yt-dlp already got
for the download: nothing extra is asked of the site (a second lookup per download
reads as a bot). Likes and comments are left out on purpose.

The info is kept on the sound (SoundMeta.source) and in the tags of its audio file
(origintag), so it goes where the file goes. A file that can't hold it (a format with no
tags here, read-only, in use) only means the second copy isn't made.

With Settings > Data & quality > Keep it inside the sound file off, it's written as a text
file next to the audio instead, "YouTube/Song.txt" (as older versions always did). Those
move, go to the bin and come back with their sound."""
from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from soundboard.i18n import _
from soundboard.sounds.soundfiles import origintag

log = logging.getLogger(__name__)

# what download_audio leaves in its temp folder for the caller (like the thumbnail)
FILE = "source.json"

# host -> (site key, the name shown: brand names, never translated). Keys with a
# picture in ui/kit/visuals/icons.py show it; the rest show a globe. Same sites as
# library._SITES (the folder a download goes in).
_SITES = {"music.youtube.com": ("ytmusic", "YouTube Music"),
          "youtube.com": ("youtube", "YouTube"), "youtu.be": ("youtube", "YouTube"),
          "tiktok.com": ("tiktok", "TikTok"), "soundcloud.com": ("soundcloud", "SoundCloud"),
          "instagram.com": ("instagram", "Instagram"), "twitter.com": ("x", "X"),
          "x.com": ("x", "X"), "reddit.com": ("reddit", "Reddit"),
          "redd.it": ("reddit", "Reddit"), "twitch.tv": ("twitch", "Twitch"),
          "facebook.com": ("facebook", "Facebook"), "fb.watch": ("facebook", "Facebook"),
          "vimeo.com": ("vimeo", "Vimeo"), "bandcamp.com": ("bandcamp", "Bandcamp"),
          "kick.com": ("kick", "Kick"), "dailymotion.com": ("dailymotion", "Dailymotion"),
          "bilibili.com": ("bilibili", "Bilibili"), "myinstants.com": ("myinstants", "Myinstants"),
          "streamable.com": ("streamable", "Streamable")}


def site_of(url: str) -> tuple[str, str] | None:
    """(key, name) of the site a link is on: a site of ours, else ("web", its host
    without "www."); None when it isn't a web link."""
    try:
        parts = urlsplit(str(url).strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    for site, found in _SITES.items():
        if host == site or host.endswith("." + site):
            return found
    return "web", host.removeprefix("www.")


def link_key(url: str) -> str:
    """One video's link written one way, to tell two links apart: no "www." / "m.",
    youtu.be and YouTube Music as the youtube.com watch link, and no query but a
    YouTube video's v= (a search hit's link and the saved sound's are often written
    differently). "" when it isn't a web link."""
    try:
        parts = urlsplit(str(url).strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not host:
        return ""
    for pre in ("www.", "m."):
        host = host.removeprefix(pre)
    path = parts.path.rstrip("/")
    if host == "youtu.be" and path:
        return "youtube.com/watch?v=" + path.lstrip("/")
    if host in ("youtube.com", "music.youtube.com"):
        v = parse_qs(parts.query).get("v")
        if path == "/watch" and v:
            return "youtube.com/watch?v=" + v[0]
        if path.startswith("/shorts/"):
            return "youtube.com/watch?v=" + path.removeprefix("/shorts/")
        host = "youtube.com"
    return host + path


def short_link(url: str) -> str:
    """A YouTube video's link as youtu.be/… (it fits a row of Explorer's Properties);
    any other link as it is."""
    key = link_key(url)
    video = key.removeprefix("youtube.com/watch?v=")
    return "https://youtu.be/" + video if video and video != key else url


def _text(v, limit: int = 300) -> str:
    return str(v).strip()[:limit] if isinstance(v, (str, int, float)) and v != "" else ""


def _http(v) -> str:
    s = _text(v, 2000)
    return s if s.startswith(("https://", "http://")) else ""


def _number(v) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def pick(info: dict, url: str) -> dict:
    """The fields kept from yt-dlp's `info` for a download of `url` ({} when it isn't a
    web link). The link is the video's own page (a short youtu.be link or a
    search hit becomes the watch link)."""
    link = _http(info.get("webpage_url")) or _http(url)
    found = site_of(url) or site_of(link)
    if not link or found is None:
        return {}
    d = info.get("upload_date")
    uploaded = (f"{d[:4]}-{d[4:6]}-{d[6:8]}" if isinstance(d, str) and len(d) == 8
                and d.isdigit() else "")
    out = {"site": found[0], "link": link,
           "title": _text(info.get("title")),
           "channel": _text(info.get("channel") or info.get("uploader")
                            or info.get("creator")),
           "channel_link": _http(info.get("channel_url") or info.get("uploader_url")),
           "uploaded": uploaded,
           "seconds": _number(info.get("duration")),
           "views": _number(info.get("view_count")),
           "added": time.strftime("%Y-%m-%d")}
    return {k: v for k, v in out.items() if v not in ("", None)}


def clean(v) -> dict:
    """A stored SoundMeta.source made safe to use: {} unless it has an http(s) link.
    The site always comes from the link, never from what was stored."""
    site = site_of(v["link"]) if isinstance(v, dict) and _http(v.get("link")) else None
    if not isinstance(v, dict) or site is None:
        return {}
    out: dict[str, str | int | None] = {
        k: _text(v.get(k)) for k in ("site", "title", "channel", "uploaded", "added")}
    out["link"] = _http(v["link"])
    out["channel_link"] = _http(v.get("channel_link"))
    out["seconds"] = _number(v.get("seconds"))
    out["views"] = _number(v.get("views"))
    out["site"] = site[0]   # (out["link"] is v["link"], stripped)
    return {k: x for k, x in out.items() if x not in ("", None)}


def shown(meta) -> dict:
    """What the pad menu and Edit show for a sound: its cleaned source, or {} while
    Settings > Data & quality > Remember where it came from is off (kept, not shown)."""
    from soundboard.online.network import quality
    return clean(meta.source) if quality.current.keep_source else {}


def forget(meta) -> None:
    """The Details box's Delete info: the sound keeps its audio, loses where it came
    from, and its text file goes. Its file's tags are the window's to clear, off the UI
    thread (SourceControl)."""
    remove(meta.file, meta.source)
    meta.source = {}


def site_name(src: dict) -> str:
    """"YouTube", "TikTok", "Instagram"… or the host of any other site."""
    found = site_of(src.get("link", ""))
    return found[1] if found else "YouTube"


def icon(src: dict) -> str:
    """The ui/kit/visuals/icons.py picture for the site: its own, else a globe."""
    key = src.get("site", "")
    return key if key in ("youtube", "ytmusic", "tiktok", "soundcloud", "myinstants") else "browser"


def length(seconds) -> str:
    """3:33 or 1:02:03."""
    s = int(seconds or 0)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


def rows(src: dict) -> list[tuple[str, str]]:
    """(label, value) for every field it has, in the order shown."""
    out = [(_("Title"), src.get("title", "")), (_("Link"), src.get("link", "")),
           (_("Channel"), src.get("channel", "")),
           (_("Channel link"), src.get("channel_link", "")),
           (_("Uploaded"), src.get("uploaded", "")),
           (_("Length"), length(src["seconds"]) if src.get("seconds") else ""),
           (_("Views"), _("{n} (when added)", n=f"{src['views']:,}")
            if src.get("views") is not None else ""),
           (_("Site"), site_name(src)), (_("Added"), src.get("added", ""))]
    return [(k, v) for k, v in out if v]


def keep(audio: str | Path, src: dict) -> None:
    """Put where it came from in the tags of `audio`, a file of ours, or in a text file
    next to it while Keep it inside the sound file is off; nothing while Remember where
    it came from is off. Best effort: the sound keeps it too. Off the UI thread."""
    from soundboard.online.network import quality
    if not src or not quality.current.keep_source:
        return
    if not quality.current.info_in_file:
        write_sidecar(audio, src)
        return
    try:
        origintag.write(audio, src)
    except (OSError, ValueError) as e:
        log.info("couldn't put where %s came from in its tags: %s", audio, e)


def text(src: dict) -> str:
    """The text file's contents: a label and its value a line."""
    pairs = rows(src)
    wide = max(len(k) for k, _v in pairs) + 2
    return "".join(f"{k + ':':<{wide}}{v}\n" for k, v in pairs)


def write_sidecar(audio: str | Path, src: dict) -> None:
    """Write the text file next to `audio`, "YouTube/Song.txt". One of the user's own
    there (a song's words) is never written over. Best effort."""
    src = clean(src)
    p = sidecar(audio)
    if not src or (p.exists() and not has_sidecar(audio, src)):
        return
    try:
        p.write_text(text(src), encoding="utf-8-sig")   # Notepad reads it as UTF-8
    except OSError:
        log.info("couldn't write %s", p, exc_info=True)


def from_file(audio: str | Path) -> dict:
    """What a file being added says about where it came from (it was a download here, or on
    a friend's board), or {}; also while Remember where it came from is off."""
    from soundboard.online.network import quality
    return clean(origintag.read(audio)) if quality.current.keep_source else {}


def sidecar(audio: str | Path) -> Path:
    """The text file an older version put next to a sound's audio: "YouTube/Song.txt"."""
    return Path(audio).with_suffix(".txt")


def has_sidecar(audio: str | Path, src: dict) -> bool:
    """Is there a text file next to `audio`, and is it ours (it has the sound's link in
    it)? One the user put there, like a song's words, is never touched."""
    link = clean(src).get("link")
    if not link:
        return False
    try:
        with open(sidecar(audio), encoding="utf-8-sig", errors="replace") as f:
            return link in f.read(1 << 16)
    except OSError:
        return False


def move_sidecar(audio: str | Path, to: str | Path, src: dict) -> None:
    """The text file follows its audio, now at `to`. Best effort."""
    if not has_sidecar(audio, src):
        return
    try:
        if sidecar(to).exists():
            remove(audio, src)   # (that name is taken: the sound has it all anyway)
        else:
            shutil.move(str(sidecar(audio)), sidecar(to))
    except OSError:
        log.info("couldn't move %s", sidecar(audio), exc_info=True)


def remove(audio: str | Path, src: dict) -> None:
    """Delete the text file next to `audio`, if there is one and it's ours."""
    if not has_sidecar(audio, src):
        return
    try:
        sidecar(audio).unlink(missing_ok=True)
    except OSError:
        log.info("couldn't remove %s", sidecar(audio), exc_info=True)


def save_for(folder: Path, info: dict, url: str) -> None:
    """download_audio's part: leave the picked info in its temp folder."""
    src = pick(info, url)
    if src:
        try:
            (folder / FILE).write_text(json.dumps(src), encoding="utf-8")
        except OSError:
            log.info("couldn't keep the source info of %s", url, exc_info=True)


def read_from(folder: Path) -> dict:
    """What save_for left in `folder`, or {}."""
    try:
        return clean(json.loads((folder / FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}

