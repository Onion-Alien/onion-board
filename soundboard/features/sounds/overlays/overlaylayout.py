"""Where a view's pieces go once someone has moved, resized or added one (`Look.layout`), and
the lines they snap to on the way (overlaycanvas.py). Plain sums: no widgets.

A layout is a list of {"id", "x", "y", "w", "h"} in the units the overlay is painted in. The
tiles' "w" and "h" are one tile's, and their "cols" and "rows" the grid it was laid out
round: with another one showing, what's right of the tiles and under them moves along
(`shown`). WINDOW is the overlay's own box once someone made it bigger than what's in it
(without one it's as big as its pieces). Without a layout (None) the overlay lays itself out,
as it always has."""
from __future__ import annotations

import math
from typing import NamedTuple

from PySide6.QtCore import QRectF

from soundboard.i18n import _

GAP = 8                 # between tiles, and what pieces snap apart to
TILES = "tiles"
WINDOW = "window"
WINDOW_MAX = 1000       # each way (the store takes no bigger number)
# buttons that aren't on the overlay until they're added: id -> (icon, words, the app-wide
# hotkey's action ("" = the overlay's own), the setting with that hotkey)
EXTRAS: dict[str, tuple[str, str, str, str]] = {
    "do:random": ("shuffle", _("Random sound"), "__random__", "random_hotkey"),
    "do:last": ("reload", _("Play again"), "__last__", "last_hotkey"),
    "do:skip": ("next", _("Skip"), "__skip__", "skip_hotkey"),
    "do:louder": ("louder", _("Louder"), "__volup__", "vol_up_hotkey"),
    "do:quieter": ("quieter", _("Quieter"), "__voldown__", "vol_down_hotkey"),
    "do:prevpage": ("nav_back", _("Previous page"), "", ""),
    "do:nextpage": ("nav_next", _("Next page"), "", ""),
    "do:prevcat": ("fold_back", _("Previous category"), "__prevcat__", "prev_cat_hotkey"),
    "do:nextcat": ("fold", _("Next category"), "__nextcat__", "next_cat_hotkey"),
    "do:clean": ("wave", _("Clean mic"), "__clean__", "clean_hotkey"),
    "do:randomvoice": ("wink", _("Random voice"), "__voicerandom__", "voice_random_hotkey"),
    "do:saybox": ("speech", _("Quick-type box"), "__saybox__", "say_box_hotkey"),
    "do:sayclip": ("copy", _("Say what I copied"), "__sayclip__", "say_clip_hotkey"),
    "do:replay": ("history", _("Save replay"), "__replay__", "replay_hotkey"),
    "do:shut": ("close", _("Close overlay"), "", ""),
}
WORDS = ("page", "flip", "category", "close")          # only words
BUTTONS = ("pause", "stop", "live", "mic", "voice")
PLACED = ("switcher", *WORDS, *BUTTONS)                 # the overlay's own, besides the tiles
SIZES = {"switcher": (206, 22), "page": (170, 24), "flip": (96, 22), "category": (110, 22),
         "close": (76, 22), "pause": (104, 22), "stop": (104, 22), TILES: (120, 120)}
BUTTON = 120, 22        # a button that's added: a tile wide
NARROW = 90             # tiles this small are no width for a button's words
FAR = 4000              # no piece goes further than this from the first


def smallest(part: str) -> tuple[int, int]:
    return {TILES: (56, 56), "switcher": (112, 20), WINDOW: (8, 8)}.get(
        part, (36, 16) if part in WORDS else (22, 22))


def biggest(part: str) -> tuple[int, int]:
    if part == WINDOW:
        return WINDOW_MAX, WINDOW_MAX
    return (360, 360) if part == TILES else (640, 80 if part in WORDS or part == "switcher"
                                             else 320)


def size_of(part: str) -> tuple[int, int]:
    """How big a piece is when it's put on the overlay."""
    return SIZES.get(part, BUTTON)


def _fit(v, lo: float, hi: float) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return round(min(max(v, lo), hi))


def clean_layout(raw) -> list[dict] | None:
    """A layout read back from the settings file, broken and unknown pieces dropped; None if
    there's none, or nothing says where the tiles go."""
    out: dict[str, dict] = {}
    for d in raw if isinstance(raw, list) else ():
        part = d.get("id") if isinstance(d, dict) else None
        if not isinstance(part, str) or part in out or part not in (TILES, WINDOW, *PLACED,
                                                                    *EXTRAS):
            continue
        (w0, h0), (w1, h1) = smallest(part), biggest(part)
        item = {"x": _fit(d.get("x"), -FAR, FAR), "y": _fit(d.get("y"), -FAR, FAR),
                "w": _fit(d.get("w"), w0, w1), "h": _fit(d.get("h"), h0, h1)}
        if part == TILES:
            item |= {"cols": _fit(d.get("cols"), 0, 10), "rows": _fit(d.get("rows"), 0, 10)}
        if None not in item.values():
            out[part] = {"id": part, **item}
    return list(out.values()) if TILES in out else None


