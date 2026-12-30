"""The overlay editor's Layout tab (`Canvas`): the overlay up close, to lay out by hand. Click a
piece to pick it, drag it, or drag its handles to resize it. With no piece picked it's the
overlay itself: its sides make its box bigger, its corners scale all of it (`scaled`), and its
edges can be dragged whatever is picked. Lines show when it's level with
another piece or as far from it as the others, and it's pulled onto them (not with Ctrl
held). A change is only kept once the mouse is let go (`changed`)."""
from __future__ import annotations

import logging
import math

from PySide6.QtCore import (QEasingCurve, QEvent, QPointF, QRect, QRectF, QSize, QSizeF, Qt,
                            QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from soundboard.i18n import _
from soundboard.sounds.config import PAD_COLORS
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import toast
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.features.sounds.overlays import overlaylayout as lay
from soundboard.features.sounds.overlays.overlayface import OverlayFace
from soundboard.features.sounds.overlays.overlaylayout import TILES, WINDOW
from soundboard.features.sounds.overlays.overlaypieces import NAMES
from soundboard.features.sounds.overlays.overlaysettings import SCALE_MAX, SCALE_MIN

log = logging.getLogger(__name__)

EDGE, TOP = 22, 44      # round the overlay; over it goes the tag of the piece picked
TAG = 28                # that tag's height
EDIT_GRID = 5, 3        # a big preset's tiles here: these many are enough to lay out round
SNAP = 7                # how near (px on the screen) a piece is pulled onto a line
HANDLE, REACH = 8, 8    # a handle's side, and how far from its middle a press still gets it
BIG_STEP = 8            # Shift + an arrow key
# a handle: the edges it drags -> where it is on the piece
HANDLES = {"lt": (0, 0), "rt": (1, 0), "lb": (0, 1), "rb": (1, 1), "l": (0, 0.5),
           "r": (1, 0.5), "t": (0.5, 0), "b": (0.5, 1)}
_BOTH, _LIE, _UP = (Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeHorCursor,
                    Qt.CursorShape.SizeVerCursor)
CURSORS = {"lt": _BOTH, "rb": _BOTH, "rt": Qt.CursorShape.SizeBDiagCursor,
           "lb": Qt.CursorShape.SizeBDiagCursor, "l": _LIE, "r": _LIE, "t": _UP, "b": _UP}


def _size(w: float, h: float) -> QSizeF:
    """Never smaller than nothing."""
    return QSizeF(max(0.0, w), max(0.0, h))


class CanvasFace(OverlayFace):
    """The overlay, `zoom` times its size, with the layout being tried."""

    def __init__(self, canvas: Canvas):
        super().__init__(canvas.ov, canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.zoom = 1.0
        self.trying: list[dict] | None = None    # the layout while something is dragged
        self._samples = [SoundMeta(id=f"sample{i}", name=_("Sound"), file="",
                                   color=PAD_COLORS[i % len(PAD_COLORS)]) for i in range(3)]

    def _k(self) -> float:
        return self.zoom

    def _layout(self) -> list[dict] | None:
        return super()._layout() if self.trying is None else self.trying

    # a few tiles are enough, and there are always some to see
    def _crop(self) -> list[int]:
        cols, __ = self.ov.grid()
        w, h = self._grid()
        return [y * cols + x for y in range(h) for x in range(w)]

    def _grid(self) -> tuple[int, int]:
        cols, rows = self.ov.grid()
        return min(cols, EDIT_GRID[0]), min(rows, EDIT_GRID[1])

    def _key(self, i: int) -> str | None:
        return super()._key(self._crop()[i])

    def _pad_key(self, i: int) -> str:
        return super()._pad_key(self._crop()[i])

    def _sounds(self) -> list:
        tiles = super()._sounds()
        out = [tiles[i] for i in self._crop()]
        if not any(out):
            out = [*self._samples, *[None] * len(out)][:len(out)]
        return out

    def _has_sounds(self) -> bool:
        return True

    def _ready(self, meta) -> bool:
        return True


class Canvas(QWidget):
    """`changed(layout)`: a piece was moved, resized or dropped in. `picked(piece)`: "" for
    none. `removed(piece)`: it was taken off. `scaled(percent)`: the whole overlay was made
    bigger or smaller. `measured`: the numbers of what's picked may have changed."""
    changed = Signal(object)
    scaled = Signal(int)
    measured = Signal()
    picked = Signal(str)
    removed = Signal(str)
    undo = Signal(int)     # Ctrl+Z (1) or Ctrl+Y (-1)

    def __init__(self, ov):
        super().__init__()
        self.ov = ov
        self.piece = ""                    # the one picked
        self._over = ""                    # the one under the mouse
        self._zero = QPointF()             # where the face's (0, 0) is, when nothing moves
        self._rects: dict[str, QRectF] = {}   # every piece, in the face's units
        self._drag: dict | None = None
        self._size_now = 0                 # the overlay's size (%) it was last fitted for
        # a card's exact shape and the whole units it came to, from the last `size_cards`
        self._cards: tuple[tuple[float, float], tuple[int, int]] | None = None
        self._lines: list[lay.Line] = []
        self._spaces: list[lay.Space] = []
        self.face = CanvasFace(self)
        self.glass = Glass(self)
        self.gone = icon_button("trash", _("Remove"), size=16)
        self.gone.setParent(self.glass)
        self.gone.setProperty("tight", True)
        self.gone.setFixedSize(24, 24)
        self.gone.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # (Delete does it)
        self.gone.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gone.clicked.connect(lambda: self.piece and self.removed.emit(self.piece))
        self.gone.hide()
        self._glide = QVariantAnimation(self)
        self._glide.setDuration(160)
        self._glide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._glide.valueChanged.connect(self._glided)
        self.setMinimumSize(120, 120)

    # ------------------------------------------------------------------ show
    def show_view(self, view: str, fresh: bool = False):
        """Show `view` as it's saved. `fresh`: fit it to the canvas whatever's there now."""
        fresh = fresh or view != self.face.view
        self.face.view, self.face.trying = view, None
        self._drag, self._lines, self._spaces = None, [], []
        self._rects = self.face.pieces()
        if self.piece not in self._rects:
            self.piece = ""
        self._fit(glide=not fresh)

    def pick(self, piece: str):
        piece = piece if piece in self._rects else ""
        if piece != self.piece:
            self.piece = piece
            self.picked.emit(piece)
        self._show_glass()

    def _room(self) -> QRectF:
        return QRectF(self.rect()).adjusted(EDGE, TOP, -EDGE, -EDGE)

    def _best(self) -> tuple[float, QPointF]:
        """The zoom that shows the overlay as big as it is on the screen, or as big as fits in
        the canvas, and where that puts its (0, 0)."""
        n, room = self.face._natural(), self._room()
        z = max(0.1, min(self.percent() / 100, room.width() / n.width(),
                         room.height() / n.height()))
        return z, room.center() - QPointF(n.width(), n.height()) * (z / 2)

    def _fit(self, glide: bool = False):
        """Fit it in, unless what's there is still a good look at it (`glide`: slowly)."""
        z, zero = self._best()
        n, now = self.face._natural(), self.face.zoom
        shown = QRectF(self._zero, _size(n.width() * now, n.height() * now))
        same, self._size_now = self._size_now == self.percent(), self.percent()
        if glide and same and 0.72 * z < now <= z * 1.02 \
                and self._room().adjusted(-6, -6, 6, 6).contains(shown):
            self._put()
        elif glide and toast.animations_on() and self.isVisible():
            self._from, self._to = (now, QPointF(self._zero)), (z, zero)
            self._glide.stop()
            self._glide.setStartValue(0.0)
            self._glide.setEndValue(1.0)
            self._glide.start()
        else:
            self._glide.stop()
            self.face.zoom, self._zero = z, zero
            self._put()

    def _glided(self, t):
        (z0, at0), (z1, at1) = self._from, self._to
        self.face.zoom, self._zero = z0 + (z1 - z0) * t, at0 + (at1 - at0) * t
        self._put()

    def _put(self):
        """The face where it belongs: its pieces stay put while the box round them grows."""
        f, off = self.face, QPointF()
        if self._drag is not None and f.trying is not None and (at := f._placed()):
            box, pad = lay.around(at.values()), f._pad()
            off = QPointF(box.x() - pad, box.y() - pad)
        f.setGeometry(QRect((self._zero + off * f.zoom).toPoint(), f.sizeHint()))
        f.update()
        self._show_glass()

    def _show_glass(self):
        self.gone.setVisible(self.piece in self._rects and self._tagged())
        if self.piece in self._rects:
            tag = self.glass.tag()
            self.gone.move(round(tag.right()) - 26, round(tag.y()) + 2)
        self.glass.update()
        self.measured.emit()

    def _tagged(self) -> bool:
        """Not while a piece is carried about: it may go where the tag is."""
        d = self._drag
        return d is None or not d["moved"] or bool(d["edges"])

    def _box(self, r: QRectF) -> QRectF:
        """A piece's rect (the face's units) on the canvas."""
        z = self.face.zoom
        return QRectF(self._zero + r.topLeft() * z, _size(r.width() * z, r.height() * z))

    # ---- the overlay itself
    def percent(self) -> int:
        """Its size, %."""
        d = self._drag
        return d["scale"] if d is not None and "scale" in d else self.ov.scale(self.face.view)

    def _inner(self) -> QRectF:
        """Its box without the padding (the face's units)."""
        n, pad = self.face._natural(), self.face._pad()
        return QRectF(pad, pad, n.width() - 2 * pad, n.height() - 2 * pad)

    def window_box(self) -> QRectF:
        """Its box on the canvas."""
        n, z = self.face._natural(), self.face.zoom
        return QRectF(QPointF(self.face.pos()), _size(n.width() * z, n.height() * z))

    def edge_at(self, at: QPointF) -> str:
        """The overlay's own side or corner under `at`, wherever along it."""
        pt = (at - self._zero) / self.face.zoom
        r = self.window_box()
        if any(p.contains(pt) for p in self._rects.values()) \
                or not r.adjusted(-REACH, -REACH, REACH, REACH).contains(at):
            return ""

        def near(a: float, b: float, reach: float = REACH) -> bool:
            return abs(a - b) <= reach
        far = 2 * REACH   # (a corner is easier to get than a side)
        side = near(at.x(), r.left()) or near(at.x(), r.right()) \
            or near(at.y(), r.top()) or near(at.y(), r.bottom())
        if not side:
            return ""
        x = "l" if near(at.x(), r.left(), far) else "r" if near(at.x(), r.right(), far) else ""
        y = "t" if near(at.y(), r.top(), far) else "b" if near(at.y(), r.bottom(), far) else ""
        return x + y if (x and y) or self.face._on("background") else ""

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        self.glass.setGeometry(self.rect())
        try:
            self._fit()
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.exception("overlay canvas: resize")

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(420, 440)

    # ------------------------------------------------------------------ what's where
    def piece_at(self, at: QPointF) -> str:
        """The smallest piece under `at`: a button that's on the tiles can still be had."""
        z = self.face.zoom
        pt = (at - self._zero) / z
        slack = max(0.0, (14 - lay.GAP * z) / 2 / z) if z else 0
        hits = [(r.width() * r.height(), part) for part, r in self._rects.items()
                if r.contains(pt)] or \
               [(r.width() * r.height(), part) for part, r in self._rects.items()
                if r.adjusted(-slack, -slack, slack, slack).contains(pt)]
        return min(hits)[1] if hits else ""

    def handles(self) -> dict[str, QPointF]:
        """The handles of the piece picked, or the overlay's own: the ones on the sides only
        where there's room."""
        mine = self.piece in self._rects
        r = self._box(self._rects[self.piece]) if mine else self.window_box()
        out = {}
        for edges, (x, y) in HANDLES.items():
            if not mine and len(edges) == 1 and not self.face._on("background"):
                continue   # (no box to see: only its size)
            side = r.height() if edges in "lr" else r.width() if edges in "tb" else 99
            if side >= 44:
                out[edges] = QPointF(r.x() + x * r.width(), r.y() + y * r.height())
        return out

    def handle_at(self, at: QPointF) -> str:
        near = [((p - at).manhattanLength(), edges) for edges, p in self.handles().items()
                if abs(p.x() - at.x()) <= REACH and abs(p.y() - at.y()) <= REACH]
        if not near:
            return ""
        if self.piece not in self._rects:
            return min(near)[1]
        # a low button's corners meet in the middle of its height: keep room to grab it
        r = self._box(self._rects[self.piece])
        inner = r.adjusted(6, 0, -6, 0)
        return "" if r.height() < 26 and inner.contains(at) else min(near)[1]

    # ------------------------------------------------------------------ dragging
    def _others(self) -> list[QRectF]:
        """What the piece can line up with. The tiles count one by one, too."""
        out = [r for part, r in self._rects.items() if part != self.piece]
        if self.piece != TILES and TILES in self._rects:
            t, (w, h) = self._rects[TILES], self._tile()
            step_x, step_y = w + lay.GAP, h + lay.GAP
            cols, rows = round((t.width() + lay.GAP) / step_x), round((t.height() + lay.GAP)
                                                                      / step_y)
            out += [QRectF(t.x() + x * step_x, t.y(), w, t.height()) for x in range(cols)]
            out += [QRectF(t.x(), t.y() + y * step_y, t.width(), h) for y in range(rows)]
        return out

    def _tile(self) -> tuple[float, float]:
        if self._drag is not None and "tile" in self._drag:
            return self._drag["tile"]
        return self.face.tile_size()

    def start(self, at: QPointF, edges: str = "", new: bool = False):
        own = self.face._layout() or ()
        r = (self._rects[self.piece] if self.piece else
             self._inner() if any(d["id"] == WINDOW for d in own) else
             lay.around(self._rects.values()))
        self._drag = {"at": QPointF(at), "rect": QRectF(r), "edges": edges, "moved": new,
                      "new": new, "tile": self.face.tile_size(), "was": dict(self._rects),
                      "zoom": self.face.zoom, "zero": QPointF(self._zero)}
        if not self.piece:
            self._others_now = []
            if len(edges) == 2:
                self._drag |= {"scale": self.percent(), "from": self.percent(),
                               "box": self.window_box()}
            return
        t = self._rects.get(TILES, QRectF())
        # (what the tiles push along is no line to keep them to)
        self._others_now = self._others() if self.piece != TILES or not edges else [
            r for r in self._others() if r.intersects(t)]

    def drag(self, at: QPointF, keys: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier):
        """The mouse is at `at` with a piece held."""
        d = self._drag
        if d is None:
            return
        way = at - d["at"]
        if not d["moved"]:
            if way.manhattanLength() < 4:
                return
            d["moved"] = True
        self._glide.stop()
        if not self.piece:
            if "scale" in d:
                self._scale_by(way)
            else:
                self._stretch(way / self.face.zoom, d["edges"])
            return
        way /= self.face.zoom
        free = bool(keys & Qt.KeyboardModifier.ControlModifier)
        even = bool(keys & Qt.KeyboardModifier.ShiftModifier)
        reach = 0.0 if free else SNAP / self.face.zoom
        r: QRectF = d["rect"]
        if d["edges"]:
            snap = self._resized(r, way, d["edges"], even, reach)
        else:
            if even:   # straight along, or straight up and down
                way = QPointF(way.x(), 0) if abs(way.x()) > abs(way.y()) else QPointF(0, way.y())
            snap = lay.snap_move(r.translated(way), self._others_now, reach)
        rect = QRectF(round(snap.rect.x()), round(snap.rect.y()), round(snap.rect.width()),
                      round(snap.rect.height()))
        self._lines, self._spaces = ([], []) if free else snap[1:]
        self._try(rect)

    def _scale_by(self, way: QPointF):
        """One of the overlay's corners is dragged: all of it follows, the corner across from
        it stays."""
        d = self._drag
        assert d is not None
        r: QRectF = d["box"]
        x = -way.x() if "l" in d["edges"] else way.x()
        y = -way.y() if "t" in d["edges"] else way.y()
        w, h = max(1.0, r.width()), max(1.0, r.height())
        by = 1 + (x * w + y * h) / (w * w + h * h)
        d["scale"] = min(max(round(d["from"] * by), SCALE_MIN), SCALE_MAX)
        by = d["scale"] / d["from"]
        self.face.zoom = d["zoom"] * by
        self._zero = QPointF(r.right() - w * by if "l" in d["edges"] else r.left(),
                             r.bottom() - h * by if "t" in d["edges"] else r.top())
        self._put()

    def _stretch(self, way: QPointF, edges: str):
        """One of the overlay's sides is dragged: its box, never smaller than what's in it."""
        assert self._drag is not None
        r, full = QRectF(self._drag["rect"]), lay.around(self._drag["was"].values())
        most = lay.WINDOW_MAX
        if "l" in edges:
            r.setLeft(max(min(r.left() + way.x(), full.left()), r.right() - most))
        if "r" in edges:
            r.setRight(min(max(r.right() + way.x(), full.right()), r.left() + most))
        if "t" in edges:
            r.setTop(max(min(r.top() + way.y(), full.top()), r.bottom() - most))
        if "b" in edges:
            r.setBottom(min(max(r.bottom() + way.y(), full.bottom()), r.top() + most))
        self.face.trying = self._layout_with(r)
        self._put()

    def _resized(self, r: QRectF, way: QPointF, edges: str, even: bool, reach: float) -> lay.Snap:
        (w0, h0), (w1, h1) = self._limits()
        out = QRectF(r)
        if "l" in edges:
            out.setLeft(r.left() + way.x())
        if "r" in edges:
            out.setRight(r.right() + way.x())
        if "t" in edges:
            out.setTop(r.top() + way.y())
        if "b" in edges:
            out.setBottom(r.bottom() + way.y())
        # the tiles keep their shape from a corner, anything else with Shift
        if len(edges) == 2 and even != (self.piece == TILES) and r.height():
            shape = r.width() / r.height()
            w = max(out.width(), out.height() * shape)
            w = min(max(w, w0, h0 * shape), w1, h1 * shape)
            snap = lay.snap_resize(self._sized(r, edges, w, w / shape), edges[0], self._others_now,
                                   reach)
            w = min(max(snap.rect.width(), w0, h0 * shape), w1, h1 * shape)
            return lay.lined_up(self._sized(r, edges, w, w / shape), self._others_now)
        snap = lay.snap_resize(out, edges, self._others_now, reach)
        w = min(max(snap.rect.width(), w0), w1)
        h = min(max(snap.rect.height(), h0), h1)
        return lay.lined_up(self._sized(r, edges, w, h), self._others_now)

    @staticmethod
    def _sized(r: QRectF, edges: str, w: float, h: float) -> QRectF:
        """`r` at another size, the sides that aren't dragged where they are."""
        x = r.right() - w if "l" in edges else r.left()
        y = r.bottom() - h if "t" in edges else r.top()
        return QRectF(x, y, w, h)

    def _limits(self) -> tuple[tuple[float, float], tuple[float, float]]:
        small, big = lay.smallest(self.piece), lay.biggest(self.piece)
        if self.piece != TILES:
            return small, big
        __, __, cols, rows = self.face._shape()
        return ((lay.span(cols, small[0]), lay.span(rows, small[1])),
                (lay.span(cols, big[0]), lay.span(rows, big[1])))

    def _layout_with(self, rect: QRectF) -> list[dict]:
        """The layout with the picked piece at `rect`: what's hidden keeps its place."""
        __, __, cols, rows = self.face._shape()
        tile = self.face.tile_size() if self._drag is None else self._drag["tile"]
        was = self._rects if self._drag is None else self._drag["was"]
        rects = dict(was)
        rects[self.piece or WINDOW] = rect
        if self._drag is not None and self._drag["edges"] and self.piece == TILES:
            rects |= self._pushed(rect)
        if self.piece == TILES and cols and rows:
            tile = ((rect.width() - (cols - 1) * lay.GAP) / cols,
                    (rect.height() - (rows - 1) * lay.GAP) / rows)
        saved = self.ov.look(self.face.view).layout
        if saved:   # (the ones not showing, moved along with the rest)
            at = lay.shown(saved, cols, rows)
            same = next((p for p in at if p in was and not at[p].isEmpty()), None)
            off = was[same].topLeft() - at[same].topLeft() if same else QPointF()
            rects |= {p: r.translated(off) for p, r in at.items() if p not in rects}
        if TILES not in rects:    # (hidden: under where they'd be)
            rects[TILES] = QRectF(lay.around(rects.values()).topLeft(), _size(0, 0))
        return lay.stored(rects, cols, rows, tile)

    def _pushed(self, rect: QRectF) -> dict[str, QRectF]:
        """Tiles made bigger or smaller take what's beside, over and under them along."""
        assert self._drag is not None
        return lay.pushed(self._drag["was"], self._drag["rect"], rect)

    def _try(self, rect: QRectF):
        self._rects[self.piece] = rect
        if self._drag is not None and self._drag["edges"] and self.piece == TILES:
            self._rects |= self._pushed(rect)
        self.face.trying = self._layout_with(rect)
        self._put()

    def drop(self, keep: bool = True):
        """The mouse was let go: keep it as it is now (or put it all back)."""
        d, layout = self._drag, self.face.trying
        self._lines, self._spaces = [], []
        if d is None:
            return
        if "scale" in d:
            self._drag = None
            if keep and d["scale"] != d["from"]:
                self.scaled.emit(d["scale"])
            else:
                self.face.zoom, self._zero = d["zoom"], d["zero"]
                self._put()
            return
        if not d["moved"] or layout is None or not keep:
            self._drag = None
            if "shape" in d:   # (`size_cards` fitted it to the canvas on the way)
                self.face.zoom, self._zero = d["zoom"], d["zero"]
            self.face.trying = None
            self._rects = self.face.pieces()
            if self.piece not in self._rects:
                self.pick("")
            self._put()
            return
        # the pieces stay where they are on the canvas once the layout starts at (0, 0)
        at = self.face._placed() or {}
        own = at.pop(WINDOW, None)
        full = lay.around(at.values())
        if own is not None and full.adjusted(-1, -1, 1, 1).contains(own):
            layout = [item for item in layout if item["id"] != WINDOW]   # (no bigger: it fits
            own = None                                                   # itself again)
        if own is not None:
            at[WINDOW] = own
        box, pad = lay.around(at.values()), self.face._pad()
        off = QPointF(box.x() - pad, box.y() - pad)
        self._zero += off * self.face.zoom
        for item in layout:
            item["x"], item["y"] = round(item["x"] - box.x()), round(item["y"] - box.y())
        self._drag = None
        self.changed.emit(layout)

    def cancel(self):
        self.drop(keep=False)

    def nudge(self, dx: int, dy: int, size: bool = False):
        """The arrow keys: move the picked piece, or (Ctrl) make it bigger or smaller."""
        if self.piece not in self._rects:
            self.pick(next(iter(self._rects), ""))
            return
        if size:
            now = self.numbers()
            self.put(w=now["w"] + dx, h=now["h"] + dy)
            return
        self.start(QPointF())
        assert self._drag is not None
        self._drag["moved"] = True
        self._try(QRectF(self._rects[self.piece]).translated(dx, dy))
        self.drop()

    # ------------------------------------------------------------------ in numbers
    def numbers(self) -> dict[str, int]:
        """Where the piece picked is in the overlay and how big it is (the tiles: one of
        them), or how big the overlay is."""
        if self.piece not in self._rects:
            n = self.face._natural()
            return {"w": round(n.width()), "h": round(n.height()), "scale": self.percent()}
        r = self._rects[self.piece]
        at = r.topLeft() - self._inner().topLeft()
        if self._drag is not None and (trying := self.face._placed()):   # (it may have grown)
            at = r.topLeft() - lay.around(trying.values()).topLeft()
        w, h = (r.width(), r.height()) if self.piece != TILES else self._tile_now(r)
        return {"x": round(at.x()), "y": round(at.y()), "w": round(w), "h": round(h)}

    def _tile_now(self, r: QRectF) -> tuple[float, float]:
        """One tile's size, with all of them at `r`."""
        __, __, cols, rows = self.face._shape()
        return ((r.width() - (cols - 1) * lay.GAP) / max(1, cols),
                (r.height() - (rows - 1) * lay.GAP) / max(1, rows))

    def limits(self) -> dict[str, tuple[int, int]]:
        """What each of `numbers` can be."""
        if self.piece not in self._rects:
            full, two = lay.around(self._rects.values()), 2 * self.face._pad()
            most, at = lay.WINDOW_MAX + two, self._inner().topLeft()   # (it grows from there)
            w, h = round(full.right() - at.x() + two), round(full.bottom() - at.y() + two)
            return {"w": (w, max(w, round(most))), "h": (h, max(h, round(most))),
                    "scale": (SCALE_MIN, SCALE_MAX)}
        (w0, h0), (w1, h1) = lay.smallest(self.piece), lay.biggest(self.piece)
        far = 2 * lay.WINDOW_MAX
        return {"x": (0, far), "y": (0, far), "w": (w0, w1), "h": (h0, h1)}

    def put(self, **to: int):
        """Change some of `numbers`."""
        now, limits = self.numbers(), self.limits()
        to = {k: min(max(v, limits[k][0]), limits[k][1]) for k, v in to.items() if k in now}
        if self._drag is not None or all(now[k] == v for k, v in to.items()):
            return
        if "scale" in to:
            self.scaled.emit(to["scale"])
            return
        n, size = now | to, "w" in to or "h" in to
        inner = self._inner()
        self._glide.stop()
        self.start(QPointF(), ("rb" if self.piece else "r") if size else "")
        assert self._drag is not None
        self._drag["moved"] = True
        if not self.piece:
            r: QRectF = self._drag["rect"]
            self._stretch(QPointF(
                inner.right() + n["w"] - now["w"] - r.right() if "w" in to else 0,
                inner.bottom() + n["h"] - now["h"] - r.bottom() if "h" in to else 0), "rb")
            self.drop()
            return
        w, h = n["w"], n["h"]
        if self.piece == TILES:
            __, __, cols, rows = self.face._shape()
            w, h = lay.span(cols, w), lay.span(rows, h)
        self._try(QRectF(inner.x() + n["x"], inner.y() + n["y"], w, h))
        self._keep_corner(inner)
        self.drop()

    # ---- the cards' size, on a slider
    def _card_shape(self) -> tuple[float, float]:
        """One card's width and height. After a slide it's the shape it had before, not the
        whole units it came to: a step at a time would bend it."""
        if self._drag is not None and "shape" in self._drag:
            return self._drag["shape"]
        w, h = self._tile_now(self._rects[TILES])
        now = round(w), round(h)
        return self._cards[0] if self._cards is not None and self._cards[1] == now else now

    def cards(self) -> tuple[int, int, int] | None:
        """The cards' size and the smallest and biggest it can be, % of the usual one, while
        they're what's picked."""
        if self.piece != TILES or TILES not in self._rects:
            return None
        usual, big = self.face.TILE, max(self._tile_now(self._rects[TILES]))
        shape = self._card_shape()
        low = lay.smallest(TILES)[0] * max(shape) / max(1.0, min(shape))
        return (round(100 * big / usual), math.ceil(100 * low / usual),
                math.floor(100 * lay.biggest(TILES)[0] / usual))

    def size_cards(self, percent: int, done: bool = True):
        """All the cards at `percent` of the usual size, in the shape they have. Not `done`:
        the slider is still held, so it's only tried."""
        if (now := self.cards()) is None or (self._drag is not None
                                             and "shape" not in self._drag):
            return
        if self._drag is None:
            if percent == now[0]:
                return
            self._glide.stop()
            shape = self._card_shape()
            self.start(QPointF(), "rb")
            assert self._drag is not None
            self._drag |= {"moved": True, "shape": shape, "cards": now[0]}
        d = self._drag
        (w, h), r = d["shape"], d["rect"]
        by = min(max(percent, now[1]), now[2]) / 100 * self.face.TILE / max(w, h)
        tile = round(w * by), round(h * by)
        __, __, cols, rows = self.face._shape()
        self._try(QRectF(r.topLeft(), _size(lay.span(cols, tile[0]), lay.span(rows, tile[1]))))
        # it's all in sight whatever size they get (a handle has to stay under the mouse)
        z, zero = self._best()
        box, pad = lay.around((self.face._placed() or {}).values()), self.face._pad()
        self.face.zoom, self._zero = z, zero - QPointF(box.x() - pad, box.y() - pad) * z
        self._put()
        if done:
            self._cards = d["shape"], tile
            self.drop(keep=percent != d["cards"])

    def _keep_corner(self, inner: QRectF):
        """The overlay's top left stays where it was when nothing else holds it there: it
        would follow the piece, and "20 from the left" would be 0 again."""
        layout, at = self.face.trying, self.face._placed()
        if not layout or not at or WINDOW in at or not self.face._on("background"):
            return
        full = lay.around(at.values())
        if full.left() > inner.left() + 0.5 or full.top() > inner.top() + 0.5:
            corner = QPointF(min(full.left(), inner.left()), min(full.top(), inner.top()))
            r = QRectF(corner, full.bottomRight())
            layout.append({"id": WINDOW, "x": round(r.x()), "y": round(r.y()),
                           "w": round(r.width()), "h": round(r.height())})

    # ------------------------------------------------------------------ a piece from the list
    def bring(self, piece: str, at: QPointF):
        """A piece dragged in from the list, held by its middle."""
        w, h = self._new_size(piece)
        self._make_room(piece)
        mid = (at - self._zero) / self.face.zoom
        self._rects[piece] = QRectF(mid.x() - w / 2, mid.y() - h / 2, w, h)
        self.piece = piece
        self.start(at, new=True)
        self.drag(at)

    def place(self, piece: str) -> list[dict]:
        """The layout with `piece` added where there's room."""
        was, self.piece = (self.piece, self._rects), piece
        self._make_room(piece)
        self._rects = lay.with_button({p: r for p, r in self._rects.items() if p != piece},
                                      piece, self._new_size(piece), self._tile()[0])
        out = self._layout_with(self._rects[piece])
        self.piece, self._rects = was
        return out

    def _new_size(self, piece: str) -> tuple[float, float]:
        """A button that's added is a tile wide."""
        w, h = lay.size_of(piece)
        tile = self._tile()[0]
        return (min(tile, lay.biggest(piece)[0]) if tile >= lay.NARROW else w, h)

    def _make_room(self, piece: str):
        """The first button added to an overlay nobody has laid out: its own line up with it."""
        if piece in lay.EXTRAS and self.ov.look(self.face.view).layout is None:
            self._rects = lay.on_columns(self._rects)

    # ------------------------------------------------------------------ the canvas itself
    def paintEvent(self, e):  # noqa: N802 - Qt
        T, r = theme.T, QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        # (neither the overlay's own colour nor the card's: it stands out from both)
        p.fillPath(path, QColor(theme.mix(T["bg"], T["muted"], 0.2)))
        p.setClipPath(path)
        dot = QColor(T["muted"])
        dot.setAlpha(90)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        for x in range(12, self.width(), 20):
            for y in range(12, self.height(), 20):
                p.drawEllipse(QPointF(x, y), 0.9, 0.9)
        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        focus = self.glass.hasFocus() and self.glass.by_key
        p.setPen(QPen(QColor(T["accent"] if focus else T["border"]), 2 if focus else 1))
        p.drawPath(path)
        p.end()


def undo_key(e) -> int:
    """1 for Ctrl+Z, -1 for Ctrl+Y or Ctrl+Shift+Z, else 0."""
    if not e.modifiers() & Qt.KeyboardModifier.ControlModifier:
        return 0
    back = not e.modifiers() & Qt.KeyboardModifier.ShiftModifier
    return {Qt.Key.Key_Z: 1 if back else -1, Qt.Key.Key_Y: -1}.get(Qt.Key(e.key()), 0)


class Glass(QWidget):
    """Over the overlay on the canvas: takes the mouse and the keys, and draws what's picked,
    its handles and the lines."""

    def __init__(self, canvas: Canvas):
        super().__init__(canvas)
        self.c = canvas
        self.by_key = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(_("Overlay"))
        self.setAccessibleDescription(_("The arrow keys move the piece that's picked, with Ctrl "
                                        "they resize it, and Delete removes it."))

    # ------------------------------------------------------------------ mouse
    def mousePressEvent(self, e):  # noqa: N802 - Qt
        if e.button() != Qt.MouseButton.LeftButton:
            return
        c, at = self.c, e.position()
        edges = c.handle_at(at)
        if not edges and (edges := c.edge_at(at)):
            c.pick("")   # (the overlay's own edge, whatever was picked)
        elif not edges:
            c.pick(c.piece_at(at))
        if c.piece or edges:
            c.start(at, edges)
            self._point(at)

    def mouseMoveEvent(self, e):  # noqa: N802 - Qt
        c, at = self.c, e.position()
        if c._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            if c.piece:   # (never dragged out of sight)
                at = QPointF(min(max(at.x(), 0), self.width()), min(max(at.y(), 0), self.height()))
            c.drag(at, e.modifiers())
        self._point(e.position())

    def mouseReleaseEvent(self, e):  # noqa: N802 - Qt
        if e.button() == Qt.MouseButton.LeftButton:
            self.c.drop()
            self._point(e.position())

    def leaveEvent(self, e):  # noqa: N802 - Qt
        self.c._over = ""
        self.update()

    def _point(self, at: QPointF):
        c = self.c
        held = c._drag is not None
        edges = c._drag["edges"] if c._drag is not None else c.handle_at(at)
        own = "" if held or edges else c.edge_at(at)
        edges = edges or own
        over = c.piece if held else WINDOW if own else c.piece_at(at)
        self.setCursor(CURSORS[edges] if edges else
                       Qt.CursorShape.ClosedHandCursor if held and c.piece else
                       Qt.CursorShape.OpenHandCursor if over else Qt.CursorShape.ArrowCursor)
        if over != c._over:
            c._over = over
            self.update()

    # ------------------------------------------------------------------ keys
    WAYS = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1),
            Qt.Key.Key_Down: (0, 1)}

    def event(self, e):
        if e.type() == QEvent.Type.ShortcutOverride and (
                undo_key(e) or e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Escape)
                and self.c.piece):
            e.accept()   # ours, not a hotkey of the window's
            return True
        return super().event(e)

    def keyPressEvent(self, e):  # noqa: N802 - Qt
        c, key = self.c, Qt.Key(e.key())
        if way := self.WAYS.get(key):
            step = BIG_STEP if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            c.nudge(way[0] * step, way[1] * step,
                    bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier))
        elif way := undo_key(e):
            c.undo.emit(way)
        elif c.piece and key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            c.removed.emit(c.piece)
        elif key == Qt.Key.Key_Escape and c._drag is not None:
            c.cancel()
        elif c.piece and key == Qt.Key.Key_Escape:
            c.pick("")
        else:
            super().keyPressEvent(e)

    def focusInEvent(self, e):  # noqa: N802 - Qt
        super().focusInEvent(e)
        self.by_key = e.reason() in (Qt.FocusReason.TabFocusReason,
                                     Qt.FocusReason.BacktabFocusReason)
        self.c.update()

    def focusOutEvent(self, e):  # noqa: N802 - Qt
        super().focusOutEvent(e)
        self.c.update()

    # ------------------------------------------------------------------ paint
    def _small(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(8)
        f.setBold(True)
        return f

    def _tag_words(self) -> tuple[str, str]:
        now = self.c.numbers()
        size = f"{now['w']} × {now['h']}"
        if "scale" in now:
            return _("Whole overlay"), size + "   " + _("{percent}%", percent=now["scale"])
        return NAMES.get(self.c.piece, ""), size

    def tag(self) -> QRectF:
        """The picked piece's name, size and Remove: always in the same corner, so it's never
        over another piece."""
        name, size = (QFontMetrics(self._small()).horizontalAdvance(t)
                      for t in self._tag_words())
        room = 62 if self.c.piece else 32   # (the overlay itself has no Remove)
        return QRectF(8, 8, min(name + size + room, self.width() - 16), TAG)

    def paintEvent(self, e):  # noqa: N802 - Qt
        c, T = self.c, theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        moving = c._drag is not None and c._drag["moved"]
        if c._over and c._over != c.piece and not moving and c._over in c._rects:
            p.setPen(QPen(QColor(T["accent"]), 1.5))
            p.drawRoundedRect(c._box(c._rects[c._over]).adjusted(-2, -2, 2, 2), 5, 5)
        elif c._over == WINDOW and c.piece and not moving:
            p.setPen(QPen(QColor(T["accent"]), 1.5))
            p.drawRect(c.window_box())
        self._guides(p)
        self._picked(p, c._box(c._rects[c.piece]) if c.piece in c._rects else c.window_box(),
                     moving)
        p.end()

    def _guides(self, p: QPainter):
        c, z = self.c, self.c.face.zoom
        ink = QColor(theme.T["danger_text"])   # (not the accent: that's the piece's own ring)
        under = QPen(QColor(0, 0, 0, 110), 3)
        for upright, at, a, b in c._lines:
            o = c._zero.x() if upright else c._zero.y()
            q = c._zero.y() if upright else c._zero.x()
            s, t0, t1 = round(o + at * z) + 0.5, q + a * z - 10, q + b * z + 10
            line = ((QPointF(s, t0), QPointF(s, t1)) if upright
                    else (QPointF(t0, s), QPointF(t1, s)))
            for pen in (under, QPen(ink, 1.2)):
                p.setPen(pen)
                p.drawLine(*line)
        f = self._small()
        fm = QFontMetrics(f)
        for upright, a, b, at in c._spaces:
            o = c._zero.y() if upright else c._zero.x()
            q = c._zero.x() if upright else c._zero.y()
            s0, s1, across = o + a * z, o + b * z, q + at * z

            def pt(along, side, up=upright):
                return QPointF(side, along) if up else QPointF(along, side)
            for pen in (under, QPen(ink, 1.2)):
                p.setPen(pen)
                p.drawLine(pt(s0, across), pt(s1, across))
                p.drawLine(pt(s0, across - 4), pt(s0, across + 4))
                p.drawLine(pt(s1, across - 4), pt(s1, across + 4))
            text = str(round(b - a))
            w, h = fm.horizontalAdvance(text) + 8, 15
            mid = pt((s0 + s1) / 2, across + (6 + (w if upright else h) / 2))
            pill = QRectF(mid.x() - w / 2, mid.y() - h / 2, w, h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawRoundedRect(pill, 4, 4)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setFont(f)
            p.setPen(QColor(self._on(ink)))
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    @staticmethod
    def _on(ink: QColor) -> str:
        """Words that read on `ink`."""
        return max(("#ffffff", "#000000"), key=lambda col: theme._contrast(col, ink.name()))

    def _picked(self, p: QPainter, r: QRectF, moving: bool):
        c, T = self.c, theme.T
        accent = QColor(T["accent"])
        p.setBrush(Qt.BrushStyle.NoBrush)
        for pen in (QPen(QColor(0, 0, 0, 110), 3.5), QPen(accent, 2)):
            p.setPen(pen)
            p.drawRect(r)
        if not moving:
            for at in c.handles().values():
                box = QRectF(at.x() - HANDLE / 2, at.y() - HANDLE / 2, HANDLE, HANDLE)
                p.setPen(QPen(accent, 1.6))
                p.setBrush(QColor(T["on_accent"]))
                p.drawRoundedRect(box, 2, 2)
        if not c._tagged():
            return
        tag, (name, size) = self.tag(), self._tag_words()
        p.setPen(QPen(QColor(T["border"]), 1))
        p.setBrush(QColor(T["card"]))
        p.drawRoundedRect(tag.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.setBrush(Qt.BrushStyle.NoBrush)
        f = self._small()
        p.setFont(f)
        fm = QFontMetrics(f)
        words = tag.adjusted(10, 0, -32 if c.piece else -10, 0)
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        p.setPen(QColor(T["text_hi"]))
        w = fm.horizontalAdvance(size)
        p.drawText(words, left, fm.elidedText(name, Qt.TextElideMode.ElideRight,
                                              int(words.width() - w - 8)))
        p.setPen(QColor(T["muted"]))
        p.drawText(words, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, size)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt
        return self.c.sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(0, 0)
