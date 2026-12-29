"""Source and age on a sound card, with full details on hover."""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter

from soundboard.core.userdata.trash import ago
from soundboard.i18n import _
from soundboard.online.services import store
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit.controls.clamplabel import ClampLabel

ICON_GAP = 4                  # a picture and its words
SIDE = 14                     # a picture
MUSIC_FROM = 30               # seconds: longer than this is music, whatever its category
SITE_ICONS = ("youtube", "ytmusic", "tiktok", "soundcloud", "twitch", "myinstants")


def length_text(secs: float) -> str:
    """5s, 35s, 2m 1s, 1h 4m."""
    n = max(1, round(secs))
    if n < 60:
        return _("{s}s", s=n)
    if n < 3600:
        return _("{m}m {s}s", m=n // 60, s=n % 60) if n % 60 else _("{m}m", m=n // 60)
    return _("{h}h {m}m", h=n // 3600, m=n % 3600 // 60)


def is_music(s: store.Sound) -> bool:
    return s.cat == "music" or s.secs > MUSIC_FROM


def kind_of(s: store.Sound) -> tuple[str, str]:
    """(picture, word): music or a sound effect."""
    return ("music", _("Music")) if is_music(s) else ("wave", _("Sound effect"))


def source_of(s: store.Sound) -> tuple[str, str]:
    """(picture, word): the site the server brought it in from, who made it, the site a
    shared link is on, or a player's own file."""
    from soundboard.online.services import sites
    from soundboard.sounds.soundfiles import sourceinfo
    if s.site:
        return sites.ICONS[s.site], "  \u00b7  ".join(
            filter(None, (sites.NAMES[s.site], s.author, s.licence.removesuffix(" 3.0"))))
    site = sourceinfo.site_of(s.link) if s.is_link else None
    if s.source and site:
        return (site[0] if site[0] in SITE_ICONS else "browser"), site[1]
    if s.author:
        return "onion", s.author
    if site:
        return (site[0] if site[0] in SITE_ICONS else "link"), _("{site} link", site=site[1])
    return "person", _("Player")


class InfoLabel(ClampLabel):
    """A sound card's facts, painted on one line: [site] Myinstants  ·  3 days ago.
    `full` (its tooltip and what a screen reader says) is the whole sentence: the
    category, music or a sound effect, and its length too."""

    def __init__(self, s: store.Sound, said: str):
        super().__init__(said, lines=1, bold=False)
        self.sound = s
        self._said = said        # "From Myinstants", "Shared by a player"…
        self._age = ""
        self.setAccessibleName(said)

    def set_when(self, cat: str, created: int):
        """Its category and when it came."""
        s = self.sound
        self._age = ago(created) if created else ""
        text = " · ".join(w for w in (self._said, cat if cat != kind_of(s)[1] else "",
                                      kind_of(s)[1], length_text(s.secs) if s.secs else "",
                                      self._age) if w)
        self.set_full(text, text)
        self.setAccessibleName(text)

    def paintEvent(self, e):
        icon, source = source_of(self.sound)
        fm = self.fontMetrics()
        x = SIDE + ICON_GAP
        text = "  \u00b7  ".join(filter(None, (source, self._age)))
        p = QPainter(self)
        snap_to_pixels(p)
        icons.icon(icon, "muted").paint(p, int(self._x(0, SIDE)), (fm.height() - SIDE) // 2 + 1,
                                        SIDE, SIDE)
        p.setLayoutDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        p.setPen(QColor(theme.T["muted"]))
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, self.width() - x)
        p.drawText(QPointF(self._x(x, fm.horizontalAdvance(text)), fm.ascent()), text)
        p.end()
