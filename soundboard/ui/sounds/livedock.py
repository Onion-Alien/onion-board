"""Live controls folded into the Sounds tab, under the pads: one header row
("› Live controls  All sounds") that opens and shuts the sliders under it, so the pads
get their room back while nothing needs changing.

The body is the Sounds tab's one SpeedPitchButton(inline=True).pop: the same widgets
the player bar's button used to pop up, made once (folding never makes them again or
connects anything twice). Folded, the body is hidden: it takes no room and no Tab
stops, and what plays keeps playing with the same speed, pitch and effects. Shut on
every start; open or shut, it stays that way while you move round the app."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel,
                               QScrollArea, QSizePolicy, QVBoxLayout)

from soundboard.i18n import _
from soundboard.ui.kit import icons, theme
from soundboard.ui.kit.pixels import snap_to_pixels

HEAD_H = 40         # the header row
MIN_BODY = 120      # the open body never squeezes below this (it scrolls instead)
PAGE_SHARE = 0.62   # ...nor takes more than this much of the Sounds tab's height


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
    """The scroll area round the body: asks for `want` px of height (the body's own, up
    to a share of the page) but squeezes to MIN_BODY in a short window and scrolls, so
    opening the Live controls never forces the mini player on a window the pads fit."""

    def __init__(self):
        super().__init__()
        self.want = MIN_BODY

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.want)


class LiveDock(QFrame):
    """The header and, open, the Live controls under it (a scroll area round them, so
    a short window keeps the header and some pads in view)."""
    toggled = Signal(bool)   # opened (True) or folded

    def __init__(self, btn, parent=None):
        super().__init__(parent)
        self.btn = btn
        self.reveal = lambda: None   # brings the Sounds tab up (set by its builder)
        self.setObjectName("transport")   # the player bar's surface, right under it
        theme.vary_texture(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 8, 4)
        lay.setSpacing(0)
        self.header = FoldHeader(btn._sub)
        lay.addWidget(self.header)
        self.view = _View()
        self.view.setObjectName("livescroll")
        self.view.setWidgetResizable(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setWidget(btn.pop)
        self.view.hide()
        lay.addWidget(self.view)
        self.header.toggled.connect(self._toggled)
        btn.pop.installEventFilter(self)   # its height changes: so does the room it takes
        self.view.installEventFilter(self)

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
        inside = fw is not None and self.view.isAncestorOf(fw)
        if on:
            self.btn.unfolding()   # counted, your presets read again
            self.btn.set_live(True)   # the playing pad's values in before it shows
        else:
            self.btn.set_live(False)   # (also when the window isn't on screen)
        self.view.setVisible(on)
        self._fit()
        if inside and not on:   # the focus was in what folded away: back to the header
            self.header.setFocus(Qt.FocusReason.OtherFocusReason)
        self.toggled.emit(on)

    def _fit(self):
        """The body as tall as it needs, up to a share of the page: past that it
        scrolls and the pads keep the rest."""
        if not self.view.isVisible():
            return
        page = self.parentWidget()
        room = page.height() if page is not None else 800
        need = self.btn.pop.sizeHint().height() + 2
        cap = max(MIN_BODY, round(room * PAGE_SHARE) - HEAD_H - 8)
        want = min(need, cap)
        # a height it asks for, not one it insists on: a fixed one became the window's
        # minimum, and a window an inch too short for it turned into the mini player
        self.view.setMinimumHeight(min(want, MIN_BODY))
        self.view.setMaximumHeight(want)
        if want != self.view.want:
            self.view.want = want
            self.view.updateGeometry()

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
            self._fit()
            if obj is self.view and ev.type() == QEvent.Type.Resize:
                self.btn._reflow()   # its room changed: cards side by side or stacked
        return super().eventFilter(obj, ev)

    def showEvent(self, e):
        super().showEvent(e)
        page = self.parentWidget()
        if page is not None and not getattr(self, "_watching", False):
            self._watching = True
            page.installEventFilter(self)
        self._fit()
