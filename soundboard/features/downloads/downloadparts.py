"""The download card's parts (features/downloads/downloadbar.py): its smooth progress bar, the
kind tag, the tick / cross flash when a pick ends, a pick's title
and source in words, the pictures' rounded corners and stand-in, and how strong the
accent glow is on this theme."""
from __future__ import annotations

import math
import re
import time
import urllib.parse

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget

from soundboard.ui.kit.appearance import theme
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.ui.kit import lite
from soundboard.ui.kit.appstate import active, pause_in_background
from soundboard.style.palettes import _contrast as contrast
from soundboard.features.downloads.downloadbits import BAR_H
from soundboard.features.downloads.downloadmotion import moves, part


GROOVE = 1.35   # the empty part of a progress line against its row


def _seen(colour: str, on: str, need: float) -> tuple[str, int]:
    """`colour`, moved towards the theme's brightest text until it stands out from `on` by
    `need`:1 (a dark accent on a dark line, a pale one on white), and by how much."""
    for i in range(0, 41):
        c = theme.mix(colour, theme.T["text_hi"], i / 40)
        if contrast(c, on) >= need:
            return c, i
    return theme.T["text_hi"], 41


_LINE_CACHE: dict[tuple[str, ...], tuple[QColor, QColor, QColor]] = {}


def line_colours(tone: str = "") -> tuple[QColor, QColor, QColor]:
    """(track, fill, the fill's far end) of a progress line on the card. The track is a
    groove, darker or lighter than the row but always seen (the line's whole length shows,
    however little is filled); the fill is at least 3:1 on it in every theme, on the groove
    that leaves the theme's own colour as it is. `tone`: "" the accent, running into the
    theme's second colour like the main buttons; "ok" or "error" how it ended."""
    T, mix = theme.T, theme.mix
    base = theme.status(tone) if tone else T["accent"]
    far = base if tone else mix(base, T.get("accent2") or base, 0.6)
    key = (T["card"], T["accent"], T["text_hi"], base, far)
    kept = _LINE_CACHE.get(key)
    if kept is None:
        row = mix(mix(T["card"], T["accent"], 0.12 * glow()), T["text"], 0.05)
        best = None
        for to in ("#000000", T["text_hi"], "#ffffff"):
            track = next((t for t in (mix(row, to, i / 50) for i in range(4, 40))
                          if contrast(t, row) >= GROOVE), None)
            if track is None:   # (a black card: nothing darker)
                continue
            moved = [_seen(x, track, 3.0) for x in (T["accent"], base, far)]
            if best is None or moved[0][1] < best[0][0][1]:
                best = moved, track
        assert best is not None   # (darker or lighter, one of them always shows)
        (_accent, near, end), track = best
        if len(_LINE_CACHE) > 64:
            _LINE_CACHE.clear()
        kept = _LINE_CACHE[key] = (QColor(track), QColor(near[0]), QColor(end[0]))
    return kept


