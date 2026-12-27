"""The board: the grid that lays out the pads, and dropped files."""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal)
from PySide6.QtGui import (QColor, QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QMainWindow, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.sounds import paths
from soundboard.style.palettes import ensure
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.sounds.library import IMPORT_EXTS
from soundboard.ui.bun.alive.bunnywidget import BunnyWidget
from soundboard.i18n import _
from soundboard.win import winpath
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.layout.focuschain import next_in_focus, previous_in_focus
from soundboard.ui.kit.layout.layouts import (take_out, widgets_of)
from soundboard.ui.kit.padlook import EDGE
from soundboard.ui.kit.pad import (LIST_ROW_H, LIST_ROW_W, MINI_PAD_MIN_W, PAD_MIME, PAD_RADIUS,
                                   PAD_SHRINK, Pad, SLIM_PAD_H, pad_height)


PAD_GAP = 8      # between two pads: 12 between their cards (padlook.EDGE each side)
HINT_H = 40      # the drop hint under the pads: one quiet line
EMPTY_FOOT = 4   # px under an empty board's drop box
# an empty board's Bun moves this long, then holds still until a sound, a drag or a
# click (drawing him every frame was most of the app's CPU on an empty board)
BUN_REST_S = 30.0


class PadGrid(QWidget):
    reorder = Signal(str, int)   # sound id, new index
    files_dropped = Signal(list)
    image_dropped = Signal(str, str)   # sound id, picture file dropped on its pad
    laid_out = Signal()   # after each relayout: slack() may have changed
    # an empty board's two ways to its first sound (most new players have no sound
    # files yet: dropping one was the only way shown)
    get_sounds = Signal()   # Get free sounds: the Free sound packs page
    add_files = Signal()    # Add sound files: the file picker
    HOW_TO = DROP_HINT = _("Drop sound files here")
    NO_MATCH = _("No sounds match the search\nor this category")
    DROP_HINT_HEIGHT = 110

    def __init__(self):
        super().__init__()
        self.pads: list[Pad] = []
        self.background_image = ""
        self.background_opacity = 0
        self.background_pad_height = 0
        self.pad_w = 150         # the size picked (Pad size); narrower only when it won't fit
        self.two_up = False      # the mini player: two smaller pads a row rather than one
        self.slim = False        # a tiny mini player: one-line rows instead of cards
        self.listed = False      # the list view (Sounds tab): one-line rows in columns
        self.row_size = "medium"   # ...and how big those rows are (LIST_ROW_H)
        self.grid = QGridLayout(self)
        self.grid.setSpacing(PAD_GAP)
        self.grid.setContentsMargins(0, 4, 0, 4)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)   # see event()
        # no sounds yet: Bun waits (sadly) above the how-to, and cheers up when
        # files are dragged over
        self.empty = QWidget()
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(0, 24, 0, EMPTY_FOOT)   # (_fit_empty: less on a short board)
        ev.setSpacing(12)
        self.bun = BunnyWidget(
            height=130, pad=16, sad=0.9,
            lines=(_("add a sound?"), _("pleeease?"), _("it's so quiet…"),
                   _("drop one on me!"), _("just one sound?"), _("I'm bored…")),
            hope_lines=(_("yes! drop it!"), _("ooh, for me?!")),
            joy_lines=(_("yay!!"), _("↑ Add sounds!"), _("hehe!")), pong=True, naps=True,
            dances=True, rest_after_s=BUN_REST_S)
        ev.addWidget(self.bun, 0, Qt.AlignmentFlag.AlignHCenter)
        # the drop box (drawn round it in paintEvent): its words, and on a board with
        # no sounds at all the two buttons that add one without a file to hand
        self.empty_box = QWidget()
        self.empty_box.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # (its words alone: DROP_HINT_HEIGHT; with the buttons, as tall as they need)
        self.empty_box.setMinimumHeight(self.DROP_HINT_HEIGHT)
        # its own height, not the room left on the page (a tall gap opened inside)
        self.empty_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        bv = QVBoxLayout(self.empty_box)
        bv.setContentsMargins(12, 10, 12, 14)
        bv.setSpacing(6)
        bv.addStretch(1)
        self.empty_text = QLabel(self.HOW_TO)
        # short lines: fits the mini player
        self.empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_text.setWordWrap(True)   # and wraps rather than losing both ends
        self.empty_text.setObjectName("empty")
        self.empty_text.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.empty_text.setStyleSheet("padding:0 12px; background:transparent;")
        bv.addWidget(self.empty_text)
        self.offer = QWidget()   # Get free sounds, Add sound files
        self.offer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        ov = QHBoxLayout(self.offer)
        ov.setContentsMargins(0, 4, 0, 0)
        ov.setSpacing(8)
        ov.addStretch(1)
        self.btn_get = QPushButton(_("Get free sounds"))
        self.btn_get.setObjectName("primary")
        self.btn_get.setToolTip(_("Ready-made sound packs: memes, gaming, TV and more. "
                                  "Add one in a click"))
        icons.set_icon(self.btn_get, "download", "on_accent")
        self.btn_get.clicked.connect(self.get_sounds)
        self.btn_files = QPushButton(_("Add sound files"))
        self.btn_files.setToolTip(_("Pick sound files on this PC"))
        icons.set_icon(self.btn_files, "music")
        self.btn_files.clicked.connect(self.add_files)
        # (centred, never stretched across: a narrow board stacks them, _fit_empty)
        ov.addWidget(self.btn_get, 0, Qt.AlignmentFlag.AlignHCenter)
        ov.addWidget(self.btn_files, 0, Qt.AlignmentFlag.AlignHCenter)
        ov.addStretch(1)
        bv.addWidget(self.offer)
        bv.addStretch(1)
        self.offer.hide()   # (relayout: a board with no sounds only)
        # Free sound packs can be reached (Offline mode: netcontrol.packs_reachable)
        self.can_get: Callable[[], bool] = lambda: True
        ev.addWidget(self.empty_box)
        self._cols = 0
        self._n_shown = 0        # pads in the grid now (drop_area)
        self._shape = None       # (columns, pad width) last laid out
        self._slack = 0          # pixels right of a full row (slack())
        self._shown: tuple[Pad, ...] | None = None   # board order, after filtering
        self._slots: dict[Pad, tuple[int, int]] = {}   # grid insertion order: row, column
        self.tab_after: QWidget | None = None   # the control Tab goes to the pads from
        self._held = None   # an edge being dragged: did a resize wait? (hold)

    def set_background(self, image: str, opacity: int):
        opacity = min(100, max(0, opacity))
        if (image, opacity) != (self.background_image, self.background_opacity):
            self.background_image, self.background_opacity = image, opacity
            self.update()

    def background_rect(self, size: QSize) -> QRectF:
        view = self.parentWidget()
        area = QRectF(0, -self.y(), self.width(),
                      view.height() if view else self.height())
        if size.isEmpty() or area.width() <= 0 or area.height() <= 0:
            return QRectF()
        return area

    def minimumSizeHint(self):
        # never wider than the scroll area around it: the pads fit themselves to its
        # width (relayout), so a narrower window can't leave them stuck wider than it
        # is, with a sideways scroll bar and the rest out of sight
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return QSize(0, super().sizeHint().height())

    def set_pads(self, pads, layout: bool = True):
        """The pads, in order. `layout`: lay them out now (False: the caller filters
        them next, and that lays them out)."""
        keep = set(pads)   # (one gone from the list is taken out of the grid by _place)
        self._slots = {p: at for p, at in self._slots.items() if p in keep}
        self.pads = pads
        self._shape = self._shown = None
        if layout:
            self.relayout(force=True)

    def set_pad_width(self, w: int):
        self.pad_w = w
        self.relayout(force=True)

    def set_two_up(self, on: bool):
        if on != self.two_up:
            self.two_up = on
            self.relayout(force=True)

    def set_slim(self, on: bool):
        if on != self.slim:
            self.slim = on
            self._spacing()
            self.relayout(force=True)

    def set_listed(self, on: bool):
        if on != self.listed:
            self.listed = on
            self._spacing()
            self.relayout(force=True)

    def set_row_size(self, size: str):
        if size in LIST_ROW_H and size != self.row_size:
            self.row_size = size
            if self.listed:
                self.relayout(force=True)

    def _spacing(self):
        self.grid.setSpacing(4 if self.slim else 6 if self.listed else PAD_GAP)

    def rows(self) -> bool:
        """Pads drawn as one-line rows: the list view, or a tiny mini player."""
        return self.slim or self.listed

    def pad_h(self, w: int) -> int:
        return self.background_pad_height or self.natural_pad_h(w)

    def natural_pad_h(self, w: int) -> int:
        # as tall as the picked size while a row only stretches or squeezes them (the
        # height followed the width: each row losing a pad as the window narrowed
        # jolted every row below); only pads squeezed past that (a narrow window, the
        # mini player) get shorter
        if self.slim:
            return SLIM_PAD_H
        if self.listed:
            return LIST_ROW_H[self.row_size]
        return pad_height(min(self.pad_w + 2 * EDGE, round(w / PAD_SHRINK)))

    def fit_width(self, room: int, slim: bool | None = None) -> tuple[int, int]:
        """(columns, pad width) for `room` pixels: the picked size, but never wider than
        the room, and two a row in the mini player while they'd still be a usable size.
        Slim rows take the whole width, one a row."""
        if self.slim if slim is None else slim:
            return 1, max(1, room)
        if self.listed and slim is None:   # the mini player's rows take the whole width
            if self.two_up:
                return 1, max(1, room)
            sp = 6
            cols = max(1, (room + sp) // (LIST_ROW_W[self.row_size] + sp))
            return cols, max(1, (room - sp * (cols - 1)) // cols)
        sp = PAD_GAP
        w = max(1, min(self.pad_w + 2 * EDGE, room))
        if self.two_up and (room + sp) // (w + sp) < 2 and room - sp >= 2 * MINI_PAD_MIN_W:
            w = (room - sp) // 2
        # the picked size is roughly what they get: the pads stretch so the row ends at
        # the edge (a fixed size left a strip as wide as most of a pad on the right),
        # or take one more a row when that hardly shrinks them
        cols = max(1, (room + sp) // (w + sp))
        if (room - sp * cols) // (cols + 1) >= w * PAD_SHRINK:
            cols += 1
        return cols, max(1, (room - sp * (cols - 1)) // cols)

    def slack(self) -> int:
        """Pixels left over right of a full row (the width rarely splits evenly)."""
        return self._slack if self.pads else 0

    def row_height(self) -> int:
        """One row of pads as they're laid out now, margins included (0 with none)."""
        m = self.grid.contentsMargins()
        if not self.pads or self._shape is None:
            return 0
        return self.pad_h(self._shape[1]) + m.top() + m.bottom()

    def _page_width(self) -> int:
        """The width the pads and the drop box have: the scroll bar's room is kept free
        whether it shows or not, so short and scrolling categories get the same columns.
        The mini player (two_up) still gets every pixel of its narrow viewport."""
        width = self.width()
        view = self.parentWidget()
        area = view.parentWidget() if view is not None else None
        if isinstance(area, QScrollArea) and not self.two_up:
            width = min(width, area.maximumViewportSize().width()
                        - area.verticalScrollBar().sizeHint().width())
        return width

    def _page_left(self) -> int:
        """Where that width starts: the kept room is past its end, so on the left when
        the page is mirrored (Arabic)."""
        return max(0, self.width() - self._page_width()) if self.isRightToLeft() else 0

    def relayout(self, force=False):
        m = self.grid.contentsMargins()
        room = self._page_width() - m.left() - m.right()
        cols, w = self.fit_width(room)
        self._slack = max(0, room - cols * w - self.grid.horizontalSpacing() * (cols - 1))
        self.laid_out.emit()
        if (cols, w) == self._shape and not force:
            return
        self._shape = (cols, w)
        # the grid switched off while the pads move: each show() / addWidget() into a
        # live layout laid the whole grid out again (85-145 ms clearing a search with
        # 600 pads); once at the end instead
        self.grid.setEnabled(False)
        try:
            self._place(cols, w, force)
            self._cols = cols
        finally:
            self.grid.setEnabled(True)
            self.grid.activate()
            # Moving children only repaints the strips they expose. The drop hint
            # also moves (or disappears), including background below every pad:
            # repaint it with the completed layout so its old border/text is erased.
            self.update()

    def _place(self, cols: int, w: int, force: bool):
        previous = self._shown
        # Filter edits force a layout. Dragging the edge only changes geometry:
        # a search with six hits in a thousand sounds only resizes six cards.
        shown = (tuple(p for p in self.pads if not p.property("filtered"))
                 if force or previous is None else previous)
        h = self.pad_h(w)
        for p in shown:
            if p.width() != w or p.height() != h:
                p.setFixedSize(w, h)
        self._n_shown = len(shown)
        same_order = shown == previous
        if shown and same_order and cols == self._cols:
            return   # the same pads in the same columns: only their size changed
        self._shown = shown
        if not shown and same_order and not force:
            return   # resizeEvent fits the empty board
        want = {p: (i // cols, i % cols) for i, p in enumerate(shown)}
        # only the pads that move are taken out and put back, and only the ones whose
        # filter changed are shown or hidden: a category click redid all of them, even
        # the hundreds out of sight
        slots, grid = self._slots, self.grid
        # read once: taking from the end leaves the items before it where they were
        # Pads are appended to slots in the same order as addWidget. A resize or
        # filter can reuse that order instead of asking indexOf for every child.
        # After set_pads the caller may have removed widgets from their parent.
        at = list(slots) if previous and len(slots) == grid.count() else widgets_of(grid)
        for i in reversed(range(len(at))):   # from the end: each take is cheap
            it = at[i]
            pad = it if isinstance(it, Pad) else None
            # (Bun's never wanted)
            if pad is None or pad not in want or slots.get(pad) != want[pad]:
                take_out(grid, i)
                if pad is not None:
                    slots.pop(pad, None)
        if not shown:
            # every pad filtered out showed nothing at all: Bun says why instead
            for p in self.pads:
                p.hide()
            self.empty_text.setText(self.NO_MATCH if self.pads else self.HOW_TO)
            self.show_offer()
            # across the whole width, however wide that is now (a fixed width here kept
            # the grid as wide as the window once was: a shrunk window showed nothing),
            # halfway down the page rather than stuck to its top
            grid.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.empty, 0, 0)
            self.empty.show()
            self._fit_empty()
            return
        grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.empty.hide()
        self.empty_text.setText(self.HOW_TO)
        for p, at in want.items():
            if p not in slots:
                # into the grid first: a new pad has no parent yet, and showing it then
                # flashed it up on the desktop as a little window of its own
                grid.addWidget(p, *at)
                slots[p] = at
        if same_order:
            return   # a different number of columns changes neither visibility nor Tab order
        for p in self.pads:
            if p in want:
                if p.isHidden():
                    p.show()
            elif not p.isHidden():
                p.hide()
        # Tab order: the pads right after `tab_after`, in the order they're shown. A pad
        # put in the grid goes to the end of the window's focus chain, past the player bar
        prev: QWidget = self.tab_after or self
        for p in shown:
            QWidget.setTabOrder(prev, p)
            prev = p

    def show_offer(self):
        """The empty board's buttons: only with no sounds at all (a search that hides
        them all isn't a way in), and Get free sounds only while packs can be had."""
        empty = not self.pads
        self.btn_get.setVisible(empty and self.can_get())
        self.offer.setVisible(empty)

    def _fit_empty(self):
        """The empty board in the room it has: its buttons side by side only where both
        fit, and Bun only where he leaves the drop box and its buttons in sight (a short
        window, 800x600, had them below the fold)."""
        if self.empty.isHidden():
            return
        row = self.offer.layout()
        if isinstance(row, QHBoxLayout):
            box, g = self.empty_box.layout(), self.grid.contentsMargins()
            bm = box.contentsMargins() if box is not None else self.empty_box.contentsMargins()
            room = (self.width() - g.left() - g.right() - bm.left() - bm.right())
            shown = [b for b in (self.btn_get, self.btn_files) if not b.isHidden()]
            need = sum(b.sizeHint().width() for b in shown) + row.spacing() * (len(shown) - 1)
            row.setDirection(QHBoxLayout.Direction.LeftToRight if need <= room
                             else QHBoxLayout.Direction.TopToBottom)
        view, ev = self.parentWidget(), self.empty.layout()
        if view is None or not isinstance(ev, QVBoxLayout):
            return
        g, box = self.grid.contentsMargins(), self.empty_box.layout()
        content = box.sizeHint().height() if box is not None else 0
        bun = self.bun.sizeHint().height()
        # roomy; snug (no gap above Bun); the box only as tall as its words and
        # buttons, not the drop box under the pads' height; then without Bun
        for top, gap, with_bun, full in ((24, 12, True, True), (0, 2, True, True),
                                         (0, 2, True, False), (24, 12, False, True)):
            h = max(content, self.DROP_HINT_HEIGHT) if full else content
            if not with_bun or g.top() + g.bottom() + top + EMPTY_FOOT + gap + bun + h \
                    <= view.height():
                break
        self.empty_box.setMinimumHeight(self.DROP_HINT_HEIGHT if full else 0)
        left = self._page_left()
        ev.setContentsMargins(left, top, max(0, self.width() - self._page_width() - left),
                              EMPTY_FOOT)
        ev.setSpacing(gap)
        self.bun.setVisible(with_bun)

    def eventFilter(self, obj, e):
        # the scroll area's view resized (taller or shorter, the same width: no
        # resizeEvent of ours): the empty board fits itself again
        if e.type() == QEvent.Type.Resize and obj is self.parentWidget():
            self._fit_empty()
        return False

    def tab_out(self, forward: bool) -> bool:
        """Tab (Shift+Tab) on a pad: focus the first control after (before) the pads."""
        tab = Qt.FocusPolicy.TabFocus.value
        w = self.window().focusWidget() or self
        for _i in range(5000):   # (the chain is a ring: never round it twice)
            w = next_in_focus(w) if forward else previous_in_focus(w)
            if w is None:
                return False
            if (w is not self and not self.isAncestorOf(w) and w.focusProxy() is None
                    and w.focusPolicy().value & tab == tab and w.isVisible() and w.isEnabled()):
                w.setFocus(Qt.FocusReason.TabFocusReason if forward
                           else Qt.FocusReason.BacktabFocusReason)
                return True
        return False

    def event(self, e):
        done = super().event(e)
        if e.type() in (QEvent.Type.Polish, QEvent.Type.StyleChange, QEvent.Type.ParentChange):
            # opaque: it paints the page colour behind itself (paintEvent), so a scroll
            # copies what's on screen and only the strip that came into view is drawn.
            # See-through, every pad in view was painted again on each wheel step. Qt
            # clears the flag when the scroll area adopts it and on each restyle (a
            # theme change), so it's set again after those
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        if e.type() == QEvent.Type.ParentChange:   # (only then: never while it's freed)
            try:   # (a Qt override never raises; the grid may be being freed)
                view = self.parentWidget()
                if view is not None:
                    view.installEventFilter(self)   # (eventFilter: its height)
            except RuntimeError:
                pass
        return done

    def paintEvent(self, e):
        # the same colour the page behind it shows; read on each paint, so a theme
        # change (theme.apply repaints every widget) follows
        p = QPainter(self)
        # no snap_to_pixels until the background is down: it's opaque (nothing is
        # cleared first), and the half-pixel nudge left a one-pixel strip of the old
        # picture at the edge of each repaint, lines behind the cards at 125 %
        # the window's faint glow, fixed to the pads (so a scroll can still copy
        # what's on screen): it lines up with the window at the top of the board
        win, view = self.window(), self.parentWidget()
        root = win.centralWidget() if isinstance(win, QMainWindow) else None
        if root is not None and view is not None:
            at = view.mapTo(root, QPoint(0, 0))
            theme.paint_window_bg(p, e.rect(), QPointF(-at.x(), -at.y()),
                                  root.width(), root.height())
        else:
            p.fillRect(e.rect(), QColor(theme.T["bg"]))
        if self.background_image and self.background_opacity:
            pm = thumbs.pixmap(self.background_image, waiter=self)
            if pm is not None and not pm.isNull():
                # Stretch the whole thumbnail across the visible board, with breathing
                # room beside the scrollbar. Keep it fixed while the cards scroll.
                target = self.background_rect(pm.size())
                clip = QPainterPath()
                clip.addRoundedRect(target, PAD_RADIUS, PAD_RADIUS)
                p.save()
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setClipPath(clip)
                p.setOpacity(self.background_opacity / 100)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawPixmap(target, pm, QRectF(pm.rect()))
                p.restore()
        snap_to_pixels(p)
        drop = self.drop_area()
        if drop is not None and drop.intersects(QRectF(e.rect())):
            # the empty room under the pads says what it's for, quietly
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self._n_shown:
                self._paint_hint(p, drop)
            else:
                p.setPen(QPen(QColor(theme.T["border"]), 1.4))
                # Keep the instructions together without reducing the actual drop target.
                width = max(560, self.offer.sizeHint().width() + 48)
                inset = max(0, (drop.width() - width) / 2)
                p.drawRoundedRect(drop.adjusted(inset, 0, -inset, 0), PAD_RADIUS, PAD_RADIUS)

    def _paint_hint(self, p: QPainter, room: QRectF):
        ink = ensure(QColor(theme.T["muted"]).name(), (QColor(theme.T["bg"]).name(),))
        size, gap = 18, 12
        fm = p.fontMetrics()
        words = fm.elidedText(self.DROP_HINT, Qt.TextElideMode.ElideRight,
                              max(1, int(room.width()) - size - gap))
        wide = size + gap + fm.horizontalAdvance(words)
        x, y = round(room.center().x() - wide / 2), room.center().y()
        rtl = self.isRightToLeft()
        dpr = self.devicePixelRatioF()
        pm = icons.pixmap("download", round(size * dpr), ink)
        pm.setDevicePixelRatio(dpr)
        p.drawPixmap(QPointF(x + wide - size if rtl else x, round(y - size / 2)), pm)
        p.setPen(QColor(ink))
        p.drawText(QRectF(x if rtl else x + size + gap, room.top(), wide - size - gap + 1,
                          room.height()), Qt.AlignmentFlag.AlignCenter, words)

    def drop_area(self) -> QRectF | None:
        """The same drop box below Bun on an empty board or below the last card row."""
        if not self.pads and not self.empty.isHidden():
            m = self.grid.contentsMargins()
            box = self.empty_box
            return QRectF(self._page_left() + m.left() + 2, self.empty.y() + box.y(),
                          self._page_width() - m.left() - m.right() - 4, box.height())
        if not self._n_shown or self._shape is None or self.rows():
            return None
        cols, w = self._shape
        m, sp = self.grid.contentsMargins(), self.grid.spacing()
        rows = -(-self._n_shown // cols)
        top = m.top() + rows * (self.pad_h(w) + sp) + 2
        room = self.height() - top - m.bottom() - 4
        if room < HINT_H:
            return None
        # the full width, whatever the pad size: as wide as the pads' columns, it
        # jumped about as Pad size moved
        return QRectF(self._page_left() + m.left() + 2, top,
                      self._page_width() - m.left() - m.right() - 4, HINT_H)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._held is not None and self._shape is not None:
            self._held = True   # laid out when it's let go (hold)
        else:
            self.relayout()
        self._fit_empty()

    def hold(self, on: bool):
        """While the window's edge is dragged (livesize.LiveResize), the pads stay where
        they are and are laid out once, when it rests or is let go. Each step stretched
        every pad to the new width: all of them resized again per pixel."""
        if on:   # (asked again mid-drag: a resize that's waiting still is)
            self._held = bool(self._held)
            return
        waited, self._held = self._held, None
        if waited:
            self.relayout()

    def pad_at(self, pos) -> Pad | None:
        return next((p for p in self.pads if p.isVisible() and p.geometry().contains(pos)),
                    None)

    def focus_step(self, pad: Pad, dx: int, dy: int):
        """Arrow keys on a pad: move the keyboard focus through the grid."""
        shown = [p for p in self.pads if not p.property("filtered")]
        if pad not in shown:
            return
        i = shown.index(pad) + dx + dy * max(1, self._cols)
        if 0 <= i < len(shown):
            shown[i].setFocus(Qt.FocusReason.TabFocusReason)

    def reveal(self, pad: Pad):
        """Scroll the pad with the keyboard focus into view."""
        view = self.parentWidget()
        area = view.parentWidget() if view is not None else None
        if isinstance(area, QScrollArea):
            area.ensureWidgetVisible(pad)

    def _drop_target(self, pos) -> int:
        """Where a dragged pad dropped at ``pos`` goes: the pad under it, else (a gap
        between pads, the margin) the nearest one; below the last row, the end."""
        shown = [(i, p.geometry()) for i, p in enumerate(self.pads) if p.isVisible()]
        if not shown or pos.y() > max(r.bottom() for _i, r in shown):
            return len(self.pads) - 1

        def dist(r) -> int:
            dx = max(r.left() - pos.x(), 0, pos.x() - r.right())
            dy = max(r.top() - pos.y(), 0, pos.y() - r.bottom())
            return dx * dx + dy * dy
        return min(shown, key=lambda ir: dist(ir[1]))[0]

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(PAD_MIME) or md.hasUrls():
            e.acceptProposedAction()
            if md.hasUrls() and not self.pads:
                self.bun.hope(True)

    def dragMoveEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(PAD_MIME) or md.hasUrls():
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.bun.hope(False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        self.bun.hope(False)
        md = e.mimeData()
        if md.hasFormat(PAD_MIME):
            sid = bytes(md.data(PAD_MIME)).decode()
            pos = e.position().toPoint()
            over = self.pad_at(pos)
            if over is None or over.meta.id != sid:   # back on itself: nothing moved
                self.reorder.emit(sid, self._drop_target(pos))
            e.acceptProposedAction()
        elif md.hasUrls():
            files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            pad = self.pad_at(e.position().toPoint())
            if pad is not None and len(files) == 1 and thumbs.is_image(files[0]):
                self.image_dropped.emit(pad.meta.id, files[0])
                e.acceptProposedAction()
                return
            self.files_dropped.emit(files)   # folders: import_files opens them up
            e.acceptProposedAction()


def expand_dropped(files: list[str]) -> list[str]:
    """Files dropped from Explorer, with folders opened up into the sound files (and zips)
    in them. An unzipped backup / sound pack folder is kept whole (see backup.py). An entry
    Windows can't look at is left out; os.path.isdir, as Path.is_dir raises on one. Looked
    through in the spelling that goes past 260 letters, but named as they were dropped."""
    expanded = []
    for f in files:
        pth = Path(f)
        if os.path.isdir(pth) and any(paths.readable_file(pth / n)
                                      for n in ("onionboard.json", "sound.json")):
            expanded.append(f)
        elif os.path.isdir(pth):
            root = Path(winpath.long(pth))
            expanded += [str(pth / x.relative_to(root)) for x in sorted(root.rglob("*"))
                         if x.suffix.lower() in IMPORT_EXTS | {".zip"} and paths.readable_file(x)]
        else:
            expanded.append(f)
    return expanded
