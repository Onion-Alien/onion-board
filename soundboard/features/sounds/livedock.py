"""Live controls on the Sounds tab: a pill ("› Live controls | All sounds") on the
player card's top line, beside Now playing's (PillRow), that opens and shuts
them. Open, they're a panel floating over the pads right above that card, no wider
than PANEL_W: nothing under it moves or resizes, and the window never needs more room
for it.

The body is the Sounds tab's one SpeedPitchButton(inline=True).pop: the same widgets
the player bar's button used to pop up, made once (folding never makes them again or
connects anything twice). Folded, the panel is hidden: it takes no Tab stops, and what
plays keeps playing with the same speed, pitch and effects. Shut on every start; open
or shut, it stays that way while you move round the app. Open, a left click anywhere
else in the window folds it, as a click outside a dialog closes it (kit/modals.py);
the click still does what it does there (a pad still plays)."""
from __future__ import annotations

from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel,
                               QLayout, QPushButton,
                               QScrollArea, QSizePolicy, QStyle, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import vsep
from soundboard.ui.kit.visuals.pixels import snap_to_pixels

if TYPE_CHECKING:
    from soundboard.ui.player.upnext import UpNextChip

HEAD_H = 38         # the pills over the player card: a 30 px chip and PILL_PAD round it
MIN_BODY = 120      # the open panel never squeezes below this (it scrolls instead)
PANEL_W = 800       # the open panel's widest: two cards side by side, no wider
PANEL_GAP = 8       # between the panel and the page's edges
STACK_W = 470       # too narrow for the two cards side by side: one card's width
PILL_PAD = 4        # a chip's (and the hover's) room inside a pill, all four sides
PILL_GAP = 8        # between the two pills, and between them and the player card
TEXT_PAD = 12       # words' room inside a pill's round end (a text button's padding)
UP_GAP = 4          # after Now playing (+ its own PILL_PAD: 8, as between its chips)
CHIP_NAME_W = 150   # a playing sound's name is cut to this, unless the row has room
CHIP_LEAST_W = 90   # ...or to this, when that keeps it and Up next on one line
BODY_PAD = 2        # the player row's controls as far from the card's top edge as its foot


class FoldHeader(QAbstractButton):
    """The header: chevron, "Live controls" and what they change ("All sounds", or the
    playing pad's name), a pill of its own over the player card, as wide as its words.
    Checked = open. Space or Enter toggles it (a button's own keys), and the chevron
    points down when open."""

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
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = self._row = QHBoxLayout(self)
        # the chevron's glyph has ~4 px of its 14 px box empty each side: 8 + 4 puts
        # its ink TEXT_PAD in, as the words end TEXT_PAD before the other end
        row.setContentsMargins(TEXT_PAD - 4, 0, TEXT_PAD, 0)
        row.setSpacing(0)
        self.chev = QLabel()
        self.chev.setFixedSize(14, 14)
        self.note = QLabel()
        self.note.setFixedSize(16, 16)
        icons.set_label_icon(self.note, "music", "accent", 16)
        self.title = QLabel(_("Live controls"))
        self.title.setObjectName("decktitle")   # matches Sounds for others / My mic (10pt 600)
        self.sub = sub
        sub.setParent(self)
        self.sep_sub = vsep()
        self.sep_sub.setFixedHeight(13)
        for w in (self.chev, self.note, self.title, sub, self.sep_sub):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.chev)
        row.addSpacing(4)   # (+ the chevron's own room)
        row.addWidget(self.note)
        row.addSpacing(6)
        row.addWidget(self.title)
        row.addSpacing(8)
        row.addWidget(self.sep_sub)
        row.addSpacing(8)
        row.addWidget(sub)
        self._ring = False   # the focus ring: only when the keyboard brought the focus here
        self.toggled.connect(self._chevron)
        self._chevron(False)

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
        icons.set_label_icon(self.chev, "fold_open" if on else "fold", "accent", 14)
        self.update()

    def keyPressEvent(self, e):   # Enter as well as Space (a button's own)
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(e)

    def tab_width(self) -> int:
        """The pill's width: the chevron, the title and what they change, padded."""
        return self.width()

    def tab_path(self, h: float | None = None) -> QPainterPath:
        """The pill's outline (fully round ends)."""
        h = self.height() if h is None else h
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self.width(), h), h / 2, h / 2)
        return path

    def event(self, e):   # the hover look
        if e.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            self._over = e.type() == QEvent.Type.HoverEnter
            self.update()
        return super().event(e)

    def sizeHint(self) -> QSize:
        return QSize(self._row.sizeHint().width(), HEAD_H)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _e):
        t = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if getattr(self, "_over", False) or self.isDown():
            # a chip-sized box: PILL_PAD in from every edge, as the chips sit in theirs
            g = PILL_PAD
            box = QRectF(g, g, self.width() - 2 * g, self.height() - 2 * g)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["card_hi"]))
            p.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        if self.hasFocus() and self._ring:   # the keyboard's spot (the accent edge)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            r = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.end()


