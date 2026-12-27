"""Stream Deck keys drawn as cards in the board's look (the theme's colours and font, a
pad's picture, its name, hotkey and length, the glow while it plays). A key is small and
looked at from an arm away: its picture fills it. A pad's key is the pad; Stop all, Random
sound and the switches are the same card with an icon. /api/key_image sends them
(soundboard.control.api.remote). UI thread only.

A key is filled edge to edge (a card's own corners showed as black notches), and its
outline and picture are rounded like the key itself (KEY_RADIUS): the Stream Deck rounds
its keys, and a square outline was cut off at the corners."""
from __future__ import annotations

import hashlib
import math
import re

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QTextBoundaryFinder,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QWidget

from soundboard.i18n import _
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.controls.seek import fmt_len

SIZE = 144      # pixels: the biggest Stream Deck keys; it scales the picture down for the rest
CARD = 96       # the card is laid out this big (as on the board) and drawn at SIZE
MIN_SIZE, MAX_SIZE = 72, 288
FLASH = 0.4     # playing: how much of its colour washes over the key (0..1)
EDGE = 2        # a pad card leaves this much round itself (for its glow): cut off on a key
KEY_RADIUS = 14  # a Stream Deck key's own rounded corners, on the CARD scale (~14 %)
LEVELS = ("volume", "speed", "pitch")   # keys that turn one of these up, down or set it
LEVEL_GROW = 1.4  # their footer (the level) is what you look at: this much bigger
NAME_PT = 10.5   # the name's size
# a picture is darkened towards the bottom so the words read on it: (where 0..1, black's alpha)
PIC_SHADE = ((0.0, 100), (0.55, 150), (1.0, 205))
FOOT_GROW = 1.4  # the most a small key's footer text grows (it fills the footer then)

# the keys that aren't a pad: what they say (on, off) and their icon
CONTROLS = {
    "stop": ("stop", lambda on: _("Stop all")),
    "random": ("dice", lambda on: _("Random sound")),
    "live": ("switch", lambda on: _("Live") if on else _("Muted")),
    "voice": ("switch", lambda on: _("Voice changer")),
    "mic": ("switch", lambda on: _("My mic")),
    "hotkeys": ("switch", lambda on: _("Hotkeys")),
    "hear": ("switch", lambda on: _("Hear mic output")),
    "mic_gate": ("switch", lambda on: _("My mic")),
    "pause": ("pause", lambda on: _("Paused") if on else _("Pause")),
    "radio": ("radio", lambda on: _("Radio")),
    "radio_live": ("switch", lambda on: _("Radio")),
    "radio_hear": ("switch", lambda on: _("Radio")),
    "alerts": ("switch", lambda on: _("Alerts")),
    "chat": ("switch", lambda on: _("Chat")),
    "voice_pick": ("voice", lambda on: _("Voice")),
    "say": ("say", lambda on: _("Say")),
    "last": ("replay_last", lambda on: _("Last")),
    "replay": ("clip", lambda on: _("Instant replay")),
    "category": ("folder", lambda on: _("Category")),
    "mode": ("mode", lambda on: _("Sound")),
    "fx": ("fx", lambda on: _("Effects")),
    "reset": ("reset", lambda on: _("Reset")),
    "queue": ("queue", lambda on: _("Up next")),
    "app": ("app", lambda on: _("Apps")),
    "page": ("page", lambda on: _("Category")),
    # one up, one down, or set to a level (lit while it's there)
    **{f"{k}{end}": (f"{k}{sign}", say)
       for k, say in (("volume", lambda on: _("Volume")), ("speed", lambda on: _("Speed")),
                      ("pitch", lambda on: _("Pitch")))
       for end, sign in (("_up", "+"), ("_down", "-"), ("_set", ""))},
    "empty": ("empty", lambda on: ""),
}
_LIT_ICONS = {"switch", "pause", "radio", "voice", "folder", "mode", "fx", "app",
              *LEVELS}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def look(meta: SoundMeta, theme: str) -> str:
    """A short tag that changes whenever the pad's key would: a plugin keeps the picture
    it has until then."""
    bits = (meta.name, meta.color, meta.image, meta.hotkey, f"{meta.duration:.1f}", theme)
    return hashlib.sha1("\0".join(map(str, bits)).encode()).hexdigest()[:10]


