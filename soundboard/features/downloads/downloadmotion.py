"""How the download card (downloadbar.py `DownloadBar`) moves: it rises out of the corner
and sinks back (`Ghost`), its rows glide to their new places when one starts, ends, joins or
leaves (`RowFilm`), and its edge closes over the list as it folds to its pill (`Veil`).

Each one carries on from where things are when it's interrupted, stops by itself, and is a
picture painted over the real card: the card and its rows are at their final size and place
from the first frame, so clicks land where they should.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import (QEasingCurve, QPoint, QPointF, QRect, QRectF, Qt, QTimer,
                            QVariantAnimation)
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from soundboard.ui.kit import lite, toast
from soundboard.features.downloads.downloadbits import RISE_MS, ROWS_MS, SINK_MS, SLIDE


def moves() -> bool:
    """The card moves, except in lite mode. Like Bun and unlike the toasts it doesn't ask
    Windows' Animation effects, which is off on many PCs: rows that jump about can't be
    followed. (Offscreen, in the tests: only when they ask, toast.ANIMATE.)"""
    if lite.on():
        return False
    app = QApplication.instance()
    if isinstance(app, QApplication) and app.platformName() in ("offscreen", "minimal"):
        return bool(toast.ANIMATE)
    return True


def curve(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    c = QEasingCurve(QEasingCurve.Type.BezierSpline)
    c.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))
    return c


SETTLE = (0.4, 0.0, 0.15, 1.0)  # moving from one place to another: a soft landing
ARRIVE = (0.15, 0.6, 0.2, 1.0)  # coming in
LEAVE = (0.3, 0.0, 0.8, 0.15)   # going


def mix(a: float, b: float, k: float) -> float:
    return a + (b - a) * k


def part(k: float, start: float, end: float) -> float:
    """How far `k` is through its stretch from `start` to `end`, 0..1."""
    return max(0.0, min(1.0, (k - start) / (end - start)))


class Ghost(QWidget):
    """The card's picture fading and sliding in its corner: in over the real card (kept out
    of sight meanwhile), out once the card is gone."""

    def __init__(self, card: QWidget, host: QWidget):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._card = card
        self._pm = QPixmap()
        self._at = QRect()
        self.k = 0.0          # 0: gone, 1: there
        self.coming = False
        self._from = self._to = 0.0
        self._anim = QVariantAnimation(self)   # (always 0..1: new ends on a finished one
        self._anim.setStartValue(0.0)          # would step it to its old end at once)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.end)
        self.hide()

    def _go(self, to: float, ms: int, how: tuple):
        self._anim.stop()
        self._from, self._to = self.k, to
        self._anim.setDuration(max(1, round(ms * abs(to - self.k))))
        self._anim.setEasingCurve(curve(*how))
        self._follow()
        self.show()
        self.raise_()
        self._anim.start()

    def rise(self):
        if not self.isVisible():
            self.k = 0.0
        self.coming = True
        self._card.setMask(QRegion(-2, -2, 1, 1))   # there, but not drawn
        self._go(1.0, RISE_MS, ARRIVE)

    def sink(self, pm: QPixmap, at: QRect):
        if not self.isVisible():
            self.k = 1.0
        self.coming = False
        self._card.clearMask()
        self._pm, self._at = pm, QRect(at)
        self._go(0.0, SINK_MS, LEAVE)

    def end(self):
        self._anim.stop()
        if self.coming:
            self._card.clearMask()
        self.coming = False
        self.hide()

    def _follow(self):
        if self.coming:   # as the card is now: its bar moves on while it rises
            self._pm, self._at = self._card.grab(), self._card.geometry()
        self.setGeometry(self._at.adjusted(0, 0, 0, SLIDE))

    def _step(self, k):
        self.k = mix(self._from, self._to, float(k))
        self._follow()
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setOpacity(self.k)
        p.drawPixmap(QPointF(0, SLIDE * (1 - self.k)), self._pm)
        p.end()


def picture(w: QWidget) -> QPixmap:
    """`w` as it looks now, nothing behind it: grab() fills in its round corners."""
    pm = QPixmap(w.size() * w.devicePixelRatioF())
    pm.setDevicePixelRatio(w.devicePixelRatioF())
    pm.fill(Qt.GlobalColor.transparent)
    w.render(pm, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    return pm


@dataclass
class Shot:
    """A row's picture: which pick, what it was doing ("run", "wait", "added"...), where."""
    url: str
    how: str
    pm: QPixmap
    at: QPointF
    size: QRectF
    alpha: float = 1.0


