"""The in-game overlay's window (`OverlayWindow`, overlay.py has how it works): the
tiles, the page and category buttons, dragging it, fading in and out, following the game's
monitor and painting it in cached layers. `overlay` re-exports it."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    QSizeF,
    QTimer,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QWidget

from soundboard.control.hotkeys import pads, winkeys
from soundboard.i18n import _
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit import lite
from soundboard.sounds.boards import thumbs
from soundboard.features.sounds.overlays.overlaylook import look
from soundboard.features.sounds.overlays.overlaysettings import (
    DRAG_START_PX,
    MONITOR_CURSOR,
    MONITOR_GAME,
    MONITOR_PRIMARY,
    SWITCH_KEYS,
    find_screen,
    key_label,
    pick_screen,
    place,
)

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


class _AnyInput(QObject):
    """Calls `done` on the first click or key press anywhere in the app."""

    def __init__(self, done):
        super().__init__()
        self._done = done

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            QTimer.singleShot(0, self._done)   # not from inside the event's delivery
        return False


class OverlayWindow(QWidget):
    """The HUD itself: frameless, see-through, always on top and never focused. It
    takes clicks (a tile plays, the footer buttons pause / stop), but clicking it
    never activates it, so the game keeps the keyboard."""
    TILE, GAP, PAD, HEAD, FOOT = 120, 8, 14, 30, 64   # square tiles, like the pictures
    BTN_W, BTN_H = 104, 22   # a footer button: both rows, so they line up
    NAME_W = 150, 280     # the preset's name between its arrows: at least, at most
    MARGIN = 36   # from the screen edge

    def __init__(self, ov: Overlay):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.ov = ov
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(_("Onion Board overlay"))
        self.playing: dict = {}
        self._hover: str | None = None     # "slot:N" / "pause" / "stop" under the mouse
        self.setMouseTracking(True)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.finished.connect(self._faded)
        self._styled = False
        self._press: QPoint | None = None     # where a press on an empty part was
        self._grab: QPoint | None = None      # while dragging: that point − window pos
        self._placed_on = None                # the screen present() put it on
        self._cache_key: tuple | None = None  # what the cached layers were drawn from
        self._layers: tuple[QPixmap, QPixmap] | None = None
        self._look: dict[str, str] = {}       # overlaylook.look(), as they were drawn
        self._fit = 1.0      # < 1 when the monitor is too narrow for the size picked

    # ------------------------------------------------------------------ geometry
    def _k(self) -> float:
        return self.ov.scale() / 100 * self._fit

    def _span(self, n: int) -> float:
        return n * self.TILE + (n - 1) * self.GAP

    def _inner_w(self) -> float:
        """The width inside the padding: the tiles', and never narrower than 3 × 3 (the
        footer's buttons need that much; a smaller grid sits in the middle)."""
        return max(self._span(self.ov.grid()[0]), self._span(3))

    def _natural(self) -> QSizeF:
        """The size in painted units (before the scale) for the grid showing."""
        rows = self.ov.grid()[1]
        return QSizeF(2 * self.PAD + self._inner_w(),
                      2 * self.PAD + self.HEAD + self._span(rows) + self.FOOT)

    def sizeHint(self):
        k, n = self._k(), self._natural()
        return QSize(round(n.width() * k), round(n.height() * k))

    def _tile_rect(self, i: int) -> QRectF:
        """Tile `i`, in reading order (top left first)."""
        cols = self.ov.grid()[0]
        left = self.PAD + (self._inner_w() - self._span(cols)) / 2
        step = self.TILE + self.GAP
        return QRectF(left + (i % cols) * step, self.PAD + self.HEAD + (i // cols) * step,
                      self.TILE, self.TILE)

    def _buttons(self) -> dict[str, QRectF]:
        """The footer buttons, in the unscaled coordinates everything is painted in."""
        top = self.sizeHint().height() / self._k() - self.PAD - self.FOOT + 8
        out = {"pause": QRectF(self.PAD, top, self.BTN_W, self.BTN_H),
               "stop": QRectF(self.PAD + self.BTN_W + self.GAP, top, self.BTN_W, self.BTN_H)}
        if not self.ov.has_sounds():   # (the words are there instead)
            out = {}
        # the switches under them, lined up
        for i, name in enumerate(self.ov.switches()):
            out[name] = QRectF(self.PAD + i * (self.BTN_W + self.GAP), top + self.BTN_H + 8,
                               self.BTN_W, self.BTN_H)
        return out

    def _switcher(self) -> dict[str, QRectF]:
        """‹ name › at the top left, once there are presets: the arrows go back and on
        through them, the name goes on too. Its width doesn't follow the name's, so the
        arrows stay under the mouse from one preset to the next."""
        if not self.ov.s.presets:
            return {}
        top, side = self.PAD - 1, self.BTN_H
        lo, hi = self.NAME_W
        w = min(hi, max(lo, self._inner_w() * 0.4))
        return {"preset-back": QRectF(self.PAD, top, side, side),
                "preset-name": QRectF(self.PAD + side + 4, top, w, side),
                "preset": QRectF(self.PAD + side + w + 8, top, side, side)}

    def _hit(self, pos) -> str | None:
        k = self._k()
        pt = QPointF(pos.x() / k, pos.y() / k)
        for name, r in (self._switcher() | self._buttons()).items():
            if r.contains(pt):
                return name
        for i, meta in enumerate(self.ov.tiles()):
            if meta is not None and self._tile_rect(i).contains(pt):
                return f"slot:{i}"
        return None

    def _mic_only(self) -> bool:
        """Muted, but your plain voice still goes out (as the rail says it)."""
        return bool(self.ov.host.engine.mic_only())

    def _all_paused(self) -> bool:
        return bool(self.playing) and all(paused for __, paused in self.playing.values())

    # ------------------------------------------------------------------ mouse
    def mouseMoveEvent(self, e):
        self.ov.keep_preview()
        self.ov._touch()   # the mouse is on it: don't auto-hide from under it
        if self._press is not None and e.buttons() & Qt.MouseButton.LeftButton:
            at = e.globalPosition().toPoint()
            if self._grab is None and (at - self._press).manhattanLength() >= DRAG_START_PX:
                self._grab = self._press - self.pos()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if self._grab is not None:
                self.move(self._clamped(at - self._grab, at))
                self.ov._touch()
            return
        hit = self._hit(e.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit
                           else Qt.CursorShape.OpenHandCursor)
            self.update()

    def _clamped(self, top_left: QPoint, cursor: QPoint) -> QPoint:
        """Keep the whole window on the monitor under the mouse."""
        sc = QGuiApplication.screenAt(cursor) or fit.screen_of(self)
        if sc is None:
            return top_left
        g = sc.geometry()
        return QPoint(min(max(top_left.x(), g.left()), g.left() + g.width() - self.width()),
                      min(max(top_left.y(), g.top()), g.top() + g.height() - self.height()))

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        dragged, self._grab, self._press = self._grab is not None, None, None
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._hover
                       else Qt.CursorShape.OpenHandCursor)
        if dragged:
            geo = self.geometry()
            sc = QGuiApplication.screenAt(geo.center()) or fit.screen_of(self)
            if sc is not None:
                self.ov.dropped(geo, sc, self._placed_on)

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.unsetCursor()
            self.update()

    def mousePressEvent(self, e):
        hit = self._hit(e.position()) if e.button() == Qt.MouseButton.LeftButton else None
        if hit:
            self.ov.click("preset" if hit == "preset-name" else hit)
            self.update()
        elif e.button() == Qt.MouseButton.LeftButton:     # anywhere else grabs it, to move it
            self._press = e.globalPosition().toPoint()

    def _screen(self, follow_game: bool):
        monitor = self.ov.s.monitor
        if monitor == MONITOR_GAME:
            if follow_game and QGuiApplication.platformName() == "windows":
                name, rect = winkeys.foreground_monitor_info()
                sc = pick_screen(QGuiApplication.screens(), name, rect)
                if sc is not None:
                    return sc
            return fit.screen_of(self) if self.isVisible() else QGuiApplication.primaryScreen()
        if monitor == MONITOR_CURSOR:
            return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if monitor != MONITOR_PRIMARY:
            sc = find_screen(QGuiApplication.screens(), monitor)
            if sc is not None:
                return sc
        return QGuiApplication.primaryScreen()   # also when that monitor is unplugged

    def _place(self, follow_game: bool):
        sc = self._screen(follow_game)
        # too big for the monitor (a wide row, a tall grid or a big size on a small
        # screen): smaller tiles, never off the edge
        self._fit = 1.0
        if sc is not None:
            k, n, room = self._k(), self._natural(), sc.availableGeometry()
            # Margins shrink with the tiles, even at high DPI on a short screen.
            self._fit = min(1.0, room.width() / ((n.width() + 2 * self.MARGIN) * k),
                            room.height() / ((n.height() + 2 * self.MARGIN) * k))
        size = self.sizeHint()
        self.resize(size)
        if sc is None:
            return
        self._placed_on = sc
        self.move(place(sc.geometry(), size, self.ov.s, round(self.MARGIN * self._k()),
                        QCursor.pos()))

    # ------------------------------------------------------------------ show / hide
    def present(self, follow_game: bool = True):
        self._place(follow_game)
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
            if not self._styled and QGuiApplication.platformName() == "windows":
                winkeys.make_overlay(int(self.winId()))
                self._styled = True
        if QGuiApplication.platformName() == "windows":
            winkeys.raise_topmost(int(self.winId()))
        self._animate(1.0, 120)
        self.update()

    def dismiss(self):
        if self.isVisible():
            self._animate(0.0, 140)

    def _animate(self, to: float, ms: int):
        self._fade.stop()
        if lite.on():   # (Lite mode: there or gone at once)
            self.setWindowOpacity(to)
            if to == 0.0:
                self.hide()
            return
        self._fade.setDuration(ms)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(to)
        self._fade.start()

    def _faded(self):
        if self._fade.endValue() == 0.0:
            self.hide()

    def set_playing(self, playing: dict):
        """Called ~30x/s while open. Repaints only what changed: a tile whose bar moved
        a pixel or more, or that started, stopped or was paused, and the footer when
        its buttons light up or flip to Resume. A paused sound's bar doesn't move, so it
        costs nothing. (Repainting all of it every tick took ~2 ms a frame.)"""
        if not (playing or self.playing or self.ov.flash):
            if self._static_key() != self._cache_key:
                self.update()   # a switch flipped somewhere else (its hotkey, the app)
            return
        old, self.playing = self.playing, dict(playing)
        if self.ov.flash or self._static_key() != self._cache_key:
            self.update()   # a pick's flash, the footer, a page flip, a sound loaded …
            return
        px = self.TILE * self._k()
        for i, meta in enumerate(self.ov.tiles()):
            if meta is None:
                continue
            was, now = old.get(meta.id), self.playing.get(meta.id)
            if was == now:
                continue
            if was is not None and now is not None and was[1] == now[1] \
                    and abs(was[0] - now[0]) * px < 1:
                self.playing[meta.id] = was   # under a pixel: keep what's drawn
                continue
            self.update(self._scaled(self._tile_rect(i)))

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
                ov.scale(), ov.opacity(), ov.colours(), ov.s.mode, ov.s.keys, ov.page, ov.pages(),
                cfg.category, cfg.category_colors.get(cfg.category), bool(cfg.categories),
                ov.s.preset, (p := ov.preset()) and p["name"], len(ov.s.presets), ov.grid(),
                ov.has_sounds(), tuple(ov.switches().items()), self._mic_only(),
                tuple(T.get(t) for t in self.THEMED),
                tuple(m and (m.id, m.name, m.color, m.id in ov.host.audio, m.image,
                             thumbs.ready(m.image) if m.image else False)
                      for m in ov.tiles()),
                ov.pad.active, tuple(pads.short(ov.pad.tile_button(i))
                                     for i in range(len(ov.tiles()))),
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
        ov, k = self.ov, self._k()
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
        tiles = [(i, self._tile_rect(i), m) for i, m in enumerate(ov.tiles()) if m is not None]
        tiles = [t for t in tiles if dirty.intersects(self._scaled(t[1]))]
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, under)
        p.scale(k, k)
        for __, r, meta in tiles:
            self._tile_bar(p, r, meta)
        p.resetTransform()
        p.drawPixmap(0, 0, over)
        p.scale(k, k)
        for i, r, meta in tiles:
            self._tile_edge(p, r, i, meta, flash == i)
        ov.pad.paint(p)
        p.end()
        if flash is not None and ov.flash is not None:   # (flash is read from it)
            QTimer.singleShot(int((ov.flash[1] - now) * 1000) + 20, self.update)

    def _paint_under(self, p: QPainter, flash: int | None):
        ov, L = self.ov, look(self.ov)
        W, H = self.width() / self._k(), self.height() / self._k()
        panel = QPainterPath()
        panel.addRoundedRect(QRectF(0.5, 0.5, W - 1, H - 1), 14, 14)
        bg = QColor(L["panel"])
        bg.setAlpha(round(255 * ov.opacity() / 100))
        p.fillPath(panel, bg)
        p.setPen(QPen(QColor(L["panel_edge"]), 1))
        p.drawPath(panel)

        f = QFont(self.font())
        f.setPointSizeF(10)
        f.setBold(True)
        ks = ov.keyset
        tiles = ov.tiles()
        n = ov.pages()
        preset = ov.preset()

        # header: which preset (or Follow Sounds), the page, and how to flip
        head = QRectF(self.PAD + 2, self.PAD - 2, W - 2 * self.PAD - 4, self.HEAD - 6)
        at = self._switcher()
        if at:
            self._paint_switcher(p, f, at, _("Follow Sounds") if preset is None
                                 else preset["name"])
            head.setLeft(at["preset"].right() + 10)
        p.setFont(f)
        p.setPen(QColor(L["panel_text"]))
        cat = ov.host.cfg.category if preset is None else ""
        page, tail = _("Page {value} of {n}", value=ov.page + 1, n=n), ""
        if preset is not None:
            title = ""   # (its name is between the arrows)
        elif cat and at:   # less room beside them: the page stays whole, the name is cut
            title, tail = cat, f"  {ov.page + 1}/{n}" if n > 1 else ""
        elif cat:
            title = f"{cat}  ·  {page}" if n > 1 else cat
        else:
            title = page if n > 1 else "" if at else _("Sounds")
        flip = ((pads.name("lb"), pads.name("rb")) if ov.pad.active else
                (key_label(ks["prev"]), key_label(ks["next"])))
        hint = f"{flip[0]}  ‹  ›  {flip[1]}" if n > 1 else ""
        small = QFont(f)
        small.setBold(False)
        small.setPointSizeF(8.5)
        # a long category name ran into the page keys: it's cut with "…" before them
        room = head.width() - (QFontMetrics(small).horizontalAdvance(hint) + 12 if hint else 0)
        col = ov.host.cfg.category_colors.get(cat) if cat else None
        if col:   # the category's colour, as on its tab
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawEllipse(QRectF(head.left(), head.center().y() - 5, 10, 10))
            p.restore()
            head = head.adjusted(16, 0, 0, 0)
            room -= 16
        fm = p.fontMetrics()
        if at and not cat and n > 1 and fm.horizontalAdvance(title) > room:
            title = f"{ov.page + 1}/{n}"   # "Page 2 of 14" doesn't fit in every language
        p.drawText(head, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(title, Qt.TextElideMode.ElideRight,
                                 max(0, int(room - fm.horizontalAdvance(tail)))) + tail)
        f.setBold(False)
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(QColor(L["panel_muted"]))
        if hint:
            p.drawText(head, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, hint)

        # tiles: an empty slot whole, a sound's card (the bar and the rest go on top)
        for i in range(len(tiles)):
            self._tile_under(p, f, self._tile_rect(i), i, tiles[i], flash == i, L)

        # footer: the other keys
        foot = QRectF(self.PAD + 2, H - self.PAD - self.FOOT + 6, W - 2 * self.PAD - 4, 28)
        self._switches(p, f)
        f.setPointSizeF(8.5)
        p.setFont(f)
        p.setPen(QColor(L["panel_muted"]))
        cat_key = ("     " + _("{key}  category", key=key_label(ks["cat"]))
                   if ov.host.cfg.categories and preset is None and not ov.pad.active else "")
        if not ov.has_sounds():
            if preset is not None:
                empty = _("This preset is empty: fill it in Settings → Overlay")
            elif cat:
                empty = _("Nothing in this category")
            else:
                empty = _("No sounds yet: add some in the Sounds tab")
            p.drawText(foot, Qt.AlignmentFlag.AlignCenter,
                       p.fontMetrics().elidedText(empty + cat_key, Qt.TextElideMode.ElideRight,
                                                  int(foot.width())))
        else:
            btns, paused, live = self._buttons(), self._all_paused(), bool(self.playing)
            self._button(p, f, "pause", "play" if paused else "pause",
                         _("Resume") if paused else _("Pause"), key_label(ks["pause"]), live)
            self._button(p, f, "stop", "stop", _("Stop all"), key_label(ks["stop"]), live,
                         short=_("Stop"))
            f.setBold(False)
            f.setPointSizeF(8.5)
            p.setFont(f)
            p.setPen(QColor(L["panel_muted"]))
            left = btns["stop"].right() + 10
            rest = QRectF(left, btns["stop"].top(), W - self.PAD - 2 - left, self.BTN_H)
            close = _("let go to close") if ov.s.mode == "hold" else _("Esc  close")
            if ov.pad.active:
                close = _("{button}  close", button=pads.short(ov.s.pad_close))
                both = _("{button}  play", button=pads.short(ov.s.pad_play)) + "     " + close
                if p.fontMetrics().horizontalAdvance(both) <= rest.width():
                    close = both
            # the other keys, cut with "…" before the close words rather than over them
            room = rest.width() - p.fontMetrics().horizontalAdvance(close) - 12
            p.drawText(rest, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(cat_key.strip(), Qt.TextElideMode.ElideRight,
                                                  max(0, int(room))))
            p.drawText(rest, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, close)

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
        for i, meta in enumerate(self.ov.tiles()):
            if meta is not None:
                self._tile_over(p, f, self._tile_rect(i), i, meta, L)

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
        for name, on in self.ov.switches().items():
            tone = "accent_text" if on else "muted" if name == "voice" else "danger_text"
            full, short = words[name][0 if on else 1]
            self._button(p, f, name, pics[name][0 if on else 1], full,
                         key_label(SWITCH_KEYS[name]), on or name != "voice", tone, short)

    def _button(self, p: QPainter, f: QFont, name: str, icon: str, text: str, key: str,
                live: bool, tone: str = "", short: str = ""):
        """A footer button: icon, name, key. Dimmed while nothing is playing. With a
        `tone` (a theme colour) the icon is the app's, in it. `short`: said instead of
        `text` where that doesn't fit."""
        T = theme.T
        r = self._buttons()[name]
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
        # the icon is drawn, not a glyph: not every font has ⏸ / ⏹
        cx, cy, s = r.left() + 14, r.center().y(), 4.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        if tone:
            side = 14
            k = self._k() * self.devicePixelRatioF()
            pm = icons.pixmap(icon, max(1, round(side * k)), T[tone])
            p.drawPixmap(QRectF(cx - side / 2, cy - side / 2, side, side), pm, QRectF(pm.rect()))
        elif icon == "pause":
            p.drawRect(QRectF(cx - s, cy - s, 3.2, 2 * s))
            p.drawRect(QRectF(cx + s - 3.2, cy - s, 3.2, 2 * s))
        elif icon == "play":
            p.drawPolygon(QPolygonF([QPointF(cx - s + 1, cy - s), QPointF(cx + s + 1, cy),
                                     QPointF(cx - s + 1, cy + s)]))
        else:
            p.drawRoundedRect(QRectF(cx - s, cy - s, 2 * s, 2 * s), 1.5, 1.5)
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

    @staticmethod
    def _path(r: QRectF) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(r, TILE_RADIUS, TILE_RADIUS)
        return path

    def _tile_under(self, p: QPainter, f: QFont, r: QRectF, i: int, meta, flash: bool,
                    L: dict[str, str]):
        path = self._path(r)
        if meta is None:
            p.setPen(QPen(QColor(L["panel_edge"]), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setPen(QColor(L["panel_muted"]))   # faint was unreadable (2.6:1) in some themes
            f.setBold(False)
            f.setPointSizeF(8.5)
            p.setFont(f)
            raw = self.ov.tile_key(i)
            if raw:
                p.drawText(r.adjusted(10, 6, -8, -6), Qt.AlignmentFlag.AlignLeft
                           | Qt.AlignmentFlag.AlignTop, key_label(raw))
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
        meta = self.ov.tiles()[i]
        if meta is None or not meta.image:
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

    @staticmethod
    def _on_pic(meta) -> bool:
        """Is the tile of `meta` drawn on its picture (it has one, and it's been read)?"""
        return bool(meta.image) and thumbs.ready(meta.image) \
            and thumbs.pixmap(meta.image) is not None

    def _tile_over(self, p: QPainter, f: QFont, r: QRectF, i: int, meta,
                   L: dict[str, str]):
        T = theme.T
        # colour strip down the left edge
        p.save()
        p.setClipPath(self._path(r))
        p.fillRect(QRectF(r.left(), r.top(), 4, r.height()), QColor(meta.color))
        p.restore()
        # key badge (a big preset's tiles past nine have none: a click plays them)
        raw = self.ov.tile_key(i)
        f.setBold(True)
        if raw:
            key = key_label(raw)
            f.setPointSizeF(8.5)
            p.setFont(f)
            badge = QRectF(r.left() + 11, r.top() + 7,
                           max(18, p.fontMetrics().horizontalAdvance(key) + 10), 17)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, key)
        if button := pads.short(self.ov.pad.tile_button(i)):   # its gamepad button, top right
            f.setPointSizeF(8.5)
            p.setFont(f)
            room = r.width() - 22 - 40
            button = p.fontMetrics().elidedText(button, Qt.TextElideMode.ElideRight, int(room))
            wide = p.fontMetrics().horizontalAdvance(button) + 10
            badge = QRectF(r.right() - 7 - wide, r.top() + 7, wide, 17)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(T["badge"]))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(T["badge_text"]))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, button)
        # name, along the bottom (the picture shows above it): white with a shadow on a
        # picture, which can be any colour
        ready = meta.id in self.ov.host.audio
        f.setPointSizeF(9.5)
        p.setFont(f)
        box = r.adjusted(11, 28, -8, -8)
        name = meta.name if ready else _("{name} (loading)", name=meta.name)
        if self._on_pic(meta):
            p.setPen(_SHADOW)
            self._name(p, box.translated(1, 1), name)
            p.setPen(_WHITE if ready else _WHITE_DIM)
        else:
            p.setPen(QColor(L["tile_text"] if ready else L["tile_muted"]))
        self._name(p, box, name)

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
