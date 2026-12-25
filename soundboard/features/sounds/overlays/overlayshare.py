"""Sharing how the overlay is laid out: a view's look as a share code ("OBL1-…"), and on the
store (its Overlays list, next to the community voices).

Only the look goes along: where each piece is, what's hidden, its size and background. Never
the sounds, keys, monitor or spot. A look from a code or the store is checked like one from
the settings file (Look.read_look), so it's only ever pieces this version knows and numbers in
their range.

    share:  {"kind": "overlay", "name", "about", "data"}
    data:   {"hidden"?: [piece], "layout"?: [{"id", "x", "y", "w", "h", tiles: "cols", "rows"}],
             "scale", "opacity"}
"""
from __future__ import annotations

import logging
import re
import urllib.parse
from dataclasses import dataclass, field

from soundboard.features.sounds.overlays.overlaysettings import MAX_VIEWS, Look, View, new_id
from soundboard.i18n import _
from soundboard.online.network import netlog
from soundboard.online.services import store, storevoices as sv
from soundboard.voices.savedvoices import CodeError, pack_code, unpack_code

log = logging.getLogger(__name__)

KIND = "overlay"
MAX_NAME, MAX_ABOUT = sv.MAX_NAME, sv.MAX_ABOUT
PREFIX, VERSION = "OBL", 1
_CODE = re.compile(rf"{PREFIX}(\d{{1,4}})-(.+)", re.IGNORECASE | re.ASCII)


def changed(look: Look) -> bool:
    """Was it laid out, or anything taken off it? (If not there's nothing to share.)"""
    return bool(look.layout or look.hidden)


def pack(look: Look) -> dict:
    """What's shared of a look."""
    out: dict = {"scale": look.scale, "opacity": look.opacity}
    if look.hidden:
        out["hidden"] = list(look.hidden)
    if look.layout:
        out["layout"] = [dict(d) for d in look.layout]
    return out


def unpack(data) -> Look | None:
    """A shared look, checked; None if there's nothing in it this version can show."""
    if not isinstance(data, dict):
        return None
    look = Look()
    look.read_look({k: data.get(k) for k in ("hidden", "layout", "scale", "opacity")})
    return look if changed(look) else None


@dataclass
class SharedLook:
    """A layout someone shared, every part checked (the Store tab's card reads it as it does
    a voice: storevoices.Voice)."""
    name: str
    look: Look
    id: str = ""
    about: str = ""
    tags: list[str] = field(default_factory=list)
    up: int = 0
    down: int = 0
    mine: int = 0
    created: int = 0
    kind: str = KIND


# ---------------------------------------------------------------- share codes
def share_code(name: str, look: Look) -> str:
    code = pack_code({"n": sv.plain(name, MAX_NAME), "d": pack(look)}, VERSION)
    return f"{PREFIX}{VERSION}-{code.partition('-')[2]}"


def read_code(text) -> SharedLook:
    """The layout in a share code, or CodeError."""
    code = "".join(str(text or "").split())   # (pasted over two lines, spaces around)
    if not code:
        raise CodeError(_("There's no code there."))
    m = _CODE.fullmatch(code)
    if m is None:
        raise CodeError(_("That isn't an overlay code (they start with “OBL”)."))
    if int(m[1]) > VERSION:
        raise CodeError(_("That code was made by a newer version of the app. Update to "
                          "use it."))
    try:
        data = unpack_code(f"OB1-{m[2]}", 1)[1]
    except CodeError:   # (in a voice code's words)
        data = {}
    look = unpack(data.get("d"))
    if look is None:
        raise CodeError(_("That code is damaged or cut short. Copy the whole thing "
                          "and try again."))
    return SharedLook(sv.plain(data.get("n"), MAX_NAME) or _("Overlay"), look)


# ---------------------------------------------------------------- the store
def shared_from(d) -> SharedLook | None:
    """One layout from the store's list, checked as if it came from anyone (it did)."""
    if not isinstance(d, dict) or d.get("kind") != KIND:
        return None
    sid, name, look = d.get("id"), sv.plain(d.get("name"), MAX_NAME), unpack(d.get("data"))
    if not isinstance(sid, str) or not re.fullmatch(f"[0-9a-f]{{{store.ID_LEN}}}", sid) \
            or not name or look is None:
        return None

    def count(key: str) -> int:
        v = d.get(key)
        return max(0, v) if isinstance(v, int) and not isinstance(v, bool) else 0
    return SharedLook(name, look, sid, sv.plain(d.get("about"), MAX_ABOUT), up=count("up"),
                      down=count("down"), created=count("created"),
                      mine=d["mine"] if d.get("mine") in (-1, 1) else 0)


def _why(code: int, err: str) -> str:
    if err == "duplicate" or code == 409:
        return _("That layout is already in the store.")
    if err in ("not a voice", "kind"):
        return _("The store can't take that layout. Change something on it first.")
    if code == 404:
        return _("That layout isn't in the store any more.")
    return sv._why(code, err)   # noqa: SLF001 - the same limits and words


def browse(install: str, sort: str = "top", query: str = "", offset: int = 0
           ) -> tuple[list[SharedLook], bool]:
    """A page of shared layouts. Call off the UI thread."""
    netlog.cause(store.FEATURE, "You opened Overlays in the Store tab: reading the list")
    q = urllib.parse.urlencode({"sort": sort if sort in ("new", "trending") else "top",
                                "kind": KIND,
                                **({"q": query[:60]} if query.strip() else {}),
                                **({"offset": offset} if offset else {})})
    got = sv._call("GET", f"/v1/voices?{q}", install, why=_why)   # noqa: SLF001
    items = got.get("voices")
    out = [s for s in map(shared_from, items if isinstance(items, list) else ()) if s]
    log.info("store overlays: %d read (sort %s, offset %d, search %s)", len(out), sort, offset,
             bool(query.strip()))
    return out, bool(got.get("more"))


def share(install: str, name: str, about: str, look: Look) -> str:
    """Put a layout on the store; its id. Call off the UI thread."""
    name = sv.plain(name, MAX_NAME)
    netlog.cause(store.FEATURE, f"You shared {netlog.quoted(name)} to the store's overlays")
    got = sv._call("POST", "/v1/voices", install,   # noqa: SLF001
                   {"kind": KIND, "name": name, "about": sv.plain(about, MAX_ABOUT),
                    "data": pack(look)}, why=_why)
    sid = got.get("id")
    if not isinstance(sid, str):
        log.warning("store overlays: share gave no id")
        raise store.StoreError(_("The sound store had a problem. Try again in a bit."))
    log.info("store overlays: shared a layout as %s", sid)
    return sid


# ---------------------------------------------------------------- taking one
def new_view(ov, shared: SharedLook) -> View | None:
    """`shared` as one more view of the overlay `ov`, where the first one opens (None: it has
    as many as there can be)."""
    views = ov.s.views
    if len(views) >= MAX_VIEWS:
        return None
    names = {v.name.casefold() for v in views}
    first, theirs = ov.s.look_dict(), pack(shared.look)
    look = {**first, "hidden": [], "layout": None, **theirs}
    name = sv._free(shared.name, lambda n: n.casefold() in names)   # noqa: SLF001
    return View(id=new_id(ov.view_ids()), name=name, **look)
