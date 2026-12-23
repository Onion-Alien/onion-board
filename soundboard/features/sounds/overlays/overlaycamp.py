"""The picture behind the overlay in the editor's Position tab (overlaystage.py): Bun, Hoot and
the Onion Alien camping by a lake at night. It's one still (`draw_camp`), drawn again only when
its size or the theme changes. The tall things stand clear of where the overlay opens by default
(the top middle); the moon, the fire and the dark hills show how see-through it is."""
from __future__ import annotations

import math
import random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)

from soundboard.style import owl
from soundboard.ui.bun.brand import onionalien
from soundboard.ui.bun.draw.bunny import draw_bunny
from soundboard.ui.bun.skits.bunskitkit import paw
from soundboard.ui.kit.appearance import theme

INK = QColor("#2b2340")          # the mascots' outline
WARM, HOT = QColor("#ff9a3c"), QColor("#ffd27a")
SHORE, GROUND = 67.0, 86.6       # % of the height: where the lake ends, where they sit
CAMP_W = 164.0                   # the camp's width in % of the height (narrower: it shrinks)
FIRE = -1.0                      # where the fire is, from the middle


def _a(colour, alpha: int) -> QColor:
    c = QColor(colour)
    c.setAlpha(alpha)
    return c


def _down(top: float, bottom: float, *stops) -> QLinearGradient:
    g = QLinearGradient(0, top, 0, bottom)
    for at, colour in stops:
        g.setColorAt(at, QColor(colour))
    return g


def _glow(p: QPainter, x: float, y: float, rx: float, ry: float, colour, alpha: int):
    """Soft light: `alpha` in the middle, gone at the edge, falling off as light does."""
    g = QRadialGradient(0, 0, 1)
    for at, k in ((0, 1), (0.2, 0.66), (0.45, 0.28), (0.7, 0.08), (1, 0)):
        g.setColorAt(at, _a(colour, round(alpha * k)))
    p.save()
    p.translate(x, y)
    p.scale(rx, ry)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(0, 0), 1, 1)
    p.restore()


def _shape(*points) -> QPainterPath:
    path = QPainterPath(QPointF(*points[0]))
    for x, y in points[1:]:
        path.lineTo(x, y)
    path.closeSubpath()
    return path


