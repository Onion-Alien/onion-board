"""Live controls on the Sounds tab: a pill ("› Live controls | All sounds") on the
player card's top line, beside Now playing's (PillRow, TabCut), that opens and shuts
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

import math

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap, QRegion,
                           QTransform)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel,
                               QLayout,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import vsep
from soundboard.ui.kit.visuals.pixels import snap_to_pixels

HEAD_H = 38         # the pills over the player card: a 30 px chip and PILL_PAD round it
MIN_BODY = 120      # the open panel never squeezes below this (it scrolls instead)
PANEL_W = 800       # the open panel's widest: two cards side by side, no wider
PANEL_GAP = 8       # between the panel and the page's edges
STACK_W = 470       # too narrow for the two cards side by side: one card's width
PILL_PAD = 4        # a chip's (and the hover's) room inside a pill, all four sides
PILL_GAP = 8        # between the two pills, and between them and the player card
TEXT_PAD = 12       # words' room inside a pill's round end (a text button's padding)
CARD_R = 12         # the player card's corners (themesheet.py: QFrame#transport)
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
        """The pill's outline (fully round ends, as TabCut draws its edge)."""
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


class PillRow(QLayout):
    """The player card's top line: the Live controls pill (`dock`), then Now playing
    (`row`) beside it, or under it, at the card's whole width, when its chips don't
    fit beside it on one line (a narrow window). Measured with each sound's name cut
    short (its chip's minimum), so a name that grows to fill the room never flips it.
    PILL_GAP between them and under them; nothing at all while neither shows."""

    def __init__(self, parent: QWidget, dock: QWidget, row: QWidget):
        super().__init__(parent)
        self._items: list = []
        self.setContentsMargins(0, 0, 0, 0)
        self.addWidget(dock)
        self.addWidget(row)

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

    def _one_line(self) -> int:
        """Now playing's width with all its chips on one line, names cut short."""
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
            ws.append(w.minimumSizeHint().width() if w.objectName() == "chip"
                      else w.sizeHint().width())
        gap = getattr(flow, "_gap", 0)
        return m.left() + m.right() + sum(ws) + gap * max(0, len(ws) - 1)

    def sizeHint(self):   # noqa: N802 - Qt API
        dock, row = (it.widget() for it in self._items)
        w = (0 if dock.isHidden() else dock.sizeHint().width() + PILL_GAP) + (
            0 if row.isHidden() else self._one_line())
        return QSize(w, self.heightForWidth(w))

    def minimumSize(self):   # noqa: N802 - Qt API
        dock, row = (it.widget() for it in self._items)
        w = max(0 if dock.isHidden() else dock.sizeHint().width(),
                0 if row.isHidden() else row.minimumSizeHint().width())
        return QSize(w, 0)

    def _place(self, rect: QRect, move: bool) -> int:
        dock_it, row_it = self._items
        dock, row = dock_it.widget(), row_it.widget()
        x, y, width = rect.x(), rect.y(), rect.width()
        hv, rv = not dock.isHidden(), not row.isHidden()
        if not hv and not rv:
            return 0
        dw = dock.sizeHint().width()
        h = 0
        if hv:
            if move:
                dock_it.setGeometry(QRect(x, y, dw, HEAD_H))
            h = HEAD_H
        if rv:
            if hv and dw + PILL_GAP + self._one_line() <= width:   # beside it
                rx, ry, rw = x + dw + PILL_GAP, y, width - dw - PILL_GAP
            elif hv:   # under it
                rx, ry, rw = x, y + HEAD_H + PILL_GAP, width
            else:
                rx, ry, rw = x, y, width
            rh = max(HEAD_H, row.heightForWidth(rw))
            if move:
                row_it.setGeometry(QRect(rx, ry, rw, rh))
            h = max(h, ry - y + rh)
        return h + PILL_GAP + BODY_PAD


