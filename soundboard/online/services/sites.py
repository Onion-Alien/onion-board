"""Community's other sites: Myinstants (a country's chart, or a search), Freesound (its CC0
sounds, found through Openverse) and SoundBible (its public domain and Creative Commons
Attribution ones). Call off the UI thread; nothing is asked before a site is picked."""
from __future__ import annotations

import hashlib
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from soundboard.i18n import _
from soundboard.online.network import net, netlog
from soundboard.online.services import store
from soundboard.sounds import library

FEATURE = "sounds_web"
NAMES = {"myinstants": "Myinstants", "freesound": "Freesound", "soundbible": "SoundBible"}
ICONS = {"myinstants": "myinstants", "freesound": "wave", "soundbible": "volume"}

REGIONS = ("us", "gb", "au", "ca", "de", "fr", "es", "br", "mx", "in", "jp")
INSTANTS_PAGE = 36   # what Myinstants lists a page

CDN = "https://cdn.freesound.org/previews/"
OPENVERSE = "https://api.openverse.org/v1/audio/"
PREVIEW = re.compile(r"\d{1,6}/(\d{1,10})_\d{1,12}-hq\.mp3")
LONGEST_MS = 30_000
_found: dict[str, list[store.Sound]] = {}   # Freesound searches: few a day, so each is kept
# Listed before anything is searched for (Openverse's CC0 results: name, preview, length)
CLIPS = (
    ("Applause 2", "277/277021_1402315-hq.mp3", 6320),
    ("Airhorn", "414/414208_6938106-hq.mp3", 1610),
    ("Cartoon Boing", "161/161122_2750714-hq.mp3", 2252),
    ("Drumroll", "191/191718_185249-hq.mp3", 5971),
    ("Retro You Lose", "253/253174_4404552-hq.mp3", 498),
    ("Small Crowd Laughing", "138/138112_1572282-hq.mp3", 4566),
    ("DJ Airhorn", "547/547020_7295304-hq.mp3", 3424),
    ("Cricket", "337/337435_1772601-hq.mp3", 998),
    ("Swoosh Explosion", "234/234555_4238641-hq.mp3", 4613),
    ("Innocent Whistle", "146/146887_197046-hq.mp3", 1917),
    ("Retro Game Heal", "346/346116_6051514-hq.mp3", 646),
    ("Applause 4", "277/277019_1402315-hq.mp3", 6840),
    ("Musket Explosion", "244/244345_1868310-hq.mp3", 1906),
    ("Cartoon Blinking", "348/348845_6387885-hq.mp3", 267),
    ("Whistle", "151/151091_1897373-hq.mp3", 1105),
    ("Drumroll 2", "49/49306_431614-hq.mp3", 4814),
    ("Cricket 2", "543/543965_4517415-hq.mp3", 2121),
)

BIBLE = "https://soundbible.com/"
BIBLE_FILE = re.compile(r"mp3/[^/\\?#%:\x00-\x1f]{1,150}\.mp3")
# the licences that let anyone use the sound, for anything (its maker is on the card)
BIBLE_LICENCES = {"Public Domain": "Public Domain", "Attribution 3.0": "CC BY 3.0"}
_ITEM = re.compile(r'data-source="([^"]{1,200})".{0,3000}?<h4>([^<]{1,60})</h4>'
                   r".{0,600}?<h3><a href='(\d{1,9})-[^']{1,200}'>([^<]{1,200})</a></h3>"
                   r'(?:.{0,3000}?trainer-profile.{0,600}?<span>([^<]{0,100})</span>)?', re.S)


class Limit(store.StoreError):
    """A site takes no more searches from here today."""


def feature(site: str) -> str:
    """The Privacy switch a site is under."""
    return f"{FEATURE}.myinstants" if site == "myinstants" else FEATURE


def browse(site: str, query: str, page: int, region: str) -> tuple[list[store.Sound], bool]:
    """A page (0 the first) of what `site` has for `query`, or without one what it lists
    itself (Myinstants: `region`'s chart). (sounds, whether there's another page)."""
    query = " ".join(query.split())
    if query:
        netlog.cause(FEATURE, f"You searched {NAMES[site]} for {netlog.quoted(query)}")
    else:
        netlog.cause(FEATURE, f"You opened {NAMES[site]} in Community")
    if site == "myinstants":
        return _instants(query, page, region)
    if site == "freesound":
        return (_freesound(query) if query else _clips()), False
    return _bible(query, page)


def _problem() -> store.StoreError:
    return store.StoreError(_("The sound store had a problem. Try again in a bit."))


def _read(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "OnionBoard"})
    try:
        with net.urlopen(req, timeout=20, feature=FEATURE) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        if e.code == 429 and url.startswith(OPENVERSE):
            raise Limit(_("That's all the Freesound searches for today. Try again "
                          "tomorrow, or pick another site.")) from None
        raise
    if len(data) > limit:
        raise _problem()
    return data


