"""The style kit (soundboard/style): Onion Watch carries an exact copy of it, so it
imports nothing from the rest of the app, and it paints in the board's current theme."""
import ast
import sys
from pathlib import Path

from soundboard.ui.kit.appearance import theme
from soundboard.style import KIT_VERSION, bunnyfit, hooks, owl, palettes

KIT = Path(__file__).resolve().parent.parent.parent / "soundboard" / "style"


def test_kit_imports_nothing_from_the_app():
    allowed = set(sys.stdlib_module_names) | {"PySide6", "__future__"}
    for path in KIT.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{path.name} imports {name}"


def test_kit_paints_in_the_current_theme():
    was = theme.current_name
    try:
        theme.set_current("Royal")
        assert hooks.theme_name() == "Royal"
        assert hooks.palette()["accent"] == theme.T["accent"]
        assert bunnyfit.outfit() == bunnyfit.OUTFITS["Royal"]
        with theme.previewing("Vampire"):
            assert bunnyfit.outfit() == bunnyfit.OUTFITS["Vampire"]
        assert bunnyfit.outfit() == bunnyfit.OUTFITS["Royal"]
    finally:
        theme.set_current(was)


def test_hoot_says_his_lines_in_the_language_picked(qapp, monkeypatch):
    monkeypatch.setattr(hooks, "tr", lambda text, **kw: f"<{text}>")
    assert owl.wait_lines()[0] == "<pleeease?>"
    assert owl.OwlWidget(80).joy_lines[0].startswith("<")


def test_board_hands_the_add_on_its_look():
    from soundboard.features.triggers.triggershost import BoardHost
    host = BoardHost.__new__(BoardHost)   # style() and kit() don't need the window
    was = theme.current_name
    try:
        theme.set_current("Lava")
        assert host.style()["theme"] == "Lava"
        assert host.kit().KIT_VERSION == KIT_VERSION
    finally:
        theme.set_current(was)


def test_textured_rules_follow_the_switch():
    from soundboard.style import textures
    was = (theme.current_name, theme.textures_on)
    try:
        theme.set_current("Carbon")
        assert "background-image" in textures.texture_style("QFrame#card")
        theme.textures_on = False
        assert theme.texture_style("QFrame#card") == ""
        theme.textures_on = True
        assert "background-image" in theme.texture_style("QFrame#card")
        assert theme.live_sheet() == palettes.live_sheet(theme.T)
    finally:
        theme.set_current(was[0])
        theme.textures_on = was[1]


def test_redrawn_texture_never_reuses_an_old_tile_file(qapp, monkeypatch, tmp_path):
    """The tile files in Temp outlive the app: one drawn by an older version must not
    stand in for a redrawn texture just because the theme's colours are the same."""
    from PySide6.QtGui import QColor, QImage

    from soundboard.style import textures
    monkeypatch.setattr(textures.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(textures, "_texture_urls", {})
    tk = dict(palettes.THEMES["Halloween"])
    old = textures.texture_url(tk)

    def redrawn(kind, tk=None, size=None):
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor(1, 2, 3, 40))
        return img
    monkeypatch.setattr(textures, "texture_image", redrawn)
    monkeypatch.setattr(textures, "_texture_urls", {})
    new = textures.texture_url(tk)
    assert new and new != old
    assert QImage(new).size().width() == 8


