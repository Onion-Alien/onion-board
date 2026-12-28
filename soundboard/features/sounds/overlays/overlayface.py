"""The in-game overlay's picture (`OverlayFace`): where each part goes for the view showing
(what's hidden leaves no gap), and painting it in cached layers. The overlay's window
(overlaywindow.py) is one; Settings' Preview and Edit show others (overlaystage.py)."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, QSizeF, QTimer, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QWidget

from soundboard.control.hotkeys import pads
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.hotkeypick import pretty_key
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.sounds.boards import thumbs
from soundboard.features.sounds.overlays.overlaylayout import (
    EXTRAS, PLACED, TILES, WINDOW, WORDS, around, free_spot, shown, size_of, span)
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlaysettings import SWITCH_KEYS, key_label, place

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

# a sound's name and its "(loading)" on its picture: white with a soft shadow, as on a pad
_SHADOW, _WHITE, _WHITE_DIM = QColor(0, 0, 0, 200), QColor("#ffffff"), QColor(255, 255, 255, 170)
TILE_RADIUS = 9
# a picture is darkened (where 0..1 down the tile, black's alpha) a bit more than a pad's:
# the name sits in the middle of a short tile and is read at a glance over a game. White
# text stays at 4.5:1 or more even on an all-white picture; a little lighter under the mouse.
PIC_SHADE = ((0.0, 125), (0.55, 170), (1.0, 210))
PIC_SHADE_HOVER = ((0.0, 100), (0.55, 150), (1.0, 205))


class OverlayFace(QWidget):
    """The overlay as `view` shows it: laid out by itself, or by the view's own layout
    (`_layout`) once a piece of it was moved."""
    TILE, GAP, PAD, HEAD, FOOT = 120, 8, 14, 30, 64   # square tiles, like the pictures
    EDGE = 2              # instead of PAD with no background: the tiles' outlines need it
    ROW = 30              # one of the footer's two rows, gone when nothing in it shows
    BTN_W, BTN_H = 104, 22   # a footer button: both rows, so they line up
    NAME_W = 150, 280     # the preset's name between its arrows: at least, at most
    MARGIN = 36   # from the screen edge
    view = ""

    def __init__(self, ov: Overlay, *args):
        super().__init__(*args)
        self.ov = ov
        self.playing: dict = {}
        self._hover: str | None = None     # "slot:N" / "pause" / "stop" under the mouse
        self._cache_key: tuple | None = None  # what the cached layers were drawn from
        self._layers: tuple[QPixmap, QPixmap] | None = None
        self._look: dict[str, str] = {}       # overlaylook.look(), as they were drawn
        self._fit = 1.0      # < 1 when the monitor is too narrow for the size picked

    # ------------------------------------------------------------------ what shows
    def _on(self, part: str) -> bool:
        return part not in self.ov.look(self.view).hidden

    def _sounds(self) -> list:
        return self.ov.tiles()

    def _tiles(self) -> list:
        return self._sounds() if self._on(TILES) else []

    def _grid(self) -> tuple[int, int]:
        return self.ov.grid()

    def _key(self, i: int) -> str | None:
        return self.ov.tile_key(i)

    def _has_sounds(self) -> bool:
        return self.ov.has_sounds()

    def _ready(self, meta) -> bool:
        return meta.id in self.ov.host.audio

    def _switches_on(self) -> dict[str, bool]:
        return {name: on for name, on in self.ov.switches().items() if self._on(name)}

    def _by_pad(self) -> bool:
        """Opened with a gamepad: its buttons are the ones to say, and there's an outline."""
        return False

    def _pad_key(self, i: int) -> str:
        """Tile `i`'s own gamepad button, as it's written ("" = none)."""
        return pads.short(self.ov.pad.tile_button(i)) if self._on("badges") else ""

    def _category_there(self) -> bool:
        return bool(self.ov.host.cfg.categories and self.ov.preset() is None
                    and self._on("category"))

    def _category_hint(self) -> str:
        ov = self.ov
        if not self._category_there() or self._by_pad():   # (no button does it)
            return ""
        return _("{key}  category", key=key_label(ov.keyset["cat"]))

    def _header(self) -> tuple[str, str, str, str]:
        """The header's words: (the category, the title, the page after it, the keys that
        flip pages), "" for what's hidden or not there."""
        ov, n = self.ov, self.ov.pages()
        ks, page = ov.keyset, _("Page {value} of {n}", value=ov.page + 1, n=n)
        flip = ((pads.name("lb"), pads.name("rb")) if self._by_pad() else
                (key_label(ks["prev"]), key_label(ks["next"])))
        hint = (f"{flip[0]}  ‹  ›  {flip[1]}"
                if n > 1 and self._on("flip") else "")
        if ov.preset() is not None or not self._on("page"):   # (its name is by the arrows)
            return "", "", "", hint
        cat = ov.host.cfg.category
        if cat and self._switcher_on():   # less room: the page stays whole, the name is cut
            return cat, cat, f"  {ov.page + 1}/{n}" if n > 1 else "", hint
        if cat:
            return cat, f"{cat}  ·  {page}" if n > 1 else cat, "", hint
        return "", page if n > 1 else "" if ov.s.presets else _("Sounds"), "", hint

    # ------------------------------------------------------------------ a layout of its own
    def _layout(self) -> list[dict] | None:
        return self.ov.look(self.view).layout

    def _there(self, part: str) -> bool:
        """Is there anything for `part` to show right now?"""
        ov = self.ov
        if part == "switcher":
            return bool(ov.s.presets)
        if part == "page":
            return any(self._header()[:3])
        if part in ("flip", "do:prevpage", "do:nextpage"):
            return ov.pages() > 1
        if part == "category":
            return self._category_there()
        return part not in ("live", "mic", "voice") or part in self.ov.switches()

    def _placed(self) -> dict[str, QRectF] | None:
        """Where each piece that shows is, with a layout, and the overlay's own box if it has
        one: a piece that turned up since it was made (a first preset's name) goes under the
        rest."""
        layout = self._layout()
        if layout is None:
            return None
        __, __, cols, rows = self._shape()
        at = shown(layout, cols, rows)
        out = {part: r for part, r in at.items()
               if part != WINDOW and self._on(part) and self._there(part)
               and not r.isEmpty()}
        for part in PLACED:
            if part not in at and self._on(part) and self._there(part):
                out[part] = free_spot(list(out.values()), at[TILES], *size_of(part))
        if WINDOW in at and self._on("background"):   # (nothing to see of it without one)
            out[WINDOW] = at[WINDOW]
        return out

    def _boxes(self) -> dict[str, QRectF] | None:
        """`_placed`, where they are painted."""
        at = self._placed()
        if at is None:
            return None
        box, pad = around(at.values()), self._pad()
        return {part: r.translated(pad - box.x(), pad - box.y()) for part, r in at.items()
                if part != WINDOW}

    def pieces(self) -> dict[str, QRectF]:
        """Each piece that shows and where it's painted, a layout or not: what's moved."""
        if (at := self._boxes()) is not None:
            return at
        out: dict[str, QRectF] = {}
        if tiles := self._tile_rects():
            left, top, cols, rows = self._shape()
            if cols and rows:
                first = tiles[top * self._grid()[0] + left]
                out[TILES] = QRectF(first.x(), first.y(), self._span(cols), self._span(rows))
        if at := self._switcher():
            out["switcher"] = at["preset-back"].united(at["preset"])
        f = self._title_font()
        head, title, title_w, hint, small = self._header_at(f)
        w = QFontMetrics(small).horizontalAdvance(hint) + 4 if hint else 0
        if hint:
            out["flip"] = QRectF(head.right() - w, head.top(), w, head.height())
        if title.strip():   # all the room there is: the next category's name may be longer
            dot = 16 if self._dot() else 0
            end = max(head.right() - (w + self.GAP if w else 0), head.left() + title_w + 2)
            out["page"] = QRectF(head.left() - dot, head.top(), end - head.left() + dot,
                                 head.height())
        out |= self._buttons()
        for part, (r, side, text) in self._footer_words(small).items():
            w = min(r.width(), QFontMetrics(small).horizontalAdvance(text) + 4)
            out[part] = QRectF(r.right() - w if side == Qt.AlignmentFlag.AlignRight
                               else r.left(), r.top(), w, r.height())
        return out

    def tile_size(self) -> tuple[float, float]:
        t = next((d for d in self._layout() or () if d["id"] == TILES), None)
        return (t["w"], t["h"]) if t else (self.TILE, self.TILE)

    # ------------------------------------------------------------------ geometry
    def _k(self) -> float:
        return self.ov.scale(self.view) / 100 * self._fit

    def _whole(self) -> bool:
        """Nothing is hidden."""
        return not self.ov.look(self.view).hidden

    def _pad(self) -> float:
        return self.PAD if self._on("background") else self.EDGE

    def _switcher_on(self) -> bool:
        return bool(self.ov.s.presets) and self._on("switcher")

    def _head(self) -> float:
        """The header's height: 0 once nothing in it shows."""
        if self._whole() or self._switcher_on() or any(self._header()):
            return self.HEAD
        return 0

    def _rows(self) -> tuple[bool, bool]:
        """Which of the footer's rows show: pause, stop and the keys (or why there's
        nothing to play), then the switches."""
        first = (not self._has_sounds() or self._on("pause") or self._on("stop")
                 or self._on("close") or self._category_there())
        return first, bool(self._switches_on())

    def _foot(self) -> float:
        first, second = self._rows()
        if self._whole() or (first and second):
            return self.FOOT
        return self.FOOT - self.ROW if first or second else 0

    def _shape(self) -> tuple[int, int, int, int]:
        """The part of the grid that shows: (first column, first row, columns, rows). With
        empty tiles hidden, the rows and columns round the sounds with nothing in them go.
        (Not with more pages: it would change size from one to the next.)"""
        cols, rows = self._grid()
        if not self._on(TILES):
            return 0, 0, 0, 0
        if self._on("empty") or self.ov.pages() > 1:
            return 0, 0, cols, rows
        used = [divmod(i, cols) for i, m in enumerate(self._tiles()) if m is not None]
        if not used:
            return 0, 0, 0, 0
        top, left = min(y for y, __ in used), min(x for __, x in used)
        return (left, top, max(x for __, x in used) - left + 1,
                max(y for y, __ in used) - top + 1)

    def _span(self, n: int) -> float:
        return span(n, self.TILE)

    def _inner_w(self) -> float:
        """The width inside the padding: the tiles', and never narrower than what's above
        and under them needs, 3 × 3 when it's all there (a smaller grid sits in the
        middle)."""
        full, cols = self._span(3), self._span(self._shape()[2])
        if self._whole():
            return max(cols, full)
        first, __ = self._rows()
        if any(self._header()) or first and (not self._has_sounds() or self._on("close")
                                             or self._category_hint()):
            return max(cols, full)
        buttons = sum(self._on(b) for b in ("pause", "stop"))
        n = len(self._switches_on())
        return max(cols, 2 * self.BTN_H + 8 + self.NAME_W[0] if self._switcher_on() else 0,
                   max(buttons, n) * (self.BTN_W + self.GAP) - self.GAP)

    def _natural(self) -> QSizeF:
        """The size in painted units (before the scale) for the grid showing."""
        pad = 2 * self._pad()
        if (at := self._placed()) is not None:
            box = around(at.values())
            return QSizeF(max(box.width(), 8) + pad, max(box.height(), 8) + pad)
        return QSizeF(pad + self._inner_w(),
                      pad + self._head() + self._span(self._shape()[3]) + self._foot())

    def sizeHint(self):
        k, n = self._k(), self._natural()
        return QSize(round(n.width() * k), round(n.height() * k))

    def placed(self, sc, cursor=None) -> QRect:
        """Where the view goes on the monitor `sc`, setting `_fit`: too big for it (a wide
        row, a tall grid or a big size on a small screen) means smaller tiles, never off
        the edge."""
        self._fit = 1.0
        k, n, room = self._k(), self._natural(), sc.availableGeometry()
        # Margins shrink with the tiles, even at high DPI on a short screen.
        self._fit = min(1.0, room.width() / ((n.width() + 2 * self.MARGIN) * k),
                        room.height() / ((n.height() + 2 * self.MARGIN) * k))
        k *= self._fit
        size = QSize(round(n.width() * k), round(n.height() * k))
        return QRect(place(sc.geometry(), size, self.ov.look(self.view),
                           round(self.MARGIN * k), cursor or QCursor.pos()), size)

    def _tile_rects(self) -> list[QRectF]:
        """Every tile, in reading order (top left first)."""
        left, top, cols, __ = self._shape()
        if not self._on(TILES):
            return []
        if (at := self._boxes()) is not None:
            box, (w, h), wide = at.get(TILES, QRectF()), self.tile_size(), self._grid()[0]
            return [QRectF(box.x() + (i % wide - left) * (w + self.GAP),
                           box.y() + (i // wide - top) * (h + self.GAP), w, h)
                    for i in range(len(self._tiles()))]
        x0 = self._pad() + (self._inner_w() - self._span(cols)) / 2
        y0, step, wide = self._pad() + self._head(), self.TILE + self.GAP, self._grid()[0]
        return [QRectF(x0 + (i % wide - left) * step, y0 + (i // wide - top) * step,
                       self.TILE, self.TILE) for i in range(len(self._tiles()))]

    def _tile_rect(self, i: int) -> QRectF:
        return self._tile_rects()[i]

    def _foot_top(self) -> float:
        return self._drawn().height() - self._pad() - self._foot() + 8

    def _drawn(self) -> QSizeF:
        """`_natural()`, after the rounding to whole pixels: what the edges line up with."""
        k, size = self._k(), self.sizeHint()
        return QSizeF(size.width() / k, size.height() / k)

    def _buttons(self) -> dict[str, QRectF]:
        """The footer buttons, in the unscaled coordinates everything is painted in."""
        if (at := self._boxes()) is not None:
            return {part: r for part, r in at.items()
                    if part not in (TILES, "switcher", *WORDS)}
        top, pad, out = self._foot_top(), self._pad(), {}
        if self._has_sounds():   # (the words are there instead)
            for name in ("pause", "stop"):
                if self._on(name):
                    out[name] = QRectF(pad + len(out) * (self.BTN_W + self.GAP), top,
                                       self.BTN_W, self.BTN_H)
        if self._rows()[0]:
            top += self.ROW
        # the switches under them, in line with them
        for i, name in enumerate(self._switches_on()):
            out[name] = QRectF(pad + i * (self.BTN_W + self.GAP), top, self.BTN_W,
                               self.BTN_H)
        return out

    def _switcher(self) -> dict[str, QRectF]:
        """‹ name › at the top left, once there are presets: the arrows go back and on
        through them, the name goes on too. Its width doesn't follow the name's, so the
        arrows stay under the mouse from one preset to the next."""
        if not self._switcher_on():
            return {}
        if (at := self._boxes()) is not None:
            if (r := at.get("switcher")) is None:
                return {}
            side = min(r.height(), r.width() / 4)
            return {"preset-back": QRectF(r.x(), r.y(), side, r.height()),
                    "preset-name": r.adjusted(side + 4, 0, -side - 4, 0),
                    "preset": QRectF(r.right() - side, r.y(), side, r.height())}
        pad, side = self._pad(), self.BTN_H
        top = max(1, pad - 1)
        lo, hi = self.NAME_W
        w = min(hi, max(lo, self._inner_w() * 0.4))
        return {"preset-back": QRectF(pad, top, side, side),
                "preset-name": QRectF(pad + side + 4, top, w, side),
                "preset": QRectF(pad + side + w + 8, top, side, side)}

    def _hit(self, pos) -> str | None:
        k = self._k()
        pt = QPointF(pos.x() / k, pos.y() / k)
        for name, r in (self._switcher() | self._buttons()).items():
            if r.contains(pt):
                return name
        for i, (meta, r) in enumerate(zip(self._tiles(), self._tile_rects())):
            if meta is not None and r.contains(pt):
                return f"slot:{i}"
        return None

    def _mic_only(self) -> bool:
        """Muted, but your plain voice still goes out (as the rail says it)."""
        return bool(self.ov.host.engine.mic_only())

    def _all_paused(self) -> bool:
        return bool(self.playing) and all(paused for __, paused in self.playing.values())

    def _scaled(self, r: QRectF) -> QRect:
        """A rect in painted (unscaled) units → widget pixels, with room for the border."""
        k = self._k()
        return QRectF(r.left() * k, r.top() * k, r.width() * k,
                      r.height() * k).toAlignedRect().adjusted(-2, -2, 2, 2)

    # ------------------------------------------------------------------ paint
    # The parts that don't move are drawn once into two cached layers: `under` (panel,
    # header, footer, tile cards) and `over` (each tile's strip, key and name). A
    # paint just stacks under → progress bars → over → tile borders.
    THEMED = ("bg", "border", "text_hi", "muted", "card", "card_hi", "accent", "badge",
              "badge_text", "danger_text", "accent_text")

    def _flash(self) -> int | None:
        ov = self.ov
        return ov.flash[0] if ov.flash and ov.flash[1] > time.monotonic() else None

    def _static_key(self) -> tuple:
        """Everything the cached layers are drawn from."""
        ov = self.ov
        cfg, T = ov.host.cfg, theme.T
        return (self.width(), self.height(), self.devicePixelRatioF(), self.font().key(),
                self.view, tuple(ov.look(self.view).hidden), self._fit,
                tuple((part, r.getRect()) for part, r in (self._placed() or {}).items()),
                tuple(self._extra_look(part) for part in self._buttons() if part in EXTRAS),
                ov.scale(self.view), ov.opacity(self.view), ov.colours(),
                ov.s.mode, ov.s.keys, ov.page, ov.pages(), cfg.category,
                cfg.category_colors.get(cfg.category), bool(cfg.categories),
                ov.s.preset, (p := ov.preset()) and p["name"], len(ov.s.presets), self._grid(),
                self._has_sounds(), tuple(ov.switches().items()), self._mic_only(),
                tuple(T.get(t) for t in self.THEMED),
                tuple(m and (m.id, m.name, m.color, self._ready(m), m.image,
                             thumbs.ready(m.image) if m.image else False)
                      for m in self._tiles()),
                tuple(map(ov.number, self._tiles())),
                self._by_pad(), tuple(map(self._pad_key, range(len(self._tiles())))),
                (ov.s.pad_play, ov.s.pad_close, pads.playstation),
                self._hover, self._flash(), bool(self.playing), self._all_paused())

    def _layer(self, draw) -> QPixmap:
        dpr = self.devicePixelRatioF()
        pm = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self._k(), self._k())
        draw(p)
        p.end()
        return pm

    def paintEvent(self, e):
        ov, k, free = self.ov, self._k(), self._layout() is not None
        now = time.monotonic()
        flash = self._flash()
        if flash is None:
            ov.flash = None   # over: set_playing needn't repaint for it any more
        key = self._static_key()
        if key != self._cache_key:
            self._layers = (self._layer(lambda p: self._paint_under(p, flash)),
                            self._layer(self._paint_over))
            self._cache_key, self._look = key, look(ov)
        assert self._layers is not None   # made above on the first paint (no key yet)
        under, over = self._layers
        dirty = e.rect()
        tiles = [(i, r, m) for i, (r, m) in enumerate(zip(self._tile_rects(), self._tiles()))
                 if m is not None]
        tiles = [t for t in tiles if dirty.intersects(self._scaled(t[1]))]
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, under)
        p.scale(k, k)
        for i, r, meta in tiles:
            self._tile_bar(p, r, meta)
            if free:   # (buttons can lie over the tiles: under those then)
                self._tile_edge(p, r, i, meta, flash == i)
        p.resetTransform()
        p.drawPixmap(0, 0, over)
        p.scale(k, k)
        for i, r, meta in tiles if not free else ():
            self._tile_edge(p, r, i, meta, flash == i)
        if self._by_pad():
            ov.pad.paint(p)
        p.end()
        if flash is not None and ov.flash is not None:   # (flash is read from it)
            QTimer.singleShot(int((ov.flash[1] - now) * 1000) + 20, self.update)

    def _paint_under(self, p: QPainter, flash: int | None):
        ov, L = self.ov, look(self.ov)
        W, H = self.width() / self._k(), self.height() / self._k()
        if self._on("background"):
            panel = QPainterPath()
            panel.addRoundedRect(QRectF(0.5, 0.5, W - 1, H - 1), 14, 14)
            bg = QColor(L["panel"])
            bg.setAlpha(round(255 * ov.opacity(self.view) / 100))
            p.fillPath(panel, bg)
            p.setPen(QPen(QColor(L["panel_edge"]), 1))
            p.drawPath(panel)

        f = self._title_font()
        if self._layout() is not None:   # its buttons and words go on top (_paint_over)
            for i, (r, meta) in enumerate(zip(self._tile_rects(), self._tiles())):
                if meta is not None or self._on("empty"):
                    self._tile_under(p, f, r, i, meta, flash == i, L)
            return
        preset = ov.preset()

        # header: which preset (or Follow Sounds), the page, and how to flip
        at = self._switcher()
        if at:
            self._paint_switcher(p, f, at, _("Follow Sounds") if preset is None
                                 else preset["name"])
        head, title, title_w, hint, small = self._header_at(f)
        if col := self._dot():   # as on its tab
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawEllipse(QRectF(head.left() - 16, head.center().y() - 5, 10, 10))
            p.restore()
        p.setFont(f)
        self._words(p, head, Qt.AlignmentFlag.AlignLeft, title, L["panel_text"])
        p.setFont(small)
        self._words(p, head, Qt.AlignmentFlag.AlignRight, hint, L["panel_muted"])

        # tiles: an empty slot whole, a sound's card (the bar and the rest go on top)
        for i, (r, meta) in enumerate(zip(self._tile_rects(), self._tiles())):
            if meta is not None or self._on("empty"):
                self._tile_under(p, f, r, i, meta, flash == i, L)

        # footer: the other keys
        self._switches(p, f)
        f.setBold(False)
        f.setPointSizeF(8.5)
        p.setFont(f)
        if not self._has_sounds():
            cat_key = "     " + hint if (hint := self._category_hint()) else ""
            foot = QRectF(self._pad() + 2, self._foot_top() - 2, W - 2 * self._pad() - 4, 28)
            self._words(p, foot, Qt.AlignmentFlag.AlignHCenter,
                        p.fontMetrics().elidedText(self._why_empty() + cat_key,
                                                   Qt.TextElideMode.ElideRight,
                                                   int(foot.width())), L["panel_muted"])
            return
        self._pause_stop(p, f)
        p.setFont(small)
        for r, flag, text in self._footer_words(small).values():
            self._words(p, r, flag, text, L["panel_muted"])

    def _title_font(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(10)
        f.setBold(True)
        return f

    def _dot(self) -> str:
        """The category's colour, for the dot before its name ("" = no dot)."""
        cat = self._header()[0]
        return self.ov.host.cfg.category_colors.get(cat, "") if cat else ""

    def _why_empty(self) -> str:
        if self.ov.preset() is not None:
            return _("This preset is empty: fill it in the overlay editor")
        if self.ov.host.cfg.category:
            return _("Nothing in this category")
        return _("No sounds yet: add some in the Sounds tab")

    def _header_at(self, f: QFont) -> tuple[QRectF, str, float, str, QFont]:
        """(where the header's words go, the title cut to fit, how wide it is, the keys on
        its right, their font)."""
        cat, title, tail, hint = self._header()
        pad, n = self._pad(), self.ov.pages()
        head = QRectF(pad + 2, max(0, pad - 2), self._drawn().width() - 2 * pad - 4,
                      self.HEAD - 6)
        at = self._switcher()
        if at:
            head.setLeft(at["preset"].right() + 10)
        small = QFont(f)
        small.setBold(False)
        small.setPointSizeF(8.5)
        # a long category name ran into the page keys: it's cut with "…" before them
        room = head.width() - (QFontMetrics(small).horizontalAdvance(hint) + 12 if hint else 0)
        if cat and self.ov.host.cfg.category_colors.get(cat):   # its dot goes before it
            head.setLeft(head.left() + 16)
            room -= 16
        fm = QFontMetrics(f)
        if at and title and not cat and n > 1 and fm.horizontalAdvance(title) > room:
            title = f"{self.ov.page + 1}/{n}"   # "Page 2 of 14" doesn't fit in every language
        title = fm.elidedText(title, Qt.TextElideMode.ElideRight,
                              max(0, int(room - fm.horizontalAdvance(tail)))) + tail
        return head, title, fm.horizontalAdvance(title), hint, small

    def _footer_words(self, small: QFont) -> dict[str, tuple]:
        """The keys written beside pause and stop: part -> (where, which side, the words)."""
        out: dict[str, tuple] = {}
        if not self._has_sounds():
            return out
        btns, fm = self._buttons(), QFontMetrics(small)
        rights = [btns[b].right() + 10 for b in ("pause", "stop") if b in btns]
        left = max(rights, default=self._pad() + 2)
        rest = QRectF(left, self._foot_top(), self._drawn().width() - self._pad() - 2 - left,
                      self.BTN_H)
        close = ""
        if self._on("close"):
            close = self._close_words(rest.width(), fm)
            out["close"] = rest, Qt.AlignmentFlag.AlignRight, close
        # the other key, cut with "…" before the close words rather than over them
        if hint := self._category_hint():
            room = rest.width() - (fm.horizontalAdvance(close) + 12 if close else 0)
            out["category"] = rest, Qt.AlignmentFlag.AlignLeft, fm.elidedText(
                hint, Qt.TextElideMode.ElideRight, max(0, int(room)))
        return out

    def _words(self, p: QPainter, r: QRectF, side: Qt.AlignmentFlag, text: str, ink: str):
        """Words on the background, or white with a shadow straight over the game."""
        flags = side | Qt.AlignmentFlag.AlignVCenter
        if not self._on("background"):
            p.setPen(_SHADOW)
            p.drawText(r.translated(1, 1), flags, text)
            p.setPen(_WHITE)
        else:
            p.setPen(QColor(ink))
        p.drawText(r, flags, text)

    def _paint_switcher(self, p: QPainter, f: QFont, at: dict[str, QRectF], name: str):
        """‹ name ›: small buttons in the theme's colours, like the footer's."""
        T = theme.T
        for part, r in at.items():
            hover = self._hover == part
            path = QPainterPath()
            path.addRoundedRect(r, 7, 7)
            card = QColor(T["card_hi"] if hover else T["card"])
            card.setAlpha(240)
            p.fillPath(path, card)
            p.setPen(QPen(QColor(T["accent"] if hover else T["border"]), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setPen(QPen(QColor(T["text_hi"]), 1.6))
            if part == "preset-name":
                small = QFont(f)
                small.setBold(False)
                small.setPointSizeF(8.5)
                fm, key = QFontMetrics(small), key_label(self.ov.keyset["preset"])
                w = fm.horizontalAdvance(key) + 10
                cap = QRectF(r.right() - 5 - w, r.center().y() - fm.height() / 2 - 1, w,
                             fm.height() + 2)
                p.setFont(f)
                room = r.adjusted(8, 0, -w - 10, 0)
                p.drawText(room, Qt.AlignmentFlag.AlignCenter,
                           p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight,
                                                      int(room.width())))
                p.setPen(Qt.PenStyle.NoPen)   # its key, as on the footer's buttons
                p.setBrush(QColor(T["badge"]))
                p.drawRoundedRect(cap, 4, 4)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setFont(small)
                p.setPen(QColor(T["badge_text"]))
                p.drawText(cap, Qt.AlignmentFlag.AlignCenter, key)
            else:   # a drawn chevron: every font's is a different size
                c, d = r.center(), 2.2 if part == "preset" else -2.2
                p.drawPolyline(QPolygonF([QPointF(c.x() - d, c.y() - 4.4),
                                          QPointF(c.x() + d, c.y()),
                                          QPointF(c.x() - d, c.y() + 4.4)]))

    def _paint_over(self, p: QPainter):
        f, L = QFont(self.font()), look(self.ov)
        for i, (r, meta) in enumerate(zip(self._tile_rects(), self._tiles())):
            if meta is not None:
                self._tile_over(p, f, r, i, meta, L)
        if self._layout() is not None:
            self._paint_pieces(p, L)

    # ---- the pieces of a layout: any size, so what's in them grows with them
    def _paint_pieces(self, p: QPainter, L: dict[str, str]):
        ov, f, at = self.ov, self._title_font(), self._boxes() or {}
        if not self._has_sounds() and TILES in at:   # why there's nothing on the tiles
            small = QFont(f)
            small.setBold(False)
            small.setPointSizeF(8.5)
            p.setFont(small)
            p.setPen(QColor(L["panel_muted"]))
            p.drawText(at[TILES].adjusted(8, 8, -8, -8), Qt.AlignmentFlag.AlignCenter
                       | Qt.TextFlag.TextWordWrap, self._why_empty())
        if switcher := self._switcher():
            r = at["switcher"]
            s = min(r.height() / self.BTN_H, r.width() / 150)
            p.save()
            p.translate(r.topLeft())
            p.scale(s, s)
            preset = ov.preset()
            self._paint_switcher(
                p, QFont(f), {k: QRectF((b.x() - r.x()) / s, (b.y() - r.y()) / s,
                                        b.width() / s, b.height() / s)
                              for k, b in switcher.items()},
                _("Follow Sounds") if preset is None else preset["name"])
            p.restore()
        for part in WORDS:
            if part in at:
                self._word_piece(p, part, at[part], L)
        self._switches(p, QFont(f))
        self._pause_stop(p, QFont(f))
        for part in at:
            if part in EXTRAS:
                icon, text, key, on = self._extra_look(part)
                self._button(p, QFont(f), part, icon, text, key, True,
                             "accent_text" if on else "text_hi")

    def _extra_look(self, part: str) -> tuple[str, str, str, bool]:
        """An added button's icon, words, hotkey, and whether what it switches is on."""
        icon, text, __, attr = EXTRAS[part]
        host = self.ov.host
        key = pretty_key(getattr(host.cfg, attr, "") or "") if attr else ""
        clean = getattr(host, "clean_mic", None) if part == "do:clean" else None
        return icon, text, key, bool(clean is not None and clean.ok and clean.is_on())

    def _word_piece(self, p: QPainter, part: str, r: QRectF, L: dict[str, str]):
        """A piece that's only words, as big as fit in `r`."""
        s = min(max(r.height() / self.BTN_H, 0.7), 3.0)
        cat, title, tail, hint = self._header()
        text = {"page": title + tail, "flip": hint, "category": self._category_hint(),
                "close": ""}[part]
        f = self._title_font()
        if part != "page":
            f.setBold(False)
            f.setPointSizeF(8.5)
        if part == "close":
            text = self._close_words(r.width() / s, QFontMetrics(f))
        p.save()
        p.translate(r.topLeft())
        p.scale(s, s)
        p.setFont(f)
        box = QRectF(0, 0, r.width() / s, r.height() / s)
        if part == "page" and (col := self._dot()):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawEllipse(QRectF(0, box.center().y() - 5, 10, 10))
            p.setBrush(Qt.BrushStyle.NoBrush)
            box.setLeft(16)
        self._words(p, box, Qt.AlignmentFlag.AlignLeft if part == "page"
                    else Qt.AlignmentFlag.AlignHCenter,
                    p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight,
                                               int(box.width()) + 1),
                    L["panel_text"] if part == "page" else L["panel_muted"])
        p.restore()

    def _close_words(self, room: float, fm: QFontMetrics) -> str:
        """How to close it; with a gamepad how to play too, if there's room."""
        if self._by_pad():
            s = self.ov.s
            close = _("{button}  close", button=pads.short(s.pad_close))
            both = _("{button}  play", button=pads.short(s.pad_play)) + "     " + close
            return both if fm.horizontalAdvance(both) <= room else close
        return _("let go to close") if self.ov.s.mode == "hold" else _("Esc  close")

    def _pause_stop(self, p: QPainter, f: QFont):
        paused, live, ks = self._all_paused(), bool(self.playing), self.ov.keyset
        at = self._buttons()
        if "pause" in at:
            self._button(p, f, "pause", "play" if paused else "pause",
                         _("Resume") if paused else _("Pause"), key_label(ks["pause"]), live)
        if "stop" in at:
            self._button(p, f, "stop", "stop", _("Stop all"), key_label(ks["stop"]), live,
                         short=_("Stop"))

    def _switches(self, p: QPainter, f: QFont):
        """Live, the mic and the voices: lit while on, struck through on red while others
        don't hear it (a voice that's off is only off). Each has a shorter word for the
        languages where the full one doesn't fit (cut, "Mikrofon ztl…" hid the state)."""
        words = {"live": ((_("Live"), _("On")),
                          (_("Mic only"), _("Mic")) if self._mic_only()
                          else (_("Muted"), _("Off"))),
                 "mic": ((_("Mic on"), _("On")), (_("Mic muted"), _("Muted"))),
                 "voice": ((_("Voice on"), _("On")), (_("Voice off"), _("Off")))}
        pics = {"live": ("live", "live_off"), "mic": ("mic", "mic_off"),
                "voice": ("voice", "voice")}
        at = self._buttons()
        for name, on in self._switches_on().items():
            if name not in at:
                continue
            tone = "accent_text" if on else "muted" if name == "voice" else "danger_text"
            full, short = words[name][0 if on else 1]
            self._button(p, f, name, pics[name][0 if on else 1], full,
                         key_label(SWITCH_KEYS[name]), on or name != "voice", tone, short)

    def _button(self, p: QPainter, f: QFont, name: str, icon: str, text: str, key: str,
                live: bool, tone: str = "", short: str = ""):
        """A footer button: icon, name, key. Dimmed while nothing is playing. With a
        `tone` (a theme colour) the icon is the app's, in it. `short`: said instead of
        `text` where that doesn't fit. Resized, what's in it grows along; a square one has
        its name under the icon, and one too small for a name only the icon."""
        T = theme.T
        r = self._buttons()[name]
        s = 1.0
        if self._layout() is not None:
            tall, wide = r.height(), r.width()
            stacked = tall >= 40 and wide < 2.4 * tall
            if stacked:
                s = min(tall, wide * 0.8) / 46
            else:
                s = min(tall / self.BTN_H, max(1.0, wide / 84), 2.2)
            if stacked or wide < 62 * s:
                self._square_button(p, f, r, name, icon, text, key, live, tone, short,
                                    s if stacked else 0)
                return
            if name in EXTRAS and len(key) > 3:   # (Ctrl+Shift+F9 left no room for the name)
                key = ""
            if s != 1.0:
                p.save()
                p.translate(r.topLeft())
                p.scale(s, s)
                r = QRectF(0, 0, wide / s, tall / s)
        hover = self._hover == name
        path = QPainterPath()
        path.addRoundedRect(r, 7, 7)
        card = QColor(T["card_hi"] if hover else T["card"])
        card.setAlpha(240)
        p.fillPath(path, card)
        p.setPen(QPen(QColor(T["accent"] if hover else T["border"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        ink = QColor(T["text_hi"] if live else T["muted"])
        cy = r.center().y()
        self._glyph(p, icon, QPointF(r.left() + 14, cy), 14, ink, tone, s)
        body = r.adjusted(26, 0, -8, 0)
        f.setBold(True)
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(ink)
        room = body.width() - (p.fontMetrics().horizontalAdvance(key) + 14 if key else 0)
        if short and p.fontMetrics().horizontalAdvance(text) > room:
            text = short
        p.drawText(body, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(room)))
        if key:   # the key on a little keycap, like a pad's hotkey badge
            f.setBold(False)
            p.setFont(f)
            fm = p.fontMetrics()
            w = fm.horizontalAdvance(key) + 10
            cap = QRectF(body.right() - w, cy - fm.height() / 2 - 1, w, fm.height() + 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(cap, 4, 4)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(cap, Qt.AlignmentFlag.AlignCenter, key)
        if s != 1.0:
            p.restore()

    def _glyph(self, p: QPainter, icon: str, c: QPointF, side: float, ink: QColor, tone: str,
               scaled: float = 1.0):
        """A button's icon round `c`. Pause, play and stop are drawn, not glyphs: not every
        font has ⏸ / ⏹. `scaled`: the painter's own scale, for a sharp picture."""
        cx, cy, s = c.x(), c.y(), 4.5 * side / 14
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        if tone:
            k = self._k() * self.devicePixelRatioF() * scaled
            pm = icons.pixmap(icon, max(1, round(side * k)), theme.T[tone])
            p.drawPixmap(QRectF(cx - side / 2, cy - side / 2, side, side), pm, QRectF(pm.rect()))
        elif icon == "pause":
            bar = 3.2 * side / 14
            p.drawRect(QRectF(cx - s, cy - s, bar, 2 * s))
            p.drawRect(QRectF(cx + s - bar, cy - s, bar, 2 * s))
        elif icon == "play":
            p.drawPolygon(QPolygonF([QPointF(cx - s + 1, cy - s), QPointF(cx + s + 1, cy),
                                     QPointF(cx - s + 1, cy + s)]))
        else:
            p.drawRoundedRect(QRectF(cx - s, cy - s, 2 * s, 2 * s), 1.5, 1.5)

    def _square_button(self, p: QPainter, f: QFont, r: QRectF, name: str, icon: str, text: str,
                       key: str, live: bool, tone: str, short: str, s: float):
        """A button with its icon over its name (`s`: how big), or only the icon (0)."""
        T, hover = theme.T, self._hover == name
        path = QPainterPath()
        corner = min(12.0, max(6.0, min(r.width(), r.height()) * 0.16))
        path.addRoundedRect(r, corner, corner)
        card = QColor(T["card_hi"] if hover else T["card"])
        card.setAlpha(240)
        p.fillPath(path, card)
        p.setPen(QPen(QColor(T["accent"] if hover else T["border"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        ink = QColor(T["text_hi"] if live else T["muted"])
        if not s:
            self._glyph(p, icon, r.center(), min(r.width(), r.height()) * 0.62, ink, tone)
            return
        p.save()
        p.translate(r.topLeft())
        p.scale(s, s)
        box = QRectF(0, 0, r.width() / s, r.height() / s)
        f.setBold(True)
        f.setPointSizeF(8)
        fm = QFontMetrics(f)
        words = text if fm.horizontalAdvance(text) <= box.width() - 6 or not short else short
        # on two lines when that's what it takes, and there's room
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        lines = 1 if fm.horizontalAdvance(words) <= box.width() - 6 else 2
        side = 18.0 if lines == 1 else 15.0
        high = side + 4 + lines * fm.height()
        if high > box.height() - 4 and lines == 2:
            lines, high = 1, 18.0 + 4 + fm.height()
            side = 18.0
        top = (box.height() - high) / 2
        self._glyph(p, icon, QPointF(box.center().x(), top + side / 2), side, ink, tone, s)
        p.setFont(f)
        p.setPen(ink)
        room = QRectF(3, top + side + 4, box.width() - 6, lines * fm.height() + 1)
        if lines == 1:
            words = fm.elidedText(words, Qt.TextElideMode.ElideRight, int(room.width()) + 1)
            p.drawText(room, flags, words)
        else:
            p.drawText(room, flags | Qt.TextFlag.TextWordWrap, words)
        if key and len(key) <= 3 and box.width() >= 44:
            f.setBold(False)
            f.setPointSizeF(6.5)
            p.setFont(f)
            km = p.fontMetrics()
            w = km.horizontalAdvance(key) + 7
            cap = QRectF(box.width() - w - 3, 3, w, km.height() + 1)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(cap, 3, 3)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(cap, Qt.AlignmentFlag.AlignCenter, key)
        p.restore()

    @staticmethod
    def _path(r: QRectF) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(r, TILE_RADIUS, TILE_RADIUS)
        return path

    def _tile_under(self, p: QPainter, f: QFont, r: QRectF, i: int, meta, flash: bool,
                    L: dict[str, str]):
        path = self._path(r)
        if meta is None:
            bare = not self._on("background")   # its outline, straight over the game
            p.setPen(QPen(_WHITE_DIM if bare else QColor(L["panel_edge"]), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            raw = self._key(i)
            if raw and self._on("badges"):   # (faint was unreadable, 2.6:1, in some themes)
                f.setBold(False)
                f.setPointSizeF(8.5)
                p.setFont(f)
                self._words(p, QRectF(r.left() + 10, r.top() + 6, r.width() - 18,
                                      p.fontMetrics().height()),
                            Qt.AlignmentFlag.AlignLeft, key_label(raw), L["panel_muted"])
            return
        card = QColor(L["tile_hi"] if flash else L["tile"])
        card.setAlpha(240)
        p.fillPath(path, card)
        pic = self._picture(r, i, flash)
        if pic is not None:   # already the tile's size, shade and corners: a plain copy
            p.drawPixmap(r, pic, QRectF(pic.rect()))

    def _picture(self, r: QRectF, i: int, lit: bool) -> QPixmap | None:
        """The sound's picture cropped to fill tile `i` (rect `r`, painted units) in real
        pixels, darkened like a pad's so the name reads on it; None for no picture, a
        missing file, or while it's being read (thumbs repaints the window then, and
        _static_key sees it's in). Cached by thumbs.fitted, so a paint is a copy."""
        meta = self._tiles()[i]
        if meta is None or not meta.image or not self._on("pictures"):
            return None
        scale = self._k() * self.devicePixelRatioF()
        lit = lit or self._hover == f"slot:{i}"
        return thumbs.fitted(meta.image, round(r.width() * scale), round(r.height() * scale),
                             self.devicePixelRatioF(), PIC_SHADE_HOVER if lit else PIC_SHADE,
                             TILE_RADIUS * self._k(), waiter=self)

    def _tile_bar(self, p: QPainter, r: QRectF, meta):
        """How far the sound has got, over the card and under its name."""
        prog, paused = self.playing.get(meta.id, (None, False))
        if prog is None:
            return
        fill = QColor(meta.color)
        fill.setAlpha(45 if paused else 85)
        p.save()
        p.setClipPath(self._path(r))
        p.fillRect(QRectF(r.left(), r.top(), r.width() * max(prog, 0.02), r.height()), fill)
        if self._on_pic(meta):   # the wash is hard to see on a picture: a line along the bottom
            line = QColor(meta.color)
            line.setAlpha(140 if paused else 255)
            p.fillRect(QRectF(r.left(), r.bottom() - 3, r.width() * max(prog, 0.02), 3), line)
        p.restore()

    def _on_pic(self, meta) -> bool:
        """Is the tile of `meta` drawn on its picture (it has one, and it's been read)?"""
        return bool(meta.image) and self._on("pictures") and thumbs.ready(meta.image) \
            and thumbs.pixmap(meta.image) is not None

    def _tile_over(self, p: QPainter, f: QFont, r: QRectF, i: int, meta,
                   L: dict[str, str]):
        T = theme.T
        # colour strip down the left edge
        if self._on("bars"):
            p.save()
            p.setClipPath(self._path(r))
            p.fillRect(QRectF(r.left(), r.top(), 4, r.height()), QColor(meta.color))
            p.restore()
        # key badge (a big preset's tiles past nine have none: a click plays them)
        raw = self._key(i)
        f.setBold(True)
        if raw and self._on("badges"):
            key = key_label(raw)
            f.setPointSizeF(8.5)
            p.setFont(f)
            badge = self._badge(r, key, f)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, key)
        if button := self._pad_key(i):   # its gamepad button, top right
            f.setPointSizeF(8.5)
            p.setFont(f)
            left = self._badge(r, key_label(raw), f).right() + 4 if raw else r.left() + 7
            button = p.fontMetrics().elidedText(button, Qt.TextElideMode.ElideRight,
                                                max(0, int(r.right() - 17 - left)))
            if button and button != "…":
                wide = p.fontMetrics().horizontalAdvance(button) + 10
                badge = QRectF(r.right() - 7 - wide, r.top() + 7, wide, 17)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T["badge"]))
                p.drawRoundedRect(badge, 5, 5)
                p.setPen(QColor(T["badge_text"]))
                p.drawText(badge, Qt.AlignmentFlag.AlignCenter, button)
        elif (n := self.ov.number(meta)) and self._on("badges"):   # its number, same place
            f.setPointSizeF(8.5)
            p.setFont(f)
            wide = p.fontMetrics().horizontalAdvance(f"#{n}") + 2
            left = self._badge(r, key_label(raw), f).right() + 4 if raw else r.left() + 7
            if r.right() - 9 - wide >= left:
                box = QRectF(r.right() - 9 - wide, r.top() + 7, wide, 17)
                if self._on_pic(meta):
                    p.setPen(_SHADOW)
                    p.drawText(box.translated(1, 1), Qt.AlignmentFlag.AlignCenter, f"#{n}")
                p.setPen(_WHITE if self._on_pic(meta) else QColor(L["tile_text"]))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, f"#{n}")
        if not self._on("names"):
            return
        # name, along the bottom (the picture shows above it): white with a shadow on a
        # picture, which can be any colour
        ready = self._ready(meta)
        big = min(max(min(r.width(), r.height()) / self.TILE, 0.8), 2.2)   # (1 unless resized)
        f.setPointSizeF(9.5 * big)
        p.setFont(f)
        box = r.adjusted(11 * big, 28 * big, -8 * big, -8 * big)
        name = meta.name if ready else _("{name} (loading)", name=meta.name)
        if self._on_pic(meta):
            p.setPen(_SHADOW)
            self._name(p, box.translated(1, 1), name)
            p.setPen(_WHITE if ready else _WHITE_DIM)
        else:
            p.setPen(QColor(L["tile_text"] if ready else L["tile_muted"]))
        self._name(p, box, name)

    @staticmethod
    def _badge(r: QRectF, key: str, f: QFont) -> QRectF:
        """The key's badge on the tile at `r`, in font `f`."""
        return QRectF(r.left() + 11, r.top() + 7,
                      max(18, QFontMetrics(f).horizontalAdvance(key) + 10), 17)

    @staticmethod
    def _name(p: QPainter, box: QRectF, text: str):
        """As many whole lines as fit (two at most), the last one cut with "…" (a third
        line showed only its top half), sitting on the bottom of `box`."""
        fm = QFontMetrics(p.font())
        raw = text.encode("utf-16-le", "replace")   # Qt counts in UTF-16 (an emoji is two)
        lay = QTextLayout(text, p.font())
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        lay.setTextOption(opt)
        lay.beginLayout()
        starts = []
        while (line := lay.createLine()).isValid():
            line.setLineWidth(box.width())
            starts.append(line.textStart())
        lay.endLayout()
        rows = max(1, min(2, int(box.height() // fm.lineSpacing())))
        top = box.bottom() - min(rows, len(starts)) * fm.lineSpacing()
        for i, at in enumerate(starts[:rows]):
            last = i == rows - 1 and len(starts) > rows
            end = starts[i + 1] if i + 1 < len(starts) and not last else len(raw) // 2
            words = raw[at * 2:end * 2].decode("utf-16-le", "replace").rstrip()
            if last:
                words = fm.elidedText(words, Qt.TextElideMode.ElideRight, int(box.width()))
            p.drawText(QRectF(box.left(), top + i * fm.lineSpacing(), box.width(),
                              fm.lineSpacing()),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, words)

    def _tile_edge(self, p: QPainter, r: QRectF, i: int, meta, flash: bool):
        T = theme.T
        prog, paused = self.playing.get(meta.id, (None, False))
        if flash:
            p.setPen(QPen(QColor(T["text_hi"]), 2.2))
        elif self._hover == f"slot:{i}":
            p.setPen(QPen(QColor(T["accent"]), 1.6))
        elif prog is not None:
            ink = QColor(meta.color)
            if paused:   # paused: the same line, faded
                ink.setAlpha(110)
            p.setPen(QPen(ink, 2))
        else:
            p.setPen(QPen(QColor(self._look["tile_edge"]), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self._path(r))