def span(n: int, side: float) -> float:
    """`n` tiles of `side` in a row, with the gaps between them."""
    return max(0.0, n * side + (n - 1) * GAP)


def pushed(rects: dict[str, QRectF], was: QRectF, now: QRectF) -> dict[str, QRectF]:
    """The pieces round the tiles once those go from `was` to `now`: what's beside them moves
    along sideways, what's over or under them up or down, never onto what's beside them. What
    ends where the tiles do (the words on how to close it) still does."""
    out = {part: QRectF(r) for part, r in rects.items() if part not in (TILES, WINDOW)}
    over = [p for p, r in out.items() if r.bottom() <= was.top() + 1]
    under = [p for p, r in out.items() if r.top() >= was.bottom() - 1]
    beside = [p for p in out if p not in over and p not in under]
    for p in beside:
        r = out[p]
        if r.left() >= was.right() - 1:
            r.translate(now.right() - was.right(), 0)
        elif r.right() <= was.left() + 1:
            r.translate(now.left() - was.left(), 0)

    def room(up: QRectF, low: QRectF) -> float:
        """How far they can close in on each other."""
        apart = up.right() <= low.left() or low.right() <= up.left()
        return float("inf") if apart else max(0.0, low.top() - up.bottom() - GAP)
    rise = min((room(out[b], out[u]) for b in beside for u in under), default=float("inf"))
    fall = min((room(out[o], out[b]) for b in beside for o in over), default=float("inf"))
    for p in under:
        out[p].translate(0, max(now.bottom() - was.bottom(), -rise))
    for p in over:
        out[p].translate(0, min(now.top() - was.top(), fall))
    _keep_right([out[p] for p in (*over, *under) if p != "page"], out.get("page"), was, now)
    return out


def _keep_right(pieces: list[QRectF], page: QRectF | None, was: QRectF, now: QRectF):
    """Take the ones that end at the tiles' right side along with it, up to what's on their
    left. The category's name (`page`) has all the room before them instead: that changes."""
    by = now.right() - was.right()
    if not by:
        return

    def level(a: QRectF, b: QRectF) -> bool:
        return a.top() < b.bottom() and b.top() < a.bottom()
    names = page is not None and any(abs(end - page.right()) <= 4 for end in (
        was.right(), *(r.left() - GAP for r in pieces if level(r, page))))
    for r in pieces:
        if abs(r.right() - was.right()) > 4 or r.left() <= was.left() + 1:
            continue
        walls = [o.right() + GAP for o in pieces
                 if o is not r and level(o, r) and o.right() <= r.left()]
        if page is not None and level(page, r) and page.left() < r.left():
            walls.append(page.left() + smallest("page")[0] + GAP)
        r.moveLeft(max(r.left() + by, min(r.left(), max(walls, default=r.left() + by))))
    if names and page is not None:
        page.setWidth(min(max(page.width() + by, smallest("page")[0]), biggest("page")[0]))


def shown(layout: list[dict], cols: int, rows: int) -> dict[str, QRectF]:
    """Where each piece is with `cols` × `rows` tiles showing."""
    t = next(d for d in layout if d["id"] == TILES)
    was = QRectF(t["x"], t["y"], span(t["cols"], t["w"]), span(t["rows"], t["h"]))
    now = QRectF(t["x"], t["y"], span(cols, t["w"]), span(rows, t["h"]))
    rects = {d["id"]: QRectF(d["x"], d["y"], d["w"], d["h"]) for d in layout}
    if now != was:
        rects |= pushed(rects, was, now)
        if WINDOW in rects:   # (the room round the tiles stays as it was)
            rects[WINDOW].adjust(0, 0, now.width() - was.width(), now.height() - was.height())
    return rects | {TILES: now}


def stored(rects: dict[str, QRectF], cols: int, rows: int, tile: tuple[float, float]
           ) -> list[dict]:
    """The layout with the pieces at `rects`, `cols` × `rows` tiles of `tile` among them."""
    out = []
    for part, r in rects.items():
        w, h = tile if part == TILES else (r.width(), r.height())
        out.append({"id": part, "x": round(r.x()), "y": round(r.y()), "w": round(w),
                    "h": round(h), **({"cols": cols, "rows": rows} if part == TILES else {})})
    return out


