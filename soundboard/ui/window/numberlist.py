"""Play by number's small list (`NumberList`, Settings → Hotkeys, off by default): while a
number is typed (numberkeys.py) it shows the sounds that number can still become, on top of
the game. It never takes focus or clicks, opens where the overlay's first view does, beside
the overlay when that's open, and has its colours."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from soundboard.control.hotkeys import winkeys
from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlay import Overlay

MAX_ROWS = 11         # #15 and #150 to #159
WIDTH = 320
PAD, HEAD, ROW = 10, 34, 28
MARGIN = 36           # from the screen's edge, as the overlay
GAP = 8               # between it and the overlay


def beside(at: QRect, other: QRect, room: QRect) -> QRect:
    """`at`, moved next to `other` if it would cover it: the first side with room."""
    if not at.intersects(other):
        return at
    for x, y in ((other.right() + 1 + GAP, other.top()),
                 (other.left() - GAP - at.width(), other.top()),
                 (other.left(), other.bottom() + 1 + GAP),
                 (other.left(), other.top() - GAP - at.height())):
        moved = QRect(QPoint(x, y), at.size())
        if room.contains(moved):
            return moved
    return at


class NumberList(QWidget):
    def __init__(self, ov: Overlay):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(_("Play by number"))
        self.ov = ov
        self.typed = ""
        self.rows: list[tuple[int, str]] = []   # (number, name) of the ones shown
        self.more = 0                           # how many didn't fit
        self._screen, self._mouse = None, QPoint()   # where it opened: it stays there

    def present(self, typed: str, found: list[tuple[int, str]]):
        """Show the digits typed and the sounds that fit."""
        self.typed, self.rows = typed, found[:MAX_ROWS]
        self.more = len(found) - len(self.rows)
        shown = self.isVisible()
        if not shown:
            from soundboard.features.sounds.overlays.overlaywindow import opens_on
            self._screen = opens_on(self.ov.look().monitor, self)
            self._mouse = QCursor.pos()
        self._place()
        on_windows = QGuiApplication.platformName() == "windows"
        if not shown:
            self.show()
            if on_windows:
                winkeys.raise_topmost(int(self.winId()))
        self.update()

    def sizeHint(self) -> QSize:
        lines = max(1, len(self.rows)) + bool(self.more)
        return QSize(WIDTH, 2 * PAD + HEAD + lines * ROW)

    def _place(self):
        size = self.sizeHint()
        if self._screen is None:
            self.resize(size)
            return
        from soundboard.features.sounds.overlays.overlaysettings import place
        geo = self._screen.geometry()
        at = QRect(place(geo, size, self.ov.look(), MARGIN, self._mouse), size)
        if self.ov.is_open and self.ov.window.isVisible():
            at = beside(at, self.ov.window.geometry(), geo)
        self.setGeometry(at)

    # ------------------------------------------------------------------ painting
    def _font(self, points: float, weight=QFont.Weight.Normal) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(points)
        f.setWeight(weight)
        return f

    def _words(self, p: QPainter, r: QRectF, text: str, ink: str, end: bool = False):
        """`text` at the start (or the end) of `r`, cut with "…". Mirrored in Arabic."""
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        if rtl:
            r = QRectF(self.width() - r.right(), r.top(), r.width(), r.height())
        fm = QFontMetricsF(p.font())
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, r.width())
        x = r.right() - fm.horizontalAdvance(text) if end != rtl else r.left()
        p.setPen(QColor(ink))
        # (on the font's own baseline: an emoji's taller font moved its row's words down)
        p.drawText(QPointF(x, r.center().y() + (fm.ascent() - fm.descent()) / 2), text)

    def paintEvent(self, _e):
        from soundboard.features.sounds.overlays.overlaylook import look
        L, T = look(self.ov), theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(L["panel"])
        bg.setAlpha(240)   # (words over a bright game have to stay readable)
        p.setBrush(bg)
        p.setPen(QPen(QColor(L["panel_edge"]), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)

        exact = bool(self.rows) and self.rows[0][0] == int(self.typed or 0)
        inner = QRectF(PAD + 8, PAD, self.width() - 2 * PAD - 16, HEAD - 6)
        p.setFont(self._font(13, QFont.Weight.Bold))
        self._words(p, inner, f"#{self.typed}", L["panel_text"])
        used = QFontMetricsF(p.font()).horizontalAdvance(f"#{self.typed}") + 12
        if exact:
            p.setFont(self._font(8.5))
            self._words(p, inner.adjusted(used, 0, 0, 0), _("Let go to play"),
                        L["panel_muted"], end=True)

        y = float(PAD + HEAD)
        if not self.rows:
            p.setFont(self._font(10))
            self._words(p, QRectF(inner.left(), y, inner.width(), ROW),
                        _("No sound has this number"), L["panel_muted"])
        p.setFont(self._font(10, QFont.Weight.DemiBold))
        digits = QFontMetricsF(p.font()).horizontalAdvance(f"#{self.rows[-1][0]}"
                                                           if self.rows else "") + 12
        for i, (n, name) in enumerate(self.rows):
            now = exact and i == 0   # the one that plays when the key is let go
            if now:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(T["accent"]))
                p.drawRoundedRect(QRectF(PAD, y, self.width() - 2 * PAD, ROW), 6, 6)
            r = QRectF(inner.left(), y, inner.width(), ROW)
            self._words(p, QRectF(r.left(), y, digits, ROW), f"#{n}",
                        T["on_accent"] if now else L["panel_muted"])
            self._words(p, r.adjusted(digits, 0, 0, 0), name,
                        T["on_accent"] if now else L["panel_text"])
            y += ROW
        if self.more:
            p.setFont(self._font(8.5))
            self._words(p, QRectF(inner.left(), y, inner.width(), ROW),
                        _("+{n}: keep typing", n=self.more), L["panel_muted"])
        p.end()