class SmoothProgressBar(QWidget):
    """A thin progress line that only fills forward (soundboard/core/jobprogress.py) and
    glides to each new value. While a step has nothing to measure (the link looked up, the
    audio converted) a streak of light runs along it, so it's plainly busy. It ends green
    or red (`finish`)."""

    LAP_S = 1.35    # the streak, once along the line
    EASE = 9.0      # how quickly the fill catches up with its value (a second's worth)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(BAR_H)
        self._busy = True
        self._progress = 0.0          # 0.0 .. 1.0, where it's going
        self._shown = 0.0             # ... and where the line is now
        self._lit = 0.0               # the streak fading in and out
        self._lap = 0.0
        self._tone, self._toned = "", 0.0   # how it ended, and how far it has turned
        self._fade = 1.0
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # behind a game: still and up to date, no frames of its own
        pause_in_background(self, self._run, self._run)

    def set_busy(self, on: bool):
        """The streak along the line: on while a step can't say how far it is."""
        if on and not self._busy and self._lit <= 0:
            self._lap = 0.0
        self._busy = on
        self._run()

    def set_progress(self, frac: float, busy: bool = False):
        frac = max(0.0, min(1.0, float(frac)))
        if self._tone or frac < self._progress:   # another job: from the start, at once
            self._tone, self._toned = "", 0.0
            self._shown = frac
        self._progress = frac
        self.set_busy(busy)

    def finish(self, ok: bool):
        """It ended: filled up and green, or red where it stopped."""
        self._tone = "ok" if ok else "error"
        if ok:
            self._progress = 1.0
        self.set_busy(False)

    def set_fade(self, k: float):
        """How much of it shows, 0..1 (the pill's line coming in as the card folds)."""
        if k != self._fade:
            self._fade = k
            self.update()

    def _run(self):
        """Its clock runs only while something on it moves and somebody can see it."""
        still = not (self._busy or self._lit > 0 or self._shown != self._progress
                     or (self._tone and self._toned < 1))
        if still or not moves() or not self.isVisible() or not active():
            self._timer.stop()
            self._shown = self._progress
            self._lit = 1.0 if self._busy else 0.0
            self._toned = 1.0 if self._tone else 0.0
            if self._busy and not moves():
                self._lap = 0.5   # (lite mode: a still light in the middle)
        elif not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()
        self.update()

    def _tick(self):
        now = time.monotonic()
        dt, self._last = min(0.1, now - self._last), now
        gap = self._progress - self._shown
        self._shown += gap * (1 - math.exp(-dt * self.EASE))
        if abs(self._progress - self._shown) < 0.002:
            self._shown = self._progress
        self._lap = (self._lap + dt / self.LAP_S) % 1.0
        self._lit = (min(1.0, self._lit + dt / 0.2) if self._busy
                     else max(0.0, self._lit - dt / 0.2))
        if self._tone:
            self._toned = min(1.0, self._toned + dt / 0.22)
        self._run()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._run()

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def sizeHint(self) -> QSize:
        return QSize(180, BAR_H)

    def paintEvent(self, _e):
        if self.width() < 20:
            return   # squeezed to a dot between the words: it says nothing
        track, fill, far = line_colours()
        if self._tone:
            _track, *ended = line_colours(self._tone)
            fill, far = (QColor(theme.mix(c.name(), e.name(), self._toned))
                         for c, e in zip((fill, far), ended))
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._fade)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:   # it fills leftwards
            p.translate(self.width(), 0)
            p.scale(-1, 1)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, rad, rad)
        w = r.width() * self._shown
        filled = QRectF(0, 0, max(r.height(), w), r.height())
        if w > 0:
            along = QLinearGradient(0, 0, r.width(), 0)
            along.setColorAt(0.0, fill)
            along.setColorAt(1.0, far)
            p.setBrush(QBrush(along))
            p.drawRoundedRect(filled, rad, rad)
        if self._lit > 0:
            self._streak(p, r, filled if w > 0 else QRectF(), fill)
        p.end()

    def _streak(self, p: QPainter, r: QRectF, filled: QRectF, fill: QColor):
        """A streak of light with a soft tail, once along the whole line and again: in the
        fill's colour on the empty part, paler on the filled one."""
        long = max(28.0, r.width() * 0.32)
        k = self._lap
        k = k * k * (3 - 2 * k)   # off gently, slowing into the end
        head = (r.width() + long) * k
        whole = QPainterPath()
        whole.addRoundedRect(r, r.height() / 2, r.height() / 2)
        done = QPainterPath()
        if not filled.isEmpty():
            done.addRoundedRect(filled, r.height() / 2, r.height() / 2)
        pale = QColor(theme.mix(fill.name(), "#ffffff", 0.6))
        for clip, colour in ((whole.subtracted(done), fill), (done, pale)):
            if clip.isEmpty():
                continue
            g = QLinearGradient(head - long, 0, head, 0)
            for at, a in ((0.0, 0.0), (0.55, 0.45), (0.85, 1.0), (0.95, 1.0), (1.0, 0.0)):
                c = QColor(colour)
                c.setAlphaF(a * self._lit)
                g.setColorAt(at, c)
            p.save()
            p.setClipPath(clip)
            p.fillRect(QRectF(head - long, 0, long, r.height()), g)
            p.restore()


class BarSlot(QWidget):
    """The progress line's place under a row's words. The line itself runs on under the
    row's buttons to its far edge, so it's the same length whichever buttons show."""

    def __init__(self, bar: SmoothProgressBar, edge: int):
        super().__init__()
        self.setFixedHeight(BAR_H)
        self.setMinimumWidth(bar.minimumWidth())
        self._bar, self._edge = bar, edge   # `edge`: how far from the row's side it ends

    def put(self):
        row, at = self.parentWidget(), self.geometry()
        if row is None or self.isHidden():   # (the mini player's is beside the words)
            return
        if self.isRightToLeft():
            at.setLeft(self._edge)
        else:
            at.setRight(row.width() - 1 - self._edge)
        self._bar.setGeometry(at)

    def moveEvent(self, ev):
        super().moveEvent(ev)
        self.put()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.put()