def _chip_width(chip: QWidget, cut: int) -> int:
    """A playing sound's chip with its name cut at `cut` px (0: its whole name)."""
    name = chip.findChild(QPushButton, "chipname")
    full, shown = chip.property("full_name"), chip.property("shown_name")
    box = chip.layout()
    if name is None or full is None or box is None:
        return chip.sizeHint().width()
    name.ensurePolished()
    if chip.property("measured") != shown:   # (a name just changed: its old size is kept)
        chip.setProperty("measured", shown)
        box.invalidate()   # only then: it asks for a layout, which measures here again
    fm = name.fontMetrics()
    # (+ 2: a name given exactly its own width can still be cut)
    want = (fm.horizontalAdvance(fm.elidedText(full, Qt.TextElideMode.ElideRight, cut))
            if cut else fm.horizontalAdvance(full) + 2)
    return chip.sizeHint().width() - fm.horizontalAdvance(shown) + want


class PillRow(QLayout):
    """The player card's top line: the Live controls pill (`dock`), then Now playing
    (`row`) beside it, or under it, at the card's whole width, when its chips don't
    fit beside it on one line (a narrow window). Up next (`up`) gets the room they
    leave: right of what's playing, or right of Live controls when that's under it.
    Measured with the sounds' names cut short, so a name that grows to fill the room
    never flips it. PILL_GAP between them and under them; nothing at all while none
    shows."""

    def __init__(self, parent: QWidget, dock: QWidget, row: QWidget, up: UpNextChip):
        super().__init__(parent)
        self._items: list = []
        self._up = up
        self.beside = False   # Now playing is on the first line
        self.setContentsMargins(0, 0, 0, 0)
        self.addWidget(dock)
        self.addWidget(row)
        self.addWidget(up)

    def addItem(self, item):   # noqa: N802 - Qt API
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):   # noqa: N802 - Qt API
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):   # noqa: N802 - Qt API
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):   # noqa: N802 - Qt API
        return Qt.Orientation(0)

    def hasHeightForWidth(self):   # noqa: N802 - Qt API
        return True

    def heightForWidth(self, w):   # noqa: N802 - Qt API
        return self._place(QRect(0, 0, w, 0), move=False)

    def setGeometry(self, rect):   # noqa: N802 - Qt API
        super().setGeometry(rect)
        self._place(rect, move=True)

    def _one_line(self, cut: int = CHIP_NAME_W) -> int:
        """Now playing's width with all its chips on one line, the first sound's name
        cut at `cut` px (0: whole; the others stay cut short)."""
        row = self._items[1].widget()
        flow = row.layout()
        if flow is None:
            return 0
        m = row.contentsMargins()
        ws = []
        for i in range(flow.count()):
            it = flow.itemAt(i)
            w = it.widget() if it is not None else None
            if w is None or w.isHidden():
                continue
            ws.append(_chip_width(w, cut) if w.property("grows") else w.sizeHint().width())
        gap = getattr(flow, "_gap", 0)
        return m.left() + m.right() + sum(ws) + gap * max(0, len(ws) - 1)

    def sizeHint(self):   # noqa: N802 - Qt API
        dock, row, up = (it.widget() for it in self._items)
        w = (0 if dock.isHidden() else dock.sizeHint().width() + PILL_GAP) + (
            PILL_PAD if row.isHidden() else self._one_line() + UP_GAP) + up.sizeHint().width()
        return QSize(w, self.heightForWidth(w))

    def minimumSize(self):   # noqa: N802 - Qt API
        dock, row, _up = (it.widget() for it in self._items)
        w = max(0 if dock.isHidden() else dock.sizeHint().width(),
                0 if row.isHidden() else row.minimumSizeHint().width())
        return QSize(w, 0)

    def _place(self, rect: QRect, move: bool) -> int:
        dock_it, row_it, up_it = self._items
        dock, row = dock_it.widget(), row_it.widget()
        x, y, width = rect.x(), rect.y(), rect.width()
        hv, rv = not dock.isHidden(), not row.isHidden()

        def put(it, *at):
            if move:   # (Arabic: the room beside Live controls fills from the right)
                it.setGeometry(QStyle.visualRect(
                    row.layoutDirection(), QRect(left, y, end - left, HEAD_H), QRect(*at)))
        h, left = HEAD_H, x   # `left`: where the first line's room starts
        end, least = x + width, self._up.least()
        if hv:
            dw = dock.sizeHint().width()
            if move:
                dock_it.setGeometry(QRect(x, y, dw, HEAD_H))
            left += dw + PILL_GAP
        up_y = y
        if not rv:
            up_x = left + PILL_PAD
        else:
            # beside Live controls, with Up next at its smallest after it
            room = left + self._one_line(CHIP_LEAST_W) + UP_GAP + least <= end
            beside = not hv or left + self._one_line() <= end and (room or not self._up.names)
            if move:
                self.beside = beside and hv
            up_x = left + PILL_PAD
            if beside and hv and not room:
                # full, and nothing waits: not a second line only to say that
                put(row_it, left, y, end - left, HEAD_H)
                up_x = end
            elif beside:
                # its whole name, as long as Up next still says the next one's
                rw = min(end - left - UP_GAP - least, self._one_line(0), max(
                    self._one_line(), end - left - UP_GAP - self._up.one_name()))
                rh = max(HEAD_H, row.heightForWidth(rw))
                put(row_it, left, y, rw, rh)
                h, up_x = rh, left + rw + UP_GAP
            else:   # under it
                rh = max(HEAD_H, row.heightForWidth(width))
                if move:
                    row_it.setGeometry(QRect(x, y + HEAD_H + PILL_GAP, width, rh))
                h = HEAD_H + PILL_GAP + rh
        up_w = self._up.fit(max(0, end - up_x))[0] if up_x < end else 0
        put(up_it, up_x, up_y + PILL_PAD, up_w, HEAD_H - 2 * PILL_PAD)
        return h + PILL_GAP + BODY_PAD


