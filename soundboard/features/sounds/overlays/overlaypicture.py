"""A small picture of the overlay in some look (`LayoutPicture`), painted as the overlay itself
is, with sample sounds on its tiles: on a shared layout's card, and in the window that shares
one."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from soundboard.features.sounds.overlays.overlayface import OverlayFace
from soundboard.features.sounds.overlays.overlaysettings import SLOTS, Look
from soundboard.i18n import _
from soundboard.sounds.config import PAD_COLORS
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.appearance import theme

SMALL = 0.5     # drawn smaller than this, the tiles' names are only specks: left out
TINT = 150      # how much of its colour a tile gets, of 255: a small one is only a dark spot


class _Shown:
    """The overlay `ov`, as it would be in `look`: everything else is asked of `ov`."""

    def __init__(self, ov, look: Look):
        self._ov, self._look, self.flash, self.page = ov, look, None, 0

    def __getattr__(self, name: str):
        return getattr(self._ov, name)

    def look(self, _view: str = "") -> Look:
        return self._look

    def scale(self, _view: str = "") -> int:
        return 100   # (it's fitted to the picture)

    def opacity(self, _view: str = "") -> int:
        return self._look.opacity

    def preset(self) -> None:
        return None

    def pages(self) -> int:
        return 2     # (so its page and the keys that flip it show)

    def switches(self) -> dict[str, bool]:
        return {"live": True, "mic": True, "voice": False}


class _Face(OverlayFace):
    def __init__(self, ov, look: Look):
        # (all it asks of an overlay, _Shown answers or passes on)
        super().__init__(_Shown(ov, look))  # pyright: ignore[reportArgumentType]
        self._fit_now = 1.0      # `_fit`, without the screen's own scale
        # (as many tiles as they have on theirs: that's not the layout's, and what they'd get)
        self._cols, self._lines = ov.grid()
        self._samples = [SoundMeta(id=f"sample{i}", name=_("Sound"), file="",
                                   color=PAD_COLORS[i % len(PAD_COLORS)])
                         for i in range(self._cols * self._lines)]

    def _grid(self) -> tuple[int, int]:
        return self._cols, self._lines

    def _sounds(self) -> list:
        return self._samples

    def _key(self, i: int) -> str | None:
        return str(i + 1) if i < SLOTS else None

    def _pad_key(self, i: int) -> str:
        return ""

    def _has_sounds(self) -> bool:
        return True

    def _ready(self, meta) -> bool:
        return True

    def _tile_under(self, p, f, r, i, meta, flash, L):   # noqa: PLR0913
        super()._tile_under(p, f, r, i, meta, flash, L)
        tint = QColor(meta.color)
        tint.setAlpha(TINT)
        p.fillPath(self._path(r), tint)

    def _name(self, p, box, text):
        if self._fit_now >= SMALL:
            super()._name(p, box, text)


def picture(ov, look: Look, room: QSize, dpr: float = 1.0) -> QPixmap:
    """The overlay in `look`, as big as fits `room`."""
    face = _Face(ov, look)
    try:
        n = face._natural()
        k = min(1.0, room.width() / max(1.0, n.width()), room.height() / max(1.0, n.height()))
        # (never less than a pixel: Qt draws nothing at all on an empty widget)
        size = QSize(max(1, int(n.width() * k)), max(1, int(n.height() * k)))
        face._fit, face._fit_now = k * dpr, k
        face.resize(max(1, round(size.width() * dpr)), max(1, round(size.height() * dpr)))
        out = QPixmap(face.size())
        out.fill(Qt.GlobalColor.transparent)
        face.render(out, renderFlags=QWidget.RenderFlag(0))
        out.setDevicePixelRatio(dpr)
        return out
    finally:
        face.deleteLater()


class LayoutPicture(QWidget):
    """`look`'s picture in the middle of it, on a quiet backdrop (some have none of their
    own)."""
    PAD = 6

    def __init__(self, ov, look: Look, size: QSize | None = None, parent=None):
        super().__init__(parent)
        self.ov, self.look = ov, look
        self._made: tuple[tuple, QPixmap] | None = None
        if size is not None:
            self.setFixedSize(size)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(_("Picture"))

    def show_look(self, look: Look):
        self.look, self._made = look, None
        self.update()

    def paintEvent(self, _e):  # noqa: N802 - Qt
        room = self.size() - QSize(2 * self.PAD, 2 * self.PAD)
        T = theme.T
        key = (room, self.devicePixelRatioF(), self.ov.grid(),
               tuple(T.get(t) for t in OverlayFace.THEMED))
        if self._made is None or self._made[0] != key:
            self._made = key, picture(self.ov, self.look, room, self.devicePixelRatioF())
        pm = self._made[1]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.mix(T["bg"], T["muted"], 0.2)))   # (the editor's canvas)
        p.drawRoundedRect(QRectF(self.rect()), 9, 9)
        size = pm.deviceIndependentSize()
        p.drawPixmap(QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                            size.width(), size.height()), pm, QRectF(pm.rect()))
        p.end()