class FadeLabel(QLabel):
    """A label that can be shown part-way (`set_fade`), in its style's own colour."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fade = 1.0

    def set_fade(self, k: float):
        if k != self._fade:
            self._fade = k
            self.update()

    def paintEvent(self, ev):
        if self._fade >= 1:
            super().paintEvent(ev)
            return
        p = QPainter(self)
        p.setOpacity(self._fade)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.drawText(self.contentsRect(), self.alignment(), self.text())
        p.end()


class KindTag(QWidget):
    """What a pick will do, as a status (an icon and a few words in the accent colour,
    no box): a filled "Add as sound" pill looked like a button to press."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("kindtag")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.icon = QLabel()
        self.icon.setFixedSize(12, 12)
        self.text = QLabel()
        self.text.setObjectName("kindtag")
        lay.addWidget(self.icon)
        lay.addWidget(self.text)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.kind, self.queued = "", False

    def set_kind(self, kind: str, queued: bool = False):
        self.kind, self.queued = kind, queued
        if queued:   # only Add as sound waits in the queue (Play once never does)
            text = _("Waiting to add")
            tip = _("Becomes a new sound on your board after the ones before it. "
                    "Nothing to press.")
        elif kind == "preview":
            text = _("Preview")
            tip = _("Preview (only you hear it)")
        elif kind == "play":
            text = _("Playing once")
            tip = _("Plays once when it's ready. It isn't added to your sounds.")
        else:
            text = _("Adding to sounds")
            tip = _("Becomes a new sound on your board when it's ready. Nothing to press.")
        self.text.setText(text)
        self.setToolTip(tip)
        self.retheme()

    def retheme(self):
        name = {"play": "play", "preview": "headphones"}.get(self.kind, "plus")
        icons.set_label_icon(self.icon, "plus" if self.queued else name, "live_text", size=12)


def _stroke(path: QPainterPath, points: list[tuple[float, float]], share: float):
    """The first `share` (0..1) of the line through `points`, added to `path`."""
    if share <= 0:
        return
    legs = [math.dist(a, b) for a, b in zip(points, points[1:])]
    left = sum(legs) * share
    path.moveTo(*points[0])
    for (ax, ay), (bx, by), leg in zip(points, points[1:], legs):
        k = min(1.0, left / leg)
        path.lineTo(ax + (bx - ax) * k, ay + (by - ay) * k)
        left -= leg
        if left <= 0:
            return