def controls_look(theme: str, language: str) -> str:
    """The same for the Stop / Random / switch keys: they change with the theme and the
    language only."""
    return hashlib.sha1(f"{theme}\0{language}".encode()).hexdigest()[:10]


def two_lines(name: str, fm: QFontMetrics, width: int) -> str:
    """The name over at most two lines `width` wide, the second cut short with "…": a
    key is narrower than a card, and one line left "Sad Trom…"."""
    name = " ".join(name.split())
    # where a line may end: after a space, or between two characters in Japanese or Chinese
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Line, name)
    units = name.encode("utf-16-le")   # Qt counts in these: an emoji is two
    first = ""
    while (end := finder.toNextBoundary()) > 0:
        part = units[:2 * end].decode("utf-16-le")
        if "가" <= part[-1] <= "힣" and end * 2 < len(units):
            continue   # Korean has spaces: not in the middle of a word
        part = part.rstrip()
        if fm.horizontalAdvance(part) > width:
            break
        first = part
    if not first:   # one word wider than the key
        return fm.elidedText(name, Qt.TextElideMode.ElideRight, width)
    rest = name[len(first):].lstrip()
    return first + ("\n" + fm.elidedText(rest, Qt.TextElideMode.ElideRight, width) if rest else "")


def png(meta: SoundMeta, playing: bool = False, size: int = SIZE,
        progress: float = 0.0) -> bytes:
    """A pad's key as a `size` x `size` PNG; `playing` draws it lit up, as on the board."""
    from soundboard.sounds.boards import thumbs

    if meta.image:   # the board reads pictures in the background: this one is needed now
        thumbs.load_now(meta.image)
    prog = max(0.0, min(1.0, float(progress))) if playing else 0.0
    return _encode(_card(meta, playing, size, progress=prog)[0])


def control_png(kind: str, on: bool, size: int = SIZE, label: str = "",
                sub: str | None = None, color: str = "") -> bytes:
    """Stop all / Random sound / a switch / action control (`kind`, a CONTROLS key) as a key:
    the pad card with the theme's accent (or custom `color`), its name (or `label`), an icon,
    and an optional footer (`sub`) and active glow."""
    from soundboard.ui.kit.widgets import pad_colours

    icon, default_label = CONTROLS[kind]
    C = pad_colours()
    switch = icon == "switch"
    text = (label or "").strip()[:48] or default_label(on)
    if _HEX.fullmatch(color):
        card_color = color
    elif icon == "stop" and on:
        card_color = C["error_text"].name()
    else:
        card_color = C["accent"].name()
    meta = SoundMeta(id=f"key:{kind}", name=text, file="", color=card_color)
    if sub is not None:
        foot = sub.strip()[:24]
    elif switch and kind != "live":
        foot = _("On") if on else _("Off")
    else:
        foot = ""
    lit = bool(on) and (icon in _LIT_ICONS or (icon == "stop" and bool(sub)))
    pm, name, below = _card(meta, lit, size, foot,
                            grow=LEVEL_GROW if icon.rstrip("+-") in LEVELS else 1.0)
    if icon != "empty":
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _icon(p, icon, on, C, two=("\n" in name), below=below)
        p.end()
    return _encode(pm)


