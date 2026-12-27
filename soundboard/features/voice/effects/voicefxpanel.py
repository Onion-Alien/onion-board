"""The Voice tab's voice changer card: `VoiceFxPanel`. Its pieces have their own
modules: effect rows (effectrow.py), sliders and switches (fxcontrols.py) and voice
cards (voicetiles.py).

It follows panel.py's pattern: it owns its widgets and emits plain dicts
(`changed`) that the main window stores in the config.
"""
from __future__ import annotations

import copy
import html
import json
import logging
import random
from collections.abc import Callable

import numpy as np

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QMenu, QPushButton,
                               QScrollArea, QTabBar, QTabWidget,
                               QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.core.reports import usage
from soundboard.voices import savedvoices
from soundboard.online.network import net
from soundboard import i18n
from engine.dsp import voicefx
from engine.dsp.voicefx import layers as fxlayers
from soundboard.features.voice.effects import describe
from soundboard.ui.kit.visuals import art
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.visuals.glow import Halo
from soundboard.features.voice.ai.aivoicebrowser import hear_button
from soundboard.features.voice.groupbar import GroupBar
from soundboard.ui.kit.panels.panel import (Flow, UndoBar, hint_label, light_reset,
                                              section_label, steady_number)
from soundboard.ui.kit.layout.layouts import take_out, widgets_of
from soundboard.ui.kit.layout.steps import finish
from soundboard.i18n import _, ngettext
from soundboard.features.effects.fxcontrols import _enable
# (callers import these from here too)
from soundboard.features.effects.fxcontrols import ParamSlider, Switch, param_text  # noqa: F401
from soundboard.features.voice.presets.voicetiles import (ALL, CUSTOM, FAVS, GROUP_ICONS,
                                            MINE, PICKED_ART, TILE_ART,
                                            TILE_GAP, VOICE_GROUPS, VOICE_ICONS,
                                            BigSwitch, VoiceTile, fx_detail)
# (the tests import these from here)
from soundboard.features.voice.presets.voicetiles import DETAIL_MIN_W, MAX_COLS, TILE_MIN_W  # noqa: F401
from soundboard.features.voice.presets.voicetiles import voice_group  # noqa: F401
from soundboard.features.effects.effectrow import (ADDON_GROUP, CALLERS, GROUPS, HERO, KEEP,
                                                    MAIN_TAB, EffectRow, on_top)
from soundboard.features.voice.effects.voicefxtiles import VoiceFxTiles
from soundboard.features.voice.effects.voicefxsaved import VoiceFxSaved
from soundboard.features.voice.effects.voicefxcards import VoiceFxCards
from soundboard.features.voice.presets.voicepics import PicLabel

log = logging.getLogger(__name__)


def default_fx_spec() -> dict:
    return {"enabled": False, "preset": CUSTOM, "effects": {}}


def at_start(spec):
    """The saved voice changer as the app starts with it: left off, it forgets the voice
    picked last time, so ON doesn't bring back one from an old run. Your own mix stays;
    left on, it comes back as it was."""
    if not isinstance(spec, dict) or spec.get("enabled") or spec.get("preset", CUSTOM) == CUSTOM:
        return spec
    custom = spec.get("custom")
    return {**spec, "preset": CUSTOM, "effects": custom if isinstance(custom, dict) else {}}


