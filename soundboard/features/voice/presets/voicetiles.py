"""The voice changer's voice cards: `VoiceTile`, the groups they're shown in, and
`BigSwitch`, a card's main on/off."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QMenu, QSizePolicy, QStyle, QStyleOptionToolButton,
                               QStylePainter, QToolButton, QToolTip)

from soundboard.ui.kit.appearance import theme
from engine.dsp import voicefx
from soundboard.ui.kit.visuals import icons
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.visuals.pixels import snap_to_pixels
from soundboard.features.effects.fxcontrols import Switch


CUSTOM = "Custom"
TILE_ART = 48     # px: a voice card's picture (when there is one, see ui/kit/visuals/art.py)
TILE_MIN_W = 124  # px: a voice card at its narrowest (the row holds as many as fit)
TILE_GAP = 8      # px: between voice cards
DETAIL_MIN_W = 148  # px: an Advanced voice card at its narrowest
DETAIL_LINES = 3  # the lines under an Advanced card's name, at most
DETAIL_TOP = 9    # px: an Advanced card's picture from its top (as a Simple card's)
DETAIL_FOOT = 10  # px: under an Advanced card's last line
LIST_ART = 30     # px: a small voice picture (a voice chat server's row)
MAX_COLS = 12     # voice cards a row, at most
PICKED_ART = 32   # px: the picked voice's picture, under the cards
# a library card (VoiceTile.library_card): picture, name and detail on one row
LIB_ART = 34      # px: its picture
LIB_TEXT_X = 54   # px: where its words start
LIB_MIN_H = 50    # px: its height, at least
LIB_TOOL = 28     # px: its Hear it and Edit voice buttons, square
LIB_TOOLS_W = 214  # px: narrower, it has no room for them
LIB_INLINE_W = 540  # px: from here the detail goes beside the name, not under it


# what each effect does, in a few plain words, for an Advanced card ("Meows instead of
# words"); built when asked, in the app's language. An add-on's effect shows its name.
def _fx_words() -> dict[str, str]:
    return {"harmony": _("Harmony voices"), "growl": _("Monster growl"),
            "robot": _("Robot buzz"), "monk": _("Monk chant"), "ringmod": _("Metal ring"),
            "cat": _("Meows instead of words"), "dog": _("Barks instead of words"),
            "goat": _("Bleats instead of words"), "sheep": _("Baas instead of words"),
            "cow": _("Moos instead of words"), "duck": _("Quacks instead of words"),
            "pig": _("Oinks instead of words"), "farm": _("Farm animals instead of words"),
            "chatter": _("Gibberish blips"), "fart": _("Farts instead of words"),
            "drums": _("Drum hits instead of words"), "whistle": _("Whistled words"),
            "kazoo": _("Kazoo buzz"), "radio": _("Radio sound"), "distortion": _("Crunchy"),
            "shout": _("Blows out when you shout"), "helmet": _("In a helmet"),
            "glitch": _("Glitchy cuts"), "bitcrush": _("8-bit crunch"),
            "chorus": _("Shimmery double"), "flanger": _("Jet swirl"), "wobble": _("Wobbly"),
            "pitch_wave": _("Swings up and down"),
            "pitch_loud": _("Squeakier when you shout"),
            "echo": _("Echoes"), "polish": _("Studio polish")}


# an Advanced card's order: the voice itself (pitch, then what it turns you into), then
# the room it's in, then the clean-up. The compressor isn't named: nearly every voice
# has one, so it said the same on every card.
_SPACE = ("echo", "reverb")
_CLEANUP = ("tone", "polish")
_UNNAMED = ("compressor",)


def _fx_phrase(etype: str, cfg: dict, words: dict[str, str]) -> list[str]:
    if etype == "pitch":
        out = [_("Auto-tuned")] if cfg.get("tune") else []
        st = round(float(cfg.get("semitones", 0) or 0))
        if st:
            out.append(ngettext("{n} note higher", "{n} notes higher", st) if st > 0 else
                       ngettext("{n} note lower", "{n} notes lower", -st))
        return out
    if etype == "pitch_hop":
        return [_("Climbs a step every word") if float(cfg.get("mode", 0) or 0) >= 0.5
                else _("New pitch every word")]
    if etype == "reverb":
        size = float(cfg.get("size", 0.5) or 0)
        return [_("Small room") if size < 0.35 else _("Big room") if size < 0.65
                else _("Big hall")]
    if etype == "tone":
        bass = float(cfg.get("bass", 0) or 0)
        return [_("Extra bass") if bass >= 2 else _("Less bass") if bass <= -2
                else _("Tone tweaked")]
    if etype == "pitch_slide":
        cls = voicefx.REGISTRY.get(etype)
        start, end = ((float(cfg.get(q.key, q.default) or 0) for q in cls.params[:2])
                      if cls is not None else (0.0, 0.0))
        return [_("Rises as you talk") if end > start else _("Sinks as you talk")]
    if etype in words:
        return [words[etype]]
    cls = voicefx.REGISTRY.get(etype)
    return [voicefx.shown(cls.name) if cls is not None else etype]


def fx_detail(effects: dict) -> str:
    """What a voice changer voice does, for its Advanced card, every effect in plain
    words: "6 notes lower · Monster growl · Crunchy · Big hall"."""
    words = _fx_words()
    rank = {t: 2 if t in _SPACE else 3 if t in _CLEANUP else 1 for t in effects}
    rank["pitch"] = 0
    parts: list[str] = []
    for etype in sorted((t for t in effects if t not in _UNNAMED), key=lambda t: rank[t]):
        cfg = effects[etype]
        parts += _fx_phrase(etype, cfg if isinstance(cfg, dict) else {}, words)
    return " · ".join(dict.fromkeys(parts)) if parts else _("No effects")


VOICE_ICONS = {"Walkie-talkie": "radio", "Old telephone": "speech",
               "Megaphone": "volume", "Stadium announcer": "volume",
               "Podcast voice": "mic", "Demon": "voice", "Ghost": "voice",
               "Alien": "voice", CUSTOM: "sliders"}


# the voice cards in groups, each voice in one ("All" shows them under these headings;
# a chip shows one group). Your own mix and saved voices are "Mine"; a voice not
# listed here (a new preset) lands in Funny until it's given a group.
VOICE_GROUPS = (
    ("funny", _("Funny"), ("Chipmunk", "High voice", "Hothead", "Singing monk",
                           "Underwater", "Drunk", "Rollercoaster", "Running out of steam",
                           "Helium leak", "Pitch roulette", "Staircase", "Shouty squeak",
                           "Choir", "Goblin", "Fairy",
                           "Nightcore", "Slowed + reverb", "Cat", "Dog",
                           "Goat", "Duck", "Pig", "Sheep", "Cow", "Farm",
                           "Ear destroyer", "Critter chatter", "Fart", "Drum kit",
                           "Whistle", "Kazoo",
                           "Blade Flutter", "Peel Squeal", "Balloon Lilt", "Turnip Trader",
                           "Prism Arpeggio", "Double Decker", "Pixel Pipers", "Rubber Reed",
                           "Quiverglass", "Crooked Cap", "Tilted Big Top")),
    ("scary", _("Scary"), ("Demon", "Dark lord", "Ghost", "Masked caller",
                           "Haunted radio", "Zombie", "Evil twin", "Giant",
                           "Hellwave AM", "Swarm Chorus")),
    ("scifi", _("Robots & sci-fi"), ("Robot", "Dalek", "Alien", "Talkbox", "Autotune",
                                     "Mecha", "Ship computer", "Glitch", "8-bit",
                                     "Virtual idol", "80s robot",
                                     "Iron Carapace", "Circuit Ferret", "Neon Ripple")),
    ("disguise", _("Disguise"), ("Deep voice", "Male voice", "Anonymous",
                                 "Secret detective", "Velvet Marquee")),
    ("places", _("Radio & places"), ("Walkie-talkie", "Old telephone", "Megaphone",
                                     "Stadium announcer", "Cave", "Podcast voice", "Pilot",
                                     "Drive-thru speaker", "Old film", "Cathedral",
                                     "Canyon Relay", "Loose Jack", "Lobby Buzz", "Amp Scuff")),
)
MINE = "mine"
# the group dropdown's pictures
GROUP_ICONS = {"funny": "laugh", "scary": "ghost", "scifi": "robot", "disguise": "voice",
               "places": "radio"}
FAVS = "favs"
ALL = ""
STAR = 22   # px: the favorite star in a voice card's corner
STAR_KEY = Qt.Key.Key_F   # on a focused voice card: add it to Favorites or take it out


class BigSwitch(Switch):
    """A card's main on/off: a big switch with ON or OFF written in it, next to the
    card's name (the small one there was easy to miss). Its words are setText()'s,
    drawn in capitals."""
    PAD, H = 14, 34

    def __init__(self, tip: str = ""):
        super().__init__(tip, hover=False)
        f = QFont(self.font())
        f.setBold(True)
        f.setPointSizeF(max(f.pointSizeF(), 9.0) + 1.5)
        self.setFont(f)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self._fit()

    def _fit(self):
        fm = self.fontMetrics()
        words = max(fm.horizontalAdvance(t.upper()) for t in (_("On"), _("Off")))
        self.setFixedSize(words + 2 * self.PAD + self.H, self.H)

    def sizeHint(self):
        return self.size()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.FontChange:
            self._fit()

    def paintEvent(self, _e):
        p = QPainter(self)
        snap_to_pixels(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        rad = r.height() / 2
        track = QColor(theme.T["accent"] if on else theme.T["groove"])
        if not self.isEnabled():
            track.setAlpha(110)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, rad, rad)
        d = r.height() - 8
        x = r.right() - d - 4 if on else r.left() + 4
        knob = QColor(theme.T["on_accent"] if on else theme.T["text"])
        if not self.isEnabled():
            knob.setAlpha(110)
        p.setBrush(knob)
        p.drawEllipse(QRectF(x, r.top() + 4, d, d))
        # the word on the side the knob isn't
        words = (QRectF(r.left() + self.PAD, r.top(), r.width() - d - 8 - self.PAD, r.height())
                 if on else QRectF(r.left() + d + 8, r.top(), r.width() - d - 8 - self.PAD,
                                   r.height()))
        text = QColor(theme.T["on_accent"] if on else theme.T["text"])
        if not self.isEnabled():
            text.setAlpha(140)
        p.setPen(text)
        p.drawText(words, Qt.AlignmentFlag.AlignCenter, self.text().upper())
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QColor(theme.T["accent_hi"]))
            p.drawRoundedRect(r, rad, rad)


def voice_group(name: str) -> str:
    """The group a voice card goes under."""
    if name == CUSTOM or name not in voicefx.PRESETS:
        return MINE
    return next((k for k, _t, names in VOICE_GROUPS if name in names), VOICE_GROUPS[0][0])


class _StarSlot(QObject):
    """Lightweight non-widget state for VoiceTile's top-right favourite star.

    Keeps the QToolButton API callers and tests expect (setChecked, isChecked,
    click, toggled, hide/show/setVisible, toolTip/accessibleName) while saving
    168 child QToolButton widgets across the Voice tab."""
    toggled = Signal(bool)

    def __init__(self, tile: VoiceTile):
        super().__init__(tile)
        self._tile = tile
        self._checked = False
        self._visible = True
        self._tip = ""
        self._a11y = ""

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, on: bool):
        on = bool(on)
        if on == self._checked:
            return
        self._checked = on
        self._tile._show_star()
        self._tile.update()
        self.toggled.emit(on)

    def click(self):
        if self._visible:
            self.setChecked(not self._checked)

    def setVisible(self, on: bool):
        on = bool(on)
        if on != self._visible:
            self._visible = on
            self._tile._show_star()

    def hide(self):
        self.setVisible(False)

    def show(self):
        self.setVisible(True)

    def isVisible(self) -> bool:
        return self._visible and self._tile.isVisible()

    def isHidden(self) -> bool:
        return not self._visible

    def isVisibleTo(self, _ancestor) -> bool:
        return self._visible

    def geometry(self) -> QRect:
        """Where it's painted, in the tile."""
        return self._tile._star_rect()

    def setToolTip(self, tip: str):
        self._tip = tip

    def toolTip(self) -> str:
        return self._tip

    def setAccessibleName(self, name: str):
        self._a11y = name

    def accessibleName(self) -> str:
        return self._a11y