def _card(meta: SoundMeta, lit: bool, size: int,
          foot: str | None = None, progress: float = 0.0,
          grow: float = 1.0) -> tuple[QPixmap, str, float]:
    """The card as a pixmap, its name as drawn (on two lines: a newline in it), and where
    the name ends (on the CARD scale)."""
    from soundboard.sounds.boards import thumbs
    from soundboard.ui.kit import lite, widgets
    from soundboard.ui.kit import pad as padkit
    from soundboard.ui.kit.visuals.pixels import snap_to_pixels

    class KeyPad(widgets.Pad):
        """A pad drawn for a key: its picture (or a wash of its colour) over all of it,
        its name on top, the hotkey and length along the foot."""
        below: float = 0.0   # where the name ends

        def devicePixelRatioF(self):   # its picture is fitted at the key's pixels, not
            return size / CARD         # the screen's: scaled up after, it was blocky

        def _key_name(self, room: QRectF) -> tuple[QFont, Qt.AlignmentFlag]:
            f = QFont(self.font())
            f.setBold(True)
            f.setPointSizeF(NAME_PT)
            flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            self.shown = two_lines(self.meta.name, QFontMetrics(f), room.toRect().width())
            drawn = QFontMetrics(f).boundingRect(room.toRect(), flags, self.shown)
            self.below = drawn.bottom() - EDGE
            return f, flags

        def _key_foot(self, room: QRectF) -> tuple[QFont, str, tuple[str, int] | None]:
            """The last line: (font, its right-hand text, the hotkey badge's (text,
            width) or None)."""
            f, right, _badge = self._footer()
            f = QFont(f)
            f.setBold(False)
            if size < SIZE:
                # the board's 8.5 pt, drawn at 72 px, was a few pixels high: bigger
                # on a small key (up to FOOT_GROW)
                f.setPointSizeF(f.pointSizeF() * min(FOOT_GROW, max(1.0, SIZE * 0.7 / size)))
            if foot is not None:
                if grow > 1 and size >= SIZE:   # (a small key's has grown already)
                    f.setPointSizeF(f.pointSizeF() * grow)
                return f, foot, None
            hk = padkit._badge_text(self.meta.hotkey)
            fm = QFontMetrics(f)
            w = fm.horizontalAdvance(hk) + 12
            if not hk or w > room.width():
                return f, right, None
            if size < SIZE or w > room.width() * 0.68:
                # a key is always 96 wide: a long hotkey ("Ctrl+Alt+7") goes over the
                # length instead, when the two don't fit side by side (the length
                # without its ⟳ / FX marks first)
                length = fmt_len(self.meta.duration)
                for text in (right, length if right.endswith(length) else "", ""):
                    if w + 6 + fm.horizontalAdvance(text) <= room.width():
                        break
                right = text
            return f, right, (hk, w)

        def _key_picture(self, r: QRectF) -> QPixmap | None:
            if not self.meta.image:
                return None
            dpr = self.devicePixelRatioF()
            return thumbs.fitted(self.meta.image, math.ceil(r.width() * dpr),
                                 math.ceil(r.height() * dpr), dpr, PIC_SHADE, KEY_RADIUS,
                                 waiter=self)

        def _paint_card(self, p: QPainter):
            snap_to_pixels(p)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = QRectF(self.rect()).adjusted(EDGE, EDGE, -EDGE, -EDGE)
            C, accent = widgets.pad_colours(), QColor(self.meta.color)
            path = QPainterPath()
            path.addRoundedRect(r, KEY_RADIUS, KEY_RADIUS)
            p.fillPath(path, C["card"])
            pic = self._key_picture(r)
            if pic is not None:
                p.drawPixmap(r.topLeft(), pic)
            else:   # its colour as a soft wash from the top
                tint = QLinearGradient(0, r.top(), 0, r.bottom())
                top, clear = QColor(accent), QColor(accent)
                top.setAlpha(32)
                clear.setAlpha(0)
                tint.setColorAt(0.0, top)
                tint.setColorAt(0.75, clear)
                p.fillPath(path, tint)
            if self.progress is not None:
                self._key_lit(p, r, path, accent)
            room = r.adjusted(10, 12, -10, -24)
            f, flags = self._key_name(room)
            p.setFont(f)
            if pic is not None:   # a soft shadow keeps it readable on any picture
                p.setPen(QColor(0, 0, 0, 200))
                p.drawText(room.translated(1, 1), flags, self.shown)
            p.setPen(QColor("#ffffff") if pic is not None else C["text_hi"])
            p.drawText(room, flags, self.shown)
            room = r.adjusted(10, r.height() - 24, -10, -6)
            f, right, badge = self._key_foot(room)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255, 200) if pic is not None else C["muted"])
            p.drawText(room, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)
            if badge is not None:
                box = QRectF(room.left(), room.top() + 1, badge[1], room.height() - 2)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(C["badge"])
                p.drawRoundedRect(box, 5, 5)
                p.setPen(C["badge_text"])
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, badge[0])

        def _key_lit(self, p: QPainter, r: QRectF, path: QPainterPath, accent: QColor):
            """It plays (or is on): washed and ringed in its colour, filling from the
            left as far as the sound has got."""
            p.save()
            p.setClipPath(path)
            done, wash, glow = QColor(accent), QColor(accent), QColor(accent)
            done.setAlpha(34)
            got = r.width() * (self.progress or 0.0)
            p.fillRect(QRectF(r.left(), r.top(), got, r.height()), done)
            if not lite.on():
                wash.setAlpha(int(90 * FLASH))
                p.fillPath(path, wash)
            p.fillRect(QRectF(r.left(), r.bottom() - 3, got, 3), accent)
            p.restore()
            p.setBrush(Qt.BrushStyle.NoBrush)
            glow.setAlpha(105)
            p.setPen(QPen(glow, 6))
            p.drawPath(path)
            p.setPen(QPen(accent, 2.2))
            p.drawPath(path)

    pad = KeyPad(meta, CARD)
    pad.shown = meta.name
    try:
        pad.setFixedSize(CARD + 2 * EDGE, CARD + 2 * EDGE)
        pad.state = "ready"
        pm = QPixmap(size, size)
        pm.setDevicePixelRatio(size / CARD)
        # see-through outside the key's curve: a rounded tile, lit or not. A colour there
        # left a pocket between a lit key's rounded glow and the square edge (and one
        # flat colour matched the card's gradient at the top only). No window background
        # either: a widget of its own paints the theme's behind it.
        pm.fill(Qt.GlobalColor.transparent)
        if lit:
            pad.progress = progress
        pad.render(pm, QPoint(-EDGE, -EDGE), renderFlags=QWidget.RenderFlag.DrawChildren)
    finally:
        pad.deleteLater()
    return pm, pad.shown, pad.below