class Footer(QWidget):
    """Edit voice's footer: `left` and `right` button groups on one line, or the right
    one under the left when the window is too narrow for both (so the window can still
    be made narrow)."""

    def __init__(self):
        super().__init__()
        self.box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        self.left, self.right = QHBoxLayout(), QHBoxLayout()
        for lay in (self.left, self.right):
            lay.setSpacing(6)
        self.left.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.right.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.box.addLayout(self.left, 1)
        self.box.addLayout(self.right, 1)

    def _both(self) -> int:
        m = self.contentsMargins()
        return (self.left.sizeHint().width() + self.right.sizeHint().width()
                + self.box.spacing() + m.left() + m.right())

    def minimumSizeHint(self) -> QSize:
        m = self.contentsMargins()
        w = max(self.left.minimumSize().width(), self.right.minimumSize().width())
        return QSize(w + m.left() + m.right(), super().minimumSizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        want = (QBoxLayout.Direction.LeftToRight if self._both() <= e.size().width()
                else QBoxLayout.Direction.TopToBottom)
        if self.box.direction() != want:
            self.box.setDirection(want)
            self.updateGeometry()


DLG_ART = 32   # the voice's picture at the top of Edit voice
POWER_TEXT = {False: _("Voice changer is OFF"), True: _("Voice changer is ON")}


class VoiceFxPanel(VoiceFxTiles, VoiceFxSaved, VoiceFxCards, QWidget):
    """The voice changer: one big on/off switch, a grid of voices to pick from, a
    way to hear yourself, and (folded away) the individual effects for fine-tuning.

    `changed(spec)` with spec = {"enabled", "preset", "effects": {type: {...}}}."""
    COMPARE_ORIGINAL = True
    EDIT_BACKGROUND = True
    changed = Signal(dict)
    folds_changed = Signal(list)   # the effect types whose cards are folded away
    hotkey_asked = Signal(str)     # right-click a voice -> Set hotkey: its name ("" key: clear)
    hotkey_cleared = Signal(str)
    renamed = Signal(str, str)     # a saved voice's old and new name
    share_asked = Signal(str)      # right-click a saved voice -> Share to the store: its name
    test_asked = Signal(bool)      # Test voice on or off: the Voice tab tells the engine
    design_wanted = Signal()       # Describe a voice: the Voice tab opens the AI's window
    # an imported code holding an AI voice or a setup (storevoices.Voice, notes) -> the
    # name it was added as, "" if not (the Voice tab adds those; None: not taken here)
    take_code: Callable[[object, list], str] | None = None
    _sampled = Signal(object, str)  # Hear it's worker: (the sample or None, why not)

    COLS = 3

    _EDITOR_ATTRS = frozenset((
        "dlg", "made_undo", "tweak", "dlg_pic", "dlg_name", "dlg_power_box",
        "dlg_power_label", "dlg_power", "delay", "btn_test", "_test_hint",
        "btn_rand", "btn_random", "btn_clear", "btn_design", "btn_mix", "btn_save",
        "btn_share", "btn_bin", "mix_strip", "_mix_flow", "more", "_pages", "_fx_cols",
        "_placed",
        "_replace", "hero_box", "btn_undo", "btn_redo", "btn_reset", "_reset_glow",
        "rows", "editor_modes", "advanced_editor", "btn_compare",
    ))

    @staticmethod
    def _row_dict(etype: str, cls, cfg: dict | None) -> dict:
        """Normalized per-effect state matching EffectRow.state() / BackdropRow.state()."""
        d = cfg if isinstance(cfg, dict) else {}
        out: dict = {"on": bool(d.get("on"))}
        for q in cls.params:
            val = d.get(q.key, q.default)
            try:
                out[q.key] = q.clamp(float(val))
            except (TypeError, ValueError):
                out[q.key] = q.default
        if etype == "backdrop":
            from engine.dsp.voicefx import backdrop
            extra = backdrop.clean_extra(d)
            if extra.get("tweaks"):
                out["tweaks"] = {k: dict(v) for k, v in extra["tweaks"].items()}
            if extra.get("sounds"):
                out["sounds"] = [dict(p) for p in extra["sounds"]]
        return out

    def __getattr__(self, name: str):
        if name in self._EDITOR_ATTRS and not self._editor_built:
            self.ensure_editor()
            return object.__getattribute__(self, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def __init__(self, spec: dict, store: savedvoices.Store | None = None,
                 play_sample: Callable[[np.ndarray], object] | None = None,
                 steps: bool = False):
        """With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, the Voice tab's first open)."""
        super().__init__()
        self._editor_built = False   # (first: __getattr__ and eventFilter ask it)
        gen = self._build(spec, store, play_sample)
        if steps:
            self.build_steps = gen
        else:
            finish(gen)

    def _build(self, spec: dict, store: savedvoices.Store | None,
               play_sample: Callable[[np.ndarray], object] | None):
        # your saved voices (Fine-tune -> "Save as a voice"): their own file, see
        # soundboard.voices.savedvoices
        self.store = store if store is not None else savedvoices.Store()
        # the board's sounds for the Background card's "Add a sound from my board":
        # [(id, name, categories)], set by the main window
        self.sound_list: Callable[[], list[tuple[str, str, list[str]]]] = list
        self._based_on = ""   # the saved voice Fine-tune started from (Save offers it)
        # cleaned: a damaged setting (hand-edited, an old backup) mustn't stop the app
        spec = {**default_fx_spec(), **voicefx.clean_spec(spec)}
        preset = spec.get("preset")
        self._preset: str = (preset if isinstance(preset, str)
                             and (preset in voicefx.PRESETS or preset in self.store.voices)
                             else CUSTOM)
        # "My own mix" while a preset is on, so picking a preset never loses it
        effects, custom = dict(spec.get("effects", {})), dict(spec.get("custom", {}))
        self._custom: dict = custom or (effects if self._preset == CUSTOM else {})
        # Fine-tune holds your own mix, not a preset you nudged (that shows as Custom
        # too, but mustn't replace the mix you made)
        self._own = self._preset == CUSTOM and self._custom == effects
        # Edit voice on a card that isn't on: the editor shows that voice while the
        # mic keeps what was on (or nothing). What was on, kept here till it closes.
        self._preview: dict | None = None
        # Make your own voice opened Edit voice: what to go back to unless it gets saved
        self._make_back: dict | None = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self.title = section_label(_("Voice changer"))
        v.addWidget(self.title)

        # ---- the big ON/OFF: the Voice tab puts `head` right after its card's name
        self.btn_power = BigSwitch()
        self.btn_power.setChecked(spec["enabled"])
        self.btn_power.toggled.connect(self._on_power)
        self.head = QWidget()
        hh = QHBoxLayout(self.head)
        hh.setContentsMargins(0, 0, 0, 0)
        hh.addWidget(self.btn_power)
        # your mic level is in the tab's status bar (features/voice/voicestatus.py), over every card
        # (to hear it: the mixer's "Hear what they hear", the one switch on every tab)

        yield
        # ---- which voices show: All (under group headings), your favorites, one group
        favs = spec.get("favorites")
        self._favs: list[str] = list(favs) if isinstance(favs, list) else []
        self._group = ALL
        self._detailed = True   # the big cards, that say what each voice does
        self.bar = GroupBar(
            [(ALL, _("All"), "sounds"), (FAVS, _("Favorites"), "star_filled"),
             *((k, t, GROUP_ICONS[k]) for k, t, _n in VOICE_GROUPS),
             (MINE, _("Mine"), "mic")],
            self._group_count,
            (_("Search voices"), _("Search")), _("Which voices show"))
        self.bar.picked.connect(lambda k: (usage.used("voice-group"), self.show_group(k)))
        self.bar.searched.connect(lambda _t: self._place_tiles())
        v.addWidget(self.bar)
        self._heads: dict[str, QLabel] = {}
        for key, text in (*((k, t) for k, t, _n in VOICE_GROUPS), (MINE, _("Mine"))):
            lbl = QLabel(text)
            lbl.setObjectName("fxgroup")
            lbl.hide()
            self._heads[key] = lbl
        self.no_favs = hint_label(_("No favorites yet. Click the star in a voice's corner "
                                    "to keep it here."))
        self.no_favs.hide()
        self.no_match = hint_label("")
        self.no_match.hide()

        # ---- pick a voice: picture cards, as many a row as the width holds
        grid = self._tile_grid = QGridLayout()
        grid.setSpacing(TILE_GAP)
        self._tile_cols = self.COLS
        self.tiles = QButtonGroup(self)
        self.tiles.setExclusive(True)
        self._tile: dict[str, VoiceTile] = {}
        self.keys: dict[str, str] = {}   # voice name -> its hotkey (the window fills it in)
        self._saved_tiles: list[VoiceTile] = []
        for name in list(voicefx.PRESETS) + [CUSTOM]:
            yield
            if name == CUSTOM:
                # your own mix: a + card like AI voices' Make your own voice (lit while
                # it's on); a click turns it on and opens Edit voice
                b = self._make_tile(name, _("Make your own voice"), None, "plus")
                b.star.hide()
                b.setToolTip(_("Your own settings: Edit voice opens them"))
                continue
            pic = art.icon(art.voice_key(name)) or art.mystery_icon()
            b = self._make_tile(name, voicefx.shown(name), pic, VOICE_ICONS.get(name, "wave"))
            b.set_detail(fx_detail(self.effects_of(name)))
        yield
        # the die: turns on one of the voices shown, at random. It isn't a voice itself,
        # so it never lights up and has no star; it goes after the last card
        self._shown: list[str] = []   # the voices the cards show now, in order
        rt = self.random_tile = VoiceTile(_("Random voice"))
        rt.library_card()
        rt.setCheckable(False)
        rt.star.hide()
        rt.setIcon(art.random_icon())
        rt.setProperty("art", True)
        rt.setIconSize(QSize(TILE_ART, TILE_ART))
        rt.setCursor(Qt.CursorShape.PointingHandCursor)
        rt.setToolTip(_("Turns on one of the voices shown here, picked at random. Click "
                        "again for another."))
        rt.set_detail(_("One of the voices shown"))
        rt.clicked.connect(lambda: (usage.used("voice-roll"), self.roll()))
        # Describe a voice: an AI service you have a key for picks the effects for words
        # you type (features/voice/effects/voicedesigndialog.py). After the die, while online
        dt = self.design_tile = VoiceTile(_("Describe a voice"))
        dt.library_card()
        dt.setCheckable(False)
        dt.star.hide()
        icons.set_icon(dt, "chat", "muted", size=TILE_ART, gap=False)   # (follows the theme)
        dt.setIconSize(QSize(TILE_ART, TILE_ART))
        dt.setCursor(Qt.CursorShape.PointingHandCursor)
        dt.setToolTip(_("Say what it should sound like, and an AI service you have a key "
                        "for picks the effects"))
        dt.set_detail(_("An AI makes it"))
        dt.clicked.connect(self.design_wanted)
        for c in range(self.COLS):
            grid.setColumnStretch(c, 1)
        self.bar.add_library(v, grid, lambda: self._fit_width(self.width()))
        v.addWidget(self.no_favs)
        v.addWidget(self.no_match)
        self.undo_bar = UndoBar(_("Bring the voice back, as it was"))
        v.addWidget(self.undo_bar)

        yield
        # ---- the voice you picked, and Edit voice (hearing it: the mixer's Hear what
        # they hear, the one switch, just below). The Voice tab pins it under
        # its scrolling cards (never scrolled out of sight); alone, it ends this panel
        self.picked = QFrame()
        self.picked.setObjectName("picked")
        # the voice's picture and name, then its buttons: side by side, or, when the
        # bar is too narrow for both (_fit_picked), the buttons on a line of their own
        self.picked_box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.picked)
        self.picked_box.setContentsMargins(12, 8, 12, 8)
        self.picked_box.setSpacing(10)
        ph = QHBoxLayout()
        ph.setSpacing(10)
        self.picked_box.addLayout(ph)
        pb = QHBoxLayout()
        pb.setSpacing(10)
        self.picked_box.addLayout(pb, 1)   # right after the name; the room left is past them
        self._picked_pb = pb
        self.picked_pic = QLabel()
        self.picked_pic.setFixedSize(PICKED_ART, PICKED_ART)
        ph.addWidget(self.picked_pic)
        self.picked_name = QLabel()
        self.picked_name.setObjectName("pickedname")
        self.picked_name.setWordWrap(True)
        self.picked_name.setMinimumWidth(40)   # a long name gives way in a narrow window
        ph.addWidget(self.picked_name)
        # which kind of voice it is, after its name (Robot alone didn't say)
        self.picked_kind = QLabel(_("(Voice changer)"))
        self.picked_kind.setObjectName("pickedkind")
        ph.addWidget(self.picked_kind)
        # picture, name and kind kept together on the left, on a line of their own too
        # (narrow): no gaps opening up between them
        self.picked_box.setAlignment(ph, Qt.AlignmentFlag.AlignLeft)
        # everything for making your own voice opens in a window of its own (on the
        # card it made the tab scroll forever)
        self.btn_tweak = QPushButton(_("Edit voice"))
        icons.set_icon(self.btn_tweak, "sliders")
        self.btn_tweak.setToolTip(_("Pitch, Randomize, every effect, and your saved voices: "
                                    "build your own voice in a window beside the app"))
        self.btn_tweak.clicked.connect(lambda: (usage.used("voice-tweak"), self.open_tweak()))
        pb.addWidget(self.btn_tweak)
        # what's on top of the voice (rain, a crowd, an echo, your own sounds): a small
        # pop-up, before Edit voice (the full editor). It's the simple way in
        self.btn_effects = QPushButton(_("Effects"))
        icons.set_icon(self.btn_effects, "sounds")
        self.btn_effects.setToolTip(_("Rain, a crowd, an echo or sounds from your board, on "
                                      "top of any voice"))
        self.btn_effects.clicked.connect(lambda: (usage.used("voice-effects"),
                                                  self.open_effects()))
        self.effects_button_menu(self.btn_effects)
        pb.insertWidget(0, self.btn_effects)
        # a short line said in this voice, in your headphones (play_sample, from the
        # Voice tab: without it there's nowhere to play it, and no button)
        self.play_sample = play_sample
        self._hearing = False
        self._waiting = ""   # a voice picked, waiting for its download (wait_for_download)
        self._then = None    # ...and what turns it on once it's in
        self._sampled.connect(self._sample_done)
        self.btn_sample = hear_button()
        self.btn_sample.clicked.connect(lambda: self.hear(self._preset))
        self.btn_sample.setParent(self.picked)   # not on the bar (as an AI voice's has
        self.btn_sample.hide()                   # none): a card's right-click Hear it
        pb.addStretch(1)
        v.addWidget(self.picked)
        self.picked.installEventFilter(self)   # (after its buttons: _fit_picked reads them)

        yield
        # ---- the "Edit voice" window (~1,458 widgets) is built lazily in ensure_editor()
        size = spec.get("panel_size")
        self._dlg_size = QSize(*size) if size else None
        self._folded_fx: set[str] = set()
        self._spec_effects = dict(spec.get("effects", {}))
        self._row_state: dict[str, dict] = {}
        # the voices mixed in on top and your effects' order (voicefx.layers)
        self._mix: dict = copy.deepcopy(fxlayers.of(self._spec_effects))
        # the Effects pop-up's extras that are on: {type: settings}
        self._extras: dict[str, dict] = {
            t: dict(c) for t, c in self._spec_effects.items()
            if isinstance(c, dict) and c.get("on") and t in voicefx.REGISTRY
            and voicefx.REGISTRY[t].extra}
        self.effects_pop = None
        self._delay_cache: dict = {}
        self._device_ms: float | None = None
        self.add_new_effects()
        self._fresh_timer = QTimer(self)
        self._fresh_timer.setSingleShot(True)
        self._fresh_timer.timeout.connect(self._clear_fresh)
        # Undo / Redo: each settled change a step (a slider drag is one), and the voice
        # you started from for Reset (set again when you pick a voice)
        self._restoring = False
        self._htimer = QTimer(self)
        self._htimer.setSingleShot(True)
        self._htimer.setInterval(400)
        self._htimer.timeout.connect(self._record)
        self._fill_saved()
        self._mark_start()
        if self.btn_power.isChecked():   # last time's voice: on once its downloads are in
            self._held_for_download(quiet=True)
        yield
        self._refresh()
        # Offline mode / the voices switch: the animals (last: it needs every widget here)
        net.on_change(self._net_changed)

    def ensure_editor(self):
        """Build the Edit voice dialog, its EffectRows and VoiceAdvanced on first use."""
        from soundboard.features.voice.effects.voiceadvanced import VoiceAdvanced
        if self._editor_built:
            return
        self._editor_built = True
        # ---- the "Edit voice" window: not modal, so the voices stay clickable. Made on
        # the app's window already when the panel is in it (open_tweak moves it there):
        # moving it later styled its ~1,400 widgets all over again, on a slow PC for
        # seconds while the window froze
        self.dlg = QDialog(self.window())
        self.dlg.setWindowTitle(_("Edit voice"))
        self.dlg.setModal(False)
        self.dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.dlg.finished.connect(self._tweak_closed)
        self.dlg.installEventFilter(self)
        self.destroyed.connect(self.dlg.deleteLater)   # (it may belong to the window)
        # Create a voice put a new voice over your own mix: its Undo, in Edit voice's
        # corner (use_made). The widget is never seen; its card is.
        self.made_undo = UndoBar(_("Back to your own mix as it was"))
        self.made_undo.setParent(self.dlg)
        self.made_undo.hide()
        dv = QVBoxLayout(self.dlg)
        dv.setContentsMargins(0, 0, 0, 10)
        dv.setSpacing(8)
        body = QFrame()
        body.setObjectName("card")   # painted like the tab's cards (sliders see-through)
        bv = QVBoxLayout(body)
        bv.setContentsMargins(16, 14, 16, 12)
        bv.setSpacing(6)
        dv.addWidget(body, 1)

        self.tweak = QFrame()
        self.tweak.setObjectName("tweak")
        tv = QVBoxLayout(self.tweak)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(10)
        # which voice you're changing (and whether you have), its delay on the right
        top = QHBoxLayout()
        top.setSpacing(10)
        self.dlg_pic = PicLabel()
        self.dlg_pic.setFixedSize(DLG_ART, DLG_ART)
        self.dlg_pic.clicked.connect(self._dlg_pic_clicked)
        top.addWidget(self.dlg_pic)
        self.dlg_name = QLabel()
        self.dlg_name.setObjectName("helptitle")
        self.dlg_name.setWordWrap(True)
        self.dlg_name.setMinimumWidth(40)
        top.addWidget(self.dlg_name, 1)
        # the voice changer's own switch, here too, so it can go off without closing this
        self.dlg_power_box = QWidget()
        pw = QHBoxLayout(self.dlg_power_box)
        pw.setContentsMargins(0, 0, 0, 0)
        pw.setSpacing(8)
        self.dlg_power_label = QLabel(_("Voice changer"))
        self.dlg_power_label.setMinimumWidth(0)
        pw.addWidget(self.dlg_power_label)
        self.dlg_power = BigSwitch()
        self.dlg_power.setChecked(self.btn_power.isChecked())
        self.dlg_power.toggled.connect(self._dlg_power_toggled)
        pw.addWidget(self.dlg_power)
        top.addWidget(self.dlg_power_box)
        tv.addLayout(top)
        # Test voice: hear what you're making, with nobody else hearing your mic
        test = QHBoxLayout()
        test.setSpacing(12)
        self.btn_test = QPushButton(_("Test voice"))
        self.btn_test.setObjectName("testvoice")
        self.btn_test.setCheckable(True)
        self.btn_test.setMinimumHeight(46)
        icons.set_icon(self.btn_test, "ear", "on_accent", checked_color="#ffffff", size=20)
        self.btn_test.toggled.connect(self._test_toggled)
        test.addWidget(self.btn_test)
        test_hint = hint_label(_("You hear this voice in your headphones. Nobody else "
                                 "hears your mic until you stop."))
        test_hint.setWordWrap(True)
        test_hint.setMinimumWidth(0)
        self._test_hint = test_hint
        self.btn_test.setToolTip(test_hint.text())
        test.addWidget(test_hint, 1)
        tv.addLayout(test)
        # Simple / Advanced on the left, the window's buttons on the right (under them when
        # it's narrow); the title bar already says "Edit voice"
        tools = Footer()
        srow = tools.right
        tv.addWidget(tools)
        self.btn_random = QPushButton(_("Randomize"))
        self.btn_random.setIcon(art.random_icon())
        self.btn_random.setIconSize(QSize(16, 16))
        self.btn_random.setToolTip(_("A random silly mix of effects, as “My own mix”: what "
                                     "it changed lights up below. Click again for another."))
        self.btn_random.clicked.connect(lambda: (usage.used("voice-random"), self.randomize()))
        # two voices at once (Robot + Demon): the other one as a layer on top of yours
        self.btn_mix = QPushButton(_("Mix in a voice"))
        icons.set_icon(self.btn_mix, "shuffle")
        self.btn_mix.setToolTip(_("Add another voice on top of this one (Robot + Demon). "
                                  "Each one you mix in shows under these buttons: turn it "
                                  "down or remove it there."))
        self.btn_mix.clicked.connect(self._mix_menu)
        self.btn_save = QPushButton(_("Save as a voice"))
        self.btn_save.setObjectName("primary")
        icons.set_icon(self.btn_save, "plus", "on_accent")
        self.btn_save.setToolTip(_("Keep these settings as a voice with a name: it gets its "
                                   "own button under “Pick a voice”."))
        self.btn_save.clicked.connect(self.save_voice)
        # saved voices: share one as a line of text, add one a friend sent
        self.btn_share = QPushButton(_("Copy share code"))
        self.btn_share.setToolTip(_("Copy the saved voice that's on as a short code to paste "
                                    "to a friend: just its name and settings"))
        self.btn_share.clicked.connect(lambda: self.copy_code(self._preset))
        self.btn_import = QPushButton(_("Import a code"))
        self.btn_import.setToolTip(_("Add a voice someone sent you as a code (it starts "
                                     "with “OB”)"))
        self.btn_import.clicked.connect(lambda: self.import_code())
        self.btn_bin = QPushButton(_("Recently deleted"))
        self.btn_bin.setToolTip(ngettext(
            "Saved voices you deleted, kept for {n} day so you can bring them back",
            "Saved voices you deleted, kept for {n} days so you can bring them back",
            savedvoices.KEEP_DAYS))
        self.btn_bin.clicked.connect(self.show_deleted)
        # the voices mixed in on top of this one: a chip each (click: its settings)
        self.mix_strip = QWidget()
        self.mix_strip.setObjectName("effectchips")
        self._mix_flow = Flow(self.mix_strip, gap=12)
        tv.addWidget(self.mix_strip)
        self.mix_strip.hide()
        self.delay = QLabel()
        self.delay.setObjectName("pill")
        steady_number(self.delay, _("{ms} ms delay", ms="000"))
        self.delay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.delay, 0, Qt.AlignmentFlag.AlignVCenter)
        bv.addWidget(self.tweak)

        # ---- the effects, a tab a group (one long page was too much to scroll):
        # Main has Pitch & voice, then Change the voice, Character,
        # Room and Add-ons, each tab's cards in two columns
        # (never seen: made on the window itself, not in the card and moved out after,
        # which styled every card in it twice)
        self.more = QTabWidget(self.dlg)
        self.more.setDocumentMode(True)
        self.more.hide()

        def tab(title: str) -> tuple[QScrollArea, QVBoxLayout]:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            page = QWidget()
            pv = QVBoxLayout(page)
            pv.setContentsMargins(0, 10, 4, 0)   # room under the tab bar, the scroll bar
            pv.setSpacing(10)
            scroll.setWidget(page)
            self.more.addTab(scroll, title)
            return scroll, pv

        self._main_scroll, mv = tab(MAIN_TAB)
        self.hero_box = QVBoxLayout()
        self.hero_box.setSpacing(10)
        mv.addLayout(self.hero_box)
        self.main_hint = hint_label(_("Switch effects on and drag their sliders to build "
                                      "your own voice. Changing anything switches to “My "
                                      "own mix”; like it? Save it as a voice and it gets a "
                                      "button of its own."))
        mv.addWidget(self.main_hint)
        mv.addStretch(1)
        # two columns a tab that stack their cards tightly, each card going under the
        # shorter one: a grid left holes beside the shorter cards
        self._pages: dict[str, tuple[QScrollArea, QHBoxLayout, list[QVBoxLayout]]] = {}
        for title, _types in (*GROUPS, (ADDON_GROUP, ())):
            scroll, pv = tab(title)
            row = QHBoxLayout()
            row.setSpacing(10)
            cols = []
            for __ in range(2):
                col = QVBoxLayout()
                col.setSpacing(10)
                col.addStretch(1)
                row.addLayout(col, 1)
                cols.append(col)
            pv.addLayout(row)
            pv.addStretch(1)
            self._pages[title] = (scroll, row, cols)
        self._fx_cols = 2
        self._placed: dict | None = None   # what each tab's columns hold now
        self._replace = QTimer(self)       # a voice pick changes many cards: once after
        self._replace.setSingleShot(True)
        self._replace.setInterval(0)
        self._replace.timeout.connect(self._place_cards)
        # the footer: Undo, Redo and Reset (back to the voice you started from) on the
        # left; Save as a voice and Done on the right, as in Edit sound
        footer = Footer()
        footer.setContentsMargins(16, 0, 16, 0)
        done = footer.left
        self.btn_undo = QPushButton(_("Undo"))
        self.btn_undo.setToolTip(_("Take back the last change (Ctrl+Z)"))
        self.btn_undo.clicked.connect(self.undo)
        self.btn_redo = QPushButton(_("Redo"))
        self.btn_redo.setToolTip(_("Do the change again (Ctrl+Y)"))
        self.btn_redo.clicked.connect(self.redo)
        self.btn_reset = QPushButton(_("Reset"))
        self.btn_reset.setObjectName("resetfx")
        icons.set_icon(self.btn_reset, "reload", size=14)
        self.btn_reset.clicked.connect(lambda: (usage.used("voice-edit-reset"),
                                                self.reset_edits()))
        self._reset_glow = Halo(self.btn_reset)   # lit while there's anything to reset
        done.addWidget(self.btn_undo)
        done.addWidget(self.btn_redo)
        done.addWidget(self._reset_glow)
        footer.right.addWidget(self.btn_save)
        btn_done = QPushButton(_("Done"))
        btn_done.clicked.connect(self.dlg.close)
        footer.right.addWidget(btn_done)
        dv.addWidget(footer)

        self.rows: dict[str, EffectRow] = {}
        self._spec_effects = {t: dict(c) for t, c in self._row_state.items()}
        self.add_new_effects()
        QShortcut(QKeySequence.StandardKey.Undo, self.dlg, self.undo)
        QShortcut(QKeySequence.StandardKey.Redo, self.dlg, self.redo)

        # Simple and Advanced: one editing area (voiceadvanced.py) over the same rows.
        # The old category tabs of effect cards stay, unseen: the rows live there.
        self.editor_modes = QTabBar()
        self.editor_modes.setDocumentMode(True)
        self.editor_modes.setExpanding(False)
        self.editor_modes.addTab(_("Simple"))
        self.editor_modes.addTab(_("Advanced"))
        tools.left.addWidget(self.editor_modes)
        srow.addWidget(self.btn_random)
        srow.addWidget(self.btn_mix)
        # the ones used less: icons, named by their tooltip and to a screen reader
        for button, icon in ((self.btn_share, "copy"), (self.btn_import, "download"),
                             (self.btn_bin, "trash")):
            button.setObjectName("iconbutton")
            button.setProperty("tight", True)
            button.setAccessibleName(button.text())
            button.setText("")
            button.setFixedSize(32, 32)
            icons.set_icon(button, icon, gap=False)
        srow.addWidget(self.btn_share)
        srow.addWidget(self.btn_import)
        srow.addWidget(self.btn_bin)
        # (the saved voices were listed before this was made: only with something in it.
        # Not before it's in the row: shown with no parent it flashes up as its own window)
        self.btn_bin.setVisible(bool(self.store.deleted))
        self.advanced_editor = VoiceAdvanced(self)
        bv.addWidget(self.advanced_editor, 1)
        self.editor_modes.currentChanged.connect(self._editor_mode)
        self.btn_compare = QPushButton(_("Hear original"))
        self.btn_compare.setCheckable(True)
        self.btn_compare.setToolTip(_("Compare with your original voice while testing. "
                                      "Only you hear it."))
        self.btn_compare.toggled.connect(self._compare_toggled)
        test.insertWidget(1, self.btn_compare)
        if not self.COMPARE_ORIGINAL:   # (shown in both modes otherwise)
            self.btn_compare.hide()
        self._show_dlg_power(self._live()[0])
        self._show_edit_state()
        self._count_tabs()
        self._show_layers()
        if self._editor_built:
            mine = self._preset in self.store.voices
            _enable(self.btn_share, mine, _("Turn on one of your saved voices to share it "
                                            "(or right-click its button)"))
            self._show_delay()

    def _editor_mode(self, index):
        """Simple or Advanced: the same voice, the same effect picked (no Undo step)."""
        self.advanced_editor.set_simple(not index)
        if index and self.dlg.isVisible():
            usage.used("voice-edit-advanced")

    def _compare_toggled(self, on):
        if on:
            usage.used("voice-edit-compare")
        if on and not self.btn_test.isChecked():
            self.btn_test.setChecked(True)
        self.changed.emit(self.spec())

    # ------------------------------------------------------------------ public
    @property
    def preset(self) -> str:
        """The voice the mic has (not one Edit voice is only showing)."""
        return self._live()[1]

    def pick(self, name: str, keep_effects: bool = False) -> bool:
        """Choose a voice (a preset name or CUSTOM) and turn the changer on. Your own
        mix is kept aside while a preset is on, and comes back with "My own mix".
        Every way of picking one comes here (its card, Random voice, a hotkey, the
        remote, a combo): a voice whose recordings aren't downloaded yet goes on once
        they are (wait_for_download). Another voice starts with no Effects on top;
        `keep_effects`: it's only for a moment, and your voice comes back with them.
        True when it's on now."""
        self._end_preview()
        self._drop_ai_note()
        self._make_back = None   # a voice picked on purpose: it stays when Edit voice closes
        if self.wait_for_download(name, self.effects_of(name),
                                  lambda: self.pick(name, keep_effects)):
            log.info("voice changer: %s picked, waiting for its download", name)
            return False
        log.info("voice changer: %s picked%s", name, " (for a moment)" if keep_effects else "")
        if not keep_effects and name != self._preset:
            self.reset_effects()
        self._load_voice(name)
        return True

    def _load_voice(self, name: str):
        mine = self._mine()
        if mine and name != CUSTOM:
            self._custom = self._state()
        self._preset = name
        self._clear_fresh()
        fx = voicefx.PRESETS.get(name)
        saved = self.store.voices.get(name)
        self._based_on = name if saved is not None else ""
        if self._editor_built:
            rows = {t: r for t, r in self.rows.items() if t not in KEEP}
            if fx is not None:
                self._own = False
                for t, r in rows.items():
                    r.load({"on": True, **fx[t]} if t in fx else None)
                self._set_mix(None)
            elif saved is not None:   # stored whole, "on" and all, like Fine-tune's rows
                self._own = False
                for t, r in rows.items():
                    r.load(saved.get(t))
                self._set_mix(saved)
            elif name == CUSTOM:
                if not mine and self._custom:
                    for t, r in rows.items():
                        r.load(self._custom.get(t))
                    self._set_mix(self._custom)
                self._own = True
                self.open_tweak()   # your own mix lives in Edit voice
        else:
            keys = [t for t in self._row_state if t not in KEEP]
            if fx is not None:
                self._own = False
                for t in keys:
                    cls = voicefx.REGISTRY[t]
                    self._row_state[t] = self._row_dict(
                        t, cls, {"on": True, **fx[t]} if t in fx else None)
                self._set_mix(None)
            elif saved is not None:
                self._own = False
                for t in keys:
                    self._row_state[t] = self._row_dict(t, voicefx.REGISTRY[t], saved.get(t))
                self._set_mix(saved)
            elif name == CUSTOM:
                if not mine and self._custom:
                    for t in keys:
                        self._row_state[t] = self._row_dict(
                            t, voicefx.REGISTRY[t], self._custom.get(t))
                    self._set_mix(self._custom)
                self._own = True
                self.open_tweak()   # your own mix lives in Edit voice
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(True)
        self.btn_power.blockSignals(False)
        self._mark_start()
        self._refresh()
        self._emit()

    def use_mix(self, effects: dict):
        """Turn the changer on with these effects as your own mix (a setup made from a
        voice that's gone since), without opening Edit voice. Once its downloads are in,
        like pick."""
        log.info("voice changer: own mix of %d effect(s) on", len(effects))
        self._end_preview()
        self._drop_ai_note()
        self._make_back = None
        on = {t: c for t, c in effects.items() if isinstance(c, dict) and c.get("on")}
        if self.wait_for_download(CUSTOM, on, lambda: self.use_mix(effects)):
            return
        self.reset_effects()
        if self._editor_built:
            rows = {t: r for t, r in self.rows.items() if t not in KEEP}
            for t, r in rows.items():
                r.load(effects.get(t))
        else:
            for t in list(self._row_state):
                if t not in KEEP:
                    self._row_state[t] = self._row_dict(t, voicefx.REGISTRY[t], effects.get(t))
        self._set_mix(effects)
        self._custom = self._state()
        self._preset = CUSTOM
        self._own = True
        self._based_on = ""
        self._clear_fresh()
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(True)
        self.btn_power.blockSignals(False)
        self._mark_start()
        self._refresh()
        self._emit()

    def _drop_ai_note(self):
        """Another voice is on: Advanced's "What the AI made" was about the one before."""
        if not self._editor_built:
            return
        editor = getattr(self, "advanced_editor", None)   # (not made yet while building)
        if editor is not None:
            editor.show_ai_note("")

    def use_made(self, effects: dict, summary: str = ""):
        """A mix made from a description (Voice tab → AI): on as your own mix, and
        Edit voice open on Advanced, with what the AI says it made (`summary`) on top
        and the effects it set lit up for a while, like randomize. A mix of your own it
        replaces can come back with the Undo on the card it shows."""
        log.info("voice changer: a described voice made, %d effect(s)", len(effects))
        before = self.snapshot()
        own = before["rows"] if before["preset"] == CUSTOM else before["custom"]
        replaced = any(isinstance(c, dict) and c.get("on") for c in own.values())
        self.use_mix(effects)
        self.open_tweak()
        self.editor_modes.setCurrentIndex(1)
        self.advanced_editor.show_ai_note(summary)
        for t, r in self.rows.items():
            r.set_fresh(t in effects)
        self._fresh_timer.start(self.FRESH_MS)
        QTimer.singleShot(60, self._scroll_to_fresh)
        if replaced:
            self.made_undo.show_for(_("Replaced “My own mix” with the new voice"),
                                    lambda: self._unmake(before))

    def _unmake(self, before: dict):
        """Create a voice's Undo: the voice as it was before, your own mix in it."""
        self._drop_ai_note()
        self._clear_fresh()
        self.restore(before)
        self._mark_start()

    def is_blank(self) -> bool:
        """No voice at all to turn on: your own mix with nothing in it (`clear_mix`)."""
        if self._preview is not None:   # (the mic's voice, not the one being edited)
            snap = self._live_snap()
            return (snap["preset"] == CUSTOM and not snap["extras"] and not any(
                isinstance(e, dict) and e.get("on") for e in snap["rows"].values())
                and not fxlayers.playing(snap["rows"]))
        if not self._editor_built:
            return (self._preset == CUSTOM and not self._extras and not any(
                c.get("on") for c in self._row_state.values())
                and not fxlayers.playing(self._state()))
        return (self._preset == CUSTOM and not self._extras and not any(
            r.chk.isChecked() for r in self.rows.values()) and not fxlayers.playing(self._state()))

    def snapshot(self) -> dict:
        """Everything `clear_mix` throws away, for `restore` (its Undo)."""
        if self._preview is not None:
            return self._live_snap()
        return {"rows": self._state(),
                "extras": {t: dict(c) for t, c in self._extras.items()},
                "custom": dict(self._custom), "preset": self._preset, "own": self._own,
                "based_on": self._based_on, "on": self.btn_power.isChecked()}

    def restore(self, snap: dict):
        if self._editor_built:
            for t, r in self.rows.items():
                r.load(snap["rows"].get(t))
        else:
            for t in list(self._row_state):
                self._row_state[t] = self._row_dict(t, voicefx.REGISTRY[t], snap["rows"].get(t))
        self._set_mix(snap["rows"])
        self._extras = {t: dict(c) for t, c in snap["extras"].items()}
        self._custom, self._preset = dict(snap["custom"]), snap["preset"]
        self._own, self._based_on = snap["own"], snap["based_on"]
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(snap["on"])
        self.btn_power.blockSignals(False)
        self._refresh()
        self._emit()

    def clear_mix(self):
        """A fresh start: off, with no effects at all (your own mix emptied too, and
        what's on top of the voice)."""
        self._end_preview()
        if self._editor_built:
            for r in self.rows.values():
                r.load(None)
        else:
            for t in list(self._row_state):
                self._row_state[t] = self._row_dict(t, voicefx.REGISTRY[t], None)
        self._set_mix(None)
        self._extras = {}
        self._custom = {}
        self._preset = CUSTOM
        self._own = True
        self._based_on = ""
        self._clear_fresh()
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(False)
        self.btn_power.blockSignals(False)
        self._mark_start()
        self._refresh()
        self._emit()

    # ------------------------------------------------------------------ undo / reset
    HISTORY_STEPS = 100

    def _voice_snap(self) -> dict:
        """The voice itself, for Undo and Reset: its effects (not what's on top of it,
        which the Effects pop-up owns) and which voice it is."""
        return {"rows": self._state(lambda t: not on_top(t)),
                "preset": self._preset, "own": self._own, "based_on": self._based_on,
                "custom": dict(self._custom)}

    @staticmethod
    def _same(a: dict, b: dict) -> bool:
        def key(snap: dict) -> str:
            return json.dumps([snap["rows"], snap["preset"]], sort_keys=True, default=str)
        return key(a) == key(b)

    def _mark_start(self):
        """A new voice (picked, saved, cleared): Reset goes back to this, and the
        history starts again from it."""
        self._start = self._voice_snap()
        self._htimer.stop()
        self._history, self._hpos = [self._start], 0
        self._show_edit_state()

    def _back_at_start(self) -> bool:
        """The voice's effects are as the voice you started from has them (a card's
        Reset, a slider dragged back): it's that voice again, not "My own mix"."""
        start = getattr(self, "_start", None)
        if start is None or start["preset"] == CUSTOM:
            return False
        now = self._state(lambda t: not on_top(t) and t not in KEEP)
        then = {t: c for t, c in start["rows"].items() if t not in KEEP}
        return json.dumps(now, sort_keys=True) == json.dumps(then, sort_keys=True)

    def reset_target(self, etype: str) -> dict | None:
        """What a card's Reset puts it back to: as the voice you're editing has it
        (off, when the voice hasn't got that effect). None: the effect's own start (your
        own mix, your mic clean-up, what's on top)."""
        start = getattr(self, "_start", None)
        if start is None or start["preset"] == CUSTOM or etype in KEEP or on_top(etype):
            return None
        return start["rows"].get(etype)

    def edited_since_start(self) -> bool:
        return not self._same(self._voice_snap(), self._start)

    def _load_snap(self, snap: dict):
        self._restoring = True
        try:
            if self._editor_built:
                for t, r in self.rows.items():
                    if not on_top(t):
                        r.load(snap["rows"].get(t))
            else:
                for t in list(self._row_state):
                    if not on_top(t):
                        self._row_state[t] = self._row_dict(
                            t, voicefx.REGISTRY[t], snap["rows"].get(t))
            self._set_mix(snap["rows"])
            self._preset, self._own = snap["preset"], snap["own"]
            self._based_on, self._custom = snap["based_on"], dict(snap["custom"])
            self._clear_fresh()
            self._refresh()
            editor = getattr(self, "advanced_editor", None)
            if editor is not None:
                editor.restored()
            self._emit()
        finally:
            self._restoring = False

    def reset_edits(self):
        """Reset: back to the voice as it was when you picked it. It's one more Undo
        step, so Ctrl+Z brings your changes back."""
        self._flush()
        if not self.edited_since_start():
            return
        self._load_snap(self._start)
        self._record()

    def _record(self):
        snap = self._voice_snap()
        if not self._same(snap, self._history[self._hpos]):
            del self._history[self._hpos + 1:]
            self._history.append(snap)
            del self._history[:-self.HISTORY_STEPS]
            self._hpos = len(self._history) - 1
        self._show_edit_state()

    def _flush(self):
        if self._htimer.isActive():
            self._htimer.stop()
            self._record()

    def undo(self):
        self._flush()
        if self._hpos > 0:
            self._hpos -= 1
            self._load_snap(self._history[self._hpos])

    def redo(self):
        self._flush()
        if self._hpos < len(self._history) - 1:
            self._hpos += 1
            self._load_snap(self._history[self._hpos])

    def _mix_menu(self):
        """Mix in a voice's list: the voices under their groups, then your saved ones."""
        m = QMenu(self.dlg)

        def add(menu: QMenu, name: str):
            pic = art.icon(art.voice_key(name)) if name in voicefx.PRESETS else None
            # (an "&" in a name shows as itself: Qt reads one as a shortcut marker)
            a = menu.addAction(self.title_of(name).replace("&", "&&"),
                               lambda: self.mix_in(name))
            if pic is not None:
                a.setIcon(pic)
        for key, title, names in VOICE_GROUPS:
            sub = m.addMenu(icons.icon(GROUP_ICONS[key]), title.replace("&", "&&"))
            for name in names:
                if name in voicefx.PRESETS and self.offered(name):
                    add(sub, name)
            sub.menuAction().setVisible(not sub.isEmpty())
        mine = [n for n in self.store.voices if self.offered(n)]
        if mine:
            sub = m.addMenu(icons.icon("mic"), _("Mine"))
            for name in mine:
                add(sub, name)
        m.exec(self.btn_mix.mapToGlobal(self.btn_mix.rect().bottomLeft()))

    def mix_in(self, name: str) -> int:
        """Mix in a voice: all of its effects, as a layer on top of yours (yours stay as
        they are, even the ones it has too). It shows as a chip under the buttons and in
        Advanced's Your voice, where it can be turned down or removed. Returns the
        number of layers it added (a mixed voice's own layers come too)."""
        usage.used("voice-mix-in")
        self._flush()   # each voice mixed in is an Undo step of its own
        fx = self.effects_of(name)
        own = {t: dict(c) for t, c in fx.items() if t != fxlayers.KEY}
        new = ([{"voice": name, "on": True, "amount": 1.0, "effects": own}] if own else [])
        new += [copy.deepcopy(d) for d in fxlayers.of(fx).get("stack", ())]
        if not new:
            busy.toast(self._parent(), html.escape(
                _("“{voice}” has no effects to mix in", voice=self.title_of(name))))
            return 0
        stack = self._mix.setdefault("stack", [])
        room = fxlayers.MAX_LAYERS - len(stack)
        if room <= 0:
            busy.toast(self._parent(), html.escape(ngettext(
                "You can mix in up to {n} voice. Remove one to add another.",
                "You can mix in up to {n} voices. Remove one to add another.",
                fxlayers.MAX_LAYERS)), "warn")
            return 0
        stack += new[:room]
        usage.used("voice-layer-added")
        self._preset = CUSTOM
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(True)
        self.btn_power.blockSignals(False)
        self._refresh()
        self._emit()
        self._flush()
        busy.toast(self._parent(), html.escape(
            _("Mixed in “{voice}”. It plays on top of your voice.", voice=self.title_of(name))))
        editor = getattr(self, "advanced_editor", None)
        if editor is not None:
            editor.show_layer(len(stack) - len(new[:room]))
        return len(new[:room])

    # ------------------------------------------------------------------ layers
    def _state(self, keep: Callable[[str], bool] | None = None) -> dict:
        """The rows' settings ({type: settings}), with the voices mixed in on top and
        your effects' order (voicefx.layers.KEY) when there are any."""
        if self._editor_built:
            out = {t: r.state() for t, r in self.rows.items() if keep is None or keep(t)}
        else:
            out = {t: copy.deepcopy(c) for t, c in self._row_state.items()
                   if keep is None or keep(t)}
        mix = {k: v for k, v in getattr(self, "_mix", {}).items() if v}
        if mix:
            out[fxlayers.KEY] = copy.deepcopy(mix)
        return out

    def _set_mix(self, effects) -> None:
        """The layers and order of `effects` ({type: settings}; None: none)."""
        self._mix = copy.deepcopy(fxlayers.of(effects or {}))

    def layers(self) -> list[dict]:
        """The voices mixed in on top: [{"voice", "on", "amount", "effects"}, ...]."""
        return self._mix.setdefault("stack", [])

    def layer_title(self, index: int) -> str:
        d = self.layers()[index]
        return self.title_of(d["voice"]) if d.get("voice") else _("Extra effects")

    def layers_changed(self):
        """A layer was added, changed, moved or removed (Advanced, a chip): like any
        change to an effect, it's your own mix now (and one Undo step)."""
        self._mix["stack"] = [d for d in self.layers() if d.get("effects")]
        self._edited()

    def remove_layer(self, index: int):
        if 0 <= index < len(self.layers()):
            log.info("voice changer: layer %d removed", index)
            del self.layers()[index]
            usage.used("voice-layer-removed")
            editor = getattr(self, "advanced_editor", None)
            if editor is not None and editor.layer is not None:
                # Advanced stays on the layer it showed (its place moved up one), or
                # on none if that's the one removed
                if editor.layer == index:
                    editor.layer, editor.layer_fx = None, ""
                elif editor.layer > index:
                    editor.layer -= 1
            self.layers_changed()

    def _show_layers(self):
        """The chips under the buttons: one a voice mixed in, click for its settings.
        Made again only when the number of them changes: a slider drag changes their
        words on every step, and remaking them each time made the drag stutter."""
        if not self._editor_built or not hasattr(self, "mix_strip"):
            return
        stack = self.layers()
        chips: list = getattr(self, "_chips", [])
        if len(chips) != len(stack) or getattr(self, "_chips_lang", None) != i18n.current():
            chips = self._make_chips(len(stack))
        self.mix_strip.setVisible(bool(stack))
        for i, (d, (b, x)) in enumerate(zip(stack, chips)):
            pct = round(d.get("amount", 1.0) * 100)
            words = (_("{voice} · {pct}%", voice=self.layer_title(i), pct=pct)
                     if d.get("on", True) else _("{voice} · off", voice=self.layer_title(i)))
            words = words.replace("&", "&&")
            if b.text() != words:
                b.setText(words)
            tip = _("Remove “{voice}”", voice=self.layer_title(i))
            if x.toolTip() != tip:
                x.setToolTip(tip)
                x.setAccessibleName(tip)

    def _make_chips(self, n: int) -> list:
        """`n` chips (a button and its ✕ each), the old ones gone."""
        flow = self._mix_flow
        gone = widgets_of(flow)
        while flow.count():
            take_out(flow)
        for w in gone:
            if w is not None:   # gone now, not when Qt gets to it: a chip left until
                w.hide()        # then was still drawn under the new ones
                w.setParent(None)
                w.deleteLater()
        chips = []
        if n:
            flow.addWidget(hint_label(_("Mixed in:")))
        for i in range(n):
            chip = QWidget()
            row = QHBoxLayout(chip)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            b = QPushButton()
            b.setObjectName("filterchip")
            b.setToolTip(_("Change how much of it you hear, or turn it off"))
            b.clicked.connect(lambda _c=False, k=i: self.open_layer(k))
            row.addWidget(b)
            x = QPushButton()
            icons.close_button(x, 22)
            x.clicked.connect(lambda _c=False, k=i: self.remove_layer(k))
            row.addWidget(x)
            flow.addWidget(chip)
            chips.append((b, x))
        self._chips, self._chips_lang = chips, i18n.current()
        return chips

    def open_layer(self, index: int):
        """A chip was clicked: that layer's settings."""
        if hasattr(self, "advanced_editor"):
            self.advanced_editor.show_layer(index)

    def edit_voice(self, name: str):
        """A voice card's right-click Edit voice: its editor open on that voice. The
        voice that's on stays on (none on: none), until you pick one yourself."""
        usage.used("voice-edit-menu")
        on, live = self._live()
        # the voice that's on, or your changes to it ("My own mix" made from it): edit it
        # live, as Edit voice does, so Reset puts the mic's voice back
        if on and (live == name or (live == CUSTOM and self._preview is None
                                    and self._start["preset"] == name)):
            self._end_preview()
        else:
            if self._preview is None:
                self._preview = {"snap": self.snapshot(), "spec": self.spec()}
            self._load_voice(name)
        self.open_tweak()

    def _live(self) -> tuple[bool, str]:
        """What the mic has: the changer on or off, and its voice."""
        if self._preview is not None:
            return self._preview["snap"]["on"], self._preview["snap"]["preset"]
        return self.btn_power.isChecked(), self._preset

    def _live_snap(self) -> dict:
        """The voice the mic has while Edit voice shows another, with your mic clean-up
        and what's on top as they are now (those aren't the voice: they apply live)."""
        assert self._preview is not None
        snap = dict(self._preview["snap"])
        snap["rows"] = {**snap["rows"], **{t: r.state() for t, r in self.rows.items()
                                           if t in KEEP}}
        snap["extras"] = {t: dict(c) for t, c in self._extras.items()}
        return snap

    def _end_preview(self):
        """Back to the voice the mic has: Edit voice closed, or a voice picked."""
        if self._preview is None:
            return
        snap = self._live_snap()
        self._preview = None
        self._clear_fresh()
        self.restore(snap)
        self._mark_start()

    def _show_edit_state(self):
        """Edit voice's top line and footer: the voice you're changing (", changed" once
        you have), Reset lit while there's anything to put back, Undo and Redo while
        there's a step to take."""
        if not self._editor_built or not hasattr(self, "_start"):
            return   # (still being made or editor not built yet)
        base = self._start["preset"]
        shown = _("My own mix") if base == CUSTOM else self.title_of(base)
        edited = self.edited_since_start()
        self.dlg_name.setText(_("{voice}, changed", voice=shown) if edited else shown)
        self.dlg.setWindowTitle(_("Edit voice: {name}", name=shown) if shown else _("Edit voice"))
        pm = self.saved_pixmap(base, DLG_ART) if base in self.store.voices else \
            art.pixmap(art.voice_key(base), DLG_ART) if base != CUSTOM else None
        if pm is None:
            pm = icons.icon(VOICE_ICONS.get(base, "wave"), "muted").pixmap(DLG_ART, DLG_ART)
        self.dlg_pic.setPixmap(pm)
        self.dlg_pic.set_editable(base in self.store.voices)
        tip = (_("Back to “{voice}” as it was when you picked it", voice=shown)
               if base != CUSTOM else _("Back to your own mix as it was"))
        self.btn_reset.setToolTip(tip)
        self.btn_reset.setAccessibleName(tip)
        self.btn_reset.setEnabled(edited)
        self._reset_glow.set_on(edited)
        light_reset(self.btn_reset, edited)
        self.btn_undo.setEnabled(self._hpos > 0 or self._htimer.isActive())
        self.btn_redo.setEnabled(self._hpos < len(self._history) - 1)

    # never ear-splitting: louder settings are capped below their slider's top
    RANDOM_CAPS = describe.CAPS

    def randomize(self, rng: random.Random | None = None):
        """A random mix for the lols: the pitch moved well away from normal plus one
        or two other effects at random settings, as "My own mix"."""
        rng = rng or random.Random()
        self._set_mix(None)   # (a new mix: nothing mixed in on top of it)
        locked = getattr(getattr(self, "advanced_editor", None), "locked", set())
        others = [t for t in self.rows if t != "pitch" and t not in KEEP and t not in CALLERS
                  and t not in locked and t not in {"voice_eq", "voice_output"}]
        chosen = set(rng.sample(others, min(len(others), rng.randint(1, 2))))
        if "pitch" in self.rows:
            chosen.add("pitch")
        for t, r in self.rows.items():
            if t in KEEP or t in locked or t in {"voice_eq", "voice_output"}:
                continue
            if t not in chosen:
                r.load(None)
                continue
            cfg: dict[str, bool | float] = {"on": True}
            for q in r.cls.params:
                hi = min(q.hi, self.RANDOM_CAPS.get((t, q.key), q.hi))
                cfg[q.key] = rng.uniform(q.lo, hi)
            if t == "pitch":
                cfg["semitones"] = rng.choice((-1, 1)) * rng.uniform(4, 12)
                cfg["mix"] = 1.0
                cfg["tune"] = rng.choice((0.0, 0.0, 1.0))   # sometimes autotuned
            r.load(cfg)
        self._own = True
        self._custom = self._state()
        self._preset = CUSTOM
        self._based_on = ""
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(True)
        self.btn_power.blockSignals(False)
        self._refresh()
        self._emit()
        # show what it did: Edit voice opens with the effects it set lit up for a while
        self.open_tweak()
        for t, r in self.rows.items():
            r.set_fresh(t in chosen)
        self._fresh_timer.start(self.FRESH_MS)
        QTimer.singleShot(60, self._scroll_to_fresh)

    FRESH_MS = 8000

    def _clear_fresh(self):
        self._fresh_timer.stop()
        if not self._editor_built:
            return
        for r in self.rows.values():
            r.set_fresh(False)

    def _scroll_to_fresh(self):
        """Inside Edit voice, pick the first lit-up effect, so its settings show."""
        fresh = [t for t, r in self.rows.items() if r.is_fresh() and r.chk.isChecked()]
        editor = self.advanced_editor
        order = [t for t in editor._order() if t in fresh]
        if order:
            editor._select(("fx", order[0]))
            editor.sync()

    def open_tweak(self):
        """Show the Edit voice window (at the size you left it), or bring it up."""
        self.ensure_editor()
        if not self.dlg.isVisible():
            # owned by the app's window, not this panel: inside a card the theme makes
            # every widget see-through (QFrame#card QWidget), the window included
            if self.dlg.parentWidget() is not self.window():
                self.dlg.setParent(self.window(), self.dlg.windowFlags())
            fit.resize_on_screen(self.dlg, self._dlg_size or self.DLG_SIZE, fit.screen_of(self))
            editor = self.advanced_editor
            if editor.simple:
                editor.overview()   # (not an effect picked in the voice edited before)
            editor.page_scroll.verticalScrollBar().setValue(0)
            self.dlg.show()
            fit.move_on_screen(self.dlg)
        self.dlg.raise_()
        self.dlg.activateWindow()

    def _tweak_closed(self, _result=0):
        self.made_undo.finish()   # (its card was on Edit voice)
        self._clear_fresh()
        self.advanced_editor.show_ai_note("")   # it was about that one AI voice
        self.btn_test.setChecked(False)
        self._end_preview()
        self._end_make()
        self._emit()   # its size goes into the settings, for next time

    def _dlg_power_toggled(self, on: bool):
        self.btn_power.setChecked(on)

    def _show_dlg_power(self, on: bool):
        """The switch at the top of Edit voice."""
        if not self._editor_built:
            return
        self.dlg_power.blockSignals(True)
        self.dlg_power.setChecked(on)
        self.dlg_power.blockSignals(False)
        self.dlg_power.setText(_("On") if on else _("Off"))
        self.dlg_power.setAccessibleName(POWER_TEXT[on])

    def _test_toggled(self, on: bool):
        if not on and hasattr(self, "btn_compare"):
            self.btn_compare.blockSignals(True)
            self.btn_compare.setChecked(False)
            self.btn_compare.blockSignals(False)
        self.btn_test.setText(_("Stop testing") if on else _("Test voice"))
        self.test_asked.emit(on)
        self.changed.emit(self.spec())   # the mic's chain: chain_spec

    def chain_spec(self) -> dict:
        """What the mic's chain runs: spec(), except during Test voice: the voice on screen,
        on, whatever the switch says. Nothing else hears it then, and it's never saved."""
        spec = self.spec()
        if not self._editor_built or not self.btn_test.isChecked():
            return spec
        if hasattr(self, "btn_compare") and self.btn_compare.isChecked():
            return {**spec, "enabled": True, "effects": {}}
        effects = self._state()
        effects.update({t: dict(c) for t, c in self._extras.items()})
        return {**spec, "enabled": True, "preset": self._preset, "effects": effects}

    def begin_make(self):
        """Make your own voice was clicked: your own mix, on, in Edit voice, until that
        closes. Unless you save it, the mic then goes back to what it had."""
        back = self._make_back or self.snapshot()
        if not (self.btn_power.isChecked() and self._preset == CUSTOM):
            self.pick(CUSTOM, keep_effects=True)   # (closing it goes back to your voice)
        self._make_back = back

    def _end_make(self):
        """Edit voice closed, not saved: the voice from before Make your own voice. What
        you made stays as My own mix, for next time."""
        back, self._make_back = self._make_back, None
        if back is None:
            return
        back["custom"] = self.spec()["custom"]
        keep = self._state(lambda t: t in KEEP or back["preset"] == CUSTOM)
        if back["preset"] != CUSTOM:
            keep.pop(fxlayers.KEY, None)
        back["rows"] = {**back["rows"], **keep}
        back["extras"] = {t: dict(c) for t, c in self._extras.items()}
        self._clear_fresh()
        self.restore(back)
        self._mark_start()

    def hideEvent(self, e):
        super().hideEvent(e)
        # the app went to the tray (not just another tab): Edit voice goes with it
        if self._editor_built and self.dlg.isVisible():
            QTimer.singleShot(0, self.dlg, self._close_if_app_hidden)   # (dropped if it's gone)

    def _close_if_app_hidden(self):
        if qt_valid(self) and not self.window().isVisible():
            self.dlg.close()

    def _fit_picked(self):
        """The voice bar, by its width: the first of these that fits. Buttons beside
        the voice's name; under it (squeezed, "Edit voice  ·  4 on" lost its words);
        then Effects as its icon alone (its tooltip and screen-reader name still
        say it); then Edit voice without its count."""
        if getattr(self, "_fitting", False):
            return   # a text change below lays the bar out again
        self._fitting = True
        try:
            tw, tb, pb = self.btn_tweak, self.btn_effects, self._picked_pb

            def width(b, text: str) -> int:   # b's width showing `text` (icon alone: "")
                fm = b.fontMetrics()
                now = b.text()
                base = b.minimumSizeHint().width() - (fm.horizontalAdvance(now) + 6
                                                      if now else 0)
                return base + (fm.horizontalAdvance(text) + 6 if text else 0)

            full = getattr(self, "_tweak_text", "") or _("Edit voice")
            bd = getattr(self, "_effects_text", "") or _("Effects")
            hear = (self.btn_sample.minimumSizeHint().width() + pb.spacing()
                    if not self.btn_sample.isHidden() else 0)
            m = self.picked_box.contentsMargins()
            line = self.picked.width() - m.left() - m.right()
            line -= self._bar_extra()
            beside = (line - PICKED_ART - min(self.picked_name.sizeHint().width(), 140)
                      - self.picked_kind.sizeHint().width() - 3 * self.picked_box.spacing())
            row, col = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
            tries = ((row, full, bd, beside), (col, full, bd, line), (col, full, "", line),
                     (col, _("Edit voice"), "", line))
            want, t_text, b_text, _room = next(
                (t for t in tries
                 if width(tw, t[1]) + pb.spacing() + width(tb, t[2]) + hear <= t[3]),
                tries[-1])
            if self.picked_box.direction() != want:
                self.picked_box.setDirection(want)
            for b, text in ((tw, t_text), (tb, b_text)):
                if b.text() != text:
                    b.setText(text)
                    icons.text_gap(b)
        finally:
            self._fitting = False

    def eventFilter(self, obj, e):
        if obj is self.picked and e.type() == QEvent.Type.Resize:
            self._fit_picked()
        if self._editor_built and obj is self.dlg and e.type() == QEvent.Type.Resize:
            self._test_hint.setText(self.btn_test.toolTip() if e.size().width() >= 700 else "")
            self.dlg_power_label.setVisible(e.size().width() >= 560)
            if self.dlg.isVisible():
                self._dlg_size = QSize(e.size())
            cols = 2 if e.size().width() >= 600 else 1
            if cols != self._fx_cols:
                self._fx_cols = cols
                self._place_cards()
            else:
                self._reshape()   # wider or narrower: the cards' text wraps differently
        return super().eventFilter(obj, e)


    def _mine(self) -> bool:
        """Is Fine-tune showing your own mix? A nudged preset counts only while you
        haven't made one."""
        made = any(isinstance(e, dict) and e.get("on")
                   for t, e in self._custom.items() if t not in KEEP)
        return self._preset == CUSTOM and (self._own or not made)

    def spec(self) -> dict:
        if self._preview is not None:   # the mic keeps what it had, not the editor's
            live, snap = self._preview["spec"], self._live_snap()
            effects = {**snap["rows"], **snap["extras"]}
            custom = effects if live["custom"] is live["effects"] else live["custom"]
            return {**live, "enabled": snap["on"], "effects": effects, "custom": custom,
                    **self._view_spec()}
        effects = self._state()
        effects.update({t: dict(c) for t, c in self._extras.items()})
        return {"enabled": self.btn_power.isChecked(), "preset": self._preset,
                "effects": effects,
                "custom": effects if self._mine() else self._custom,
                **self._view_spec()}

    def _view_spec(self) -> dict:
        return {**({"favorites": list(self._favs)} if self._favs else {}),
                **({"panel_size": [self._dlg_size.width(), self._dlg_size.height()]}
                   if self._dlg_size else {})}

    def show_errors(self, errors: dict[str, str]):
        if not self._editor_built:
            return
        for t, r in self.rows.items():
            r.set_error(errors.get(t, ""))
        if self._editor_built and hasattr(self, "advanced_editor"):
            self.advanced_editor.schedule()

    # ------------------------------------------------------------------ internals
    def _on_power(self, on: bool):
        if not on and self._make_back is not None:   # off on purpose: it stays off
            self._make_back["on"] = False
        if not on:
            self.cancel_wait()   # switched off: a voice still downloading stays off too
        elif self._preview is None and self._held_for_download():
            return
        if self._preview is not None:
            self._preview["snap"]["on"] = on
        self._refresh()
        self._emit()

    def _held_for_download(self, quiet: bool = False) -> bool:
        """Switched on (the switch, a hotkey, Voices ON, start-up) with a voice whose
        recordings aren't in: the switch goes back off until they are, then on."""
        name = self._preset
        if not self.wait_for_download(name, self.effects_of(name),
                                      lambda: self.btn_power.setChecked(True), quiet):
            return False
        self.btn_power.blockSignals(True)
        self.btn_power.setChecked(False)
        self.btn_power.blockSignals(False)
        self._refresh()
        return True

    def _count_on(self, rows: dict | None = None) -> int:
        # the voice's own effects: what's on top of it is Effects' count
        known = self.rows if self._editor_built else self._row_state
        if rows is not None:   # (a snapshot's)
            return sum(bool(isinstance(e, dict) and e.get("on")) for t, e in rows.items()
                       if t in known and t not in HERO and not on_top(t))
        if not self._editor_built:
            return sum(bool(c.get("on")) for t, c in self._row_state.items()
                       if t not in HERO and not on_top(t))
        return sum(r.chk.isChecked() for t, r in self.rows.items()
                   if t not in HERO and not on_top(t))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # only a new width: fewer voices a row makes it taller, and refitting on that
        # can flip it back and forth (the Apps tab's cards jumped up and down that way)
        if e.size().width() != e.oldSize().width():
            self._fit_width(self.width())

    def _fit_width(self, width: int):
        """As many voice cards a row as the width holds, at least one."""
        lay = self.layout()
        assert lay is not None   # made in __init__
        m = lay.contentsMargins()
        room = width - m.left() - m.right()
        cols = self.bar.columns(room)
        if cols != self._tile_cols:
            self._tile_cols = cols
            self._place_tiles()
            lay.activate()

    def _refresh(self):
        on, live = self._live()
        if self.btn_power.isChecked() != on:   # (Edit voice's own picks don't turn it on)
            self.btn_power.blockSignals(True)
            self.btn_power.setChecked(on)
            self.btn_power.blockSignals(False)
        self.btn_power.setText(_("On") if on else _("Off"))
        self.btn_power.setAccessibleName(POWER_TEXT[on])
        self._show_dlg_power(on)
        self._show_picked()
        # only a voice that's actually in use is highlighted
        self.tiles.setExclusive(False)
        for name, b in self._tile.items():
            b.setChecked(on and name == live)
        self.tiles.setExclusive(True)
        mix = self._custom if self._preset != CUSTOM else self._state()
        self._tile[CUSTOM].set_detail(fx_detail(
            {t: c for t, c in mix.items()
             if not on_top(t) and isinstance(c, dict) and c.get("on")}))
        n = self._count_on(self._preview["snap"]["rows"] if self._preview is not None
                           else None)
        self._tweak_text = (ngettext("Edit voice  ·  {n} on", "Edit voice  ·  {n} on", n)
                            if n else _("Edit voice"))
        self.btn_tweak.setText(self._tweak_text)   # (_fit_picked may shorten it)
        self.btn_tweak.setAccessibleName(self._tweak_text)
        self._count_tabs()
        ne = self.effects_count()
        text = ngettext("Effects  ·  {n}", "Effects  ·  {n}", ne) if ne else _("Effects")
        self.btn_effects.setAccessibleName(text)
        self._effects_text = text
        self.btn_effects.setText(text)
        self._fit_picked()   # a longer count may not fit beside the name any more
        self._show_layers()
        if self._editor_built:
            mine = self._preset in self.store.voices
            _enable(self.btn_share, mine, _("Turn on one of your saved voices to share it "
                                            "(or right-click its button)"))
            self._show_delay()

    def show_picked_row(self, room: bool | None = None):
        """The bar under the cards shows only while the voice changer is on: after
        Stop it went on naming the voice, as if it were still changing your mic.
        `room`: whether the Voice tab has a place for it now (its own tab showing)."""
        if room is not None:
            self._picked_room = room
        self.picked.setVisible(getattr(self, "_picked_room", True)
                               and (self._live()[0]
                                    or getattr(self, "_paused", False)))

    def set_paused(self, paused: bool):
        """Paused from its bar (or by the Voices switch): the bar stays, dimmed, with its
        play button to bring the voice back (VoicePanel._show_bar_controls)."""
        self._paused = paused
        self.show_picked_row()

    def _bar_extra(self) -> int:
        """The width of the bar's pause and ✕ (the Voice tab adds them), and a gap."""
        ctl = getattr(self, "bar_controls", None)
        return ctl.sizeHint().width() + self.picked_box.spacing() if ctl is not None else 0

    def _show_picked(self):
        """The bar under the cards: the voice that's on, by name."""
        self.show_picked_row()
        name = self._live()[1]
        shown = _("My own mix") if name == CUSTOM else voicefx.shown(name)
        pm = self.saved_pixmap(name, PICKED_ART) if name in self.store.voices else \
            art.pixmap(art.voice_key(name), PICKED_ART) if name != CUSTOM else None
        if pm is None:
            pm = icons.icon(VOICE_ICONS.get(name, "wave"), "muted").pixmap(PICKED_ART,
                                                                            PICKED_ART)
        self.picked_pic.setPixmap(pm)
        self.picked_name.setText(shown)

    def _edited(self, etype: str = ""):
        if etype in KEEP:     # your mic clean-up, the Background: the voice stays picked
            self._refresh()
            self._emit()
            return
        if self._back_at_start():   # every change undone by hand: that voice again
            self._preset, self._own = self._start["preset"], self._start["own"]
            self._based_on = self._start["based_on"]
        else:
            self._preset = CUSTOM
        if (self._preview is None and not self.btn_power.isChecked()
                and (any(r.chk.isChecked() for r in self.rows.values())
                     or fxlayers.playing(self._state()))):
            self.btn_power.blockSignals(True)
            self.btn_power.setChecked(True)   # touching an effect means you want it on
            self.btn_power.blockSignals(False)
        self._refresh()
        self._emit()

    def _emit(self):
        if hasattr(self, "_history") and not self._restoring:
            self._htimer.start()   # a drag's many changes: one step when it settles
        self._show_edit_state()
        self.changed.emit(self.spec())