def _ink(width: float = 0.75) -> QPen:
    return QPen(INK, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


def draw_camp(p: QPainter, w: float, h: float):
    """The scene filling 0, 0, w, h. Everything in it is measured in % of the height, from
    the middle of the width."""
    u = h / 100
    half = w / u / 2
    p.save()
    p.translate(w / 2, 0)
    p.scale(u, u)
    p.setPen(Qt.PenStyle.NoPen)
    # the theme's accent tints the night, a loud one no more than a quiet one
    night = theme.mix("#0c1230", theme.mix("#0c1230", theme.T["accent"], 0.4), 0.35)
    haze = theme.mix("#6f7fc4", theme.T["accent"], 0.28)
    _sky(p, half, night, haze)
    _hills(p, half, night, haze)
    _lake(p, half, night, haze)
    _woods(p, half, night)
    k = min(1.0, half * 2 / CAMP_W)
    _ground(p, half, night, k)
    p.save()
    p.translate(0, GROUND)       # narrower: smaller, still standing on the ground
    p.scale(k, k)
    p.translate(0, -GROUND)
    _camp(p, night, u * k * p.device().devicePixelRatioF())
    p.restore()
    _front(p, half, night)
    p.restore()


# ---------------------------------------------------------------- far away
def _moon_x(half: float) -> float:
    return -min(70.0, half * 0.78, half - 11)


def _sky(p: QPainter, half: float, night: str, haze: str):
    p.fillRect(QRectF(-half, 0, 2 * half, 100), _down(
        0, 62, (0, theme.mix(night, "#000000", 0.35)), (0.45, theme.mix(night, haze, 0.18)),
        (0.8, theme.mix(night, haze, 0.52)), (1, theme.mix(haze, "#ffc9a8", 0.35))))
    rng = random.Random(11)      # always the same stars
    # the Milky Way, up across the sky to the right
    for i in range(26):
        t = i / 25
        x, y = (-0.35 + t * 1.35) * half, 52 - t * 60 + rng.uniform(-3, 3)
        _glow(p, x, y, rng.uniform(13, 21), rng.uniform(6, 10),
              theme.mix(haze, "#ffffff", rng.uniform(0.1, 0.45)), 34)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(330):
        if i % 3:                # most are in it
            t = rng.random()
            x, y = (-0.35 + t * 1.35) * half + rng.gauss(0, 7), 52 - t * 60 + rng.gauss(0, 6)
        else:
            x, y = rng.uniform(-half, half), rng.uniform(0, 52)
        if not 0 <= y <= 54:
            continue
        size = rng.choice((0.14, 0.14, 0.18, 0.18, 0.24, 0.34))
        p.setBrush(_a(rng.choice(("#ffffff", "#ffffff", "#cfe0ff", "#ffe9c9")),
                      round(rng.uniform(90, 235) * (1 - y / 75))))
        p.drawEllipse(QPointF(x, y), size, size)
    for x, y, r in ((-0.36, 9, 1.7), (0.44, 34, 1.5), (0.63, 12, 1.1), (-0.93, 35, 1.3),
                    (-0.3, 38, 1.0), (0.86, 40, 1.4)):   # a few that twinkle
        _glow(p, x * half, y, r * 1.9, r * 1.9, "#dfe8ff", 120)
        star = QPainterPath(QPointF(x * half, y - r))
        for i in range(1, 5):
            a = i * math.pi / 2 - math.pi / 2
            star.quadTo(QPointF(x * half, y),
                        QPointF(x * half + math.cos(a) * r, y + math.sin(a) * r))
        p.setBrush(QColor("#ffffff"))
        p.drawPath(star)
    # a shooting star
    x, y = half * 0.62, 21
    tail = QLinearGradient(x, y, x - 17, y - 8)
    tail.setColorAt(0, _a("#ffffff", 240))
    tail.setColorAt(1, _a("#ffffff", 0))
    p.setBrush(tail)
    p.drawPath(_shape((x, y - 0.35), (x + 0.4, y + 0.3), (x - 17, y - 8)))
    _glow(p, x, y, 2, 2, "#ffffff", 190)
    # the moon
    x, y, r = _moon_x(half), 21, 8.5
    _glow(p, x, y, 42, 42, theme.mix(haze, "#ffffff", 0.6), 120)
    face = QRadialGradient(x - 2.5, y - 3, r * 1.7)
    face.setColorAt(0, QColor("#fffdf2"))
    face.setColorAt(0.6, QColor("#f7ecce"))
    face.setColorAt(1, QColor("#d9c7a4"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(face)
    p.drawEllipse(QPointF(x, y), r, r)
    p.setBrush(_a("#c9b48c", 95))
    for dx, dy, size in ((-3, -2.4, 1.9), (2.8, 1.6, 2.4), (-1.6, 4, 1.2), (3.2, -4, 1.1),
                         (-5.4, 2, 0.9)):
        p.drawEllipse(QPointF(x + dx, y + dy), size, size * 0.92)


def _hills(p: QPainter, half: float, night: str, haze: str):
    """Mountains, the far ones in the haze, the moon on their left sides."""
    ridges = (
        (0.60, ((-1.1, 56), (-0.86, 45), (-0.7, 51), (-0.47, 37), (-0.28, 49), (-0.1, 43),
                (0.1, 52), (0.36, 39), (0.55, 49), (0.74, 41), (0.95, 51), (1.1, 46))),
        (0.32, ((-1.1, 51), (-0.95, 54), (-0.7, 58), (-0.55, 54), (-0.3, 59), (-0.12, 53),
                (0.08, 58), (0.24, 52), (0.5, 58), (0.66, 50), (0.86, 57), (1.1, 51))))
    for far, tops in ridges:
        pts = [(x * half, y) for x, y in tops]
        p.setBrush(_down(36, 64, (0, theme.mix(night, haze, far)),
                         (1, theme.mix(night, haze, min(0.9, far + 0.3)))))
        p.drawPath(_shape((pts[0][0], 70), *pts, (pts[-1][0], 70)))
        for a, b, c in zip(pts, pts[1:], pts[2:]):
            if b[1] < a[1] and b[1] < c[1]:   # a peak: moonlight down one side of it
                lit = QLinearGradient(0, b[1], 0, b[1] + 12)
                lit.setColorAt(0, _a("#e6edff", round(130 * far)))
                lit.setColorAt(1, _a("#e6edff", 0))
                p.setBrush(lit)
                d = min(12.0, a[1] - b[1] + 3)
                left = b[0] - (b[0] - a[0]) * d / max(1.0, a[1] - b[1])
                p.drawPath(_shape(b, (b[0] + 1.2, b[1] + d * 0.35), (b[0] - 0.8, b[1] + d * 0.6),
                                  (b[0] + 0.6, b[1] + d), (left, b[1] + d)))


def _pine(p: QPainter, x: float, foot: float, tall: float, colour):
    """A pine: three skirts of branches, the lowest the widest."""
    tree = QPainterPath()
    tree.setFillRule(Qt.FillRule.WindingFill)
    tree.addRect(QRectF(x - tall * 0.025, foot - tall * 0.2, tall * 0.05, tall * 0.2))
    for top, bottom, wide in ((0.42, 0.9, 0.25), (0.2, 0.66, 0.19), (0.0, 0.4, 0.125)):
        t, b, r = foot - tall * (1 - top), foot - tall * (1 - bottom), tall * wide
        skirt = QPainterPath(QPointF(x, t))
        skirt.quadTo(QPointF(x + r * 0.35, (t + b) / 2 + tall * 0.04), QPointF(x + r, b))
        skirt.quadTo(QPointF(x + r * 0.5, b - tall * 0.015), QPointF(x, b + tall * 0.02))
        skirt.quadTo(QPointF(x - r * 0.5, b - tall * 0.015), QPointF(x - r, b))
        skirt.quadTo(QPointF(x - r * 0.35, (t + b) / 2 + tall * 0.04), QPointF(x, t))
        tree.addPath(skirt)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(colour)
    p.drawPath(tree)


def _lake(p: QPainter, half: float, night: str, haze: str):
    rng = random.Random(5)
    x = -half - 2
    while x < half + 2:          # the woods on the far side
        _pine(p, x, 61.5, rng.uniform(4.5, 9), QColor(theme.mix(night, haze, 0.2)))
        x += rng.uniform(1.3, 2.4)
    p.fillRect(QRectF(-half, 61, 2 * half, 40), _down(
        61, 76, (0, theme.mix(night, haze, 0.62)), (1, theme.mix(night, haze, 0.22))))
    mist = _down(57, 64, (0, _a(haze, 0)), (0.6, _a(theme.mix(haze, "#ffffff", 0.35), 95)),
                 (1, _a(haze, 0)))
    p.fillRect(QRectF(-half, 57, 2 * half, 7), mist)
    at = _moon_x(half)           # the moon on the water
    _glow(p, at, 66, 17, 8, "#fff3d0", 130)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(9):
        y, long = 62.2 + i * 1.15, 1.6 + i * 0.75 + rng.uniform(-0.5, 1.6)
        p.setBrush(_a("#fff6dc", 215 - i * 13))
        p.drawRoundedRect(QRectF(at - long + rng.uniform(-1, 1), y, long * 2, 0.42), 0.2, 0.2)
    for __ in range(26):         # ripples
        x, y = rng.uniform(-half, half), rng.uniform(63, 74)
        p.setBrush(_a("#dfe6ff", 30))
        p.drawRoundedRect(QRectF(x, y, rng.uniform(3, 9), 0.26), 0.13, 0.13)


def _woods(p: QPainter, half: float, night: str):
    """The trees round the camp, tall at the sides and none in the middle."""
    dark = theme.mix(night, "#04100f", 0.55)
    for side in (-1, 1):
        # (on the left they keep clear of the moon and its light on the water)
        trees = (((0.93, 73, 21, 0.09), (1.01, 76, 31, 0.0)) if side < 0 else
                 ((0.66, 71, 19, 0.16), (0.76, 72, 25, 0.12), (0.87, 74, 33, 0.07),
                  (0.99, 76, 44, 0.0)))
        for at, foot, tall, shade in trees:
            _pine(p, side * half * at, foot, tall, QColor(theme.mix(dark, "#6c86b8", shade)))


# ---------------------------------------------------------------- the camp
def _ground(p: QPainter, half: float, night: str, k: float):
    grass = theme.mix(night, "#2f5a4a", 0.62)
    bank = QPainterPath(QPointF(-half, SHORE + 5))
    bank.cubicTo(QPointF(-half * 0.55, SHORE + 3.5), QPointF(-half * 0.45, SHORE + 0.5),
                 QPointF(0, SHORE + 0.5))
    bank.cubicTo(QPointF(half * 0.5, SHORE + 0.5), QPointF(half * 0.6, SHORE + 3),
                 QPointF(half, SHORE + 2))
    bank.lineTo(half, 100)
    bank.lineTo(-half, 100)
    bank.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_down(SHORE, 100, (0, theme.mix(grass, "#8fb0c8", 0.14)), (0.4, grass),
                     (1, theme.mix(grass, "#000000", 0.62))))
    p.drawPath(bank)
    p.save()
    p.setClipPath(bank)          # the fire's light on it
    _glow(p, FIRE * k, GROUND - 2, 78 * k, 23 * k, WARM, 215)
    _glow(p, FIRE * k, GROUND - 1, 34 * k, 9 * k, HOT, 190)
    p.restore()
    rng = random.Random(3)
    for __ in range(int(half * 0.6)):   # tufts of grass
        x, y = rng.uniform(-half, half), rng.uniform(SHORE + 7, 97)
        near = max(0.0, 1 - math.hypot((x - FIRE) / 62, (y - GROUND) / 20))
        p.setBrush(QColor(theme.mix(theme.mix(grass, "#000000", 0.2), "#e8b25a", near * 0.55)))
        size = 0.6 + (y - SHORE) / 34
        for lean in (-0.8, 0.1, 0.9):
            blade = QPainterPath(QPointF(x - 0.28 * size, y))
            blade.quadTo(QPointF(x, y - size), QPointF(x + lean * size, y - 1.7 * size))
            blade.quadTo(QPointF(x + 0.3 * size, y - size), QPointF(x + 0.28 * size, y))
            p.drawPath(blade)


def _shadow(p: QPainter, x: float, y: float, r: float):
    """Under something by the fire, thrown away from it."""
    _glow(p, x + (x - FIRE) * 0.07, y, r, r * 0.2, "#05060f", 230)


def _camp(p: QPainter, night: str, px: float):
    """`px`: device pixels for one of the units it's drawn in."""
    _tent(p, 48, GROUND - 4)
    _lights(p)
    _glow(p, FIRE, GROUND - 9, 62, 40, WARM, 74)     # the fire lights the air
    _stump(p, -50, GROUND + 0.6)
    _stump(p, 25.5, GROUND + 1, 11.5, 5.0)
    _shadow(p, -25, GROUND + 1, 15)
    _mascot(p, QRectF(-62.5, GROUND - 34, 25, 30), px, -1, lambda q, r: owl.draw_owl(
        q, r, look=0.75, beak=0.25))
    _mascot(p, QRectF(-40.5, GROUND - 35, 30, 36), px, -1, _bun)
    _mascot(p, QRectF(12, GROUND - 35, 27, 32.4), px, 1, lambda q, r: onionalien.draw_alien(
        q, r, mouth_open=0.8))
    _fire(p, FIRE, GROUND)
    _lantern(p, 67, GROUND + 1.5)


def _mascot(p: QPainter, at: QRectF, px: float, side: int, draw):
    """One of them, drawn as everywhere in the app, then lit: warm on the side of the fire,
    the night on the other. `side`: which side of the fire they're on (-1 left)."""
    room = at.adjusted(-at.width() * 0.3, -at.height() * 0.3, at.width() * 0.3,
                       at.height() * 0.1)      # tall hats, ears, wide collars
    img = QImage(max(1, math.ceil(room.width() * px)), max(1, math.ceil(room.height() * px)),
                 QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    q = QPainter(img)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    q.scale(px, px)
    q.translate(-room.topLeft())
    draw(q, at)
    q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
    c, r = at.center(), at.width() * 0.62
    dark = QLinearGradient(c.x() + side * r, c.y() - r * 0.5, c.x() - side * r, c.y() + r * 0.4)
    dark.setColorAt(0, _a("#141a45", 120))
    dark.setColorAt(0.55, _a("#141a45", 26))
    dark.setColorAt(1, _a("#141a45", 0))
    q.fillRect(room, dark)
    warm = QRadialGradient(FIRE, GROUND - 7, abs(c.x() - FIRE) + r * 0.8)
    warm.setColorAt(0, _a(WARM, 105))
    warm.setColorAt(0.5, _a(WARM, 52))
    warm.setColorAt(1, _a(WARM, 0))
    q.fillRect(room, warm)
    q.end()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(room, img)


def _tent(p: QPainter, x: float, foot: float):
    """A ridge tent, its open door towards us, a light on inside. Its canvas is the theme's
    second colour, kept to what stands out from the woods."""
    cloth = theme.mix(theme.T["accent2"], "#e2703a", 0.6)
    shade, lit = theme.mix(cloth, "#1a1238", 0.45), theme.mix(cloth, "#ffd9a0", 0.35)
    top, left, right, back = (x - 5, foot - 33), (x - 25, foot), (x + 13, foot), x + 28
    _glow(p, x + 2, foot + 1, 36, 4.5, "#05060f", 210)
    p.setPen(_ink())
    for a, b in ((top, (x - 29, foot + 1)), ((back - 9, foot - 28), (back + 6, foot))):
        p.setPen(QPen(QColor("#d8cdb6"), 0.4))   # its ropes
        p.drawLine(QPointF(*a), QPointF(*b))
    side = QPainterPath(QPointF(*top))           # the roof going back
    side.quadTo(QPointF(x + 6, foot - 29), QPointF(back - 9, foot - 28))
    side.quadTo(QPointF(back - 3, foot - 13), QPointF(back, foot - 3))
    side.lineTo(*right)
    side.quadTo(QPointF(x + 5, foot - 14), QPointF(*top))
    p.setPen(_ink())
    p.setBrush(_down(foot - 32, foot, (0, theme.mix(shade, lit, 0.35)), (1, shade)))
    p.drawPath(side)
    front = QPainterPath(QPointF(*top))
    front.quadTo(QPointF(x + 5, foot - 14), QPointF(*right))
    front.lineTo(*left)
    front.quadTo(QPointF(x - 14, foot - 14), QPointF(*top))
    glow = QLinearGradient(left[0], foot, right[0], foot - 10)
    glow.setColorAt(0, QColor(lit))
    glow.setColorAt(1, QColor(cloth))
    p.setBrush(glow)
    p.drawPath(front)
    door = QPainterPath(QPointF(x - 5, foot - 25))
    door.quadTo(QPointF(x + 1, foot - 11), QPointF(x + 5, foot))
    door.lineTo(x - 16, foot)
    door.quadTo(QPointF(x - 10, foot - 11), QPointF(x - 5, foot - 25))
    inside = QRadialGradient(x - 5, foot - 8, 19)
    inside.setColorAt(0, QColor("#fff0b8"))
    inside.setColorAt(0.45, QColor("#ffc45e"))
    inside.setColorAt(1, QColor("#b9572b"))
    p.setBrush(inside)
    p.drawPath(door)
    for out, tie in ((-1, x - 16), (1, x + 5)):  # its flaps, rolled to the sides
        flap = QPainterPath(QPointF(x - 5, foot - 25))
        flap.quadTo(QPointF(x - 5 + out * 5.5, foot - 13), QPointF(tie, foot))
        flap.lineTo(tie + out * 3.4, foot)
        flap.quadTo(QPointF(x - 5 + out * 9.5, foot - 13), QPointF(x - 5, foot - 25))
        p.setBrush(QColor(lit if out < 0 else theme.mix(cloth, "#ffffff", 0.12)))
        p.drawPath(flap)


def _lights(p: QPainter):
    """A string of lights from the tent to the pole by Hoot's stump."""
    a, b = QPointF(43, GROUND - 37), QPointF(-64, GROUND - 37)
    p.setPen(QPen(QColor("#5d4630"), 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(b, QPointF(b.x() - 1, GROUND - 3))
    wire = QPainterPath(a)
    wire.quadTo(QPointF(-11, GROUND - 25), b)
    p.setPen(QPen(QColor("#1b1a2c"), 0.35))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(wire)
    colours = ("#ffd36b", "#ff8f6b", "#8fe3c0", "#9cc4ff", "#ff9fce")
    n = 13
    for i in range(1, n):
        at = wire.pointAtPercent(i / n)
        c = QColor(colours[i % len(colours)])
        _glow(p, at.x(), at.y() + 1, 3.6, 3.6, c, 150)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.mix(c.name(), "#ffffff", 0.45)))
        p.drawEllipse(QPointF(at.x(), at.y() + 1.0), 0.72, 0.95)


def _stump(p: QPainter, x: float, foot: float, r: float = 9.5, tall: float = 6.0):
    _shadow(p, x, foot, r * 1.35)
    trunk = QPainterPath(QPointF(x - r * 0.86, foot - tall))
    trunk.quadTo(QPointF(x - r * 0.84, foot - 1.5), QPointF(x - r, foot - 0.2))
    trunk.quadTo(QPointF(x, foot + 1.9), QPointF(x + r, foot - 0.2))
    trunk.quadTo(QPointF(x + r * 0.84, foot - 1.5), QPointF(x + r * 0.86, foot - tall))
    trunk.closeSubpath()
    bark = QLinearGradient(x - r, 0, x + r, 0)
    near, far = (0, 1) if x > FIRE else (1, 0)
    bark.setColorAt(near, QColor("#b5733f"))
    bark.setColorAt(far, QColor("#432b2b"))
    p.setPen(_ink())
    p.setBrush(bark)
    p.drawPath(trunk)
    p.setBrush(QColor("#d9a468"))
    p.drawEllipse(QPointF(x, foot - tall), r * 0.86, r * 0.24)
    p.setPen(QPen(QColor("#a87443"), 0.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(x, foot - tall), r * 0.5, r * 0.13)


def _bun(p: QPainter, r: QRectF):
    """Bun, a marshmallow on a stick over the fire in his paw."""
    draw_bunny(p, r, look=0.8, mouth=0.45, nod=3, hold=(None, (81, 92)))
    s = r.width() / 100          # his canvas is 100 x 120
    hand = r.topLeft() + QPointF(81, 92) * s
    end = QPointF(FIRE - 4.5, GROUND - 14.5)
    back = hand - (end - hand) * 0.35
    p.setPen(QPen(INK, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(back, end)
    p.setPen(QPen(QColor("#b98148"), 0.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(back, end)
    p.save()
    p.translate(end)
    p.rotate(math.degrees(math.atan2(end.y() - hand.y(), end.x() - hand.x())))
    soft = QLinearGradient(0, -2, 0, 2.2)
    soft.setColorAt(0, QColor("#fffaf0"))
    soft.setColorAt(0.55, QColor("#ffe9c4"))
    soft.setColorAt(1, QColor("#d9964e"))
    p.setPen(_ink(0.6))
    p.setBrush(soft)
    p.drawRoundedRect(QRectF(-2.1, -1.9, 4.6, 3.8), 1.3, 1.3)
    p.restore()
    p.save()
    p.translate(r.topLeft())
    p.scale(s, s)
    paw(p, 81, 92, -20)
    p.restore()


def _flame(x: float, foot: float, wide: float, tall: float, lean: float) -> QPainterPath:
    """One tongue of the fire, leaning `lean` at its tip."""
    f = QPainterPath(QPointF(x + lean, foot - tall))
    f.cubicTo(QPointF(x + lean * 0.4 + wide * 0.1, foot - tall * 0.72),
              QPointF(x + wide, foot - tall * 0.55), QPointF(x + wide, foot - tall * 0.25))
    f.cubicTo(QPointF(x + wide, foot + tall * 0.04), QPointF(x - wide, foot + tall * 0.04),
              QPointF(x - wide, foot - tall * 0.25))
    f.cubicTo(QPointF(x - wide, foot - tall * 0.5),
              QPointF(x + lean * 0.4 - wide * 0.35, foot - tall * 0.62),
              QPointF(x + lean, foot - tall))
    f.closeSubpath()
    return f


def _fire(p: QPainter, x: float, foot: float):
    _glow(p, x, foot - 1, 13, 3, "#1a0c10", 255)      # ash
    for dx, dy in ((-6.6, -1.7), (-3.4, -2.3), (3.4, -2.3), (6.6, -1.7)):   # stones behind
        _stone(p, x + dx, foot + dy, 1.9)
    p.setPen(_ink())
    for tilt in (-17, 17):       # two logs, crossed
        p.save()
        p.translate(x, foot - 2.6)
        p.rotate(tilt)
        p.setBrush(QColor("#7a4a2c"))
        p.drawRoundedRect(QRectF(-8.6, -1.3, 17.2, 2.6), 1.3, 1.3)
        p.setBrush(QColor("#d9a468"))
        end = 7.6 if tilt < 0 else -7.6
        p.drawEllipse(QPointF(end, 0), 0.9, 1.3)
        p.restore()
    p.setPen(Qt.PenStyle.NoPen)
    _glow(p, x, foot - 7, 17, 17, HOT, 185)
    base = foot - 1.8
    red = QPainterPath()
    red.setFillRule(Qt.FillRule.WindingFill)
    for dx, wide, tall, lean in ((-2.9, 2.6, 10, -1.6), (0, 4.4, 17, 1.1), (3.0, 2.5, 11.5, 1.9)):
        red.addPath(_flame(x + dx, base, wide, tall, lean))
    for flames, top, bottom in (
            (red.simplified(), "#ff5a2a", "#ff8a2c"),
            (_flame(x - 0.1, base, 3.5, 12, 0.7).united(_flame(x + 2.6, base, 1.7, 7, 1.2)),
             "#ff9d2e", "#ffc24a"),
            (_flame(x - 0.3, base, 2.2, 7, 0.3), "#ffe27a", "#fff8dc")):
        p.setBrush(_down(base - 16, base, (0, top), (1, bottom)))
        p.drawPath(flames)
    for dx, dy, size in ((-2.6, 19, 0.42), (2.8, 20.5, 0.5), (-1.2, 22.5, 0.34), (5.6, 16.5, 0.34),
                         (1.0, 27, 0.3), (-4.6, 21, 0.28), (4.4, 24.5, 0.28)):   # sparks
        _glow(p, x + dx, foot - dy, size * 3.4, size * 3.4, WARM, 190)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffe3a0"))
        p.drawEllipse(QPointF(x + dx, foot - dy), size, size)
    for dx, dy in ((-8.3, 0), (-4.4, 1.1), (0, 1.5), (4.4, 1.1), (8.3, 0)):   # stones in front
        _stone(p, x + dx, foot + dy, 2.2)


def _stone(p: QPainter, x: float, y: float, r: float):
    lit = QRadialGradient(x + (FIRE - x) * 0.18, y - r * 0.7, r * 1.7)
    lit.setColorAt(0, QColor("#e2a77c"))
    lit.setColorAt(0.5, QColor("#8b7d8c"))
    lit.setColorAt(1, QColor("#4e4a66"))
    p.setPen(_ink(0.6))
    p.setBrush(lit)
    p.drawEllipse(QPointF(x, y), r, r * 0.72)


def _lantern(p: QPainter, x: float, foot: float):
    _glow(p, x + 0.6, foot, 5, 1.1, "#05060f", 230)
    _glow(p, x, foot - 4, 14, 14, HOT, 150)
    p.setPen(_ink(0.7))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(x - 2, foot - 11, 4, 5), 0, 180 * 16)
    p.setBrush(QColor("#fff0b8"))
    p.drawRoundedRect(QRectF(x - 2, foot - 7, 4, 5.4), 1, 1)
    p.setBrush(QColor("#4b5578"))
    p.drawRoundedRect(QRectF(x - 2.6, foot - 1.9, 5.2, 1.9), 0.6, 0.6)
    p.drawRoundedRect(QRectF(x - 2.3, foot - 8.4, 4.6, 1.7), 0.8, 0.8)


def _front(p: QPainter, half: float, night: str):
    """Dark grass close by, in the corners, and the edges a little darker: a frame."""
    dark = QColor(theme.mix(night, "#000000", 0.45))
    rng = random.Random(8)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(dark)
    for side in (-1, 1):
        x = 0.0
        while x < half * 0.42:
            tall = 11 * (1 - x / (half * 0.42)) ** 1.3 * rng.uniform(0.6, 1.1) + 1.2
            lean = rng.uniform(-1, 2.6)
            at = side * (half - x)
            blade = QPainterPath(QPointF(at - 0.8, 101))
            blade.quadTo(QPointF(at - 0.3, 100 - tall * 0.6), QPointF(at - side * lean, 100 - tall))
            blade.quadTo(QPointF(at + 0.7, 100 - tall * 0.5), QPointF(at + 0.8, 101))
            p.drawPath(blade)
            x += rng.uniform(0.6, 1.3)
    edge = QRadialGradient(0, 0, 1)
    edge.setColorAt(0.72, _a("#02030a", 0))
    edge.setColorAt(1, _a("#02030a", 120))
    p.save()
    p.translate(0, 52)
    p.scale(half * 1.35, 68)
    p.fillRect(QRectF(-1, -1, 2, 2), edge)
    p.restore()