def _pen(ink: QColor, width: float) -> QPen:
    """A rounded pen for the icons' strokes."""
    return QPen(ink, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


def _icon(p: QPainter, icon: str, on: bool, C: dict[str, QColor], two: bool = False,
          below: float = 0.0):
    """The control's icon between the name and the footer (logical CARD x CARD); lower
    and a little smaller under a name on two lines, clear of where it ends (`below`: a
    script with taller letters goes further down)."""
    if icon == "stop":   # red: the theme's own (its Stop all's pink read as purple-ish)
        ink = QColor(C["error_text"])
    elif icon in _LIT_ICONS:
        ink = QColor(C["accent"] if on else C["muted"])
    else:
        ink = QColor(C["accent"])
    cx, cy = CARD / 2, (min(66, max(61, below + 15)) if two else 55)
    p.translate(cx, cy)
    p.scale(0.8 if two else 0.92, 0.8 if two else 0.92)
    cx = cy = 0
    p.setPen(Qt.PenStyle.NoPen)
    if icon == "stop":
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(cx - 13, cy - 13, 26, 26), 6, 6)
    elif icon == "dice":
        p.setPen(QPen(ink, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(cx - 15, cy - 15, 30, 30), 7, 7)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        for dx, dy in ((-7, -7), (0, 0), (7, 7)):
            p.drawEllipse(QRectF(cx + dx - 3, cy + dy - 3, 6, 6))
    elif icon == "pause":
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(-11, -13, 8, 26), 3, 3)
        p.drawRoundedRect(QRectF(3, -13, 8, 26), 3, 3)
    elif icon == "radio":
        p.setBrush(ink)
        p.drawEllipse(QRectF(-4, -4, 8, 8))
        pen = _pen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r in (10, 16):
            p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), -45 * 16, 90 * 16)
            p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), 135 * 16, 90 * 16)
    elif icon == "voice":
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(-6, -15, 12, 18), 6, 6)
        pen = _pen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-12, -8, 24, 18), 180 * 16, 180 * 16)
        p.drawLine(QPointF(0, 10), QPointF(0, 15))
        p.drawLine(QPointF(-7, 15), QPointF(7, 15))
    elif icon == "say":
        pen = _pen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-16, -13, 32, 22), 7, 7)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawPolygon(QPolygonF([QPointF(-7, 9), QPointF(-12, 16), QPointF(-1, 9)]))
        for dx in (-7, 0, 7):
            p.drawEllipse(QRectF(dx - 2.2, -4.2, 4.4, 4.4))
    elif icon in ("replay_last", "reset"):
        pen = _pen(ink, 3)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-13, -13, 26, 26), 40 * 16, 290 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawPolygon(QPolygonF([QPointF(7, -15), QPointF(15, -7), QPointF(4, -5)]))
    elif icon == "clip":
        pen = QPen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(-14, -14, 28, 28))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["error_text"]))
        p.drawEllipse(QRectF(-7, -7, 14, 14))
    elif icon == "folder":
        pen = _pen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-16, -9, 32, 22), 5, 5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(-16, -13, 14, 6), 3, 3)
    elif icon == "mode":
        pen = _pen(ink, 3)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-14, -13, 28, 26), 0, 180 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(-16, -2, 7, 14), 3, 3)
        p.drawRoundedRect(QRectF(9, -2, 7, 14), 3, 3)
    elif icon == "fx":
        pen = _pen(ink, 2.6)
        p.setPen(pen)
        for x, ky in ((-11, -5), (0, 5), (11, -2)):
            p.drawLine(QPointF(x, -13), QPointF(x, 13))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawEllipse(QRectF(x - 4, ky - 4, 8, 8))
            p.setPen(pen)
    elif icon == "queue":
        pen = _pen(ink, 2.8)
        p.setPen(pen)
        for y in (-10, -2, 6):
            p.drawLine(QPointF(-15, y), QPointF(4, y))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawPolygon(QPolygonF([QPointF(8, -4), QPointF(17, 2), QPointF(8, 8)]))
    elif icon == "app":
        pen = QPen(ink, 2.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(-15, -13, 30, 26), 5, 5)
        p.drawLine(QPointF(-15, -5), QPointF(15, -5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawPolygon(QPolygonF([QPointF(-4, -1), QPointF(7, 4), QPointF(-4, 9)]))
    elif icon == "page":
        pen = _pen(ink, 3)
        p.setPen(pen)
        p.drawLine(QPointF(-6, -10), QPointF(-14, 0))
        p.drawLine(QPointF(-14, 0), QPointF(-6, 10))
        p.drawLine(QPointF(6, -10), QPointF(14, 0))
        p.drawLine(QPointF(14, 0), QPointF(6, 10))
    elif icon.rstrip("+-") in LEVELS:
        _level_icon(p, icon.rstrip("+-"), icon[-1], ink)
    else:   # a switch, as the board's own: filled with the knob right when on
        track = QRectF(cx - 20, cy - 11, 40, 22)
        if on:
            p.setBrush(ink)
            p.drawRoundedRect(track, 11, 11)
            p.setBrush(C["on_accent"])
            p.drawEllipse(QRectF(track.right() - 19, track.top() + 3, 16, 16))
        else:
            p.setPen(QPen(ink, 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(1, 1, -1, -1), 10, 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawEllipse(QRectF(track.left() + 4, track.top() + 4, 14, 14))


def _level_icon(p: QPainter, what: str, sign: str, ink: QColor):
    """A speaker (volume), a gauge (speed) or a note (pitch), with a + or - beside it on
    a key that turns it up or down."""
    steps = sign in ("+", "-")
    if steps:
        p.setPen(_pen(ink, 3.4))
        p.drawLine(QPointF(13, 0), QPointF(24, 0))
        if sign == "+":
            p.drawLine(QPointF(18.5, -5.5), QPointF(18.5, 5.5))
        p.translate(-7 if what == "volume" else -9, 0)
    p.setPen(_pen(ink, 2.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if what == "volume":
        p.setBrush(ink)
        p.drawPolygon(QPolygonF([QPointF(-14, -4), QPointF(-9, -4), QPointF(-2, -10),
                                 QPointF(-2, 10), QPointF(-9, 4), QPointF(-14, 4)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for r in ((7,) if steps else (7, 13)):
            p.drawArc(QRectF(-r, -r, 2 * r, 2 * r), -45 * 16, 90 * 16)
    elif what == "speed":
        p.drawArc(QRectF(-14, -11, 28, 28), -20 * 16, 220 * 16)
        p.drawLine(QPointF(0, 3), QPointF(6, -4))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawEllipse(QRectF(-3, 0, 6, 6))
    else:
        p.drawPolyline(QPolygonF([QPointF(-5, 9), QPointF(-5, -12), QPointF(9, -15),
                                  QPointF(9, 6)]))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawEllipse(QRectF(-13, 5, 9.5, 8))
        p.drawEllipse(QRectF(1, 2, 9.5, 8))


def _encode(pm: QPixmap) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    return bytes(data.data())