class TabCut(QWidget):
    """Over the player card: the window's own background across the card's top band,
    leaving two pills standing in it, Live controls (`header`) and Now playing
    (`playing_row`, as wide as its chips), a gap above the rest of the card. Paints
    nothing while neither shows: the card is a plain card then, its own edge on."""

    def __init__(self, card: QWidget, header: FoldHeader,
                 playing_row: QWidget | None = None):
        super().__init__(card)
        self.card = card
        self.header = header
        self.playing_row = playing_row
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        card.installEventFilter(self)
        for w in (header, header.sub, header.parentWidget(), playing_row):
            if w is not None:
                w.installEventFilter(self)
        self.setGeometry(card.rect())
        self.raise_()

    def _alive(self) -> bool:
        return all(shiboken6.isValid(w) for w in (self.card, self.header)) and (
            self.playing_row is None or shiboken6.isValid(self.playing_row))

    def _shown(self, w: QWidget | None) -> bool:
        """Shown in the card (or will be, once the card itself shows)."""
        return w is not None and w.isVisibleTo(self.card)

    def _playing_width(self) -> int:
        """The Now playing pill's width: to its right-most chip, then PILL_PAD."""
        row = self.playing_row
        if row is None or not self._shown(row):
            return 0
        right = 0
        for child in row.children():
            if isinstance(child, QWidget) and not child.isHidden():
                right = max(right, child.geometry().right() + 1)
        return right + PILL_PAD if right > 0 else 0

    def pills(self) -> list[QRectF]:
        """The pills in the card: Live controls, then Now playing (when shown)."""
        out = []
        h = self.header
        dock = h.parentWidget()
        if self._shown(h) and (dock is None or self._shown(dock)):
            at = h.mapTo(self.card, QPoint(0, 0))
            out.append(QRectF(at.x() + 0.5, at.y() + 0.5, h.width() - 1, h.height() - 1))
        pw = self._playing_width()
        row = self.playing_row
        if pw > 0 and row is not None:
            at = row.mapTo(self.card, QPoint(0, 0))
            out.append(QRectF(at.x() + 0.5, at.y() + 0.5, pw - 1, row.height() - 1))
        return out

    def body_top(self, pills: list[QRectF]) -> float:
        return max(r.bottom() for r in pills) + 0.5 + PILL_GAP

    def _sync_state(self):
        if not self._alive():
            return
        # Now playing shown counts even with no chip in it: its chips are made again on
        # every play and pause, and for that moment the card's edge came back and moved
        # everything in it by a pixel (on a tab with no Live controls header)
        tabbed = bool(self.pills()) or self._shown(self.playing_row)
        if self.card.property("tabbed") != tabbed:
            self.card.setProperty("tabbed", tabbed)
            self.card.style().unpolish(self.card)
            self.card.style().polish(self.card)
            # its edge on or off: the frame's width (the room round what's in it)
            # is only measured again on a style change
            QApplication.sendEvent(self.card, QEvent(QEvent.Type.StyleChange))
            self._asked_key = None   # (drawn again below, whatever the pills)
        key = self._paths_key()
        if key == self._asked_key:
            # (a child's move or layout pass that left the pills as they were: the
            # chips' own repaints show it, nothing here looks any different)
            return
        self._asked_key = key
        self.update()

    def eventFilter(self, obj, ev):   # noqa: N802 - Qt API
        t = ev.type()
        if obj is self.card and t == QEvent.Type.Resize:
            self.setGeometry(self.card.rect())
            self.raise_()
        if t in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide,
                 QEvent.Type.ShowToParent, QEvent.Type.HideToParent,
                 QEvent.Type.LayoutRequest, QEvent.Type.ChildAdded,
                 QEvent.Type.ChildRemoved):   # (sub text or chips changed)
            self._sync_state()
        return False

    _asked_key: tuple | None = None   # the pills' key when a repaint was last asked for
    _kept_paths: tuple | None = None   # (key, cut, outline)

    def _paths_key(self, pills: list[QRectF] | None = None) -> tuple:
        """What the cut and the outline are made from: they're only made again when
        one of these changes (a playing sound repaints inside the card 24 times a
        second, and the cut is a path subtraction per pill, not a cheap one)."""
        pills = self.pills() if pills is None else pills
        return (self.width(), self.height(),
                tuple((r.x(), r.y(), r.width(), r.height()) for r in pills))

    def _paths(self, pills: list[QRectF] | None = None
               ) -> tuple[tuple, QPainterPath | None, QPainterPath]:
        pills = self.pills() if pills is None else pills
        key = self._paths_key(pills)
        kept = self._kept_paths
        if kept is None or kept[0] != key:
            kept = self._kept_paths = (key, self._make_cut(pills),
                                       self._make_outline(pills))
        return kept

    def cut_path(self) -> QPainterPath | None:
        """The card's top band, round the pills and the gap under them."""
        return self._paths()[1]

    def outline_path(self) -> QPainterPath:
        """The edges: each pill's, and the card's under them (the card's own edge is
        off while it has the pills: themesheet.py, QFrame#transport[tabbed])."""
        return self._paths()[2]

    def _make_cut(self, pills: list[QRectF]) -> QPainterPath | None:
        if not pills:
            return None
        # everything round the card's body, not only the band over it: the card's
        # square background would show at the body's top corners, and a pixel past
        # each side so a scaled screen (125 %) leaves no sliver of it down the edge
        band = QPainterPath()
        band.addRect(QRectF(-1, -1, self.width() + 2, self.height() + 2))
        top = self.body_top(pills)
        body = QPainterPath()
        body.addRoundedRect(QRectF(0.5, top + 0.5, self.width() - 1,
                                   self.height() - top - 1), CARD_R, CARD_R)
        band = band.subtracted(body)
        for r in pills:
            pill = QPainterPath()
            pill.addRoundedRect(r, HEAD_H / 2, HEAD_H / 2)
            band = band.subtracted(pill)
        return band

    def _make_outline(self, pills: list[QRectF]) -> QPainterPath:
        top = self.body_top(pills) if pills else 0.0
        edge = QPainterPath()
        edge.addRoundedRect(QRectF(0.5, top + 0.5, self.width() - 1,
                                   self.height() - top - 1), CARD_R, CARD_R)
        for r in pills:
            edge.addRoundedRect(r, HEAD_H / 2, HEAD_H / 2)
        return edge

    def _draws_in(self, region: QRegion, pills: list[QRectF]) -> bool:
        """Whether a repaint of `region` reaches anything this paints: the band with
        the pills, and the card's edge under it (a line round it, its corners
        rounded). It lies over the whole card, so the seek bar and the time moving
        under it brought it here on every tick, to paint nothing new."""
        top = int(self.body_top(pills)) + 2 if pills else 0
        edge = CARD_R + 2   # (the rounded corners lie inside squares this big)
        body = QRect(0, top, self.width(), self.height() - top)
        safe = QRegion(body.adjusted(2, 2, -2, -2))
        for x, y in ((body.left(), body.top()), (body.right() - edge + 1, body.top()),
                     (body.left(), body.bottom() - edge + 1),
                     (body.right() - edge + 1, body.bottom() - edge + 1)):
            safe = safe.subtracted(QRegion(QRect(x, y, edge, edge)))
        return not region.subtracted(safe).isEmpty()

    def paintEvent(self, e):
        if not self.card.property("tabbed"):
            return
        pills = self.pills()
        _key, path, outline = self._paths(pills)
        if not self._draws_in(e.region(), pills):
            return
        if path is not None:
            self._paint_cut(path)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = (theme.polish_tokens(theme.T, False)["edge"] if theme.polished()
                else theme.T["border"])   # the card's own edge colour (themesheet.py)
        p.setPen(QPen(QColor(edge), 1))
        p.drawPath(outline)
        p.end()

    def _cut_brush(self) -> QBrush:
        """The window's background where the cut lies, a little past each side: on a
        scaled screen (125 %) the card's last pixel lies past a picture just its size,
        and the brush wrapped round to its far side there, a dark line down the
        card's edge."""
        win = self.window()
        at = self.mapTo(win, QPoint(0, 0))
        m = 2
        dpr = self.devicePixelRatioF()
        w, h = self.width() + 2 * m, self.height() + 2 * m
        bg = QPixmap(math.ceil(w * dpr), math.ceil(h * dpr))
        bg.setDevicePixelRatio(dpr)
        q = QPainter(bg)
        theme.paint_window_bg(q, QRectF(0, 0, w, h),
                              QPointF(m - at.x(), m - at.y()), win.width(), win.height())
        q.end()
        brush = QBrush(bg)
        brush.setTransform(QTransform.fromTranslate(-m, -m))
        return brush

    def _paint_cut(self, path: QPainterPath):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillPath(path, self._cut_brush())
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

    def _span(self) -> tuple[int, int]:
        """(left, width): from the pads' left edge (a picked pad's ring never peeks out
        beside it, and it lines up with the player card under it), PANEL_W at most."""
        host = self._host
        if host is None:
            return PANEL_GAP, PANEL_W
        x = PANEL_GAP if self._left is None else self._left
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
