"""The Voice tab's AI voices card: pick a character and talk.

The add-on (addons/ai-voices) does the converting in its own process; this card
installs it, starts and stops it (soundboard.speech.ai.aivoice) and shows how it's
doing. It looks and works as the voice changer's card: the same big ON/OFF switch
next to its name, the same picture cards (or list) under chips: All (a heading per kind),
Favorites, Men, Women, In between & fun, Mine. Picking one turns it on, and the voice
that's on gets the same bar under the cards: Edit voice (the voice changer's window,
with its pitch on top), Make your own
voice (features/voice/ai/aivoicebrowser.py), Hear it. Settings
are a plain dict (`changed`) the Voice tab keeps in the speech settings under "ai".
Its methods live in three mixins beside it: `aivoicecards` (the voice cards and the
voice bar), `aivoicemine` (your own voices, pitch, the backup voice) and `aivoicerun`
(settings, start / stop, the helper's events). The card is split by where the voices
come from (`aivoicesections`): Onion voices (the add-on's), then Computer voices (voice
servers and Piper voice packs that read out what you type).
"""
from __future__ import annotations

import html
import json
import logging
import re
import threading

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout,
                               QWidget)

from soundboard.addons import aiaddon, addonmarks
from soundboard.core.diagnostics import applog, errors
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.online.network import net
from soundboard.addons import modules as mods
from soundboard.i18n import _
from soundboard.speech.ai import aivoice
from soundboard.speech.ai import aivoicelist as avl
from soundboard.speech.voices import piper
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.visuals import icons
from soundboard.features.voice.ai.aivoicebrowser import Previewer, hear_button
from soundboard.ui.bun.alive.bunnywidget import BunnyWidget
from soundboard.ui.kit.controls.glowbutton import GlowButton
from soundboard.ui.kit.panels.panel import Flow, UndoBar, fold_button, hint_label, section_label
from soundboard.features.voice.groupbar import GroupBar
from soundboard.features.voice.effects.voicefxpanel import (
    PICKED_ART, TILE_ART, TILE_GAP, BigSwitch,
                                                    VoiceTile)
from soundboard.ui.kit.layout.steps import finish
from soundboard.ui.kit.wheelguard import no_wheel
# the card's parts (callers import their names from here too)
from soundboard.features.voice.ai.aivoicecards import (ALL, FAVS, KINDS, KIND_ICONS, MAKE,  # noqa: F401
                                              LANGS, MINE, AiVoiceCards,
                                              art_key, emoji_icon, voice_icon,
                                              voice_kind)
from soundboard.features.voice.ai.aivoicemine import AiVoiceMine
from soundboard.features.voice.ai.aivoiceimport import ImportSection
from soundboard.features.voice.ai.aivoicesections import (ROBOT_H, ROBOT_PAD, SECTION_GAP, GetBox,
                                                 SourceSection, addon_status)
from soundboard.features.voice.speech.computervoices import ComputerVoices
from soundboard.features.voice.speech.pocketttssection import ClipVoicesSection
from soundboard.features.voice.ai.trainvoicesection import TrainSection
from soundboard.features.voice.ai.aivoicerun import LOAD_TIMEOUT_MS, AiVoiceRun  # noqa: F401

log = logging.getLogger(__name__)

BACKUP_LABELS = [(_("A built-in voice (still hides yours)"), "voice"),
                 (_("My real voice"), "mic"), (_("Silence"), "mute")]


def read_voices(module: mods.ModuleInfo | None,
                mine: list[dict] | None = None) -> list[dict]:
    """The add-on's voices.json "voices" (id, name, description, emoji…), first brought
    up to date with the app's built-in voices and your own (`mine`, else read from
    your file) when it's the installed copy (aivoicelist.sync); [] if unreadable."""
    if module is None:
        return []
    try:
        voices = avl.sync(module.path, avl.Store().voices if mine is None else mine,
                          aiaddon.removable(module))
        if voices:
            return voices + imported_voices(module)
        data = json.loads((module.path / "voices.json").read_text(encoding="utf-8"))
        return [v for v in data.get("voices", [])
                if isinstance(v, dict) and isinstance(v.get("id"), str) and v.get("name")]
    except (OSError, ValueError, AttributeError):
        return []


def imported_voices(module: mods.ModuleInfo) -> list[dict]:
    """Your imported voices, when this add-on can run them (aivoiceimport)."""
    from soundboard.speech.ai import aivoiceimport
    return aivoiceimport.Store().panel_voices() if aivoiceimport.version_ok(module) else []


def model_downloaded(module: mods.ModuleInfo | None) -> bool:
    return module is not None and all(
        (module.path / "model" / f).is_file()
        for f in ("stream.onnx", "speaker.onnx", "voices.npz"))