# ------------------------------------------------------------------ Myinstants
def _instants(query: str, page: int, region: str) -> tuple[list[store.Sound], bool]:
    from soundboard.online.youtube.ytsearch import _myinstants_page
    from soundboard.online.youtube.ytsites import MYINSTANTS, _over_tor
    if region not in REGIONS:
        raise ValueError(region)
    if query:
        url = f"{MYINSTANTS}/en/search/?name={urllib.parse.quote_plus(query)}&page={page + 1}"
    else:
        url = f"{MYINSTANTS}/en/index/{region}/?page={page + 1}"
    hits = _over_tor(lambda: _myinstants_page(url, INSTANTS_PAGE), MYINSTANTS)
    found = {h.link: store.Sound("mi-" + hashlib.sha256(h.link.encode()).hexdigest()[:16],
                                 h.title, "link", link=h.link, source="myinstants",
                                 site="myinstants") for h in hits}
    return list(found.values()), len(hits) >= INSTANTS_PAGE


# ------------------------------------------------------------------ Freesound
def _clip(title, path: str, ms, author="") -> store.Sound | None:
    """A Freesound preview as a sound, or None for one that's odd or too long."""
    match = PREVIEW.fullmatch(path)
    if (match and isinstance(title, str) and title.strip()
            and isinstance(ms, (int, float)) and 0 < ms <= LONGEST_MS):
        return store.Sound("fs-" + match[1], title.strip()[:60], "mp3", link=CDN + path,
                           author=author[:60] if isinstance(author, str) else "",
                           secs=ms / 1000, site="freesound", licence="CC0")
    return None


def _clips() -> list[store.Sound]:
    return [s for s in (_clip(*c) for c in CLIPS) if s]


def _freesound(query: str) -> list[store.Sound]:
    """Openverse takes about 10 searches a day from one address without an account. A
    result counts only as a preview on Freesound's own server, never any other address."""
    key = query.casefold()
    if key in _found:
        return list(_found[key])
    raw = json.loads(_read(OPENVERSE + "?" + urllib.parse.urlencode(
        {"q": query, "license": "cc0", "source": "freesound", "page_size": 20}), 2 << 20))
    items = raw.get("results") if isinstance(raw, dict) else None
    found = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("license") != "cc0":
            continue
        link = str(item.get("url") or "")
        if link.startswith(CDN):
            s = _clip(item.get("title"), link.removeprefix(CDN), item.get("duration"),
                      item.get("creator") or "")
            if s:
                found[s.id] = s
    _found[key] = list(found.values())
    return list(_found[key])


# ------------------------------------------------------------------ SoundBible
def _bible(query: str, page: int) -> tuple[list[store.Sound], bool]:
    """Its search (one page, all it has), or its newest sounds a page at a time."""
    path = ("search.php?" + urllib.parse.urlencode({"q": query}) if query
            else f"royalty-free-sounds-{page + 1}.html")
    text = _read(BIBLE + path, 2 << 20).decode("utf-8", "replace")
    more = not query and f"royalty-free-sounds-{page + 2}.html" in text
    return parse_bible(text), more


def parse_bible(text: str) -> list[store.Sound]:
    found = {}
    # a sound at a time, so one that's odd can't take the next one's name or licence
    for part in text.split('class="audioplayer-tobe')[1:]:
        m = _ITEM.search(part)
        licence = BIBLE_LICENCES.get(m[2].strip()) if m else None
        file = html.unescape(m[1]) if m else ""
        name = html.unescape(m[4]).strip()[:60] if m else ""
        if m and licence and name and BIBLE_FILE.fullmatch(file):
            found[m[3]] = store.Sound(
                "sb-" + m[3], name, "mp3", link=BIBLE + urllib.parse.quote(file),
                author=html.unescape(m[5] or "").strip()[:60], site="soundbible",
                licence=licence)
    return list(found.values())


# ------------------------------------------------------------------ the files
def fetch(sound: store.Sound) -> Path:
    """A Freesound or SoundBible sound's file, fetched once into the app folder's "store"."""
    path = sound.path
    if not path.resolve().is_relative_to((library.APP_DIR / "store").resolve()):
        raise _problem()
    if path.is_file() and path.stat().st_size:
        return path
    if not ((sound.site == "freesound" and sound.link.startswith(CDN)
             and PREVIEW.fullmatch(sound.link.removeprefix(CDN)))
            or (sound.site == "soundbible" and sound.link.startswith(BIBLE)
                and BIBLE_FILE.fullmatch(urllib.parse.unquote(sound.link.removeprefix(BIBLE))))):
        raise _problem()
    netlog.cause(FEATURE, f"You played or added {netlog.quoted(sound.name)} in Community")
    data = _read(sound.link, store.MAX_BYTES)
    if not store.looks_like(data, sound.ext):
        raise _problem()
    store._write(path, data)
    if not path.is_file():   # (the disk's full, say: _write only logs it)
        raise _problem()
    return path
