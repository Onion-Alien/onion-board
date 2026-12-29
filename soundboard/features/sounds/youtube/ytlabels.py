"""Words on the web search's cards (ytsearch.py): view and like counts, and `ClampLabel`, a
label cut to a few lines with an ellipsis (the Store's cards use it too)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QSizePolicy

from soundboard.ui.kit.controls.clamplabel import ClampLabel
from soundboard.ui.kit.appearance import theme
from soundboard.online.youtube import ytdl
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit import plaintext
from soundboard.i18n import ngettext
from soundboard.ui.kit.visuals.pixels import snap_to_pixels


def fmt_count(n: int) -> str:
    """1234 -> "1.2K", 4553746 -> "4.6M" (YouTube's way of rounding)."""
    for size, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if n >= size:
            v = n / size
            return (f"{v:.1f}".rstrip("0").rstrip(".") if v < 10 else f"{v:.0f}") + unit
    return str(n)


def _count(kind: str, n: int, shown: str) -> str:
    """"1.2K views": `n` picks the word's form, `shown` is the number as written."""
    if kind == "views":
        return ngettext("{count} view", "{count} views", n, count=shown)
    if kind == "likes":
        return ngettext("{count} like", "{count} likes", n, count=shown)
    return ngettext("{count} comment", "{count} comments", n, count=shown)


def stats_text(r: ytdl.Result) -> tuple[str, str]:
    """(the card's line, its tooltip) for a hit's views, likes and comments, as its
    search entry gave them: nothing for what it didn't say. No video page is fetched
    for more (a look-up per hit is scraping, and the kind that gets you bot-checked)."""
    parts, tip = [], []
    for n, kind in ((r.views, "views"), (r.likes, "likes"), (r.comments, "comments")):
        if n is not None:
            parts.append(_count(kind, n, fmt_count(n)))
            tip.append(_count(kind, n, f"{n:,}"))
    return " · ".join(parts), ", ".join(tip)


plain_tip = plaintext.plain_tip   # (titles come from the web and the store)


class TitleLabel(ClampLabel):
    """A card's title: up to two lines, and only as tall as the lines it has (a one-line
    title leaves no hole over the channel)."""

    def _fit(self):
        self.setMinimumHeight(self.heightForWidth(0))
        self.setMaximumHeight(self.fontMetrics().lineSpacing() * self.lines + 2)
        self.updateGeometry()

    def set_full(self, text: str, tip: str = ""):
        super().set_full(text, tip)
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        fm = self.fontMetrics()
        two = w > 0 and self.lines > 1 and fm.horizontalAdvance(self.full) > w
        return fm.lineSpacing() * (2 if two else 1) + 2


class StatsLabel(ClampLabel):
    """Compact metadata with the same painted symbols as the app's controls: as many of
    the counts as there's room for, all of them in the tooltip."""
    ICON_GAP, FIELD_GAP = 4, 12

    def __init__(self):
        super().__init__("", lines=1, bold=False)
        self.fields = []
        self.shown: list[tuple[str, str]] = []   # the fields that fit (fit())
        self._room = 0
        self._w = 0
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(self._w, self.minimumHeight())

    minimumSizeHint = sizeHint

    def _side(self) -> int:
        return max(12, min(16, self.fontMetrics().height()))

    def fit(self, room: int):
        """As wide as the counts that fit whole in `room` px, the first ones first."""
        self._room = room
        self.shown, x = [], 0
        for icon, text in self.fields:
            w = self._side() + self.ICON_GAP + self.fontMetrics().horizontalAdvance(text) + 1
            if self.shown and x + self.FIELD_GAP + w > room:
                break
            x += w + (self.FIELD_GAP if self.shown else 0)
            self.shown.append((icon, text))
        if self._w != x:
            self._w = x
            self.updateGeometry()
        self.update()

    def set_stats(self, result):
        self.fields = [(icon, fmt_count(n))
                       for n, icon in ((result.views, "triggers"), (result.likes, "like"),
                                       (result.comments, "speech"))
                       if n is not None]
        text, tip = stats_text(result)
        self.set_full(text, tip)
        self.setAccessibleName(text)
        self.fit(self._room)
        self.setVisible(bool(text))

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setLayoutDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        p.setFont(self.font())
        p.setPen(QColor(theme.T["muted"]))
        fm = self.fontMetrics()
        side, x = self._side(), 0
        for icon, text in self.shown:
            icons.icon(icon, "muted").paint(p, int(self._x(x, side)), (fm.height() - side) // 2,
                                            side, side)
            x += side + self.ICON_GAP
            w = fm.horizontalAdvance(text)
            p.drawText(QPointF(self._x(x, w), fm.ascent()), text)   # (level with the channel)
            x += w + 1 + self.FIELD_GAP
        p.end()