def test_cards_side_by_side_start_a_big_texture_in_different_places(qapp):
    """Every card started its texture at its own corner, so cards above or beside each
    other showed the same fireworks lined up: a big tile gets a rule per shift, and the
    cards made one after another pick different ones."""
    from PySide6.QtWidgets import QFrame

    from soundboard.style import textures
    fireworks = dict(theme.THEMES["Fireworks"])
    css = textures.texture_style("QFrame#card, QFrame#setcard", fireworks)
    assert css.count("background-image") == len(textures.SHIFTS)
    assert 'QFrame#setcard[texshift="2"]' in css
    scanlines = dict(theme.THEMES["Amber Terminal"])   # a 3 px tile can't line up
    assert textures.texture_style("QFrame#card", scanlines).count("background-image") == 1
    a, b = QFrame(), QFrame()
    theme.vary_texture(a)
    theme.vary_texture(b)
    assert a.property("texshift") != b.property("texshift")
    tile = textures.texture_image("fireworks", fireworks)
    moved = textures._shifted(tile, 0.5, 0.25)   # the same tile, started further in
    assert moved.pixel(0, 0) == tile.pixel(tile.width() // 2, tile.height() // 4)


def test_paint_glow_caches_pixmap_and_matches_direct_paint(qapp, monkeypatch):
    """paint_glow caches its rendered aurora pixmap per size/theme and blits the same
    pixels as direct radial-gradient painting, including for offset child rects."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QImage, QPainter

    from soundboard.style import textures

    tk = dict(palettes.THEMES["Dark"])
    textures._glow_cache.clear()
    calls = []
    real_direct = textures._paint_glow_direct

    def counted(*a, **k):
        calls.append(1)
        return real_direct(*a, **k)

    monkeypatch.setattr(textures, "_paint_glow_direct", counted)

    def render(origin, rect, w, h):
        img = QImage(160, 120, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(tk["bg"]))
        p = QPainter(img)
        textures.paint_glow(p, rect, origin, w, h, tk)
        p.end()
        return img

    a = render(QPointF(-20, -15), QRectF(0, 0, 160, 120), 240, 180)
    b = render(QPointF(-20, -15), QRectF(0, 0, 160, 120), 240, 180)
    assert len(calls) == 1   # second paint reused the cached pixmap
    assert a == b

    monkeypatch.setattr(textures, "_GLOW_MAX_SIDE", 0)   # force direct paint
    direct = render(QPointF(-20, -15), QRectF(0, 0, 160, 120), 240, 180)
    for y in range(0, 120, 4):
        for x in range(0, 160, 4):
            ca, cd = a.pixelColor(x, y), direct.pixelColor(x, y)
            assert abs(ca.red() - cd.red()) <= 2
            assert abs(ca.green() - cd.green()) <= 2
            assert abs(ca.blue() - cd.blue()) <= 2


def test_paint_glow_cache_keeps_to_its_size_after_a_resize(qapp):
    """A resize passes through many window sizes: the glow pictures kept stay within
    _GLOW_CACHE_BYTES (eight full windows stayed in RAM for good), the newest kept."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QImage, QPainter

    from soundboard.style import textures

    tk = dict(palettes.THEMES["Dark"])
    textures._glow_cache.clear()
    img = QImage(8, 8, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    try:
        for w in range(2500, 1300, -40):   # ~0.5 MB a size
            textures.paint_glow(p, QRectF(0, 0, 8, 8), QPointF(0, 0), w, 1000, tk)
    finally:
        p.end()
    kept = sum(textures._pixmap_bytes(pm) for pm in textures._glow_cache.values())
    assert kept <= textures._GLOW_CACHE_BYTES
    assert next(reversed(textures._glow_cache))[:2] == (1340, 1000)
    textures._glow_cache.clear()


def test_paint_glow_keeps_one_theme_per_window_size(qapp, monkeypatch):
    """A theme switch doesn't leave the old theme's window-sized picture in RAM; small
    previews of many themes at one size all stay."""
    from collections import OrderedDict

    from soundboard.style import textures

    monkeypatch.setattr(textures, "_glow_cache", OrderedDict())
    dark, light = dict(palettes.THEMES["Dark"]), dict(palettes.THEMES["Light"])
    textures._glow_pixmap(1200, 800, 1.0, False, dark)
    textures._glow_pixmap(1200, 800, 1.0, True, light)
    assert [k[:4] for k in textures._glow_cache] == [(1200, 800, 1.0, True)]
    textures._glow_pixmap(60, 40, 1.0, False, dark)
    textures._glow_pixmap(60, 40, 1.0, True, light)
    assert sum(k[:2] == (60, 40) for k in textures._glow_cache) == 2


def test_a_windows_glow_is_small_in_ram_and_looks_the_same(qapp, monkeypatch):
    """A window's glow picture was kept whole (8 MB in a 1080p window): kept small and
    stretched, it's the same to the eye, and pieces painted one by one meet unseen."""
    from collections import OrderedDict

    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QImage, QPainter

    from soundboard.style import textures

    monkeypatch.setattr(textures, "_glow_cache", OrderedDict())
    w, h = 1001, 703   # (no multiple of the shrink)
    tk = dict(palettes.THEMES["Christmas"])

    def render(rects):
        img = QImage(w, h, QImage.Format.Format_RGB32)
        img.fill(QColor(tk["bg"]))
        p = QPainter(img)
        for rect in rects:
            textures.paint_glow(p, rect, QPointF(0, 0), w, h, tk)
        p.end()
        return bytes(img.constBits())

    def furthest(a, b):
        return max(abs(x - y) for x, y in zip(a, b, strict=True))

    whole = render([QRectF(0, 0, w, h)])
    pieces = render([QRectF(x, y, min(97, w - x), min(61, h - y))
                     for x in range(0, w, 97) for y in range(0, h, 61)])
    assert furthest(whole, pieces) <= 2
    kept = sum(textures._pixmap_bytes(pm) for pm in textures._glow_cache.values())
    assert kept <= w * h * 4 / 15
    monkeypatch.setattr(textures, "_GLOW_MAX_SIDE", 0)   # force direct paint
    assert furthest(whole, render([QRectF(0, 0, w, h)])) <= 4


def test_window_resize_releases_old_background_and_keeps_preview(qapp, monkeypatch):
    from collections import OrderedDict

    from soundboard.style import textures
    from soundboard.ui.kit.widgets import WindowRoot

    monkeypatch.setattr(textures, "_glow_cache", OrderedDict())
    monkeypatch.setattr(theme, "textures_on", True)
    monkeypatch.setattr(theme, "current_name", "Dark")
    preview = textures._glow_pixmap(32, 40, 1.0, False, theme.T)
    window = WindowRoot()
    try:
        window.resize(800, 600)
        window.show()
        qapp.processEvents()
        window.grab()
        assert any(key[:2] == (800, 600) for key in textures._glow_cache)
        window.resize(900, 600)
        qapp.processEvents()
        window.grab()
        assert {key[:2] for key in textures._glow_cache} == {(32, 40), (900, 600)}
        assert textures._glow_pixmap(32, 40, 1.0, False, theme.T) is preview
    finally:
        window.close()


def test_working_out_a_theme_makes_hardly_any_qcolor(monkeypatch):
    """Every start works out all the themes: with a QColor or two made for each contrast
    it tried, that was thousands of them, a tenth of what loading the app's code took."""
    made = []
    real = palettes.QColor
    monkeypatch.setattr(palettes, "QColor", lambda *a: made.append(a) or real(*a))
    for name in ("Dark", "Flashbang", "Onion"):
        palettes.finish(dict(palettes.THEMES[name], muted="#6c6c74", ok_text="#13ce66"))
    assert len(made) < 30


def test_contrast_and_mix_are_what_qt_makes_of_the_colours():
    def lum(c):
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
              for v in (c.redF(), c.greenF(), c.blueF())]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    colours = ["#000000", "#ffffff", "#7859f7", "#0B120E", "#fff", "red", "#c6ff00", "#0a0b0c"]
    for a in colours:
        for b in colours:
            hi, lo = sorted((lum(palettes.QColor(a)), lum(palettes.QColor(b))), reverse=True)
            assert abs(palettes._contrast(a, b) - (hi + 0.05) / (lo + 0.05)) < 0.001, (a, b)
        assert palettes._mix(a, "#123456", 0) == palettes.QColor(a).name()
        assert palettes._mix(a, "#123456", 1) == "#123456"
    assert palettes._mix("#000000", "#ff8001", 0.5) == "#804000"
