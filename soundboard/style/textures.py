"""The themes' Textured style, shared by Onion Board and Onion Watch: each theme's
see-through texture (its `texture` token; texture_image() draws a tile in a theme's
colours, texture_style() tiles it on a stylesheet's surfaces) and the soft glow of its
accent colours behind the window (paint_glow()).

Part of the style kit (see __init__.py): imports nothing from either app.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
import hashlib
import math
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QRadialGradient)

from . import hooks
from .palettes import is_light_colour


def _ink(colour: str, alpha: float) -> QColor:
    c = QColor(colour)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def _carbon_tile(p: QPainter, size: int, light: QColor, dark: QColor) -> None:
    """2x2 twill weave: each cell a tow of fibres shaded across its width, the
    neighbouring cells turned 90 degrees, so it tiles into carbon fibre."""
    c = size / 2
    for i in range(2):
        for j in range(2):
            x, y = i * c, j * c
            if (i + j) % 2:
                g = QLinearGradient(QPointF(x, y), QPointF(x + c, y))
            else:
                g = QLinearGradient(QPointF(x, y), QPointF(x, y + c))
            g.setColorAt(0.0, dark)
            g.setColorAt(0.5, light)
            g.setColorAt(1.0, dark)
            p.fillRect(QRectF(x, y, c, c), g)


# Each texture: its tile size and which colour it draws with by default ("lift" = the
# theme's brightest text colour, "shade" = black, or a theme token like "accent2").
TEXTURES = {
    "carbon": (14, "lift"), "scanlines": (3, "shade"), "grid": (24, "accent2"),
    "dots": (12, "lift"), "diagonal": (12, "lift"),
    "ruled": (24, "accent2"), "waves": (32, "accent"),
    "crosshatch": (8, "lift"), "diamond": (20, "accent"), "scales": (24, "accent"),
    "embers": (96, "accent2"), "petals": (64, "accent2"), "dither": (2, "shade"),
    "halftone": (10, "shade"), "frost": (64, "lift"), "webs": (320, "lift"),
    "fireworks": (600, "accent"), "snow": (600, "lift"), "snow_bar": (240, "lift"),
    "aurora": (600, "accent"),
}
TEXTURE_TILE = {k: v[0] for k, v in TEXTURES.items()}

# Where each card starts a big tile (a fraction of it across and down), so two cards
# side by side or one above the other don't show the same bursts or webs lined up:
# the app gives each card one in turn (its "texshift" property). Small tiles can't
# line up visibly and keep one. Three, so neighbours in one column and in two differ: a
# stylesheet can't start a picture part way in, so each is a whole tile of its own in RAM
# (1.4 MB for a 600 px one; six of them took 10 MB with Christmas on).
SHIFTS = ((0, 0), (0.37, 0.61), (0.71, 0.23))
SHIFT_MIN_TILE = 160


def art_image(png: Iterable[str]) -> QImage:
    """A picture from a *_art.py file (PNG, base64). Its kind is given: left to work it out,
    Qt loads every picture plugin it has (a PDF reader among them), and they stay in RAM."""
    import base64
    # (PySide's stub says bytes; it only takes str)
    return QImage.fromData(base64.b64decode("".join(png)),
                           "PNG")  # pyright: ignore[reportArgumentType]


def _webs_image(size: int, ink: str, alpha: float) -> QImage:
    """Halloween's cobweb art (webs_art.py, white silk on black) as a `size` tile in
    `ink`, its brightest threads at `alpha`."""
    from .webs_art import WEBS_PNG
    shape = art_image(WEBS_PNG)
    if shape.width() != size:
        shape = shape.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(_ink(ink, 1.0))
    img.setAlphaChannel(shape.convertToFormat(QImage.Format.Format_Grayscale8))
    out = QImage(size, size, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(alpha)
    p.drawImage(0, 0, img)
    p.end()
    return out


def _fireworks_image(size: int, tk: dict[str, str], alpha: float) -> QImage:
    """Fireworks' bursts (fireworks_art.py, white sparks on black) as a `size` tile,
    swept from the theme's accent to its accent2 and back across the diagonal (once per
    tile, so it still meets itself), its brightest sparks at `alpha`."""
    from .fireworks_art import FIREWORKS_PNG
    shape = art_image(FIREWORKS_PNG)
    if shape.width() != size:
        shape = shape.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    sweep = QLinearGradient(QPointF(0, 0), QPointF(size / 4, size / 4))
    sweep.setSpread(QLinearGradient.Spread.ReflectSpread)
    sweep.setColorAt(0, QColor(tk["accent"]))
    sweep.setColorAt(1, QColor(tk["accent2"]))
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    p = QPainter(img)
    p.fillRect(img.rect(), sweep)
    p.end()
    img.setAlphaChannel(shape.convertToFormat(QImage.Format.Format_Grayscale8))
    out = QImage(size, size, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(alpha)
    p.drawImage(0, 0, img)
    p.end()
    return out


def _snow_image(size: int, ink: str, alpha: float, mini: bool = False) -> QImage:
    """Christmas' snowflake art (snow_art.py, white flakes on black) as a `size` tile in
    `ink`, its brightest flakes at `alpha`. `mini=True` uses the smaller flakes sized for
    slim control bars."""
    from .snow_art import SNOW_BAR_PNG, SNOW_PNG
    shape = art_image(SNOW_BAR_PNG if mini else SNOW_PNG)
    if shape.width() != size:
        shape = shape.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(_ink(ink, 1.0))
    img.setAlphaChannel(shape.convertToFormat(QImage.Format.Format_Grayscale8))
    out = QImage(size, size, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(alpha)
    p.drawImage(0, 0, img)
    p.end()
    return out


def _aurora_image(size: int, alpha: float, stars) -> QImage:
    """Northern Lights' curtains of light (aurora_art.py, in their own colours) as a `size`
    tile, the brightest at `alpha`, with a few faint stars (`stars`, a random.Random)."""
    from .aurora_art import AURORA_PNG
    art = art_image(AURORA_PNG)
    out = QImage(size, size, QImage.Format.Format_ARGB32)
    out.fill(Qt.GlobalColor.transparent)
    # stretched with a little of its other side round it, so its edges still meet
    n, m = art.width(), 8
    wide = QImage(n + 2 * m, n + 2 * m, QImage.Format.Format_ARGB32_Premultiplied)
    wide.fill(Qt.GlobalColor.transparent)
    p = QPainter(wide)
    for x in (m - n, m, m + n):
        for y in (m - n, m, m + n):
            p.drawImage(x, y, art)
    p.end()
    p = QPainter(out)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    p.setOpacity(alpha)
    p.drawImage(QRectF(0, 0, size, size), wide, QRectF(m, m, n, n))
    p.setOpacity(1.0)
    p.setPen(Qt.PenStyle.NoPen)
    for _ in range(46):
        r = stars.choice((0.6, 0.6, 0.8, 1.1))
        p.setBrush(_ink("#eaf4ff", stars.uniform(0.12, 0.38)))
        p.drawEllipse(QPointF(stars.uniform(2, size - 2), stars.uniform(2, size - 2)), r, r)
    p.end()
    return out


def texture_image(kind: str, tk: dict[str, str] | None = None, size: int | None = None) -> QImage:
    """One see-through tile of theme texture `kind`, in theme `tk`'s colours. It lies
    over a card's own colour, so hover and the theme's shades still show through, and
    every mark stays faint enough for text on top to read."""
    tk = tk or hooks.palette()
    size = size or TEXTURES.get(kind, (14, ""))[0]
    ink_key = tk.get("texture_ink") or TEXTURES.get(kind, (0, "lift"))[1]
    light = is_light_colour(tk["panel"])
    ink = ("#000000" if ink_key == "shade" or (ink_key == "lift" and light)
           else tk["text_hi"] if ink_key == "lift" else tk.get(ink_key, tk["accent"]))
    k = float(tk.get("texture_strength", 1.0))   # a theme can turn its texture up or down
    a = (lambda x: _ink(ink, x * k))
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    import random
    rng = random.Random(7)   # the same specks every time, so tiles meet without a seam
    if kind == "carbon":
        _carbon_tile(p, size, _ink("#ffffff", 0.07 * k), _ink("#000000", 0.30 * k))
    elif kind == "scanlines":   # a darker row every third pixel, like an old CRT
        p.fillRect(QRectF(0, 0, size, 1), a(0.28))
    elif kind == "grid":        # one lit line along the top and left of each tile
        p.fillRect(QRectF(0, 0, size, 1), a(0.13))
        p.fillRect(QRectF(0, 0, 1, size), a(0.13))
    elif kind == "dots":
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(a(0.10))
        r = size * 0.14
        for c in (0.25, 0.75):
            p.drawEllipse(QPointF(size * c, size * c), r, r)
    elif kind == "halftone":    # comic-book print dots
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(a(0.09))
        for cx, cy in ((0, 0), (size, 0), (0, size), (size, size), (size / 2, size / 2)):
            p.drawEllipse(QPointF(cx, cy), size * 0.2, size * 0.2)
    elif kind in ("frost", "embers"):   # fixed-seed specks
        n, alpha = {"frost": (220, 0.10), "embers": (40, 0.30)}[kind]
        for _ in range(n):
            x, y = rng.randrange(size), rng.randrange(size)
            img.setPixelColor(x, y, a(alpha * rng.uniform(0.4, 1.0)))
    elif kind == "diagonal":    # thin pinstripes, bottom-left to top-right
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(a(0.07), 1.5))
        for off in (-size, 0, size):
            p.drawLine(QPointF(off, size), QPointF(off + size, 0))
    elif kind == "crosshatch":
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(a(0.045), 1))
        for off in (-size, 0, size):
            p.drawLine(QPointF(off, size), QPointF(off + size, 0))
            p.drawLine(QPointF(off, 0), QPointF(off + size, size))
    elif kind == "ruled":       # notebook paper: one faint line per text row
        p.fillRect(QRectF(0, size - 1, size, 1), a(0.16))
    elif kind == "waves":
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(a(0.08), 1.2))
        import math
        path = QPainterPath(QPointF(0, size / 2))
        for x in range(1, size + 1):
            path.lineTo(QPointF(x, size / 2 + math.sin(x / size * 2 * math.pi) * size / 6))
        p.drawPath(path)
    elif kind == "diamond":     # a thin lattice, like damask wallpaper
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(a(0.08), 1))
        h = size / 2
        diamond = QPainterPath(QPointF(h, 0))
        for pt in ((size, h), (h, size), (0, h), (h, 0)):
            diamond.lineTo(QPointF(*pt))
        p.drawPath(diamond)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(a(0.12))
        p.drawEllipse(QPointF(h, h), 1.2, 1.2)
    elif kind == "scales":      # overlapping rings, like the layers of an onion
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(a(0.08), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        h = size / 2
        for cx, cy in ((0, h), (size, h), (h, size), (h, 0), (0, -h + size * 2), (size, h * 3)):
            for r in (h * 0.95, h * 0.6):
                p.drawEllipse(QPointF(cx, cy), r, r)
    elif kind == "petals":      # a few soft blossoms scattered across the tile
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(5):
            x, y, r = rng.uniform(4, size - 4), rng.uniform(4, size - 4), rng.uniform(1.5, 3)
            p.setBrush(a(0.20))
            p.drawEllipse(QPointF(x, y), r * 1.3, r)
    elif kind == "webs":        # cobwebs over the whole tile (webs_art.py), tinted
        p.drawImage(0, 0, _webs_image(size, ink, 0.11 * k))
    elif kind == "fireworks":   # bursts in both accents (fireworks_art.py)
        p.drawImage(0, 0, _fireworks_image(size, tk, 0.2 * k))
    elif kind in ("snow", "snow_bar"):  # mixed crystal snowflakes in icy white (snow_art.py)
        snow_ink = "#eaf6ff" if (not light and ink_key == "lift") else ink
        mini = (kind == "snow_bar")
        p.drawImage(0, 0, _snow_image(size, snow_ink, (0.18 if mini else 0.20) * k, mini=mini))
    elif kind == "aurora":      # curtains of light and a few stars (aurora_art.py)
        p.drawImage(0, 0, _aurora_image(size, 0.34 * k, rng))
    elif kind == "dither":      # a 1-pixel checkerboard, like 256-colour dithering
        img.setPixelColor(0, 0, a(0.10))
        img.setPixelColor(1, 1, a(0.10))
    p.end()
    return img


_texture_urls: dict[tuple, str] = {}


def texture_style(selector: str, tk: dict[str, str] | None = None) -> str:
    """A stylesheet rule tiling theme `tk`'s texture (default: the current theme's) on
    `selector`; "" when it has none. A big tile gets a rule per SHIFTS too, for the
    widgets whose "texshift" property picks one. Whether Textured is on is the app's to
    check."""
    tk = hooks.palette() if tk is None else tk
    if not (url := texture_url(tk)):
        return ""
    css = f'{selector} {{ background-image:url("{url}"); background-repeat:repeat-xy; }}\n'
    if TEXTURES[tk["texture"]][0] >= SHIFT_MIN_TILE:
        parts = [s.strip() for s in selector.split(",")]
        for i in range(1, len(SHIFTS)):
            if shifted := texture_url(tk, i):
                sel = ", ".join(f'{s}[texshift="{i}"]' for s in parts)
                css += f'{sel} {{ background-image:url("{shifted}"); }}\n'
    return css


def texture_url(tk: dict[str, str], shift: int = 0) -> str:
    """Theme `tk`'s texture tile as a file for a stylesheet ("" when it has none),
    started SHIFTS[`shift`] of the way in: made once, then remembered."""
    kind = tk.get("texture", "")
    if kind not in TEXTURES:
        return ""
    key = (kind, tk["panel"], tk["text_hi"], tk["accent"], tk["accent2"],
           tk.get("texture_ink", ""), tk.get("texture_strength", ""), shift)
    if url := _texture_urls.get(key):
        return url
    # named after the tile's own pixels, not its colours: a tile redrawn in a new version
    # gets a new file instead of the old drawing left in Temp by an older copy
    img = _shifted(texture_image(kind, tk), *SHIFTS[shift])
    pixels = bytes(img.constBits())[:img.sizeInBytes()]
    folder = Path(tempfile.gettempdir()) / "onion-style"
    path = folder / f"tex-{kind}-{hashlib.md5(pixels).hexdigest()[:10]}.png"
    try:
        folder.mkdir(exist_ok=True)
        if not path.exists():
            img.save(str(path))
    except OSError:
        return ""
    _texture_urls[key] = url = path.as_posix()
    return url


def _shifted(img: QImage, fx: float, fy: float) -> QImage:
    """Seamless tile `img` started `fx`, `fy` of the way in (it wraps round)."""
    if not (fx or fy):
        return img
    w, h = img.width(), img.height()
    dx, dy = round(fx * w), round(fy * h)
    out = QImage(w, h, img.format())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    for ox in (-dx, w - dx):
        for oy in (-dy, h - dy):
            p.drawImage(ox, oy, img)
    p.end()
    return out


# The Textured glow: soft blobs of the theme's two accent colours behind the cards,
# (centre x, centre y, radius) as fractions of the window, which colour, how strong.
AURORA = (((0.12, 0.0, 0.55), "accent", 0.22), ((0.95, 1.05, 0.6), "accent2", 0.14),
          ((0.6, 0.35, 0.45), "accent", 0.07))


# Cached glow pixmaps keyed by (w, h, dpr, light, accent, accent2) so repaints blit
# instead of rasterising three full-window radial gradients on every paintEvent. A
# window's is kept at a quarter of its size and stretched as it's painted: the glow has no
# detail to lose (3 of 255 shades off at most), and whole it took 8 MB of RAM in a 1080p
# window, 14 MB in a 1440p one. Kept to _GLOW_CACHE_BYTES, not a count: one per size a
# resize passed through adds up; the many small Appearance previews fit beside the
# window's without pushing it out.
_GLOW_CACHE_MAX = 64
_GLOW_CACHE_BYTES = 4 * 2**20
_GLOW_MAX_SIDE = 4096
_GLOW_BIG_PX = 400 * 300   # a window's, not a preview's: one theme's kept per size, and...
_GLOW_SHRINK = 4           # ...at one pixel for this many each way
_glow_cache: OrderedDict[tuple[int, int, float, bool, str, str], QPixmap] = OrderedDict()


def discard_glow_size(width: int, height: int) -> None:
    """Release the old window background on resize. Keep pictures at other sizes
    available for surfaces such as the Appearance previews."""
    for key in list(_glow_cache):
        if key[:2] == (width, height):
            del _glow_cache[key]


def _paint_glow_direct(p: QPainter, rect, origin: QPointF, width: float, height: float,
                       light: bool, tk: dict[str, str]) -> None:
    side = max(width, height)
    for (cx, cy, r), key, strength in AURORA:
        g = QRadialGradient(QPointF(origin.x() + cx * width, origin.y() + cy * height),
                            r * side)
        c = QColor(tk[key])
        c.setAlphaF(strength * (0.55 if light else 1.0))
        g.setColorAt(0, c)
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(rect, QBrush(g))


def _glow_scale(w: int, h: int, dpr: float) -> float:
    """How many pixels of its glow picture a `w` x `h` surface has for each of its own."""
    return dpr / _GLOW_SHRINK if w * h >= _GLOW_BIG_PX else dpr


def _glow_pixmap(w: int, h: int, dpr: float, light: bool, tk: dict[str, str]) -> QPixmap:
    key = (w, h, round(dpr, 2), light, tk["accent"], tk["accent2"])
    pm = _glow_cache.get(key)
    if pm is not None:
        _glow_cache.move_to_end(key)
        return pm
    k = _glow_scale(w, h, dpr)
    pm = QPixmap(math.ceil(w * k), math.ceil(h * k))
    pm.fill(Qt.GlobalColor.transparent)
    gp = QPainter(pm)
    gp.scale(k, k)
    try:
        # (to the picture's own edge: a last pixel only partly in the window is stretched too)
        _paint_glow_direct(gp, QRectF(0, 0, pm.width() / k, pm.height() / k), QPointF(0, 0),
                           float(w), float(h), light, tk)
    finally:
        gp.end()
    if w * h >= _GLOW_BIG_PX:   # a window's: the theme before's isn't drawn again
        for old in [k for k in _glow_cache if k[:3] == key[:3]]:
            del _glow_cache[old]   # (small previews show many themes at one size: kept)
    _glow_cache[key] = pm
    total = sum(_pixmap_bytes(v) for v in _glow_cache.values())
    while len(_glow_cache) > 1 and (len(_glow_cache) > _GLOW_CACHE_MAX
                                    or total > _GLOW_CACHE_BYTES):
        total -= _pixmap_bytes(_glow_cache.popitem(last=False)[1])   # (never the new one)
    return pm


def _pixmap_bytes(pm: QPixmap) -> int:
    return pm.width() * pm.height() * 4


def paint_glow(p: QPainter, rect, origin: QPointF, width: float, height: float,
               tk: dict[str, str] | None = None) -> None:
    """Textured's soft glow of theme `tk`'s two accent colours (default: the current
    theme), over a window background already painted, aligned to the window's
    `origin` and size."""
    tk = hooks.palette() if tk is None else tk
    light = is_light_colour(tk["bg"])
    w, h = round(width), round(height)
    dev = p.device()
    dpr = (float(dev.devicePixelRatioF())
           if dev is not None and hasattr(dev, "devicePixelRatioF") else 1.0)
    r = QRectF(rect)
    sx, sy = r.x() - origin.x(), r.y() - origin.y()
    if (w > 0 and h > 0 and max(w, h) <= _GLOW_MAX_SIDE
            and w * h * dpr * dpr <= _GLOW_MAX_SIDE * _GLOW_MAX_SIDE
            and sx >= 0 and sy >= 0 and sx + r.width() <= w and sy + r.height() <= h):
        pm = _glow_pixmap(w, h, dpr, light, tk)
        k = _glow_scale(w, h, dpr)
        src = QRectF(sx * k, sy * k, r.width() * k, r.height() * k)
        smooth = QPainter.RenderHint.SmoothPixmapTransform
        was = p.testRenderHint(smooth)
        p.setRenderHint(smooth, was or k != dpr)
        p.drawPixmap(r, pm, src)
        p.setRenderHint(smooth, was)
        return
    _paint_glow_direct(p, rect, origin, width, height, light, tk)