class VoiceTile(QToolButton):
    """A voice card: picture over name. A name too long for the card ends in "…" (a
    saved voice's can be 32 characters), the whole name in its tip; an "&" in it
    shows as itself (Qt reads one as a shortcut marker).
    `library_card()` makes it a voice library's card: one row, picture, name and
    detail, and (`tools`) Hear it and Edit voice buttons, `sample` and `tune`."""
    sample = Signal()   # its Hear it button
    tune = Signal()     # its Edit voice button (or Enter)

    def __init__(self, title: str):
        super().__init__()
        self.title = title
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setObjectName("voicetile")
        self.setCheckable(True)
        self.setMinimumWidth(TILE_MIN_W)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(title)
        self.setMouseTracking(True)
        self._tip = ""          # its own tip; a cut-short name shows the whole name
        # the lit card's tip, when its second click turns off something other than the
        # voice changer (a language card: the translating)
        self.on_tip = ""
        self.detailed = False   # Advanced: a line under the name saying what it does
        self.detail = ""
        self._cut = False
        self._detail_cut = False   # Advanced: its detail ends in "…" (the tip has it all)
        self._lines = -1           # Advanced: the detail lines its height was last measured with
        self.progress: float | None = None   # its download, 0 to 1, while it waits for it
        self._star_hover = False
        self._star_down = False
        self.compact = False   # a library card (library_card)
        self.tools = False     # ...with Hear it and Edit voice
        self._pressed_tool = ""   # the one a left button went down on
        # a favorite? the star in its top-right corner (painted directly on the tile)
        self.star = _StarSlot(self)
        self.toggled.connect(self._show_star)   # on the picked (accent) card: white
        self.toggled.connect(self._show_tip)    # the lit card says a click turns it off
        self._show_star()
        self._fit_name(TILE_MIN_W)

    def library_card(self, tools: bool = False):
        """Make it a library card; `tools`: with Hear it and Edit voice."""
        self.compact = True
        self.tools = tools
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.updateGeometry()

    def tool_rect(self, tool: str) -> QRect:
        """Where a library card's "play" (Hear it) or "sliders" (Edit voice) is."""
        nth = 2 if tool == "play" else 1   # (from the star)
        return QRect(self.width() - 6 - STAR - nth * LIB_TOOL, (self.height() - LIB_TOOL) // 2,
                     LIB_TOOL, LIB_TOOL)

    def _has_tools(self) -> bool:
        return self.tools and self.width() >= LIB_TOOLS_W

    def _tool_at(self, pos) -> str:
        if self._has_tools():
            for tool in ("play", "sliders"):
                if self.tool_rect(tool).contains(pos):
                    return tool
        return ""

    def _star_rect(self) -> QRect:
        y = (self.height() - STAR) // 2 if self.compact else 4
        return QRect(self.width() - STAR - 4, y, STAR, STAR)

    def _show_star(self, *_a):
        on = self.star.isChecked()
        tip = (_("Remove “{name}” from Favorites", name=self.title) if on
               else _("Add “{name}” to Favorites", name=self.title))
        self.star.setToolTip(tip)
        self.star.setAccessibleName(tip)
        # the star is painted, not a widget, so the card itself says whether it's a
        # favorite and how to change that from the keyboard
        if self.star.isHidden():
            self.setAccessibleDescription("")
        elif on:
            self.setAccessibleDescription(_("In your Favorites. Press {key} to take it out.",
                                            key="F"))
        else:
            self.setAccessibleDescription(_("Press {key} to add it to your Favorites.",
                                            key="F"))
        self.update()

    def add_star_action(self, menu: QMenu):
        """Its Add to / Remove from Favorites in a right-click menu (none when it has
        no star)."""
        if self.star.isHidden():
            return
        tip = self.star.toolTip()
        menu.addAction(icons.icon("star_filled" if self.star.isChecked() else "star"),
                       tip, self.star.click)

    def keyPressEvent(self, e):   # noqa: N802 - Qt
        if self.tools and e.key() == Qt.Key.Key_Return and not e.isAutoRepeat():
            self.tune.emit()
            e.accept()
            return
        if (e.key() == STAR_KEY and not self.star.isHidden() and not e.isAutoRepeat()
                and not e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
            self.star.click()
            e.accept()
            return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):   # noqa: N802 - Qt
        """A card with no menu of its own still offers its star (mouse or Menu key)."""
        if self.star.isHidden():
            super().contextMenuEvent(e)
            return
        m = QMenu(self)
        self.add_star_action(m)
        m.exec(e.globalPos())

    def setToolTip(self, tip: str):
        self._tip = tip
        self._show_tip()

    def set_progress(self, done: float | None):
        """Downloading its recordings (0 to 1): a bar along its foot, and its tip says
        so; None: done (or dropped)."""
        if done == self.progress:
            return
        self.progress = done
        self._show_tip()
        self.update()

    def _show_tip(self, *_a):
        """Its own tip; the lit card's says what a second click turns off: the voice
        changer (clicking the voice that's on is the off switch), or its `on_tip`."""
        if self.progress is not None:
            tip = _("Downloading “{name}”: {percent}%. It goes on once it's in; click "
                    "again to cancel.", name=self.title, percent=round(self.progress * 100))
        elif self.isCheckable() and self.isChecked():
            tip = self.on_tip or _("“{name}” is on. Click it again to turn the voice changer off.",
                    name=self.title)
        else:
            tip = self._tip or (self.title if self._cut else "")
            if self.detail and (self.detailed or self.compact) and self._detail_cut:
                tip = f"{tip or self.title}\n{self.detail}"
        super().setToolTip(tip)

    def set_detailed(self, on: bool):
        """Advanced (on): a bigger card, with its `detail` under the name. It's as tall
        as its lines need; a shorter card grows to its row's tallest (Minimum), so a row
        stays level with no empty foot on every card."""
        self.detailed = on
        self.setMinimumWidth(DETAIL_MIN_W if on else TILE_MIN_W)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Minimum if on else QSizePolicy.Policy.Fixed)
        self.updateGeometry()
        self._fit_name(self.width())
        self.update()

    def set_detail(self, text: str):
        """What the voice does, in a few words (shown on the Advanced card)."""
        if text != self.detail:
            self.detail = text
            self._fit_name(self.width())
            self.update()

    def _detail_font(self) -> QFont:
        f = QFont(self.font())
        f.setBold(False)
        f.setPointSizeF(max(f.pointSizeF() - 0.5, 7.0))
        return f

    def _detail_lines(self, width: int) -> list[str]:
        """Its detail on the lines it takes at `width` (none without one)."""
        if not self.detail:
            return []
        return wrap_lines(QFontMetrics(self._detail_font()), self.detail, width - 16,
                          DETAIL_LINES)

    def _detailed_h(self) -> int:
        """An Advanced card's height: picture, name and the lines its detail takes now
        (a card left room for three, so most had an empty foot)."""
        if self.compact:
            lines = self.fontMetrics().height() + QFontMetrics(self._detail_font()).height()
            return max(LIB_MIN_H, lines + 14)
        lines = self._lines = len(self._detail_lines(max(self.width(), DETAIL_MIN_W)))
        return (DETAIL_TOP + self.iconSize().height() + 4 + self.fontMetrics().height() + 2
                + lines * QFontMetrics(self._detail_font()).lineSpacing() + DETAIL_FOOT)

    def sizeHint(self):
        if self.compact:
            return QSize(DETAIL_MIN_W, self._detailed_h())
        s = super().sizeHint()
        return QSize(s.width(), self._detailed_h()) if self.detailed else s

    def minimumSizeHint(self):
        # (QToolButton's is its sizeHint: the detail's room is in it already)
        s = super().minimumSizeHint()
        return QSize(DETAIL_MIN_W, s.height()) if self.detailed else s

    def paintEvent(self, e):
        if self.compact:
            self._paint_library()
        elif not self.detailed:
            super().paintEvent(e)
        else:
            self._paint_detailed()
        if self.progress is not None:
            self._paint_progress(self.progress)
        if not self.star.isHidden():
            self._paint_star()

    def _picture(self, size: QSize) -> QPixmap:
        """Its picture; an icon in its colour for the picked card (its grey all but
        vanished on the accent)."""
        return self.icon().pixmap(size, QIcon.Mode.Normal,
                                  QIcon.State.On if self.isChecked() else QIcon.State.Off)

    def _paint_library(self):
        """A library card: the button's frame, then picture, name, detail and tools on
        one row (the detail under the name on a narrow card)."""
        p = QStylePainter(self)
        opt = QStyleOptionToolButton()
        self.initStyleOption(opt)
        opt.text, opt.icon = "", QIcon()
        p.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, opt)
        h = self.height()
        p.drawPixmap(QRect(10, (h - LIB_ART) // 2, LIB_ART, LIB_ART),
                     self._picture(QSize(LIB_ART, LIB_ART)))
        on = self.isChecked()
        ink = "on_accent" if on else "muted"
        end = self.width() - 10
        if not self.star.isHidden():
            end -= STAR
        if self._has_tools():
            for tool in ("play", "sliders"):
                rect = self.tool_rect(tool)
                glyph = icons.pixmap(tool, 16, icons.resolve(ink))
                p.drawPixmap(rect.adjusted(6, 6, -6, -6), glyph)
            end = self.tool_rect("play").left() - 4
        x = LIB_TEXT_X
        name = QFont(self.font())
        name.setPointSizeF(max(name.pointSizeF(), 10))
        name.setWeight(QFont.Weight.DemiBold)
        detail = self._detail_font()
        detail.setPointSizeF(max(detail.pointSizeF(), 8.5))
        inline = self.width() >= LIB_INLINE_W and bool(self.detail)
        two = self.detail and not inline
        top = (h - QFontMetrics(name).height() - (QFontMetrics(detail).height() if two else 0)) // 2
        # the detail column starts in one place on every card as wide, tools or not
        split = x + (self.width() - 10 - STAR - 2 * LIB_TOOL - x) // 3
        detail_y = ((h - QFontMetrics(detail).height()) // 2 if inline
                    else top + QFontMetrics(name).height())
        for font, text, color, left, y, right in (
                (name, self.title, ink if on or self.property("missing") else "text",
                 x, top, split - 10 if inline else end),
                (detail, self.detail, ink, split if inline else x,
                 detail_y, end)):
            p.setFont(font)
            p.setPen(QColor(theme.T[color]))
            fm = QFontMetrics(font)
            p.drawText(QRect(left, y, right - left, fm.height()), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(text, Qt.TextElideMode.ElideRight, max(0, right - left)))
        p.end()

    def _paint_star(self):
        sr = self._star_rect()
        on, picked = self.star.isChecked(), self.isChecked()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._star_hover:
            r = QRectF(sr)
            if picked:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.T["btn_hover"]))
                p.drawRoundedRect(r, 11, 11)
            else:
                p.setPen(QPen(QColor(theme.T["border_hi"]), 1))
                p.setBrush(QColor(theme.T["card"]))
                p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 11, 11)
        color = "on_accent" if picked else ("accent" if on else "muted")
        pm = icons.pixmap("star_filled" if on else "star", 16, icons.resolve(color))
        x = sr.left() + (sr.width() - 16) // 2
        y = sr.top() + (sr.height() - 16) // 2
        p.drawPixmap(x, y, pm)
        p.end()

    def mouseMoveEvent(self, e):
        over = (not self.star.isHidden()) and self._star_rect().contains(e.position().toPoint())
        if over != self._star_hover:
            self._star_hover = over
            self.update(self._star_rect())
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        if self._star_hover:
            self._star_hover = False
            self.update(self._star_rect())
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._pressed_tool = self._tool_at(e.position().toPoint())
            if self._pressed_tool:
                e.accept()
                return
        if (e.button() == Qt.MouseButton.LeftButton and not self.star.isHidden()
                and self._star_rect().contains(e.position().toPoint())):
            self._star_down = True
            e.accept()
            return
        self._star_down = False
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self._pressed_tool and e.button() == Qt.MouseButton.LeftButton:
            tool, self._pressed_tool = self._pressed_tool, ""
            if self._tool_at(e.position().toPoint()) == tool:
                (self.sample if tool == "play" else self.tune).emit()
            e.accept()
            return
        if self._star_down and e.button() == Qt.MouseButton.LeftButton:
            self._star_down = False
            if (not self.star.isHidden()
                    and self._star_rect().contains(e.position().toPoint())):
                self.star.click()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def event(self, e):
        if e.type() == QEvent.Type.ToolTip and (tool := self._tool_at(e.pos())):
            tip = _("Hear it") if tool == "play" else _("Edit voice")
            QToolTip.showText(e.globalPos(), tip, self)
            return True
        if (e.type() == QEvent.Type.ToolTip and not self.star.isHidden()
                and self._star_rect().contains(e.pos())):
            QToolTip.showText(e.globalPos(), self.star.toolTip(), self)
            return True
        return super().event(e)

    def _paint_progress(self, got: float):
        """The download's bar: a track along the card's foot, filled as far as it got."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        h = 4
        track = QRectF(10, self.height() - h - 5, self.width() - 20, h)
        p.setBrush(QColor(theme.T["border_hi"]))
        p.drawRoundedRect(track, h / 2, h / 2)
        done = QRectF(track)
        done.setWidth(max(h, track.width() * got))
        p.setBrush(QColor(theme.T["accent"]))
        p.drawRoundedRect(done, h / 2, h / 2)
        p.end()

    def _paint_detailed(self):
        """Advanced: the card as Simple draws it (picture over name), and what the voice
        does under the name, on up to DETAIL_LINES lines."""
        from PySide6.QtWidgets import QStyle, QStyleOptionToolButton, QStylePainter
        p = QStylePainter(self)
        opt = QStyleOptionToolButton()
        self.initStyleOption(opt)
        opt.text, opt.icon = "", QIcon()
        p.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, opt)   # its card
        w, art = self.width(), self.iconSize()
        y = DETAIL_TOP
        p.drawPixmap((w - art.width()) // 2, y, self._picture(art))
        y += art.height() + 4
        on = self.isChecked()
        name = QFont(self.font())
        name.setBold(on)   # (as the stylesheet's lit card)
        p.setFont(name)
        p.setPen(QColor(theme.T["on_accent" if on else
                                 "muted" if self.property("missing") else "text"]))
        fm = QFontMetrics(name)
        p.drawText(QRect(8, y, w - 16, fm.height()), Qt.AlignmentFlag.AlignCenter,
                   self.text().replace("&&", "&"))
        y += fm.height() + 2
        if self.detail:
            font = self._detail_font()
            p.setFont(font)
            fm = QFontMetrics(font)
            p.setPen(QColor(theme.T["on_accent" if on else "muted"]))
            for line in self._detail_lines(w):
                p.drawText(QRect(8, y, w - 16, fm.lineSpacing()),
                           Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                           line)
                y += fm.lineSpacing()
        p.end()   # (before the download bar's painter)

    def _fit_name(self, width: int):
        if self.compact:
            self.setText(self.title.replace("&", "&&"))
            self._cut = self._detail_cut = True
            self._show_tip()
            return
        room = width - 16
        shown = self.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight,
                                              max(0, room))
        self.setText(shown.replace("&", "&&"))
        self._cut = shown != self.title
        lines = self._detail_lines(width) if self.detailed else []
        self._detail_cut = bool(lines) and " ".join(lines) != self.detail
        self.setToolTip(self._tip)
        # its height said one line more or less than it takes now: its row's height
        # changes. (Against the lines its last height was measured with, not the last
        # resize's: a hidden tab's layout can measure it at a width it never gets a
        # resize for, and the row kept that height, cutting off its last line.)
        if (self.detailed
                and len(self._detail_lines(max(width, DETAIL_MIN_W))) != self._lines):
            self.updateGeometry()   # (its sizeHint measures it again)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_name(self.width())


def wrap_lines(fm: QFontMetrics, text: str, width: int, most: int) -> list[str]:
    """`text` on lines `width` px wide, `most` of them, the last ending in "…" if it
    doesn't all fit. A line breaks after a " · " where it can ("deeper 0.5" stays
    together), else between words."""
    words: list[str] = []
    for i, part in enumerate(text.split(" · ")):
        if i:
            words[-1] += " ·"
        words += [part] if fm.horizontalAdvance(part) <= width else part.split(" ")
    lines: list[str] = []
    line = ""
    for i, w in enumerate(words):
        if not line or fm.horizontalAdvance(f"{line} {w}") <= width:
            line = f"{line} {w}" if line else w
            continue
        lines.append(line.removesuffix(" ·"))
        if len(lines) == most - 1:
            line = " ".join(words[i:])
            break
        line = w
    lines.append(fm.elidedText(line, Qt.TextElideMode.ElideRight, width))
    return lines[:most]
