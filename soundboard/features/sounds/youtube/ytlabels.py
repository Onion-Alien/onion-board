"""Words on the web search's cards (ytsearch.py): view and like counts, and `ClampLabel`, a
label cut to a few lines with an ellipsis (the Store's cards use it too)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter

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


class StatsLabel(ClampLabel):
    """Compact metadata with the same painted symbols as the app's controls."""

    def __init__(self):
        super().__init__("", lines=1, bold=False)
        self.fields = []

    def set_stats(self, result):
        self.fields = [(icon, fmt_count(n))
                       for n, icon in ((result.views, "triggers"), (result.likes, "like"),
                                       (result.comments, "speech"))
                       if n is not None]
        text, tip = stats_text(result)
        self.set_full(text, tip)
        self.setAccessibleName(text)
        self.setVisible(bool(text))

    def paintEvent(self, e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setFont(self.font())
        p.setPen(QColor(theme.T["muted"]))
        fm = self.fontMetrics()
        side = max(12, min(16, fm.height()))
        x = 0
        for icon, text in self.fields:
            room = self.width() - x - side - 5
            if room < fm.horizontalAdvance("…"):
                break
            icons.icon(icon, "muted").paint(p, x, (self.height() - side) // 2, side, side)
            x += side + 5
            shown = fm.elidedText(text, Qt.TextElideMode.ElideRight, room)
            p.drawText(QPointF(x, (self.height() - fm.height()) / 2 + fm.ascent()), shown)
            x += fm.horizontalAdvance(shown) + 14
        p.end()