class RowFilm(QWidget):
    """The rows going from how they were to how they are. `hold` keeps the old pictures up
    while the card changes underneath; once it has settled they glide over."""

    def __init__(self, card: QWidget, shots: Callable[[], list[Shot]],
                 settle: Callable[[], None], ground: Callable[[QPainter], None],
                 running_row: QWidget):
        super().__init__(card)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._shots, self._settle, self._ground = shots, settle, ground
        self._running_row = running_row
        self._old: dict[str, Shot] = {}
        self._new: dict[str, Shot] = {}
        self._cover = QRegion()
        self.k = 0.0
        self._due = QTimer(self)
        self._due.setSingleShot(True)
        self._due.timeout.connect(self._begin)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(ROWS_MS)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(curve(*SETTLE))
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.end)
        self.hide()

    def hold(self):
        if self._due.isActive():
            return   # (several changes in one go: one glide)
        if self.running():
            self._old = {s.url: s for s in self._now() if s.alpha > 0.05}
        else:
            self._old = {s.url: s for s in self._shots()}
        self._anim.stop()
        self._new = {}
        self.k = 0.0
        self._cover = self._covered()
        self.show()
        self._due.start(0)

    def running(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def end(self):
        self._due.stop()
        self._anim.stop()
        self._old, self._new = {}, {}
        self.hide()

    def _begin(self):
        self._settle()   # laid out, and the card on its way to its new size
        if not self.isVisible():
            return
        self._new = {s.url: s for s in self._shots()}
        run_was = next((s for s in self._old.values() if s.how == "run"), None)
        run_is = next((s for s in self._new.values() if s.how == "run"), None)
        if run_was and run_is and run_was.url == run_is.url and run_was.at == run_is.at:
            # still the one running: left alone, its bar and Bun go on
            del self._old[run_was.url], self._new[run_is.url]
        if (self._old.keys() == self._new.keys()
                and all(self._old[u].at == s.at and self._old[u].how == s.how
                        for u, s in self._new.items())):
            self.end()   # nothing moved
            return
        self._cover = self._covered()
        self._anim.start()

    def _covered(self) -> QRegion:
        out = QRegion()
        for s in (*self._old.values(), *self._new.values()):
            out += s.size.translated(s.at).toAlignedRect()
        return QRegion(out.boundingRect())

    def _now(self) -> list[Shot]:
        """Every picture as it is at this moment, the ones going first (they're under)."""
        k, out = self.k, []
        for url, s in self._old.items():
            n = self._new.get(url)
            if self._new and (n is None or s.how == "run" != n.how):
                gone = part(k, 0.0, 0.45)
                out.append(Shot(url, s.how, s.pm, s.at, s.size, s.alpha * (1 - gone)))
            elif n is None:   # held
                out.append(s)
        for url, n in self._new.items():
            s = self._old.get(url)
            if s is None or s.how == "run" != n.how:
                come = part(k, 0.35, 1.0)
                out.append(Shot(url, n.how, n.pm, n.at + QPointF(0, 10 * (1 - come)),
                                n.size, come))
                continue
            at = QPointF(mix(s.at.x(), n.at.x(), k), mix(s.at.y(), n.at.y(), k))
            if s.how != n.how:   # (it starts: its small row becomes the big one)
                going = part(k, 0.05, 0.5)
                out.append(Shot(url, s.how, s.pm, at, s.size, s.alpha * (1 - going)))
                out.append(Shot(url, n.how, n.pm, at, n.size, part(k, 0.25, 0.75)))
            else:
                out.append(Shot(url, n.how, n.pm, at, n.size, mix(s.alpha, 1.0, k)))
        return out

    def _step(self, k):
        self.k = float(k)
        for s in self._new.values():
            if s.how == "run":   # Bun and its bar go on as it glides
                s.pm = picture(self._running_row)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setClipRegion(self._cover)
        self._ground(p)
        for s in self._now():
            p.setOpacity(s.alpha)
            p.drawPixmap(s.at, s.pm)
        p.end()


class Veil(QWidget):
    """The card's own colour closing over the list (`shut`, 0..1) while the card folds."""

    def __init__(self, card: QWidget, ground: Callable[[QPainter], None]):
        super().__init__(card)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self._ground = ground
        self.shut = 0.0
        self.hide()

    def pose(self, rect: QRect, shut: float):
        self.shut = shut
        self.setGeometry(rect)
        self.setVisible(shut > 0)
        self.raise_()
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setOpacity(self.shut)
        self._ground(p)
        p.end()
