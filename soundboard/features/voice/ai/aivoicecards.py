"""The AI voices card's voice cards: their pictures, chips, favorites, Simple / Advanced
cards and the bar under the voice that's on (Edit voice). Mixed into AiVoicePanel
(aivoicepanel.py)."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QBoxLayout, QMenu, QPushButton, QToolButton,
                               QWidget)

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.speech.ai import aivoicelist as avl
from soundboard.speech.voices import piper
from soundboard.speech.voices.customvoices import CustomVoice
from soundboard.ui.kit.visuals import art
from soundboard.ui.kit.visuals import icons
from soundboard.features.voice.ai.aivoicebrowser import HEAR, mine_icon
from soundboard.features.voice.groupbar import no_match
from soundboard.features.voice.speech.speechtiles import lang_icon
from soundboard.features.voice.effects.voicefxpanel import (
    DETAIL_MIN_W, MAX_COLS, PICKED_ART, TILE_ART,
                                              TILE_GAP, TILE_MIN_W, VoiceTile)
from soundboard.features.voice.addons.voiceservers import picture_pixmap

log = logging.getLogger(__name__)

if TYPE_CHECKING:

    class _Panel(QWidget):
        # what AiVoicePanel itself provides, for the type checker only
        def __getattr__(self, name: str) -> Any: ...
else:
    _Panel = object


# the chips over the voice cards: All shows a heading per kind (avl.who), your own
# first (under the long ready-made grid, the ones you recorded were out of sight)
ALL, FAVS, MINE, LANGS = "", "favs", "mine", "languages"
IMPORTED = "imported"   # a model you imported: its card is in Import a model
MAKE = "+make"   # the Make your own voice card's place among the voice ids
KINDS = ((MINE, _("Mine")), ("men", _("Men")), ("women", _("Women")),
         ("other", _("In between & fun")), (LANGS, _("Languages")))
KIND_ICONS = {"men": "voice", "women": "voice", "other": "laugh", MINE: "mic",
              LANGS: "browser"}


def voice_kind(voice: dict) -> str:
    """The heading a voice card goes under: yours under Mine, a downloaded language's
    voice under Languages, else who it sounds like."""
    if voice.get("language"):
        return LANGS
    if voice.get("imported"):
        return IMPORTED      # (in Import a model's own section, not under a heading here)
    return MINE if avl.is_mine(voice) else avl.who(voice)


def is_language_voice(vid: str) -> bool:
    """A card for a downloaded language's own voice (`piper:xx`), not an AI voice: it
    reads your translated words, so it's picked on Speak another language."""
    return vid.startswith(piper.PREFIX)


def who_word(tag: str) -> str:
    """A voice's tag (who it sounds like), in the app's language."""
    words = {"man": _("Masculine"), "woman": _("Feminine"), "either": _("In between"),
             "cartoon": _("Cartoon"), "monster": _("Monster")}
    return words.get(tag.lower(), tag)


def ai_detail(voice: dict) -> str:
    """What an AI voice sounds like, for its Advanced card: who it sounds like, how
    high it sits and its formant, in Edit voice's words ("Masculine · 88 Hz · deeper 1")."""
    if voice.get("language"):
        return _("Reads your translated words")
    parts = [who_word(str(t)) for t in voice.get("tags", []) if isinstance(t, str)][:2]
    if voice.get("pitch_hz"):
        parts.append(_("{hz} Hz", hz=round(float(voice["pitch_hz"]))))
    f = float(voice.get("formant") or 0)
    if f:
        parts.append(_("deeper {amount}", amount=f"{abs(f):g}") if f < 0 else
                     _("brighter {amount}", amount=f"{abs(f):g}"))
    return " · ".join(parts)


def emoji_icon(emoji: str, size: int = TILE_ART) -> QIcon:
    """A voice's emoji as a card picture (the AI voices have emoji, not drawings)."""
    pm = QPixmap(size * 2, size * 2)   # drawn at 2x: sharp on a high-DPI screen too
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont("Segoe UI Emoji")
    f.setPixelSize(int(size * 0.8))
    p.setFont(f)
    p.drawText(0, 0, size, size, Qt.AlignmentFlag.AlignCenter, emoji or "🎙️")
    p.end()
    return QIcon(pm)