def around(rects) -> QRectF:
    """The box round all of them."""
    out = QRectF()
    for r in rects:
        out = out.united(r)   # (an empty one doesn't count)
    return out


def on_columns(rects: dict[str, QRectF]) -> dict[str, QRectF]:
    """The pieces of an overlay that laid itself out, ready for buttons to be added: the ones
    under the tiles get as wide as a tile, on the tiles' columns, and the words beside them go
    on a line of their own under them, out of the new ones' way."""
    out = {part: QRectF(r) for part, r in rects.items()}
    low = [part for part in BUTTONS if part in out]
    if not low:
        return out
    left, w = min(out[p].left() for p in low), BUTTON[0]
    for top in {out[p].top() for p in low}:
        row = sorted((p for p in low if out[p].top() == top), key=lambda p: out[p].left())
        for i, p in enumerate(row):
            out[p] = QRectF(left + i * (w + GAP), top, w, out[p].height())
    under = max(out[p].bottom() for p in low) + GAP
    for p in ("category", "close"):
        if p in out:
            out[p].moveTop(under)
    if "close" in out:   # (it's written against the right edge)
        out["close"].moveRight(max(left + 3 * w + 2 * GAP,
                                   out[TILES].right() if TILES in out else 0))
    return out


def with_button(rects: dict[str, QRectF], part: str, size: tuple[float, float],
                tile: float) -> dict[str, QRectF]:
    """`rects` with a new `part` where there's room, on one of the tiles' columns if it can.
    A line of only words at the very bottom makes way for a new row of buttons."""
    out = {p: QRectF(r) for p, r in rects.items()}
    tiles = out.get(TILES) or around(out.values())
    others = [r for p, r in out.items() if p not in WORDS]
    last = max((r.bottom() for r in others), default=tiles.bottom())
    words = [p for p in WORDS if p in out and out[p].top() >= last]
    n = max(3, round((tiles.width() + GAP) / (tile + GAP)))
    first = min([tiles.left(), *(out[p].left() for p in BUTTONS if p in out)])
    spot = free_spot([r for p, r in out.items() if p not in words], tiles, *size,
                     columns=[first + i * (tile + GAP) for i in range(n)])
    if words and spot.bottom() + GAP > (top := min(out[p].top() for p in words)):
        for p in words:
            out[p].translate(0, spot.bottom() + GAP - top)
    out[part] = spot
    return out


def free_spot(rects: list[QRectF], tiles: QRectF, w: float, h: float,
              columns: list[float] | None = None) -> QRectF:
    """Room for a new piece: beside what's under the tiles, else on a new row under it all.
    `columns`: where it would rather start."""
    box = around(rects)
    if box.isEmpty():
        return QRectF(tiles.x(), tiles.y(), w, h)
    low = max((r.bottom() for r in rects), default=box.bottom())
    ys = sorted({tiles.bottom() + GAP, low + GAP, *(r.top() for r in rects)})
    xs = [*(columns or ()), *sorted({box.left(), *(r.right() + GAP for r in rects)})]
    for y in ys:
        if y < tiles.bottom():
            continue
        for x in xs:
            spot = QRectF(x, y, w, h)
            if x + w <= max(box.right(), box.left() + w) + 0.5 and not any(
                    spot.adjusted(-5, -5, 5, 5).intersects(r) for r in rects):
                return spot
    return QRectF(box.left(), low + GAP, w, h)


# ---------------------------------------------------------------- snapping
class Line(NamedTuple):
    """A line to draw while something is lined up: `upright` at x = `at` from `a` to `b`, or
    lying at y = `at`."""
    upright: bool
    at: float
    a: float
    b: float


class Space(NamedTuple):
    """The room between two pieces, drawn with its size: from `a` to `b` along a row
    (`upright`: a column), at `at` across it."""
    upright: bool
    a: float
    b: float
    at: float


class Snap(NamedTuple):
    rect: QRectF
    lines: list[Line]
    spaces: list[Space]


# the sums for both directions are the same: a rect as (start, end, start across, end across)
def _along(r: QRectF, upright: bool) -> tuple[float, float, float, float]:
    x, y = (r.left(), r.right()), (r.top(), r.bottom())
    return (*y, *x) if upright else (*x, *y)


def _marks(r: tuple) -> tuple[float, float, float]:
    return r[0], (r[0] + r[1]) / 2, r[1]


def _beside(a: tuple, b: tuple) -> bool:
    """Next to each other, not only somewhere along."""
    return a[2] < b[3] and b[2] < a[3]


