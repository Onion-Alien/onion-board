"""Regenerate the Stream Deck plugin's pictures (addons/streamdeck/*.sdPlugin/imgs/): the plugin
and category icons from the logo in theme.py (PNG, as Elgato's store wants), and the
action list icons and key pictures (SVG, drawn here).

    .venv\\Scripts\\python tools\\pictures\\make_streamdeck_icons.py
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # no window needed

from PySide6.QtGui import QGuiApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))   # run from tools\: make `soundboard` importable
IMGS = ROOT / "addons" / "streamdeck" / "com.onionalien.onionboard.sdPlugin" / "imgs"

# name → size (the @2x file is twice that)
LOGOS = {"plugin": 256, "category": 28}

LIST = "#efefef"     # action list icons: light on clear (Elgato's style)
ACCENT = "#7c5cff"   # PAD_COLORS[0]

# the shapes, on a 20x20 grid for the list icons and inside a 144x144 key
WAVE = ('<rect x="3" y="8" width="2.4" height="4" rx="1.2"/><rect x="7" y="4" width="2.4" '
        'height="12" rx="1.2"/><rect x="11" y="6" width="2.4" height="8" rx="1.2"/>'
        '<rect x="15" y="8.5" width="2.4" height="3" rx="1.2"/>')
STOP = '<rect x="5" y="5" width="10" height="10" rx="2"/>'
DICE = ('<rect x="3" y="3" width="14" height="14" rx="3" fill="none" stroke-width="1.8" '
        'stroke="{c}"/><circle cx="7" cy="7" r="1.4"/><circle cx="10" cy="10" r="1.4"/>'
        '<circle cx="13" cy="13" r="1.4"/>')
SWITCH = ('<rect x="2" y="6" width="16" height="8" rx="4" fill="none" stroke-width="1.8" '
          'stroke="{c}"/><circle cx="{x}" cy="10" r="2.6"/>')
VOICE = ('<rect x="7.5" y="2.5" width="5" height="9" rx="2.5"/>'
         '<path d="M5 9.5a5 5 0 0 0 10 0" fill="none" stroke="{c}" stroke-width="1.8" '
         'stroke-linecap="round"/>'
         '<path d="M10 14.5v3M7 17.5h6" fill="none" stroke="{c}" stroke-width="1.8" '
         'stroke-linecap="round"/>')
SAY = ('<rect x="2.5" y="3.5" width="15" height="10.5" rx="3" fill="none" stroke="{c}" '
       'stroke-width="1.8"/>'
       '<polygon points="6,14 4.5,17.5 9.5,14"/>'
       '<circle cx="7" cy="8.7" r="1.1"/><circle cx="10" cy="8.7" r="1.1"/><circle cx="13" '
       'cy="8.7" r="1.1"/>')
CONTROL = ('<rect x="3" y="3" width="6" height="6" rx="1.5"/>'
           '<rect x="11" y="3" width="6" height="6" rx="1.5"/>'
           '<rect x="3" y="11" width="6" height="6" rx="1.5"/>'
           '<rect x="11" y="11" width="6" height="6" rx="1.5" fill="none" stroke="{c}" '
           'stroke-width="1.6"/>')
FX = ('<path d="M5 3.5v13M10 3.5v13M15 3.5v13" stroke="{c}" stroke-width="1.6" '
      'stroke-linecap="round"/>'
      '<circle cx="5" cy="7" r="2.2"/><circle cx="10" cy="13" r="2.2"/><circle cx="15" cy="9" '
      'r="2.2"/>')
LEVEL = ('<path d="M2.5 8v4h2.7l4 3.6V4.4L5.2 8z" stroke="{c}" stroke-width="1.2" '
         'stroke-linejoin="round"/>'
         '<path d="M12.2 7h5.6M15 4.2v5.6M12.2 14h5.6" stroke="{c}" stroke-width="1.8" '
         'stroke-linecap="round"/>')
RADIO = ('<circle cx="10" cy="10" r="2"/>'
         '<path d="M6.5 6.5a5 5 0 0 0 0 7M13.5 6.5a5 5 0 0 1 0 7" fill="none" stroke="{c}" '
         'stroke-width="1.6" stroke-linecap="round"/>'
         '<path d="M4 4a8.5 8.5 0 0 0 0 12M16 4a8.5 8.5 0 0 1 0 12" fill="none" stroke="{c}" '
         'stroke-width="1.6" stroke-linecap="round"/>')
APP = ('<rect x="2.5" y="3.5" width="15" height="13" rx="2.5" fill="none" stroke="{c}" '
       'stroke-width="1.8"/>'
       '<line x1="2.5" y1="7.2" x2="17.5" y2="7.2" stroke="{c}" stroke-width="1.5"/>'
       '<polygon points="8.5,9.5 13,12 8.5,14.5"/>')
SLOT = ('<rect x="3" y="3" width="14" height="14" rx="3" fill="none" stroke="{c}" '
        'stroke-width="1.8" stroke-dasharray="3 2"/>'
        '<rect x="7" y="7" width="6" height="6" rx="1.5"/>')
PAGE = ('<path d="M8 5.5L4 10l4 4.5M12 5.5L16 10l-4 4.5" fill="none" stroke="{c}" '
        'stroke-width="1.9" '
        'stroke-linecap="round" stroke-linejoin="round"/>')
DIAL_VOL = ('<circle cx="10" cy="10" r="6.8" fill="none" stroke="{c}" stroke-width="1.8"/>'
            '<path d="M10 10L14 6.5" stroke="{c}" stroke-width="2" stroke-linecap="round"/>'
            '<circle cx="10" cy="10" r="1.5"/>')
DIAL_FX = ('<circle cx="10" cy="10" r="6.8" fill="none" stroke="{c}" stroke-width="1.8" '
           'stroke-dasharray="32 10"/>'
           '<path d="M10 5.5v4.5l3 2" fill="none" stroke="{c}" stroke-width="1.8" '
           'stroke-linecap="round" stroke-linejoin="round"/>')
DIAL_BROWSE = ('<circle cx="10" cy="10" r="6.8" fill="none" stroke="{c}" stroke-width="1.8"/>'
               '<path d="M7.5 10h5M10 7.5v5" stroke="{c}" stroke-width="1.8" '
               'stroke-linecap="round"/>')


def list_icon(shape: str, colour: str = LIST, x: int = 13) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" '
            'viewBox="0 0 20 20">'
            f'<g fill="{colour}">{shape.format(c=colour, x=x)}</g></svg>\n')


def key(shape: str, bg: str, fg: str = "#ffffff", x: int = 13, top: bool = False) -> str:
    """A 144x144 key: rounded background, the shape big in the middle (or near the top,
    leaving room for a title under it)."""
    scale, dy = (3.2, 10) if top else (4.4, 28)
    dx = (144 - 20 * scale) / 2
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" '
            'viewBox="0 0 144 144">'
            f'<rect width="144" height="144" rx="26" fill="{bg}"/>'
            f'<g transform="translate({dx:g} {dy:g}) scale({scale:g})" fill="{fg}">'
            f'{shape.format(c=fg, x=x)}</g></svg>\n')


SVGS = {
    "play": list_icon(WAVE),
    "stop": list_icon(STOP),
    "random": list_icon(DICE),
    "toggle": list_icon(SWITCH),
    "voice": list_icon(VOICE),
    "say": list_icon(SAY),
    "control": list_icon(CONTROL),
    "fx": list_icon(FX),
    "level": list_icon(LEVEL),
    "radio": list_icon(RADIO),
    "app": list_icon(APP),
    "slot": list_icon(SLOT),
    "page": list_icon(PAGE),
    "dial-volume": list_icon(DIAL_VOL),
    "dial-fx": list_icon(DIAL_FX),
    "dial-browse": list_icon(DIAL_BROWSE),
    "play-key": key(WAVE, "#3d2f80", top=True),
    "stop-key": key(STOP, "#80303d"),
    "random-key": key(DICE, "#3d2f80"),
    "toggle-on": key(SWITCH, ACCENT, top=True),
    "toggle-off": key(SWITCH, "#3a3a44", fg="#9a9aa6", x=7, top=True),
    "voice-key": key(VOICE, "#3d2f80", top=True),
    "say-key": key(SAY, "#2f4f6e", top=True),
    "control-key": key(CONTROL, "#383848", top=True),
    "fx-key": key(FX, "#4b2d73", top=True),
    "level-key": key(LEVEL, "#3d2f80", top=True),
    "radio-key": key(RADIO, "#2a5454", top=True),
    "app-key": key(APP, "#344260", top=True),
    "page-key": key(PAGE, "#383848", top=True),
}


def main():
    _app = QGuiApplication(sys.argv)   # QPainter needs a live application object
    from soundboard.ui.kit.appearance import theme
    IMGS.mkdir(parents=True, exist_ok=True)
    for name, size in LOGOS.items():
        theme.logo_image(size).save(str(IMGS / f"{name}.png"))
        theme.logo_image(size * 2).save(str(IMGS / f"{name}@2x.png"))
    for name, svg in SVGS.items():
        (IMGS / f"{name}.svg").write_text(svg, encoding="utf-8", newline="\n")
    print(f"wrote {len(LOGOS) * 2} PNGs and {len(SVGS)} SVGs to {IMGS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