def art_key(voice: dict) -> str:
    """A built-in AI voice's picture in assets/art: "ai-voice-bear" (yours have none)."""
    return "" if avl.is_mine(voice) else "ai-voice-" + art.slug(str(voice.get("id", "")))


def voice_icon(voice: dict, size: int = TILE_ART) -> QIcon:
    """A voice's card picture: its drawing (ui/kit/visuals/art.py) when there is one, else its
    emoji; one of yours, the picture you picked or My own mix's."""
    if avl.is_mine(voice):
        return mine_icon(voice) or emoji_icon(str(voice.get("emoji") or ""), size)
    key = art_key(voice)
    pic = art.icon(key) if key else None
    return pic or emoji_icon(str(voice.get("emoji") or ""), size)


class ServerTile(VoiceTile):
    """A voice server's card on AI voices: no star (a server isn't one of the add-on's
    voices), and its tip says what it does rather than the voice changer's words."""

    def __init__(self, title: str):
        super().__init__(title)
        self.star.hide()

    def _show_tip(self, *_a):
        QToolButton.setToolTip(self, _("Speaks your typed lines"))


class AiVoiceCards(_Panel):
    """AiVoicePanel's voice cards and the voice bar."""

    def _mark_tile(self):
        """Light up the picked voice's card only while the AI voice is on (like the
        voice changer's cards): off, no card looks switched on. With no AI voice on,
        the language voice reading your translated words is lit."""
        vid = (self.current_voice() if self.is_on() else
               piper.voice_id(self.speaking) if self.speaking else None)
        self.tiles.setExclusive(False)
        for i, b in self._tile.items():
            b.setChecked(i == vid)
        self.tiles.setExclusive(True)

    # ------------------------------------------------------------ the voice cards
    def _fill_tiles(self):
        """(Re)make a card for each voice the add-on has."""
        for b in self._tile.values():
            self.tiles.removeButton(b)
            self._tile_grid.removeWidget(b)
            b.hide()   # until it's gone it would paint over the regrown grid
            b.deleteLater()
        self._tile = {}
        for vo in (*self.voices, *self.language_voices):
            vid = vo["id"]
            b = VoiceTile(vo["name"])
            if self._detailed:
                b.set_detailed(True)
            b.library_card(not is_language_voice(vid))
            if b.tools:
                b.sample.connect(lambda v=vo: self.hear_card(v))
                b.tune.connect(lambda i=vid: self.bar.tune.emit(i))
            b.setIcon(lang_icon(vo["language"], True) if vo.get("language")
                      else voice_icon(vo))
            b.setIconSize(QSize(TILE_ART, TILE_ART))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.set_detail(ai_detail(vo))
            tags = avl.tag_line(vo)
            about = str(vo.get("about") or vo.get("description") or "")
            b.setToolTip(f"{tags}. {about}" if tags and about else tags or about)
            b.clicked.connect(lambda __=False, i=vid: self._tile_clicked(i))
            b.star.setChecked(vid in self._favs)
            b.star.toggled.connect(lambda on, i=vid: self.set_favorite(i, on))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, i=vid, w=b: self._card_menu(i, w.mapToGlobal(pos)))
            self.tiles.addButton(b)
            self._tile[vid] = b
        self._place_tiles()
        self._show_about()

    def _place_tiles(self):
        """The cards the picked chip shows: All under a heading per kind (lowest voice
        first), else one kind (or your favorites, in the order you starred them)."""
        g, cols = self._tile_grid, self._tile_cols
        for w in (*self._tile.values(), *self._heads.values(), self.make_tile):
            g.removeWidget(w)
        by_id = {vo["id"]: vo for vo in (*self.voices, *self.language_voices)
                 if vo["id"] in self._tile and not vo.get("imported")}
        low_first = sorted(by_id.values(), key=lambda vo: vo.get("pitch_hz", 0))
        rows: list[tuple[str, list[str]]]
        if self._group == ALL:
            rows = [(k, [vo["id"] for vo in low_first if voice_kind(vo) == k])
                    for k, _t in KINDS]
        elif self._group == FAVS:
            rows = [("", [i for i in self._favs if i in by_id])]
        else:
            rows = [("", [vo["id"] for vo in low_first if voice_kind(vo) == self._group])]
        found = self.bar.text()
        if found:
            rows = [(k, [i for i in ids if self.bar.matches(self._tile[i].title, i)])
                    for k, ids in rows]
        # Make your own voice: the last card under Mine (and in Mine), even with none yet
        make = not found and self._group in (ALL, MINE)
        if make:
            rows = [(k, ids + [MAKE] if k == MINE or self._group == MINE else ids)
                    for k, ids in rows]
        shown: set[str] = set()
        r = 0
        for head, group in rows:
            if not group:
                continue
            if head:
                g.addWidget(self._heads[head], r, 0, 1, cols)
                r += 1
            for i, vid in enumerate(group):
                g.addWidget(self._tile.get(vid) or self.make_tile, r + i // cols, i % cols)
            r += (len(group) + cols - 1) // cols
            shown.update(group)
        for k, lbl in self._heads.items():
            lbl.setVisible(self._group == ALL and any(
                (MINE if i == MAKE else voice_kind(by_id[i])) == k for i in shown))
        for vid, b in self._tile.items():
            b.setVisible(vid in shown)
        self.make_tile.setVisible(make)
        self.no_favs.setVisible(self._group == FAVS and not shown and not found)
        no_match(self.no_match, found, shown)
        for c in range(MAX_COLS):
            g.setColumnStretch(c, 1 if c < cols else 0)
        self.sec_import.place({vo["id"]: self._tile[vo["id"]] for vo in self.voices
                               if vo.get("imported") and vo["id"] in self._tile}, cols)

    def show_group(self, key: str):
        """Show one chip's voices (ALL, FAVS, MINE or an avl.WHO key)."""
        self._group = key
        self.bar.set_group(key)
        self._place_tiles()

    def _group_count(self, key: str) -> int:
        """How many voices a group holds (the dropdown's numbers)."""
        listed = [vo for vo in (*self.voices, *self.language_voices)
                  if vo["id"] in self._tile and not vo.get("imported")]
        if key == ALL:
            return len(listed)
        if key == FAVS:
            return sum(i in self._tile for i in self._favs)
        return sum(voice_kind(vo) == key for vo in listed)

    @property
    def favorites(self) -> list[str]:
        return list(self._favs)

    def set_favorite(self, vid: str, on: bool):
        """Star or unstar a voice: Favorites lists them in the order you starred them."""
        if on == (vid in self._favs):
            return
        if on:
            usage.used("ai-voice-favorite")   # the name only (usage.py)
            self._favs.append(vid)
            achievements.at_least("favorites", len(self._favs))
        else:
            self._favs.remove(vid)
        b = self._tile.get(vid)
        if b is not None and b.star.isChecked() != on:
            b.star.setChecked(on)   # (toggled comes back here and finds nothing to do)
        if self._group == FAVS:
            self._place_tiles()
        self._emit()

    def _fit_width(self, width: int):
        """As many voice cards a row as the width holds, at least one."""
        cols = self.bar.columns(width)
        if cols != self._tile_cols:
            self._tile_cols = cols
            self._place_tiles()
            self._place_servers()

    # ------------------------------------------------------------ voice servers
    def set_servers(self, servers: list[tuple[CustomVoice, bool | None, bool]]):
        """The custom voices' servers as cards: [(server, online (None: not asked
        yet), on)]. On, a server reads your typed lines; a click switches it."""
        if [cv.id for cv, _o, _on in servers] != list(self._server_tiles) or any(
                self._server_tiles[cv.id].title != cv.name for cv, _o, _on in servers):
            for b in self._server_tiles.values():
                self._server_grid.removeWidget(b)
                b.hide()
                b.deleteLater()
            self._server_tiles = {}
            for cv, _o, _on in servers:
                b = ServerTile(cv.name)
                b.set_detailed(self._detailed)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda on, i=cv.id: (usage.used("voice-server-card"),
                                                       self.server_switched.emit(i, on)))
                self._server_tiles[cv.id] = b
            self._place_servers()
        for cv, online, on in servers:
            b = self._server_tiles[cv.id]
            pic = picture_pixmap(cv, TILE_ART)
            b.setIcon(QIcon(pic) if pic is not None else icons.icon("speech", "muted"))
            b.setIconSize(QSize(TILE_ART, TILE_ART))
            b.set_detail(_("Checking…") if online is None
                         else _("Online") if online else _("Offline"))
            b.setChecked(on)

    def _place_servers(self):
        """The server cards, the downloaded voices' and Download voices
        (computervoices), then Add voices last."""
        g, cols = self._server_grid, max(1, self._tile_cols)
        cards = self._computer_cards()
        for i, b in enumerate(cards):
            g.removeWidget(b)
            g.addWidget(b, i // cols, i % cols)
        for c in range(MAX_COLS + 1):   # spare width after the last card, not between
            g.setColumnStretch(c, 1 if c == min(cols, len(cards)) else 0)
        self._size_servers()

    def _computer_cards(self) -> list:
        """Computer voices' cards in order: servers, downloaded voices, Add voices."""
        more = self.computer.cards() if hasattr(self, "computer") else []
        return [*self._server_tiles.values(), *more, self.add_tile]

    def _size_servers(self):
        """The server cards as wide as the AI voices' cards under them: a column's share
        of the width less the gaps (a grid with empty columns leaves out their gaps, so
        stretching its columns made the cards a few pixels wider)."""
        cols = max(1, self._tile_cols)
        w = (self.width() - (cols - 1) * TILE_GAP) // cols
        for b in self._computer_cards():
            least = DETAIL_MIN_W if self._detailed else TILE_MIN_W
            b.setMinimumWidth(least)
            b.setMaximumWidth(max(w, least))

    def show_detailed(self):
        """Every card the big kind, saying what its voice sounds like."""
        self._detailed = True
        for b in (*self._tile.values(), self.make_tile, *self._computer_cards()):
            b.set_detailed(True)
        self._tile_cols = 0   # refit for the new width a voice needs
        self._fit_width(self.width())

    # ------------------------------------------------------------ the voice bar
    def show_picked_row(self, room: bool | None = None):
        """The bar under the cards shows only while the AI voice is on, as the voice
        changer's does. `room`: whether the Voice tab has a place for it now (its own
        tab showing)."""
        if room is not None:
            self._picked_room = room
        self.picked.setVisible(getattr(self, "_picked_room", True)
                               and (self.is_on() or getattr(self, "_paused", False)))

    def set_paused(self, paused: bool):
        """Paused from its bar (or by the Voices switch): the bar stays, dimmed, with its
        play button to bring the voice back (VoicePanel._show_bar_controls)."""
        self._paused = paused
        self.show_picked_row()

    def _bar_extra(self) -> int:
        """The width of the bar's pause and ✕ (the Voice tab adds them), and a gap."""
        ctl = getattr(self, "bar_controls", None)
        return ctl.sizeHint().width() + self.picked_box.spacing() if ctl is not None else 0

    def _fit_picked(self):
        """The buttons beside the voice's name while they fit there, else on a line of
        their own under it (where they wrap, narrow)."""
        if not hasattr(self, "_picked_btns"):
            return
        box = self.picked_box
        btns = [b for b in self._picked_btns.findChildren(QPushButton) if not b.isHidden()]
        need = (sum(b.sizeHint().width() for b in btns) + 10 * max(0, len(btns) - 1))
        m = box.contentsMargins()
        line = self.picked.width() - m.left() - m.right() - self._bar_extra()
        beside = (line - PICKED_ART - min(self.picked_name.sizeHint().width(), 140)
                  - self.picked_kind.sizeHint().width() - 3 * box.spacing())
        want = (QBoxLayout.Direction.LeftToRight if need <= beside
                else QBoxLayout.Direction.TopToBottom)
        if box.direction() != want:
            box.setDirection(want)
        # beside the name they keep one line (half the bar was too little for all of
        # them, so they wrapped); under it they wrap when they must
        self._picked_btns.setMinimumWidth(
            need if want == QBoxLayout.Direction.LeftToRight else 0)

    def open_tweak(self):
        """Edit voice: the voice changer's Edit voice window on this AI voice, its pitch
        and its own effects (the Voice tab opens it: features/voice/ai/aivoicefx.py)."""
        self.edit_wanted.emit()

    def hear_card(self, voice: dict, effects=None):
        if self.previewer.available():
            usage.used("ai-voice-hear")
            self.previewer.hear(self.b_hear, voice, self._sampled, self._say, effects)

    def _card_menu(self, vid: str, pos: QPoint):
        """A voice card's right-click menu, as the voice changer's: Hear it, Edit voice,
        its hotkey, and for one of your own voices change, share code and delete."""
        from soundboard.ui.kit.controls.hotkeypick import pretty_key
        vo = next((v for v in self.voices if v["id"] == vid), None)
        if vo is None:
            return   # (a language's voice: nothing to edit or hear on its own)
        m = QMenu(self)
        if self.previewer.available():
            m.addAction(icons.icon("headphones"), HEAR, lambda: (
                usage.used("ai-voice-hear"),
                self.previewer.hear(self.b_hear, vo, self._sampled, self._say)))
            m.addSeparator()
        m.addAction(icons.icon("sliders"), _("Edit voice…"), lambda: self.edit_voice(vid))
        key = self.keys.get(vid, "")
        m.addAction(icons.icon("keyboard"),
                    _("Hotkey: {key}…", key=pretty_key(key)) if key else _("Set a hotkey…"),
                    lambda: self.hotkey_asked.emit(vid))
        if key:
            m.addAction(icons.icon("close"), _("Clear hotkey"),
                        lambda: self.hotkey_cleared.emit(vid))
        if (tile := self._tile.get(vid)) is not None:
            tile.add_star_action(m)
        if vo.get("imported"):
            m.addSeparator()
            m.addAction(icons.icon("trash", "danger_text"), _("Delete"),
                        lambda: self.sec_import.delete(vid))
        if avl.is_mine(vo):
            m.addSeparator()
            if self.can_make():
                m.addAction(icons.icon("edit"), _("Change this voice"), lambda: self.edit(vid))
            m.addAction(icons.icon("image"), _("Change picture…"),
                        lambda: self.change_picture(vid))
            if self.can_copy_code(vid):
                m.addAction(icons.icon("copy"), _("Copy share code"),
                            lambda: self.copy_code(vid))
            m.addAction(icons.icon("trash", "danger_text"), _("Delete"),
                        lambda: self.delete(vid))
        m.exec(pos)

    def edit_voice(self, vid: str):
        """A card's Edit voice: that voice picked, and Edit voice open on it."""
        usage.used("ai-voice-edit-menu")
        self.pick(vid)
        self.open_tweak()

    def set_language_voices(self, voices: list[dict], speaking: str):
        """The downloaded languages' voices ({"id": "piper:xx", "name", "language",
        "about"}) as cards under Languages, and the language being spoken now ("":
        none, or an AI voice says it)."""
        self.speaking = speaking
        if voices != self.language_voices:
            self.language_voices = voices
            self._fill_tiles()
        else:
            self._mark_tile()

    def _tile_clicked(self, vid: str):
        """A voice card: that voice, on; the one that's on already: off (as the voice
        changer's cards). A language's voice: speak that language with it (the AI
        voice goes off, or it would say the lines instead)."""
        if is_language_voice(vid):
            usage.used("ai-voice-language")
            lang = vid[len(piper.PREFIX):]
            if self.is_on():
                self.stop()
            self.language_picked.emit("" if self.speaking == lang else lang)
            return
        if self.is_on() and vid == self.current_voice():
            self.stop()
            return
        self.use(vid)

    def use(self, vid: str):
        """A card was clicked: that voice, on now (like the voice changer's cards)."""
        self.pick(vid)
        if vid in self._tile and not self.is_on():
            self.b_start.setChecked(True)      # _toggle starts it with this voice

    def pick(self, vid: str):
        """Make this the voice: the next Start, or now if it's on."""
        if vid not in self._tile:
            return
        log.info("AI voices: picked %s (on: %s)", vid, self.ctl.running)
        self.s["voice"] = vid
        self._show_about()
        if self.ctl.running:
            # (still loading: it's used once it's ready; until then "starting…" stays,
            # as the backup voice is what others hear)
            self.ctl.set_voice(vid, self.s["pitch"])
            usage.voice_used("ai-voice", vid)
            self._voice_name = self._voice().get("name", "")
            if self._status == "on":
                self._state(_("● switching to {voice}…", voice=self._voice_name))
        self._emit()
