"""Library usage, size labels and limit controls shared by Setup, Settings and Sounds."""
from __future__ import annotations

from PySide6.QtCore import QLocale, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QSlider, QWidget

from soundboard.i18n import _
from soundboard.sounds.storage import space
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.seek import SLIDER_MAX_W
from soundboard.ui.kit.wheelguard import no_wheel


def _nobreak(s: str) -> str:
    """A size never wraps between its number and its unit ("1.3 / GB")."""
    return s.replace(" ", " ")


def size_words(n: int) -> str:
    """Bytes as people read them: "340 MB" under a GB, "1.2 GB" from there."""
    if n < space.GIB:
        mb = round(n / 2**20)
        return _nobreak(_("{n} MB", n=QLocale().toString(max(1, mb) if n else 0)))
    return _nobreak(_("{n} GB", n=QLocale().toString(n / space.GIB, "f", 1)))


def limit_words(gb: int) -> str:
    """One of space.STEPS_GB: "5 GB", or "No limit"."""
    return _nobreak(_("{n} GB", n=QLocale().toString(gb))) if gb else _("No limit")


# what the bar's track may be drawn in: the one the accent shows best on, of those that
# show on the card at all
TRACKS = ("groove", "border", "border_hi", "card", "card_hi", "inset", "bg", "btn", "field")


def bar_colours(t: dict) -> tuple[str, str]:
    """(track, fill) token names for UsageBar in theme tokens `t`: the fill is the accent
    where it shows about 3:1 on the track, else the accent's text colour, else the text
    (Flashbang's yellow on white)."""
    from soundboard.style import palettes
    seen = [k for k in TRACKS if k in t and palettes._contrast(t[k], t["panel"]) >= 1.2]
    track = max(seen or ["border_hi"], key=lambda k: palettes._contrast(t["accent"], t[k]))
    fill = next((k for k in ("accent", "accent_text")
                 if palettes._contrast(t[k], t[track]) >= 2.95), "text_hi")
    return track, fill


class UsageBar(QWidget):
    """How full the library is: a slim rounded bar, the theme's accent, or its warning
    colour once it's over the limit. `fraction` 0..1."""

    H = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.fraction = 0.0
        self.over = False

    def set_value(self, fraction: float, over: bool = False) -> None:
        self.fraction = min(1.0, max(0.0, fraction))
        self.over = over
        self.update()

    def paintEvent(self, _e):   # noqa: N802 - Qt API
        t = theme.T
        track, fill_key = bar_colours(t)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setBrush(QColor(t[track]))
        p.drawRoundedRect(r, rad, rad)
        if self.fraction > 0:
            w = max(r.height(), r.width() * self.fraction)   # a sliver still shows as a dot
            fill = QRectF(r.right() - w + 1, r.top(), w, r.height()) if self.isRightToLeft() \
                else QRectF(r.left(), r.top(), w, r.height())
            p.setBrush(QColor(t["warn_text"] if self.over else t[fill_key]))
            p.drawRoundedRect(fill, rad, rad)
        p.end()


class LimitSlider(QWidget):
    """The space limit: a slider over space.STEPS_GB (1 GB … 50 GB, No limit at the
    right end) with its value beside it. `changed(gb)` when it's moved."""

    changed = Signal(int)

    def __init__(self, gb: int = 0, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(space.STEPS_GB) - 1)
        self.slider.setPageStep(1)
        self.slider.setAccessibleName(_("Space limit"))
        no_wheel(self.slider)
        self.value = QLabel()
        self.value.setObjectName("section")   # the number that matters, in the heading weight
        self.value.setProperty("keepline", True)
        widest = max((limit_words(gb) for gb in space.STEPS_GB),
                     key=lambda s: self.value.fontMetrics().horizontalAdvance(s))
        self.value.setMinimumWidth(self.value.fontMetrics().horizontalAdvance(widest) + 8)
        self.slider.setMaximumWidth(SLIDER_MAX_W)
        row.addWidget(self.slider, 1)
        row.addWidget(self.value)
        row.addStretch(0)
        self.slider.valueChanged.connect(self._moved)
        self.set_gb(gb)

    def gb(self) -> int:
        return space.STEPS_GB[self.slider.value()]

    def set_gb(self, gb: int) -> None:
        """Show `gb` without saying it changed."""
        gb = space.clean_gb(gb)
        self.slider.blockSignals(True)
        self.slider.setValue(space.STEPS_GB.index(gb))
        self.slider.blockSignals(False)
        self._show()

    def _show(self) -> None:
        words = limit_words(self.gb())
        self.value.setText(words)
        self.slider.setAccessibleDescription(words)

    def _moved(self, _i: int) -> None:
        self._show()
        self.changed.emit(self.gb())


def limit_hint(gb: int) -> str:
    return (_("When a new sound takes your library past this, Onion Board keeps it and "
              "asks what to do.") if gb else
            _("Your sounds can take as much room as they need."))