def _rooms(me: tuple, others: list[tuple]) -> list[tuple[float, tuple]]:
    """Where `me` keeps an even distance: (its start there, (the one before it, the one
    after)), at the usual gap, or the one its neighbours have between them."""
    size, near, out = me[1] - me[0], [o for o in others if _beside(me, o)], []
    for o in near:
        out += [(o[1] + GAP, (o, None)), (o[0] - GAP - size, (None, o))]
    for a in near:
        for b in near:
            room = b[0] - a[1]
            if a is b or room <= 0:
                continue
            if not any(o is not a and o is not b and o[0] >= a[1] and o[1] <= b[0]
                       for o in near):
                out.append((a[1] + (room - size) / 2, (a, b)))   # in the middle
                if _beside(a, b) and room <= 200:
                    out += [(b[1] + room, (b, None)), (a[0] - room - size, (None, a))]
    return out


def _pull(me: tuple, others: list[tuple], reach: float) -> float:
    """How far to move `me` along: to line up with something, or keep an even distance."""
    best, pull = reach + 1e-6, 0.0
    moves = [m - n for o in others for m, n in zip(_marks(o), _marks(me))]
    # (a hair further, so lining up wins over the gap when they're as near)
    moves_by_room = [start - me[0] for start, __ in _rooms(me, others)]
    for d, extra in [*((d, 0.0) for d in moves), *((d, 0.25) for d in moves_by_room)]:
        if abs(d) + extra < best:
            best, pull = abs(d) + extra, d
    return pull


def _drawn(me: tuple, others: list[tuple], upright: bool) -> list[Line]:
    """The line through what `me` is lined up with now: one says it, an edge before the
    middle (level with a piece of its own size, it's all three)."""
    ends: dict[float, list[float]] = {}
    for o in others:
        for m, n in zip(_marks(o), _marks(me)):
            if abs(m - n) < 0.5:
                ends.setdefault(round(n, 1), [me[2], me[3]]).extend((o[2], o[3]))
    first = min(ends, key=lambda at: (abs(at - (me[0] + me[1]) / 2) < 0.5, at), default=None)
    return [] if first is None else [Line(not upright, first, min(ends[first]),
                                          max(ends[first]))]


def _spaces(me: tuple, others: list[tuple], upright: bool) -> list[Space]:
    out: dict[tuple[float, float], Space] = {}
    for start, (a, b) in _rooms(me, others):
        if abs(start - me[0]) >= 0.5:
            continue
        for one, two in ((a, me), (me, b)):
            if one is None or two is None or two[0] - one[1] < 1:
                continue
            across = (max(one[2], two[2]) + min(one[3], two[3])) / 2
            out[round(one[1], 1), round(two[0], 1)] = Space(upright, one[1], two[0], across)
    return sorted(out.values(), key=lambda s: s.b - s.a)[:4]


def snap_move(rect: QRectF, others: list[QRectF], reach: float) -> Snap:
    """`rect`, pulled to line up with `others` or keep an even distance to them."""
    out = QRectF(rect)
    for upright in (False, True):
        d = _pull(_along(out, upright), [_along(o, upright) for o in others], reach)
        out.translate(0 if upright else d, d if upright else 0)
    return lined_up(out, others)


def lined_up(rect: QRectF, others: list[QRectF]) -> Snap:
    """The lines for `rect` where it is."""
    lines: list[Line] = []
    spaces: list[Space] = []
    for upright in (False, True):
        me, them = _along(rect, upright), [_along(o, upright) for o in others]
        lines += _drawn(me, them, upright)
        spaces += _spaces(me, them, upright)
    return Snap(rect, lines, spaces)


def snap_resize(rect: QRectF, edges: str, others: list[QRectF], reach: float) -> Snap:
    """`rect` with its dragged `edges` ("l", "r", "t", "b") pulled to line up with others'
    edges, the usual gap, or another piece's size."""
    out = QRectF(rect)
    for upright, low, high in ((False, "l", "r"), (True, "t", "b")):
        first = low in edges
        if not first and high not in edges:
            continue
        me = _along(out, upright)
        now, still = (me[0], me[1]) if first else (me[1], me[0])
        goals = []
        for o in (_along(o, upright) for o in others):
            goals += [o[0], o[1], still + (o[0] - o[1] if first else o[1] - o[0])]
            if _beside(me, o):
                goals.append(o[1] + GAP if first else o[0] - GAP)
        near = min(goals, key=lambda g: abs(g - now), default=now)
        if abs(near - now) <= reach:
            {"l": out.setLeft, "r": out.setRight, "t": out.setTop, "b": out.setBottom}[
                low if first else high](near)
    return lined_up(out, others)