def install_step(line: str) -> str | None:
    """What the card says for one line of the add-on's install output: each install
    step's command ("> -m pip install …") becomes a short stage, the voice download's
    percentage updates it, and pip's own chatter is None (the stage stays up)."""
    s = line.strip()
    if s.startswith("> "):
        if " venv " in s + " ":
            return _("Getting Python ready…")
        if " pip " in s:
            return _("Installing the voice engine (a few minutes)…")
        if "--download" in s:
            return _("Downloading the voices…")
        return _("Setting up…")
    m = re.search(r"voice model: (\d+) ?%", s)
    if m:
        return _("Downloading the voices: {percent}%", percent=int(m.group(1)))
    return None


class AiVoicePanel(AiVoiceCards, AiVoiceMine, AiVoiceRun, QWidget):
    changed = Signal(dict)
    live_changed = Signal(bool)
    modules_changed = Signal()      # got or removed the add-on: the Voice tab rescans
    install_started = Signal()      # an install or update began
    install_ended = Signal(bool)    # an install or update finished (ok)
    effects_wanted = Signal()       # the bar's Effects: the Voice tab opens the pop-up
    edit_wanted = Signal()          # Edit voice: the Voice tab opens the full window
    hotkey_asked = Signal(str)      # right-click a card -> Set a hotkey: the voice's id
    hotkey_cleared = Signal(str)
    voices_changed = Signal()       # the voices were read again: their hotkeys may be live now
    voice_pictured = Signal(str)    # one of your voices got another picture: its id
    language_picked = Signal(str)   # a language voice's card: speak that language ("": stop)
    server_switched = Signal(str, bool)   # a voice server's card: its voice id, on
    custom_wanted = Signal()        # Computer voices' Add voices: the Custom voices dialog
    _event = Signal(dict)
    _install_line = Signal(str)     # a raw line of the install's output
    _install_note = Signal(str)     # our own words for the card, shown as they are
    _install_done = Signal(bool, str)
    _sampled = Signal(object, object, str)   # a Hear it sample is made (Previewer)
    _looked = Signal(object)        # a worker looked inside this add-on's model

    def __init__(self, controller: aivoice.AiVoiceController, settings: dict | None,
                 module_list: list[mods.ModuleInfo], engine=None, steps: bool = False):
        """With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, the Voice tab's first open)."""
        super().__init__()
        gen = self._build(controller, settings, module_list, engine)
        if steps:
            self.build_steps = gen
        else:
            finish(gen)

    def _build(self, controller: aivoice.AiVoiceController, settings: dict | None,
               module_list: list[mods.ModuleInfo], engine):
        self.ctl = controller
        self.engine = engine           # for Hear it (None: no samples)
        self.store = avl.Store()       # your own voices
        self.s = aivoice.clean_settings(settings)
        controller.on_event = self._event.emit
        controller.set_backup(self.s["backup"])
        self._event.connect(self._on_event)
        self._install_line.connect(self._on_install_line)
        self._install_note.connect(lambda t: self.lbl_install.setText(t))
        self._last_line = ""            # the install's last output: the error if it fails
        self._install_done.connect(self._on_install_done)
        self._installing = False
        self._done_note = ""            # the toast when this install worked ("": the usual)
        self._voice_name = ""
        self._connected = self._retried = False   # this start's helper (_start_helper)
        self._load_timer = QTimer(self, singleShot=True, interval=LOAD_TIMEOUT_MS)
        self._load_timer.timeout.connect(lambda: self._event.emit({"type": "timeout"}))
        self._status = "off"
        self.module: mods.ModuleInfo | None = None
        self.voices: list[dict] = []
        self.previewer = Previewer(
            self, lambda: self.module if self.module is not None and self.module.installed
            else None, self._play_sample if engine is not None else None)
        self._looked.connect(self._model_looked)
        self._sampled.connect(lambda b, d, e: self.previewer.done(b, d, e, self._say))

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self.title = section_label(_("AI voices"))
        v.addWidget(self.title)

        # ---- the big ON/OFF, as the voice changer's: the Voice tab puts `head` right
        # after its card's name. Picking a voice turns it on too
        self.b_start = BigSwitch(_("AI voices"))
        self.b_start.setText(_("Off"))
        self.b_start.toggled.connect(self._toggle)
        self.head = QWidget()
        hh = QHBoxLayout(self.head)
        hh.setContentsMargins(0, 0, 0, 0)
        hh.addWidget(self.b_start)
        # how it's doing while it's on (starting, who you sound like, a failure); empty
        # and hidden while it's off
        self.lbl_state = hint_label("")
        self.lbl_state.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_state.setMinimumWidth(0)
        self.lbl_state.hide()
        v.addWidget(self.lbl_state)

        yield
        # ---- one section per place the voices come from, all open, one under the
        # other: Onion voices (the add-on's) first, then Computer voices
        self.sec_onion = SourceSection(
            _("Onion voices"), "onion",
            _("Talk, and others hear a character instead of you. Runs on your PC."))
        self.sec_computer = SourceSection(
            _("Computer voices"), "speech",
            _("Voices that read out what you type, from a voice server or a voice pack."))
        # ---- a tab for each kind of voice, under the switch: with a few add-ons in, all
        # of them one under the other was far taller than the window
        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        self._tab_btns: dict[str, QPushButton] = {}
        self._pages: dict[str, QWidget] = {}
        page_v: dict[str, QVBoxLayout] = {}   # (each page's layout)
        self.tab_row = QWidget()
        self.tab_row.setObjectName("subtabs")   # (chips, not the Voice tab's big tabs)
        tabs = Flow(self.tab_row, gap=8)
        for key, icon, name, tip in (
                ("onion", "onion", _("Onion voices"), ""),
                ("trained", "person", _("Trained voices"),
                 _("Voices you trained yourself: import one, or train one here")),
                ("clip", "mic", _("Clip voices"),
                 _("Sounds and typed words in the voice of a short clip")),
                ("computer", "speech", _("Computer voices"), "")):
            b = QPushButton(name)
            b.setObjectName("filterchip")
            b.setCheckable(True)
            icons.set_icon(b, icon)
            if tip:
                b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, k=key: self._pick_tab(k, save=True))
            self._tab_group.addButton(b)
            self._tab_btns[key] = b
            tabs.addWidget(b)
            page = self._pages[key] = QWidget()
            pv = page_v[key] = QVBoxLayout(page)
            pv.setContentsMargins(0, 0, 0, 0)
            pv.setSpacing(v.spacing())
            page.hide()
        v.addWidget(self.tab_row)
        for page in self._pages.values():
            v.addWidget(page)
        onion = page_v["onion"]
        onion.addWidget(self.sec_onion)
        yield
        self.sec_import = ImportSection(self)   # voices you trained yourself (aivoiceimport)
        yield

        # custom voices (a TTS server on this PC): a card each, whether or not AI voices
        # are installed (VoicePanel fills them: set_servers), then a card that adds one
        # (the Custom voices dialog), as Mine ends with Make your own voice
        self._server_grid = QGridLayout()
        self._server_grid.setSpacing(TILE_GAP)
        self.sec_computer.body.addLayout(self._server_grid)
        self._server_tiles: dict[str, VoiceTile] = {}
        at = self.add_tile = VoiceTile(_("Add voices"))
        at.setCheckable(False)
        at.star.hide()
        icons.set_icon(at, "plus", "muted", size=TILE_ART, gap=False)   # (follows the theme)
        at.set_detail(_("Server or voice pack"))
        at.setIconSize(QSize(TILE_ART, TILE_ART))
        at.setCursor(Qt.CursorShape.PointingHandCursor)
        at.clicked.connect(lambda: self.custom_wanted.emit())
        self._server_grid.addWidget(at, 0, 0)
        yield
        # then the voices downloaded from the list, and Download voices (computervoices)
        self.computer = ComputerVoices(self, engine)
        yield

        self.ready_box = QWidget()
        rv = QVBoxLayout(self.ready_box)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(12)

        # ---- which voices show: All (a heading per kind), your favorites, one kind
        favs = self.s.pop("favorites", None)   # kept here, added back by _emit
        self._favs: list[str] = list(favs) if isinstance(favs, list) else []
        self._group = ALL
        self._detailed = True   # the big cards, that say what each voice sounds like
        self.bar = GroupBar(
            [(ALL, _("All"), "sounds"), (FAVS, _("Favorites"), "star_filled"),
             *((k, t, KIND_ICONS[k]) for k, t in KINDS)],
            self._group_count,
            (_("Search AI voices"), _("Search")), _("Which voices show"))
        self.bar.picked.connect(lambda k: (usage.used("ai-voice-group"), self.show_group(k)))
        self.bar.searched.connect(lambda _t: self._place_tiles())
        rv.addWidget(self.bar)
        self._heads: dict[str, QLabel] = {}
        for key, text in KINDS:
            lbl = QLabel(text)
            lbl.setObjectName("fxgroup")
            lbl.hide()
            self._heads[key] = lbl
        self.no_favs = hint_label(_("No favorites yet. Click the star in a voice's corner "
                                    "to keep it here."))
        self.no_favs.hide()
        self.no_match = hint_label("")
        self.no_match.hide()

        yield
        # ---- pick a voice: a card each, as many a row as the width holds; under Mine,
        # after your own, a card that makes one (as the voice changer's My own mix)
        self._tile_grid = QGridLayout()
        self._tile_grid.setSpacing(TILE_GAP)
        self._tile_cols = 3
        self.tiles = QButtonGroup(self)
        self.tiles.setExclusive(True)
        self._tile: dict[str, VoiceTile] = {}
        self.language_voices: list[dict] = []   # set_language_voices
        self.speaking = ""       # the language a language voice speaks now
        mt = self.make_tile = VoiceTile(_("Make your own voice"))
        mt.library_card()
        mt.setCheckable(False)
        mt.star.hide()
        icons.set_icon(mt, "plus", "muted", size=TILE_ART, gap=False)   # (follows the theme)
        mt.set_detail(_("From your voice or a mix"))
        mt.setIconSize(QSize(TILE_ART, TILE_ART))
        mt.setCursor(Qt.CursorShape.PointingHandCursor)
        mt.clicked.connect(lambda: self.edit(None))
        self.bar.add_library(rv, self._tile_grid, lambda: self._fit_width(self.width()))
        rv.addWidget(self.no_favs)
        rv.addWidget(self.no_match)
        self.undo_bar = UndoBar(_("Bring the voice back"))
        rv.addWidget(self.undo_bar)
        self.lbl_sample = QLabel("")
        self.lbl_sample.setObjectName("muted")
        self.lbl_sample.setWordWrap(True)
        self.lbl_sample.hide()
        rv.addWidget(self.lbl_sample)
        self.sec_onion.body.addWidget(self.ready_box)

        yield
        # ---- the voice that's on: a bar like the voice changer's (the Voice tab pins it
        # under its scrolling cards). Its picture and name, then Edit voice,
        # the same as the voice changer's bar. Make your own voice is the + card under
        # Mine; Hear it, change and delete are on a card's right-click (kept here,
        # hidden, for what they do)
        self.picked = QFrame()
        self.picked.setObjectName("picked")
        self.picked_box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.picked)
        self.picked_box.setContentsMargins(12, 8, 12, 8)
        self.picked_box.setSpacing(10)
        ph = QHBoxLayout()
        ph.setSpacing(10)
        self.picked_box.addLayout(ph)
        self.picked_pic = QLabel()
        self.picked_pic.setFixedSize(PICKED_ART, PICKED_ART)
        ph.addWidget(self.picked_pic)
        self.picked_name = QLabel()
        self.picked_name.setObjectName("pickedname")
        self.picked_name.setTextFormat(Qt.TextFormat.PlainText)
        self.picked_name.setWordWrap(True)
        self.picked_name.setMinimumWidth(40)   # a long name gives way in a narrow window
        ph.addWidget(self.picked_name)
        # which kind of voice it is, after its name (Robot alone didn't say)
        self.picked_kind = QLabel(_("(AI voice)"))
        self.picked_kind.setObjectName("pickedkind")
        ph.addWidget(self.picked_kind)
        # picture, name and kind kept together on the left, on a line of their own too
        # (narrow): no gaps opening up between them
        self.picked_box.setAlignment(ph, Qt.AlignmentFlag.AlignLeft)
        self._picked_btns = QWidget()
        bflow = Flow(self._picked_btns, gap=10)
        self.picked_box.addWidget(self._picked_btns, 1)   # right after the name
        # what's on top of the voice: the voice changer's Effects pop-up, the same
        # things (one list for both bars; they play on the AI voice too)
        self.btn_effects = QPushButton(_("Effects"))
        icons.set_icon(self.btn_effects, "sounds")
        self.btn_effects.setToolTip(_("Rain, a crowd, an echo or sounds from your board, on "
                                      "top of any voice"))
        self.btn_effects.clicked.connect(lambda: self.effects_wanted.emit())
        bflow.addWidget(self.btn_effects)   # first, as on the voice changer's bar
        self.btn_tweak = QPushButton(_("Edit voice"))
        icons.set_icon(self.btn_tweak, "sliders")
        self.btn_tweak.clicked.connect(lambda: self.open_tweak())
        bflow.addWidget(self.btn_tweak)
        self.b_make = QPushButton(_("Make your own voice"))
        icons.set_icon(self.b_make, "plus")
        self.b_make.clicked.connect(lambda: self.edit(None))
        self.b_hear = hear_button()
        self.b_hear.clicked.connect(lambda: (usage.used("ai-voice-hear"), self.previewer.hear(
            self.b_hear, self._voice(), self._sampled, self._say)))
        self.b_edit = QPushButton()
        icons.set_icon(self.b_edit, "edit")
        self.b_edit.setToolTip(_("Change this voice"))
        self.b_edit.setAccessibleName(_("Change this voice"))
        self.b_edit.clicked.connect(lambda: self.edit(self.s["voice"]))
        self.b_delete = QPushButton()
        icons.set_icon(self.b_delete, "trash", "danger_text")
        self.b_delete.setToolTip(_("Delete this voice (you can bring it back)"))
        self.b_delete.setAccessibleName(_("Delete this voice (you can bring it back)"))
        self.b_delete.clicked.connect(lambda: self.delete(self.s["voice"]))
        for b in (self.b_make, self.b_hear, self.b_edit, self.b_delete):
            b.setParent(self.picked)   # (a parent: never a window of its own)
            b.hide()
        self.b_bin = QPushButton("")
        self.b_bin.setObjectName("fold")
        icons.set_icon(self.b_bin, "trash", "muted", "text", size=12)
        self.b_bin.clicked.connect(self.show_deleted)
        bflow.addWidget(self.b_bin)
        onion.addWidget(self.picked)
        self.picked.installEventFilter(self)   # (after its buttons: _fit_picked reads them)
        self.picked.hide()                     # (only while it's on: show_picked_row)

        yield
        # ---- the pitch: on top of Edit voice's Main (made with the panel, placed in the
        # window the first time it opens)
        self.pitch_box = QWidget(self)
        grid = QGridLayout(self.pitch_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.addWidget(section_label(_("Pitch")), 0, 0)
        prow = QHBoxLayout()
        self.chk_auto = QCheckBox(_("Match the voice"))
        self.chk_auto.setToolTip(_("Moves your pitch to where this voice naturally sits, "
                                 "whoever is talking. Off: your own pitch."))
        self.chk_auto.setChecked(self.s["auto_pitch"])
        grid.addWidget(self.chk_auto, 0, 1, Qt.AlignmentFlag.AlignRight)
        self.sl_pitch = QSlider(Qt.Orientation.Horizontal)
        self.sl_pitch.setRange(-24, 24)            # half semitones
        self.sl_pitch.setValue(int(round(self.s["pitch"] * 2)))
        self.sl_pitch.setMinimumHeight(28)
        self.sl_pitch.setToolTip(_("Higher or lower than that, in semitones"))
        prow.addWidget(self.sl_pitch, 1)
        self.lbl_pitch = QLabel("")
        self.lbl_pitch.setMinimumWidth(38)
        self.lbl_pitch.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        prow.addWidget(self.lbl_pitch)
        grid.addLayout(prow, 1, 0, 1, 2)
        grid.setColumnStretch(1, 1)
        self.pitch_box.hide()
        self.keys: dict[str, str] = {}   # voice id -> its hotkey (the window fills it in)

        yield
        # ---- not set up: Robo-Bun, what it is, Get (the same box as every add-on's)
        self.bun_robot = BunnyWidget(height=ROBOT_H, pad=ROBOT_PAD, robot=True)
        self.missing = GetBox(self.bun_robot)
        self.lbl_missing = self.missing.words
        self.b_install = self.missing.add_button(GlowButton(_("Install AI voices")))
        icons.set_icon(self.b_install, "plus")
        self.b_install.setToolTip(_("One-time download, about 65 MB."))
        self.b_install.clicked.connect(lambda: self._install())
        self.b_get = self.missing.add_button(GlowButton(_("Get AI voices")))
        icons.set_icon(self.b_get, "download")
        self.b_get.setToolTip(_("An optional add-on: about 180 MB, from this project's GitHub "
                                "page."))
        self.b_get.clicked.connect(self._get)
        self.lbl_install = self.missing.note
        self.loading_bar = self.missing.bar
        self.sec_onion.body.insertWidget(0, self.missing)   # (shown instead of the voices)

        yield
        # ---- the add-on itself: what covers you if it stops, update, remove (there
        # whether it's on or off: it's removed only while off)
        self.btn_opts = fold_button(_("More options"))
        self.sec_onion.body.addWidget(self.btn_opts, 0, Qt.AlignmentFlag.AlignLeft)
        self.opts = QWidget()
        ov = QVBoxLayout(self.opts)
        ov.setContentsMargins(0, 0, 0, 0)
        ov.setSpacing(10)
        brow = QHBoxLayout()
        brow.setSpacing(12)
        brow.addWidget(QLabel(_("If the AI voice stops")))
        self.cb_backup = QComboBox()
        for label, key in BACKUP_LABELS:
            self.cb_backup.addItem(label, key)
        self.cb_backup.setCurrentIndex(max(0, self.cb_backup.findData(self.s["backup"])))
        self.cb_backup.setToolTip(_("What others hear if the AI voice crashes or can't keep "
                                    "up: by default a built-in voice changer preset, so your "
                                    "real voice still isn't heard."))
        self.cb_backup.setMaximumWidth(360)
        brow.addWidget(self.cb_backup, 1)
        brow.addStretch(1)
        ov.addLayout(brow)
        self.b_update = self.sec_onion.add_action(
            "reload", _("Update AI voices"), lambda: self._install(update=True),
            _("Gets a newer version if there is one, then runs its install again."))
        self.b_remove = self.sec_onion.add_action(
            "trash", _("Remove AI voices"), self._remove,
            _("Deletes the add-on, its voice model and its Python environment from this "
              "PC. Get it again any time."))
        self.lbl_credits = hint_label("")
        ov.addWidget(self.lbl_credits)
        self.sec_onion.body.addWidget(self.opts)
        self.opts.hide()
        gap = SECTION_GAP - v.spacing()   # (between two sources, more than between parts)
        trained = page_v["trained"]
        trained.addWidget(self.sec_import)
        trained.addSpacing(gap)
        yield
        self.sec_trained = TrainSection(engine, lambda: self.ready())   # your own, trained
        self.sec_trained.voice_made.connect(lambda vid: (self.sec_import.store.reload(),
                                                         self._resync(), self.pick(vid)))
        self.sec_trained.modules_changed.connect(self.modules_changed.emit)
        trained.addWidget(self.sec_trained)
        yield
        from soundboard.features.voice.ai.clipvoicesection import ClipVoiceSection
        self.sec_clip = ClipVoiceSection(self)   # Sounds in a clip's voice: its own add-on
        clip = page_v["clip"]
        clip.addWidget(self.sec_clip)
        clip.addSpacing(gap)
        yield
        self.sec_clips = ClipVoicesSection(engine)   # Pocket TTS: type in a clip's voice
        clip.addWidget(self.sec_clips)
        page_v["computer"].addWidget(self.sec_computer)
        yield
        self._pick_tab(self.s.get("tab", "onion"))   # the one open last time
        self.btn_opts.toggled.connect(self.opts.setVisible)
        no_wheel(self.sl_pitch, self.cb_backup)

        self.chk_auto.toggled.connect(self._auto_toggled)
        self.sl_pitch.valueChanged.connect(self._pitch_moved)
        self.sl_pitch.sliderReleased.connect(self._pitch_released)
        self.cb_backup.currentIndexChanged.connect(self._backup_picked)
        self._show_pitch()
        yield
        self.set_modules(module_list)

    # ------------------------------------------------------------ modules
    def set_modules(self, module_list: list[mods.ModuleInfo], voices: list[dict] | None = None):
        """`voices`: the add-on's read_voices(), when a worker already read them. Else
        they're listed now, and again if a look inside the model (on a worker: its file
        can take seconds on a slow disk) says it has other speakers than they use."""
        self.module = next((m for m in module_list
                            if m.id == aivoice.MODULE_ID and not m.error), None)
        self.sec_import.set_modules(module_list)
        self.voices = read_voices(self.module) if voices is None else voices
        self.sec_trained.set_modules(module_list)
        self.sec_clip.set_modules(module_list)
        self._fill_tiles()
        self.voices_changed.emit()
        self.lbl_credits.setText(self.module.credits if self.module else "")
        self._refresh()
        self.computer.addon_changed()
        m = self.module
        if voices is None and m is not None and avl.not_looked(m.path):
            def look():
                avl.model_speakers(m.path)
                return m
            worker.start(look, self._looked, "ai-voices-model", error=worker.SKIP, owner=self)

    def _model_looked(self, module: mods.ModuleInfo):
        """The model's speakers are known now: the voices again, if that changes them."""
        if module is not self.module:   # removed or updated meanwhile
            return
        voices = read_voices(module, self.store.voices)
        if voices != self.voices:
            self.voices = voices
            self._fill_tiles()
            self.voices_changed.emit()
            self._refresh()

    def ready(self) -> bool:
        """Installed, its model downloaded and its voices there: it works offline."""
        m = self.module
        return m is not None and m.installed and model_downloaded(m) and bool(self.voices)

    def _refresh(self):
        m = self.module
        ok = m is not None and m.installed and model_downloaded(m) and bool(self.voices)
        if self._installing:
            self.ready_box.setVisible(False)
            self.missing.setVisible(True)
        else:
            self.ready_box.setVisible(ok)
            self.missing.setVisible(not ok)
        self.b_install.setVisible(m is not None and not ok)
        self.b_get.setVisible(m is None)
        self.b_update.setVisible(m is not None)
        # a copy that came with the app too, once there's something of it to delete
        self.b_remove.setVisible(m is not None and (aiaddon.removable(m) or m.installed
                                                    or model_downloaded(m)))
        self.btn_opts.setVisible(m is not None and not self._installing)
        self.b_update.setEnabled(not self._installing and not self.ctl.running)
        self.b_remove.setEnabled(not self._installing and not self.ctl.running)
        self.sec_onion.set_status(*addon_status(m, ok, self._installing))
        if net.offline():   # Offline mode: nothing here can be fetched (the card goes
            for b in (self.b_get, self.b_install, self.b_update):   # when not ready)
                b.setVisible(False)
        if m is None:
            self.opts.hide()
            self.btn_opts.setChecked(False)
            self.lbl_missing.setText(_(
                "AI voices are an optional add-on (about 180 MB, the voice model and its "
                "runtime). Nothing is downloaded until you press Get AI voices."))
        elif m.broken:   # the Python they were set up with is gone (soundboard.online.tools.pyget)
            self.lbl_missing.setText(_("AI voices stopped working: the Python they were set "
                                       "up with is gone from this PC. Press Repair to set "
                                       "them up again."))
        elif not ok:
            self.lbl_missing.setText(_("AI voices need a one-time install first: about 65 MB "
                                       "(the voice model and its runtime)."))
        if not self._installing:
            fix = m is not None and m.broken
            self.b_install.setText(_("Repair") if fix else _("Install AI voices"))
            icons.set_icon(self.b_install, "reload" if fix else "plus")
        can_make = self.can_make()
        tip = (_("Blend two voices and set how deep and how high it is") if can_make else
               _("Only for AI voices installed with the Get AI voices button"))
        for b in (self.b_make, self.make_tile):
            b.setEnabled(can_make)
            b.setToolTip(tip)
        # the switch works once the voices are here; till then the card says what's
        # missing (and it's off: nothing to start)
        usable = (ok and not self._installing) or self.is_on()
        self.b_start.setEnabled(usable)
        self.b_start.setToolTip("" if usable else self.lbl_missing.text())
        self.sec_import.refresh()

    def _pick_tab(self, key: str, save: bool = False):
        """Show the `key` tab's voices (`save`: picked just now, so it opens there
        next time)."""
        if key not in self._pages:
            key = "onion"
        self._tab_btns[key].setChecked(True)
        for k, page in self._pages.items():
            page.setVisible(k == key)
        if save and self.s.get("tab", "onion") != key:
            if key == "onion":
                self.s.pop("tab", None)
            else:
                self.s["tab"] = key
            self._emit()

    def current_tab(self) -> str:
        return next(k for k, b in self._tab_btns.items() if b.isChecked())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # only a new width: fewer cards a row makes it taller, and refitting on that
        # can flip it back and forth
        if e.size().width() != e.oldSize().width():
            self._fit_width(self.width())
            self._size_servers()

    def eventFilter(self, obj, e):
        if obj is self.picked and e.type() == QEvent.Type.Resize:
            self._fit_picked()
        return super().eventFilter(obj, e)

    def _resync(self):
        """Your own voices changed: write them into the add-on and list them again."""
        old = self.s["voice"]
        self.voices = read_voices(self.module, self.store.voices)
        self._favs = [i for i in self._favs if any(vo["id"] == i for vo in self.voices)]
        self._fill_tiles()
        self.voices_changed.emit()
        if self.current_voice() != old:     # it was deleted: the first one instead
            self.pick(self.current_voice())
        self._emit()

    # ------------------------------------------------------------ get / remove
    def _get(self):
        if self._installing:
            return
        self._installing = True
        log.info("AI voices: Get AI voices pressed, downloading the add-on")
        busy.set_busy(self.b_get, True)
        self.b_get.setText(_("Getting AI voices…"))
        self._done_note = ""
        self.install_started.emit()
        self._last_line = ""
        self._refresh()
        self.bun_robot.build()
        self.missing.start(_("asking GitHub for the add-on…"))

        def progress(done: int, total: int):
            if total:
                busy.emit(self._install_note, _("downloading: {percent}% of {size} MB",
                                                percent=done * 100 // total,
                                                size=f"{total / 1e6:.0f}"))

        def work():
            try:
                offer = aiaddon.latest()
                if offer is None:
                    raise mods.ModuleError(_("there's no AI voices add-on to download yet"))
                info = aiaddon.install(aiaddon.fetch(offer, progress))
                busy.emit(self._install_note,
                          _("setting up its Python environment (a few minutes)…"))
                ok = mods.install(info, lambda line: busy.emit(self._install_line, line),
                                  on_note=lambda t: busy.emit(self._install_note, t))
                busy.emit(self._install_done, ok, "")
            except Exception as e:  # noqa: BLE001 - the button must come back
                # a bug: report it. A download that failed (offline, the connection
                # dropped: UpdateError) is said on the tab, not reported as a crash
                if not isinstance(e, (mods.ModuleError, OSError, updates.UpdateError)):
                    applog.report(where="AI voices download")
                busy.emit(self._install_done, False, aiaddon.friendly(e))

        threading.Thread(target=addonmarks.marked(addonmarks.AI_VOICES, work),
                         name="ai-voices-get", daemon=True).start()

    def _remove(self):
        m = self.module
        if m is None or self.ctl.running or self._installing:
            return

        log.info("AI voices: removing the add-on")

        def go():
            with piper.let_go():
                aiaddon.remove(m)

        def done(_r=None):
            self.modules_changed.emit()
            busy.toast(self, _("AI voices are removed."), "ok")

        self.sec_onion.removing(go, done, self._refresh)

    # ------------------------------------------------------------ install
    def installing(self) -> bool:
        return self._installing

    def update_for(self, done_note: str) -> bool:
        """Update AI voices without the button being pressed (a language's voice needs
        the newer add-on): `done_note` is the toast when it's in. False when it can't
        run now (not installed, already busy, or the AI voice is on)."""
        m = self.module
        if m is None or not m.installed or self._installing or self.ctl.running:
            return False
        self._install(done_note)
        return True

    def auto_update(self) -> bool:
        """A newer add-on is out and updates install themselves (the start's update
        check: soundboard.addons.autoupdate): Update AI voices, as if pressed. Not while
        one of its voices is on or it's busy (False: the next start has another go)."""
        m = self.module
        if m is None or not m.installed or self._installing or self.ctl.running:
            return False
        self._install(_("✓ AI voices are updated."), update=True)
        return True

    def _newer_addon(self, m, progress) -> mods.ModuleInfo:
        """Update AI voices, off the UI thread: a newer release swapped in for the copy
        `m` (its code and voice model come as one zip), or `m` when there's none, it
        came with the app, or GitHub can't be asked: its install still runs, so a repair
        works offline. A failed download leaves `m` working and raises."""
        if not aiaddon.removable(m):
            return m
        try:
            offer = aiaddon.latest()
        except (OSError, ValueError, updates.UpdateError) as e:
            log.info("AI voices: couldn't ask for a newer version: %s", e)
            return m
        if offer is None or not updates.newer(offer.version, m.version):
            log.info("AI voices: %s is the newest, repairing it in place", m.version)
            return m
        log.info("AI voices: updating %s -> %s", m.version, offer.version)
        return aiaddon.install(aiaddon.fetch(offer, progress))

    def _install(self, done_note: str = "", update: bool = False):
        m = self.module
        if m is None or self._installing:
            return
        self._installing = True
        log.info("AI voices: %s %s", "update" if update else "install", m.version)
        self._done_note = done_note
        self.install_started.emit()
        self._refresh()
        busy.set_busy(self.b_install, True)
        self.b_install.setText(_("Installing… (a few minutes)"))
        self._last_line = ""
        self.bun_robot.build()
        self.missing.start(_("starting…"))

        def progress(done: int, total: int):
            if total:
                busy.emit(self._install_note, _("downloading: {percent}% of {size} MB",
                                                percent=done * 100 // total,
                                                size=f"{total / 1e6:.0f}"))

        def work():
            try:
                with piper.let_go():   # its reader of the computer voices runs in its folder
                    info = self._newer_addon(m, progress) if update else m
                    ok = mods.install(info, lambda line: busy.emit(self._install_line, line),
                                      on_note=lambda t: busy.emit(self._install_note, t))
                busy.emit(self._install_done, ok, "")
            except Exception as e:  # noqa: BLE001 - the buttons must come back
                if not isinstance(e, (mods.ModuleError, OSError, updates.UpdateError)):
                    applog.report(where="module install")     # a bug: report it
                busy.emit(self._install_done, False, errors.plain(e))

        threading.Thread(target=addonmarks.marked(addonmarks.AI_VOICES, work),
                         name="ai-voices-install", daemon=True).start()

    def _on_install_line(self, t: str):
        """Robo-Bun does the work on screen: the card shows the stage, not pip's output,
        and keeps the last line in case it's the error."""
        self._last_line = t
        step = install_step(t)
        if step:
            self.lbl_install.setText(step)

    def _on_install_done(self, ok: bool, err: str = ""):
        self._installing = False
        for b in (self.b_install, self.b_get):
            busy.set_busy(b, False)
        self.b_install.setText(_("Install AI voices"))
        self.b_get.setText(_("Get AI voices"))
        last = self.lbl_install.text()
        self.missing.stop()
        self.bun_robot.stop_building(ok)
        if ok:
            log.info("AI voices: install done")
            self.modules_changed.emit()     # a fresh download is a new module folder
            self._refresh()
            busy.toast(self, self._done_note
                       or _("AI voices are installed. Pick a voice to turn it on."), "ok")
        else:
            self._refresh()                 # the buttons come back to try again
            why = errors.inside(err or self._last_line[-160:] or last)
            log.warning("AI voices: install failed: %s", why)
            # nothing downloaded yet (offline, GitHub down): there's no add-on folder
            # with an install.bat to point at
            text = (_("⚠ Install failed: {error}. Press it again to retry.", error=why)
                    if self.module is None else
                    _("⚠ Install failed: {error}. Press it again to retry; if it keeps "
                      "failing, run install.bat in the add-on's folder to see why.",
                      error=why))
            busy.toast(self, html.escape(text.removeprefix("⚠ ")), "error")
        self.install_ended.emit(ok)

    def shutdown(self):
        self._load_timer.stop()
        self.sec_trained.shutdown()
        self.ctl.shutdown()