class Outcome(QWidget):
    """How a download ended, flashed for a moment: a small green tick in front of the
    picture (or Bun) when it worked, a red ✗ there when it didn't (the bar's background
    turns red then too: DownloadBar.paintEvent, under the words). No badge behind the
    mark; it's drawn in one stroke, stays a moment and fades. Clicks go through it."""

    SHOW_MS = 1000
    MARK = 20.0          # the tick's or ✗'s size, px

    def __init__(self, bar: QFrame):
        super().__init__(bar)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.ok = True
        self.spot = QRectF()   # the picture's box, in the bar's pixels (empty: no badge)
        self._k = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(self.SHOW_MS)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.hide)
        self.hide()

    def play(self, ok: bool, spot: QRectF):
        self.ok, self.spot = ok, spot
        bar = self.parentWidget()
        assert bar is not None   # made on the bar
        self.setGeometry(bar.rect())
        self.raise_()
        self.show()
        self._anim.stop()
        self._anim.start()

    def stop(self):
        self._anim.stop()
        self.hide()

    def running(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def k(self) -> float:
        return self._k

    def _step(self, k):
        if lite.on():   # (lite mode: there whole and still, then gone at once)
            k = 0.5 if k < 0.95 else 1.0
            if k == self._k:
                return
        self._k = float(k)
        self.update()
        bar = self.parentWidget()
        if not self.ok and bar is not None:
            bar.update()   # its red background fades with it

    def paintEvent(self, _e):
        k = self._k
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        red = QColor(theme.status("error"))
        if self.spot.isEmpty():
            p.end()
            return
        ms = k * self.SHOW_MS
        pop = part(ms, 0, 220)                                 # lands a little big, settles
        fade = 1.0 - part(ms, self.SHOW_MS - 220, self.SHOW_MS)
        size = 1.0 if lite.on() else 0.7 + 0.3 * pop + 0.22 * math.sin(math.pi * pop)
        u = self.MARK / 2 * size
        drawn = 1.0 if lite.on() else part(ms, 30, 260)       # ... drawn in one stroke
        c = self.spot.center()
        path = QPainterPath()
        if self.ok:
            strokes = [[(-0.8, 0.05), (-0.25, 0.6), (0.85, -0.6)]]
        else:
            strokes = [[(-0.62, -0.62), (0.62, 0.62)], [(0.62, -0.62), (-0.62, 0.62)]]
        for i, line in enumerate(strokes):
            share = part(drawn, i / len(strokes), (i + 1) / len(strokes))
            _stroke(path, [(c.x() + x * u, c.y() + y * u) for x, y in line], share)
        p.setBrush(Qt.BrushStyle.NoBrush)
        edge = QColor(theme.T["bg"]).darker(140)   # a thin dark edge: shows on any picture
        edge.setAlphaF(0.7 * fade)
        p.setPen(QPen(edge, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        mark = QColor(theme.status("ok") if self.ok else red)
        mark.setAlphaF(fade)
        p.setPen(QPen(mark, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        p.end()


AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus", ".webm", ".mp4")


def pretty_title(title: str) -> str:
    """A title as a person would write it: a file name loses its extension, and a name
    made of underscores or dashes ("my_cool-song") becomes words ("My Cool Song").
    A real title with spaces keeps its dashes ("Artist - Song")."""
    t = (title or "").strip()
    if t.lower().endswith(AUDIO_EXTS):
        t = t.rsplit(".", 1)[0]
    if " " not in t:   # a slug or file name
        t = t.replace("_", " ").replace("-", " ")
    else:
        t = t.replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if t and t == t.lower():
        t = t.title()
    return t


def source_of(url: str) -> tuple[str, str]:
    """(icon name, site name) for the page a sound comes from."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")

    def under(*domains):
        return any(host == d or host.endswith("." + d) for d in domains)
    if host == "music.youtube.com":
        return "ytmusic", "YouTube Music"
    if under("youtube.com", "youtu.be", "youtube-nocookie.com"):
        return "youtube", "YouTube"
    if under("soundcloud.com", "snd.sc"):
        return "soundcloud", "SoundCloud"
    if under("tiktok.com"):
        return "tiktok", "TikTok"
    if under("myinstants.com"):
        return "myinstants", "Myinstants"
    return "browser", host


_ROUNDED_CACHE: dict[tuple[int, int, int, int, float], QPixmap] = {}
_PLACEHOLDER_CACHE: dict[tuple[int, int, int, float, str, str, str], QPixmap] = {}


def _rounded(pm: QPixmap, w: int, h: int, radius: int, dpr: float) -> QPixmap:
    """`pm` filled into a w x h box (cropped, not squashed) with rounded corners."""
    key = (pm.cacheKey(), w, h, radius, dpr)
    cached = _ROUNDED_CACHE.get(key)
    if cached is not None:
        return cached
    out = QPixmap(round(w * dpr), round(h * dpr))
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(path)
    src = pm.scaled(round(w * dpr), round(h * dpr), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap(QRectF(0, 0, w, h), src, QRectF(
        (src.width() - w * dpr) / 2, (src.height() - h * dpr) / 2, w * dpr, h * dpr))
    p.end()
    if len(_ROUNDED_CACHE) >= 64:
        _ROUNDED_CACHE.clear()
    _ROUNDED_CACHE[key] = out
    return out


def _placeholder(w: int, h: int, radius: int, dpr: float) -> QPixmap:
    """The picture for a sound with none of its own (an MP3 link, a search card whose
    art hasn't come yet): the theme's accent in a soft gradient with a sound wave on it."""
    T = theme.T
    key = (w, h, radius, dpr, T["card"], T["accent"], T["live_text"])
    cached = _PLACEHOLDER_CACHE.get(key)
    if cached is not None:
        return cached
    out = QPixmap(round(w * dpr), round(h * dpr))
    out.setDevicePixelRatio(dpr)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0, QColor(theme.mix(T["card"], T["accent"], 0.75)))
    grad.setColorAt(1, QColor(theme.mix(T["card"], T["accent"], 0.25)))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(0, 0, w, h), radius, radius)
    side = round(h * 0.6)
    glyph = icons.pixmap("wave", round(side * dpr), T["live_text"])
    glyph.setDevicePixelRatio(dpr)
    p.drawPixmap(round((w - side) / 2), round((h - side) / 2), glyph)
    p.end()
    if len(_PLACEHOLDER_CACHE) >= 16:
        _PLACEHOLDER_CACHE.clear()
    _PLACEHOLDER_CACHE[key] = out
    return out


SOFT = 0.5   # the glow's strength when the theme's cards aren't its accent's colour


def theme_matches_accent() -> bool:
    """The theme's own cards are a shade of its accent: Lava's dark orange cards and
    orange accent, Ocean's navy and cyan. Then the banner's accent glow is the theme's
    look and shows in full; on Dark (near-black cards, a purple accent), Light or Royal
    (gold on violet) the same glow was all anyone saw, so it shows at half."""
    card, accent = QColor(theme.T["card"]), QColor(theme.T["accent"])
    hc, ha = card.hsvHueF(), accent.hsvHueF()
    if hc < 0 or ha < 0:   # a grey: no colour to match
        return False
    colour = card.hsvSaturationF() * card.valueF()   # how far from grey the cards are
    presence = max(0.0, min(1.0, (colour - 0.04) / 0.1))
    same_hue = max(0.0, math.cos(abs(hc - ha) * 2 * math.pi))   # 1 = the same colour
    return presence * same_hue >= 0.6


def glow() -> float:
    """The accent glow's strength: 1 on a theme it matches, else SOFT."""
    return 1.0 if theme_matches_accent() else SOFT