class _View(QScrollArea):
    """The scroll area round the body: it floats (LiveDock.panel), so it asks the
    window for no room at all."""

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


class _ClickOutside(QObject):
    """On the app while the panel is open: a left press in the dock's window, off the
    panel, the header and the player bar's button (those open and fold it themselves),
    folds it, and the press goes on to what it was on. A press in another window (a
    menu or a dialog the panel opened) leaves it open. Esc in the panel folds it too."""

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
        elif (ev.type() == QEvent.Type.KeyPress and ev.key() == Qt.Key.Key_Escape
                and isinstance(obj, QWidget) and obj.window() is self.dock.window()):
            # Esc with the keyboard in the panel or on its header folds it, as Esc
            # closes a pop-up (a menu or a dialog it opened is a window of its own)
            dock = self.dock
            fw = QApplication.focusWidget()
            if fw is not None and (fw is dock.header or dock.panel.isAncestorOf(fw)):
                dock.set_open(False, focus=True, ring=True)
                return True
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
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # the panel: the player bar's surface and an edge, so it reads as lifted off it
        self.panel = QFrame()
        self.panel.setObjectName("transport")
        self.panel.setProperty("floating", True)   # (themesheet.py: its edge)
        theme.vary_texture(self.panel)
        pl = self._pl = QVBoxLayout(self.panel)
        pl.setContentsMargins(8, 10, 8, 10)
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
        self._left: int | None = None
        self.header.toggled.connect(self._toggled)
        btn.pop.installEventFilter(self)   # its height changes: so does the panel's

    def float_over(self, host: QWidget, below: QWidget | None = None,
                   above: QWidget | None = None, left: int | None = None):
        """The panel floats in `host` (the Sounds page), along its bottom edge, its
        top no higher than `below`'s (the pads: the categories stay in view) unless it
        needs more room, then no higher than under `above` (the toolbar)."""
        if self._host is not None and self._host is not host and shiboken6.isValid(self._host):
            self._host.removeEventFilter(self)
        self._host = host
        self._below = below
        self._above = above
        self._left = left   # its left edge when there are no pads to line up with
        self.panel.setParent(host)
        self.panel.hide()
        host.installEventFilter(self)

    def host(self) -> QWidget | None:
        return self._host

    def move_to(self, host: QWidget, below: QWidget | None = None,
                above: QWidget | None = None, left: int | None = None):
        """The panel floats in `host` from now on (the Sounds page, or the tabs' area
        over another tab that shows the header): open, it shows there at once."""
        if host is self._host:
            return
        self.float_over(host, below, above, left)
        if self.is_open():
            self._place()
            self.panel.show()
            self.panel.raise_()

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

    def _pads(self) -> QWidget | None:
        """What the panel lines up with, while it shows in the panel's page: the mini
        player borrows the pads, and Qt can't say where they are in the page then."""
        below, host = self._below, self._host
        if below is None or host is None or not below.isVisible():
            return None
        return below if host.isAncestorOf(below) else None

    def _span(self) -> tuple[int, int]:
        """(left, width): from the pads' left edge (a picked pad's ring never peeks out
        beside it, and it lines up with the player card under it), PANEL_W at most."""
        host = self._host
        if host is None:
            return PANEL_GAP, PANEL_W
        x = PANEL_GAP if self._left is None else self._left
        if (below := self._pads()) is not None:   # (in line with the player card too)
            x = max(0, below.mapTo(host, QPoint(0, 0)).x())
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
        if (below := self._pads()) is not None:
            top = max(top, below.mapTo(host, QPoint(0, 0)).y())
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
