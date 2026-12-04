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

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit import icons, theme
from soundboard.ui.kit.pixels import snap_to_pixels

HEAD_H = 40         # the header row
MIN_BODY = 120      # the open panel never squeezes below this (it scrolls instead)
PANEL_W = 800       # the open panel's widest: two cards side by side, no wider
PANEL_GAP = 8       # between the panel and the page's edges
STACK_W = 470       # too narrow for the two cards side by side: one card's width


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
        for w in (self.chev, self.title, sub):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.chev)
        row.addWidget(self.title)
        row.addWidget(sub, 1)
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
        icons.set_label_icon(self.chev, "fold_open" if on else "fold", "accent", 16)
        self.update()

    def keyPressEvent(self, e):   # Enter as well as Space (a button's own)
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(e)

    def sizeHint(self) -> QSize:
        return QSize(self._row.sizeHint().width(), HEAD_H)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, HEAD_H)

    def paintEvent(self, _e):
        t = theme.T
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() or self.isDown():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["card_hi"]))
            p.drawRoundedRect(r, 8, 8)
        if self.hasFocus() and self._ring:   # the keyboard's spot (the accent edge)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(t["accent"]), 1.5))
            p.drawRoundedRect(r, 8, 8)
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
