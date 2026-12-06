"""A still of a window over it while the app restyles, faded in and out: switching a
theme, its texture or the highlight colour blends instead of flashing.

A dimmed picture covers each window while its widgets take the new style. The
old picture then fades over a single snapshot of the restyled window, so the
widgets underneath only repaint once. A plain cover blends the two pictures
without dimming or a mascot.

Part of the style kit (see __init__.py): imports nothing from either app.

    with cover.covered([window], scrim, mascot):   # scrim: the new theme's background
        restyle()
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEasingCurve, QEvent, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from .appstate import snap_to_pixels

FADE_MS = 260       # then the picture fades to the restyled window
SCRIM_ALPHA = 150   # how far the picture dims (0..255) once it's in


def animate() -> bool:
    """Fade at all? The app swaps in its own (a calmer mode): without, the cover is
    up dimmed at once and gone at once."""
    return True


class Cover(QWidget):
    """A picture of `window` over it: `scrim` (dimming) and `mascot` (a picture in the
    middle) appear with cover(); uncover() fades it all to what's under it. Both
    None: a plain blend."""

    def __init__(self, window: QWidget, scrim: QColor | None = None,
                 mascot: QPixmap | None = None):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setGeometry(window.rect())
        self.still: QPixmap = window.grab()
        self.scrim = QColor(scrim) if scrim is not None else None
        if self.scrim is not None:
            self.scrim.setAlpha(SCRIM_ALPHA)
        self.mascot = mascot
        self.k = 0.0        # 0..1, how far the dimming and the mascot are in
        self.fresh: QPixmap | None = None   # the restyled window, while fading out
        self.face = QPixmap()                # and the cover's own look, flattened
        self.left = 1.0     # 1..0, how much of the old picture is still over it
        self._fade: QVariantAnimation | None = None

    def paintEvent(self, _e):
        p = QPainter(self)
        if self.fresh is not None:   # fading out: the cover's look over the new window
            p.drawPixmap(self.rect(), self.fresh)
            p.setOpacity(self.left)
            p.drawPixmap(self.rect(), self.face)
        else:
            self._paint(p)
        p.end()

    def _paint(self, p: QPainter):
        # opaque: the full picture goes down before snap_to_pixels, or its nudge leaves
        # an edge row of whatever was on screen before
        p.drawPixmap(self.rect(), self.still)
        if self.k > 0 and self.scrim is not None:
            c = QColor(self.scrim)
            c.setAlpha(round(self.scrim.alpha() * self.k))
            p.fillRect(self.rect(), c)
        snap_to_pixels(p)
        if self.k > 0 and self.mascot is not None and not self.mascot.isNull():
            size = self.mascot.deviceIndependentSize()
            at = QRectF((self.width() - size.width()) / 2,
                        (self.height() - size.height()) / 2, size.width(), size.height())
            p.setOpacity(self.k)
            p.drawPixmap(at, self.mascot, QRectF(self.mascot.rect()))

    def cover(self):
        """Show the dimmed picture before the UI thread restyles the window."""
        _fade_in([self])

    def uncover(self):
        """Fade to the restyled window, then go: its picture is taken once (the cover
        out of the way for it) and the old one fades over it, so the widgets under
        the cover are painted once, not on every frame of the fade."""
        self.raise_()
        if not animate():
            self.hide()
            self.deleteLater()
            return
        window = self.parentWidget()
        if window is not None:
            # the cover as it looks now, flat (fading the dimming and the mascot on
            # their own would tint the new window too), and the window under it
            self.face = QPixmap(self.still.size())
            self.face.setDevicePixelRatio(self.still.devicePixelRatio())
            p = QPainter(self.face)
            self._paint(p)
            p.end()
            self.hide()
            # the layouts the restyle asked for, done first: the picture was taken
            # before them and faded in a layout a few pixels off (the theme cards
            # jumped sideways and back on a switch)
            settle_layouts()
            self.fresh = window.grab()
            self.show()
        fade = self._fade = QVariantAnimation(self)
        fade.setDuration(FADE_MS)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setEasingCurve(QEasingCurve.Type.InOutQuad)
        fade.valueChanged.connect(self._fading)
        fade.finished.connect(self.deleteLater)
        fade.start()

    def _fading(self, v):
        self.left = float(v)
        self.update()


def settle_layouts():
    """Run the layout passes Qt has queued (each can queue another: a few rounds)."""
    for _ in range(2):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


def _fade_in(covers: list[Cover]):
    """Cover each window in its dimmed picture before the restyle starts."""
    for c in covers:
        c.k = float(c.scrim is not None or c.mascot is not None)
        c.raise_()
        c.show()
        c.repaint()


def on_screen(w: QWidget) -> bool:
    return w.isVisible() and not w.isMinimized()


class covered:
    """Covers over `windows` (those on screen) for a `with` block. `make(window)` gives
    each one's Cover (default: a plain blend). A quick second switch: the covers
    still fading go first, or a picture taken through one would show the look before
    that one."""

    def __init__(self, windows, make=None):
        direct = Qt.FindChildOption.FindDirectChildrenOnly
        self.covers: list[Cover] = []
        for w in windows:
            for old in w.findChildren(Cover, options=direct):
                old.hide()
                old.deleteLater()
        for w in windows:
            if on_screen(w):
                self.covers.append(make(w) if make is not None else Cover(w))

    def __enter__(self):
        _fade_in(self.covers)
        return self.covers

    def __exit__(self, *_exc):
        for c in self.covers:
            c.uncover()
        return False
