"""Live controls on the Sounds tab: one header row ("› Live controls  All sounds"),
the top line of the player card, that opens and shuts them. Open, they're a panel
floating over the pads right above that card, no wider than PANEL_W: nothing under it
moves or resizes, and the window never needs more room for it.

The body is the Sounds tab's one SpeedPitchButton(inline=True).pop: the same widgets
the player bar's button used to pop up, made once (folding never makes them again or
connects anything twice). Folded, the panel is hidden: it takes no Tab stops, and what
plays keeps playing with the same speed, pitch and effects. Shut on every start; open
or shut, it stays that way while you move round the app. Open, a left click anywhere
else in the window folds it, as a click outside a dialog closes it (kit/modals.py);
the click still does what it does there (a pad still plays)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit import icons, theme
from soundboard.ui.kit.panel import vsep
from soundboard.ui.kit.pixels import snap_to_pixels
from soundboard.ui.kit.plaintext import plain_tip

HEAD_H = 40         # the header row
MIN_BODY = 120      # the open panel never squeezes below this (it scrolls instead)
PANEL_W = 800       # the open panel's widest: two cards side by side, no wider
PANEL_GAP = 8       # between the panel and the page's edges
STACK_W = 470       # too narrow for the two cards side by side: one card's width
TAB_PAD = 15        # the tab's room right of "All sounds" (the hover's 11 + its gap)
HOVER_GAP = 4       # the hover's room inside the tab's edges, the same on all four sides
CARD_R = 12         # the player card's corners (themesheet.py: QFrame#transport)
PILL_TEXT_W = 200   # the Now playing pill's name at most, then "…"
PILL_GAP = 8        # the tab's room right of the pill


class FoldHeader(QAbstractButton):
    """The header: chevron, "Live controls" and what they change ("All sounds", or the
    playing pad's name), the whole row one button. Checked = open. Space or Enter
    toggles it (a button's own keys), and the chevron points down when open."""

    def __init__(self, sub: QLabel, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setText(_("Live controls"))
        self.setAccessibleName(_("Live controls"))
        self.setToolTip(_("Speed, pitch and effects of the sounds playing now"))
        self.setFixedHeight(HEAD_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = self._row = QHBoxLayout(self)
        row.setContentsMargins(10, 0, 12, 0)
        row.setSpacing(8)
        self.chev = QLabel()
        self.chev.setFixedSize(16, 16)
        self.title = QLabel(_("Live controls"))
        self.title.setObjectName("tabcardtitle")   # DESIGN.md: Large
        self.sub = sub
        sub.setParent(self)
        # "Now playing" and the picked sound's name in a pill, after what they change
        self.sep_sub = vsep()
        self.sep_sub.setFixedHeight(16)
        self.sep_np = vsep()
        self.sep_np.setFixedHeight(16)
        self.np_title = QLabel(_("Now playing"))
        self.np_title.setObjectName("muted")
        self.pill = QFrame()
        self.pill.setObjectName("nowpill")
        self.pill.setFixedHeight(26)
        pl = self._pill_row = QHBoxLayout(self.pill)
        pl.setContentsMargins(10, 0, 10, 0)
        pl.setSpacing(8)
        self.pill_name = QLabel()
        self.pill_name.setObjectName("nowpillname")
        self.pill_name.setTextFormat(Qt.TextFormat.PlainText)   # sound names are user text
        self.pill_dot = QLabel("\u25cf")   # the dot: it plays
        self.pill_dot.setObjectName("nowpilldot")
        pl.addWidget(self.pill_name)
        pl.addWidget(self.pill_dot)
        for w in (self.chev, self.title, sub, self.sep_sub, self.sep_np, self.np_title,
                  self.pill, self.pill_name, self.pill_dot):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.chev)
        row.addWidget(self.title)
        row.addSpacing(2)
        row.addWidget(self.sep_sub)
        row.addSpacing(2)
        row.addWidget(sub)
        row.addSpacing(2)
        row.addWidget(self.sep_np)
        row.addSpacing(2)
        row.addWidget(self.np_title)
        row.addWidget(self.pill)
        row.addStretch(1)
        self._np = ""
        self.set_playing("")
        self._ring = False   # the focus ring: only when the keyboard brought the focus here
        self._card: QWidget | None = None   # the card it sits on (TabCut sets it)
        self.toggled.connect(self._chevron)
        self._chevron(False)

    def set_playing(self, name: str):
        """The picked sound's name in the Now playing pill; blank hides the pill."""
        self._np = name
        self.pill.setToolTip(plain_tip(name) if name else "")
        self._fit_pill()

    def _fit_pill(self):
        """The pill's name cut to the room the row has left (never squeezing "All
        sounds"); no room for even a few letters, the pill and its title go."""
        name = self._np
        room = self.width() - self._words_w() if self.width() > 1 else PILL_TEXT_W
        sp = self._row.spacing()
        m = self._pill_row.contentsMargins()
        fixed = (5 * sp + 5 + self.np_title.sizeHint().width() + m.left() + m.right()
                 + self._pill_row.spacing() + self.pill_dot.sizeHint().width()
                 + self._row.contentsMargins().right())
        text_w = min(PILL_TEXT_W, room - fixed)
        fits = bool(name) and text_w >= 40
        if fits:
            self.pill_name.setText(self.pill_name.fontMetrics().elidedText(
                name, Qt.TextElideMode.ElideRight, text_w))
        for w in (self.sep_np, self.np_title, self.pill):
            w.setVisible(fits)
        self.update()

    def resizeEvent(self, e):   # noqa: N802 - Qt API
        super().resizeEvent(e)
        self._fit_pill()

    def set_ring(self, on: bool):
        self._ring = on
        self.update()

    def focusInEvent(self, e):   # a mouse click (here or on the player bar's button) shows no ring
        self._ring = e.reason() in (Qt.FocusReason.TabFocusReason,
                                    Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._ring = False
        super().focusOutEvent(e)

    def _chevron(self, on: bool):
        icons.set_label_icon(self.chev, "fold_open" if on else "fold", "accent", 16)
        self.update()

    def keyPressEvent(self, e):   # Enter as well as Space (a button's own)
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(e)

    def _words_w(self) -> int:
        """The chevron, the title and what they change: the tab without Now playing."""
        m = self._row.contentsMargins()
        sp = self._row.spacing()
        w = m.left() + self.chev.width() + sp + self.title.sizeHint().width()
        if not self.sub.isHidden() and self.sub.text():
            # title | 2 | divider | 2 | sub: four gaps, the two spacings and the line
            w += 4 * sp + 5 + self.sub.fontMetrics().horizontalAdvance(self.sub.text())
        return w

    def tab_width(self) -> int:
        """The tab's width: the chevron, the title and what they change, then room for
        its curve (and Now playing, when it shows). The header row is the card's width,
        the tab only this much of it."""
        w = self._words_w() + TAB_PAD
        if not self.pill.isHidden():   # sub | 2 | divider | 2 | Now playing | pill, then
            # the pill's gap above and below on its right too
            w += (5 * self._row.spacing() + 5 + self.np_title.sizeHint().width()
                  + self.pill.sizeHint().width() - TAB_PAD + PILL_GAP)
        return min(w, self.width())

    def tab_top(self) -> int:
        """How far the card's top edge is above this row (the tab starts there)."""
        card = self._card
        return self.mapTo(card, QPoint(0, 0)).y() if card is not None else 0

    def tab_path(self, h: float | None = None) -> QPainterPath:
        """The tab's outline in the header: straight sides, its top corners round as
        the card's are, from the card's top edge down to the row's foot."""
        h = self.height() if h is None else h
        top = float(-self.tab_top())
        right = float(self.tab_width())
        path = QPainterPath(QPointF(0, h))
        path.lineTo(0, top + CARD_R)
        path.quadTo(0, top, CARD_R, top)
        path.lineTo(right - CARD_R, top)
        path.quadTo(right, top, right, top + CARD_R)
        path.lineTo(right, h)
        path.closeSubpath()
        return path

    def hitButton(self, pos: QPoint) -> bool:   # noqa: N802 - Qt API
        # (the empty card beside the tab is not the button)
        return pos.x() < self.tab_width()

    def event(self, e):   # the hover look only over the tab itself
        if e.type() in (QEvent.Type.HoverMove, QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            over = e.type() != QEvent.Type.HoverLeave and self.hitButton(e.position().toPoint())
            if over != getattr(self, "_over", False):
                self._over = over
                self.setCursor(Qt.CursorShape.PointingHandCursor if over
                               else Qt.CursorShape.ArrowCursor)
                self.update()
        return super().event(e)

    def sizeHint(self) -> QSize:
        return QSize(self._row.sizeHint().width(), HEAD_H)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, HEAD_H)

    def paintEvent(self, _e):
        t = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if getattr(self, "_over", False) or self.isDown():
            # A rounded box in the tab, the same gap from all four of the tab's edges
            # (its top is the card's top, above this row).
            g = HOVER_GAP
            top = -self.tab_top() + g
            box = QRectF(g, top, self.tab_width() - 2 * g, self.height() - g - top)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["card_hi"]))
            p.drawRoundedRect(box, CARD_R - g, CARD_R - g)
        if self.hasFocus() and self._ring:   # the keyboard's spot (the accent edge)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            p.drawPath(self.tab_path(self.height() - 1).translated(0.75, 0.75))
        p.end()


class TabCut(QWidget):
    """Over the player card: the window's own background on the card's top right, so
    the Live controls header reads as a folder tab on the card, its right side
    curving down into the card's top edge. Paints nothing while the header is hidden
    (the other tabs) or the card is too narrow for a tab to look like one."""

    def __init__(self, card: QWidget, header: FoldHeader):
        super().__init__(card)
        self.card = card
        self.header = header
        header._card = card   # (its hover follows the tab as the card shows it)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._tab = -1
        card.installEventFilter(self)
        header.installEventFilter(self)
        header.sub.installEventFilter(self)
        self.setGeometry(card.rect())
        self.raise_()

    def eventFilter(self, obj, ev):   # noqa: N802 - Qt API
        t = ev.type()
        if obj is self.card and t == QEvent.Type.Resize:
            self.setGeometry(self.card.rect())
            self.raise_()
        elif t in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide,
                   QEvent.Type.Paint):   # (the sub's text changed: it repaints)
            tab = self.header.tab_width() if self.header.isVisible() else -1
            tabbed = tab > 0   # the card's top edge line off: the tab's top is plain
            if self.card.property("tabbed") != tabbed:
                self.card.setProperty("tabbed", tabbed)
                self.card.style().unpolish(self.card)
                self.card.style().polish(self.card)
            if t != QEvent.Type.Paint or tab != self._tab:
                self._tab = tab
                self.update()
        return False

    def _paths_key(self) -> tuple:
        """What the cut and the outline are made from: they're only made again when
        one of these changes (a playing sound repaints inside the card 24 times a
        second, and the outline is a path subtraction, not a cheap one)."""
        h = self.header
        if not h.isVisible():
            return (None, self.width(), self.height())
        top = h.mapTo(self.card, QPoint(0, 0))
        return (h.tab_width(), self.width(), self.height(), top.x(), top.y(), h.height())

    def _paths(self) -> tuple[QPainterPath | None, QPainterPath]:
        key = self._paths_key()
        kept = getattr(self, "_kept_paths", None)
        if kept is None or kept[0] != key:
            cut = self._make_cut(key)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            edge = QPainterPath()
            edge.addRoundedRect(r, CARD_R, CARD_R)
            kept = self._kept_paths = (key, cut, edge if cut is None else edge.subtracted(cut))
        return kept[1], kept[2]

    def cut_path(self) -> QPainterPath | None:
        """The card's top right, beside the tab: from the tab's straight right side to
        the card's right edge, down to the header's foot, with round corners where it
        meets the tab's top and the card below."""
        return self._paths()[0]

    def _make_cut(self, key: tuple) -> QPainterPath | None:
        tab = key[0]
        if tab is None:
            return None
        w = float(self.width())
        if tab + 3 * CARD_R > w:   # no room beside it: the card as it was
            return None
        h = self.header
        top = QPoint(key[3], key[4])
        foot = float(top.y() + h.height())
        r = min(CARD_R, foot / 2)
        x = top.x() + float(tab)
        path = QPainterPath(QPointF(x - r, 0))
        path.lineTo(w, 0)
        path.lineTo(w, foot + CARD_R)
        path.quadTo(w, foot, w - CARD_R, foot)
        path.lineTo(x + r, foot)
        path.quadTo(x, foot, x, foot - r)
        path.lineTo(x, r)
        path.quadTo(x, 0, x - r, 0)
        path.closeSubpath()
        return path

    def outline_path(self) -> QPainterPath:
        """The card's edge, round the tab and on beside it (the card's own edge is off
        while it has the tab: themesheet.py, QFrame#transport[tabbed])."""
        return self._paths()[1]

    def _draws_in(self, region: QRegion, cut: QPainterPath | None) -> bool:
        """Whether a repaint of `region` reaches anything this paints: the card's edge
        (a line round it, its corners rounded) and the cut. It lies over the whole card,
        so the seek bar and the time moving under it brought it here on every tick, to
        paint nothing new."""
        edge = CARD_R + 2   # (the rounded corners lie inside squares this big)
        r = self.rect()
        safe = QRegion(r.adjusted(2, 2, -2, -2))
        for x, y in ((r.left(), r.top()), (r.right() - edge + 1, r.top()),
                     (r.left(), r.bottom() - edge + 1),
                     (r.right() - edge + 1, r.bottom() - edge + 1)):
            safe = safe.subtracted(QRegion(QRect(x, y, edge, edge)))
        if cut is not None:
            safe = safe.subtracted(QRegion(cut.boundingRect().toAlignedRect()
                                           .adjusted(-2, -2, 2, 2)))
        return not region.subtracted(safe).isEmpty()

    def paintEvent(self, e):
        if not self.header.isVisible():
            return
        path = self.cut_path()
        if not self._draws_in(e.region(), path):
            return
        if path is not None:
            self._paint_cut(path)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = (theme.polish_tokens(theme.T, False)["edge"] if theme.polished()
                else theme.T["border"])   # the card's own edge colour (themesheet.py)
        p.setPen(QPen(QColor(edge), 1))
        p.drawPath(self.outline_path())
        p.end()

    def _paint_cut(self, path: QPainterPath):
        win = self.window()
        at = self.mapTo(win, QPoint(0, 0))
        bg = QPixmap(self.size() * self.devicePixelRatioF())
        bg.setDevicePixelRatio(self.devicePixelRatioF())
        q = QPainter(bg)
        theme.paint_window_bg(q, QRectF(0, 0, self.width(), self.height()),
                              QPointF(-at.x(), -at.y()), win.width(), win.height())
        q.end()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillPath(path, QBrush(bg))
        p.end()


class _View(QScrollArea):
    """The scroll area round the body: it floats (LiveDock.panel), so it asks the
    window for no room at all."""

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


class _ClickOutside(QObject):
    """On the app while the panel is open: a left press in the dock's window, off the
    panel, the header and the player bar's button (those open and fold it themselves),
    folds it, and the press goes on to what it was on. A press in another window (a
    menu or a dialog the panel opened) leaves it open."""

    def __init__(self, dock: LiveDock):
        super().__init__(dock)
        self.dock = dock

    def eventFilter(self, obj, ev):   # noqa: N802 - Qt API
        if (ev.type() == QEvent.Type.MouseButtonPress
                and ev.button() == Qt.MouseButton.LeftButton and isinstance(obj, QWidget)):
            dock = self.dock
            # where it was, not who got it: a press the knob under it passes on reaches
            # the page round the panel too
            at = ev.globalPosition().toPoint()
            if (dock.panel.isVisible() and obj.window() is dock.window()
                    and not any(w.isVisible() and w.rect().contains(w.mapFromGlobal(at))
                                for w in (dock.panel, dock, dock.btn))):
                dock.set_open(False)
        return False


class LiveDock(QWidget):
    """The header, the top line of the player bar's card, and, open, the Live controls
    in a panel of their own floating over the pads right above it (`float_over`): no
    wider than PANEL_W, as tall as they need up to the page's height (past that they
    scroll). It moves nothing: the pads stay where they are under it."""
    toggled = Signal(bool)   # opened (True) or folded

    def __init__(self, btn, parent=None):
        super().__init__(parent)
        self.btn = btn
        self.reveal = lambda: None   # brings the Sounds tab up (set by its builder)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = FoldHeader(btn._sub)
        if getattr(btn, "hint", ""):   # (what the panel's own line used to say)
            self.header.setToolTip(self.header.toolTip() + "\n" + btn.hint)
        lay.addWidget(self.header)
        # the panel: the player bar's surface and an edge, so it reads as lifted off it
        self.panel = QFrame()
        self.panel.setObjectName("transport")
        self.panel.setProperty("floating", True)   # (themesheet.py: its edge)
        theme.vary_texture(self.panel)
        pl = self._pl = QVBoxLayout(self.panel)
        pl.setContentsMargins(4, 6, 4, 6)
        pl.setSpacing(0)
        self.view = _View()
        self.view.setObjectName("livescroll")
        self.view.setWidgetResizable(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setStyleSheet("QScrollArea#livescroll, QScrollArea#livescroll > QWidget > "
                                "QWidget { background:transparent; }")
        self.view.setWidget(btn.pop)
        pl.addWidget(self.view)
        self.panel.hide()
        self._outside = _ClickOutside(self)   # (its own object: gone with the dock)
        self._host = self._below = self._above = None
        self.header.toggled.connect(self._toggled)
        btn.pop.installEventFilter(self)   # its height changes: so does the panel's

    def float_over(self, host: QWidget, below: QWidget | None = None,
                   above: QWidget | None = None):
        """The panel floats in `host` (the Sounds page), along its bottom edge, its
        top no higher than `below`'s (the pads: the categories stay in view) unless it
        needs more room, then no higher than under `above` (the toolbar)."""
        self._host = host
        self._below = below
        self._above = above
        self.panel.setParent(host)
        self.panel.hide()
        host.installEventFilter(self)

    def is_open(self) -> bool:
        return self.header.isChecked()

    def set_open(self, on: bool, focus: bool = False, ring: bool = False):
        """`focus`: the keyboard's spot moves to the header; `ring`: and shows (the
        keyboard asked: a mouse click leaves no ring round the header)."""
        if on != self.header.isChecked():
            self.header.setChecked(on)   # (-> _toggled)
        if focus:
            self.header.setFocus(Qt.FocusReason.OtherFocusReason)
            self.header.set_ring(ring)

    def _toggled(self, on: bool):
        fw = QApplication.focusWidget()
        inside = fw is not None and self.panel.isAncestorOf(fw)
        if on:
            self.btn.unfolding()   # counted, your presets read again
            self.btn.set_live(True)   # the playing pad's values in before it shows
        else:
            self.btn.set_live(False)   # (also when the window isn't on screen)
        self._place()
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
            self._place()   # (measured again now it's laid out)
        if inside and not on:   # the focus was in what folded away: back to the header
            self.header.setFocus(Qt.FocusReason.OtherFocusReason)
        app = QApplication.instance()
        if app is not None:   # watched only while open: folded, clicks cost nothing
            (app.installEventFilter if on else app.removeEventFilter)(self._outside)
        self.toggled.emit(on)

    def room(self) -> int:
        """The width the body has inside the panel (less a scroll bar's room, there or
        not: its coming and going never flips the cards' layout)."""
        return self._span()[1] - self._chrome()

    def _span(self) -> tuple[int, int]:
        """(left, width): from the pads' left edge (a picked pad's ring never peeks out
        beside it, and it lines up with the player card under it), PANEL_W at most."""
        host = self._host
        if host is None:
            return PANEL_GAP, PANEL_W
        x = PANEL_GAP
        if self._below is not None and self._below.isVisible():   # (in line with the
            x = max(0, self._below.mapTo(host, QPoint(0, 0)).x())   # player card too)
        w = min(PANEL_W, host.width() - x - PANEL_GAP)
        if w < self.btn.side_by_side_w() + self._chrome():
            w = min(w, STACK_W)   # one card above the other: one card's width, no wider
        return x, max(1, w)

    def _chrome(self) -> int:
        """The panel's width round the body: its margins and a scroll bar's room."""
        m = self._pl.contentsMargins()
        return m.left() + m.right() + self.view.verticalScrollBar().sizeHint().width()

    def _place(self):
        """The panel along the page's bottom, at its left: as wide as PANEL_W allows,
        as tall as the body needs up to the page's height."""
        host = self._host
        if host is None:
            return
        x, w = self._span()
        m = self._pl.contentsMargins()
        pop = self.btn.pop
        need = pop.sizeHint().height()
        if pop.hasHeightForWidth():   # at the width it really gets: wrapped text there
            need = max(need, pop.heightForWidth(w - self._chrome()))   # takes more lines
        want = need + m.top() + m.bottom() + 2
        top = PANEL_GAP
        if self._below is not None and self._below.isVisible():
            top = max(top, self._below.mapTo(host, QPoint(0, 0)).y())
        if want > host.height() - PANEL_GAP - top and self._above is not None:
            # short of room under the categories: over them too, up to the toolbar,
            # rather than a scroll bar for the last few pixels
            top = min(top, self._above.geometry().bottom() + PANEL_GAP)
        if want > host.height() - PANEL_GAP - top:
            top = PANEL_GAP   # still short: the whole page's height before a scroll bar
        h = min(want, host.height() - PANEL_GAP - top)
        h = max(h, min(MIN_BODY, host.height()))
        rect = QRect(x, host.height() - PANEL_GAP - h, max(1, w), max(1, h))
        if self.panel.geometry() != rect:
            self.panel.setGeometry(rect)

    def eventFilter(self, obj, ev):
        if (ev.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize)
                and self.panel.isVisible()):
            self._place()
            if obj is self._host and ev.type() == QEvent.Type.Resize:
                self.btn._reflow()   # its room changed: cards side by side or stacked
        return super().eventFilter(obj, ev)
