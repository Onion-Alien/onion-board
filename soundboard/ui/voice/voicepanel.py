"""The Voice tab: lays out its cards (Clean mic, voice changer, AI voices, Languages)
and the tab's bottom bar.

The cards live in their own files: `CleanMicPanel` (cleanmicpanel.py), `VoiceFxPanel`
(voicefxpanel.py), `SpeechPanel` (speechpanel.py) and `AiVoicePanel` (aivoicepanel.py).
`VoicePanel` owns the chain wiring between them. Its methods live in four mixins beside
it: `voicecombos` (My voice combos), `voiceswitch` (voices on and off), `voicecards` (the
cards, tabs and status chips) and `voiceaddons` (finding add-ons, custom voices).
"""
from __future__ import annotations

import html
import threading
from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.addons import modules as mods
from soundboard.core import usage
from soundboard.mic import voicesetups
from soundboard import voicefx
from soundboard.online import net
from soundboard.speech.aivoice import AiVoiceController
from soundboard.speech.live import SpeechController
from soundboard.ui.kit import a11y, appstate, icons
from soundboard.ui.kit.panel import Flow, UndoBar
from soundboard.ui.window.responsive import FitWidth, touch
from soundboard.ui.voice import aivoicefx
from soundboard.ui.voice.speechpanel import SpeechPanel
from soundboard.ui.voice.voicefxpanel import EffectRow, VoiceFxPanel
from soundboard.ui.voice.voicestatus import VoiceStatusBar
from soundboard.i18n import _
# the tab's parts (callers import their names from here too)
from soundboard.ui.voice.voicecombos import VoiceCombos
from soundboard.ui.voice.voiceswitch import VoiceSwitch
from soundboard.ui.voice.voicecards import (CARD_ICONS, ORDER, TAB_KEYS, TAB_NAMES,  # noqa: F401
                                            CardBadge, VoiceCards)
from soundboard.ui.voice.voiceaddons import CustomVoices, VoiceAddons

__all__ = ["VoicePanel", "VoiceFxPanel", "SpeechPanel", "EffectRow"]


class VoicePanel(VoiceCombos, VoiceSwitch, VoiceCards, VoiceAddons, QWidget):
    """The Voice tab, shaped like the others: cards (live voice first, then the
    voice changer, AI voices and languages) and the tab's bottom bar. Owns the chain wiring for
    the engine.

    `fx_changed(spec)` and `speech_changed(settings)` are for the main window to
    save in the config."""
    fx_changed = Signal(dict)
    speech_changed = Signal(dict)
    active_changed = Signal(bool)   # the voice changer or the computer voice is on / off
    clip_ready = Signal(object, str)   # a typed line saved as a sound (SpeechPanel)
    share_asked = Signal(str)   # Share to the store: the voice, as the Share window lists it
    light_changed = Signal(bool)   # Use less CPU switched by hand
    room_changed = Signal()   # the voices' minimum height changed: the window fits again
    live_tabs_changed = Signal()   # a tab's "on" dot came or went (live_tabs)

    def _create_voice(self):
        from soundboard.ui.voice.voicedesigndialog import VoiceDesignDialog

        dialog = VoiceDesignDialog(self, self.engine)

        def use_voice():
            self.speech.s["voice"] = dialog.saved_voice
            self.speech.changed.emit(dict(self.speech.s))
            self.speech.installs._recheck_voices_asked()
            if self._tabs["ai"].isVisibleTo(self):
                self.show_tab("ai", asked=True)

        dialog.accepted.connect(use_voice)
        dialog.open()

    def _show_custom(self):
        """Custom voices: AI voices shown (their button is on its head), then the dialog
        under that button."""
        if self._tabs["ai"].isVisibleTo(self):
            self.show_tab("ai", asked=True)
        self.custom.open_by(self.b_custom)

    def set_light(self, on: bool):
        """Show Use less CPU as on or off (the main window decides; no signal)."""
        self.chk_light.blockSignals(True)
        self.chk_light.setChecked(bool(on))
        self.chk_light.blockSignals(False)

    def __init__(self, engine, fx_spec: dict | None = None, speech: dict | None = None):
        super().__init__()
        self.engine = engine
        self._active = None              # last is_active() sent out (active_changed)
        # the warning shown (_show_problem): its panel is made further down, but a
        # signal can already flip the voice on while the tab is still being built
        self._oops_for = ""
        # Clean mic goes on with a voice unless Settings > Audio says not to (set by the
        # main window), and the voices that were on when it last looked (_clean_with_voice;
        # None while the tab is built or Undo puts the voices back: nothing was picked)
        self.clean_with_voice: Callable[[], bool] = lambda: True
        self._voices_seen: dict | None = None
        self.chain = voicefx.VoiceChain()
        engine.voice_chain = self.chain
        # the Background's loops (changed built-in sounds, board sounds), made on a
        # worker and handed straight to the chain
        from soundboard.voicefx import backdrop
        self.backdrop = backdrop.Maker(self.chain.set_beds)
        # the board's sounds (library.SoundMeta), for the Background: set by the main window
        self.board_sounds: Callable[[], list] = list
        self.modules = mods.discover()
        mods.load_effects(self.modules)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.setSpacing(8)
        # what's on and your mic level, whatever's folded or scrolled away: at the
        # bottom, just above the mixer (added below, after the cards; the Say bar on top)
        self.bar = VoiceStatusBar()
        # what Voices ON (or a grey chip's click) brings back, in the bar's order, and
        # the language that was being spoken in ("lang")
        self._back: list[str] = []
        self._back_lang = ""
        # the ones Stop all turned off: remembered for Voices ON, but not left on the On
        # Air card in red
        self._stopped: set[str] = set()
        self._stopping_all = False   # Stop all at work: Clean mic stays (_clean_with_voice)
        # the voice changer's ✕: ON won't turn its picked voice on until it's on again
        self._fx_forgot = False
        self._switching = False          # set_voices / toggle_one at work (_update_bar)
        self.bar.open_card.connect(self._open_card)
        self.bar.master_toggled.connect(self._master_flipped)
        self.bar.toggle.connect(self.toggle_one)
        self.bar.turn_off.connect(lambda k: (usage.used("voice-chip-off"), self.forget_one(k)))
        self.bar.reset_asked.connect(self.reset_voices)
        self.reset_undo = UndoBar(_("Put the voices back, exactly as they were"))
        outer.addWidget(self.reset_undo)   # in the window, so its card shows there
        scroll = self._scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        a11y.scroll_stop(scroll, _("Voice"))
        page = FitWidth()   # the voice changer fits itself to the width (_fit_width)
        body = QWidget()
        # the full width, in line with the Say bar above (the cards fill it: the voice
        # changer with more voices a row, the rest with their own rows)
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(body)
        self._body = body
        pv = QVBoxLayout(body)
        pv.setContentsMargins(0, 4, 8, 12)   # left edge in line with the download bar
        pv.setSpacing(12)
        # a row of tabs, one card under it: the voice changer, AI voices, another
        # language (they wrap onto two lines when narrow).
        # They and My voice combos scroll away with the card: pinned above it, on a short
        # window they left the voices a sliver (the Say bar and the bottom bar stay)
        tab_row = QWidget()
        self._tab_flow = Flow(tab_row, gap=8)
        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        self._tabs: dict[str, QPushButton] = {}
        self._cards: dict[str, QFrame] = {}
        self._states: dict[str, QLabel] = {}
        head = self._head = QVBoxLayout()   # the tabs, then My voice combos (placed below)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        pv.addLayout(head)
        self._card_box = QVBoxLayout()
        self._card_box.setContentsMargins(0, 0, 0, 0)
        pv.addLayout(self._card_box, 1)   # all spare height here, none to the head
        # spare height goes under the card: each card is held at the top of its box
        # (_section), at its height for the width. Not pv.addStretch(): with a stretch
        # under it the card got its one-line height instead, so a card with wrapped text
        # was squeezed (controls shorter than they can be, text cut off) when narrow
        # "folded": Edit voice's folded effect cards ("fx.<type>"); "tab": the tab open
        saved_folds = speech.get("folded") if isinstance(speech, dict) else None
        self._folded = ({k for k in saved_folds if isinstance(k, str)}
                        if isinstance(saved_folds, list) else set())
        tab = speech.get("tab") if isinstance(speech, dict) else None
        if tab in ("custom", "addons"):
            tab = "ai"                    # custom voices are a dialog on AI voices now
        self._tab = tab if tab in TAB_KEYS else "fx"
        scroll.setWidget(page)
        # the tabs are the tab's heading: a line under them keeps them apart from My
        # setups (they looked like one row of the same buttons)
        tab_head = QWidget()
        th = QVBoxLayout(tab_head)
        th.setContentsMargins(0, 0, 0, 0)
        th.setSpacing(8)
        # Use less CPU, right after the tabs (it wraps with them, added below): it's for
        # every voice, not one card. On by itself in lite mode (the main window says which)
        self.chk_light = QCheckBox(_("Use less CPU"))
        self.chk_light.setObjectName("onbackdrop")   # no box of its own round it
        self.chk_light.setToolTip(_(
            "For slower PCs: the voices use less CPU. The voice changer skips hiss "
            "removal and its robot voices and echoes are a little simpler. Speech "
            "recognition uses the smaller model if it's downloaded (other languages are "
            "heard a little less well) and translations are simpler. AI voices stay as they "
            "are: they can't get lighter without sounding worse. On by itself in lite mode."))
        self.chk_light.toggled.connect(self.light_changed)
        th.addWidget(tab_row)
        rule = QFrame()
        rule.setObjectName("voicetabrule")
        rule.setFixedHeight(1)
        th.addWidget(rule)
        head.addWidget(tab_head)
        # My voice combos: under the tabs, so it's there whichever part is showing
        self.setups = voicesetups.Store()   # (its bar is placed once the panels are made)
        outer.addWidget(scroll, 1)

        # Clean mic, the first tab: noise out of your mic before any voice. Unlike the
        # voices it stays on from last time: it doesn't change who you sound like
        from soundboard.ui.voice.cleanmicpanel import CleanMicPanel
        self.clean = CleanMicPanel(self.chain, engine,
                                   speech.get("clean") if isinstance(speech, dict) else None)
        self.clean.changed.connect(self._clean_changed)
        self.clean.live_changed.connect(self._clean_live)
        self._section("clean", self.clean, self.clean.title, self.clean.head)
        # its bar, as a voice's: its preset by name, and Edit for its Mic settings (no
        # Effects: it isn't a voice). Its pause turns it off with the bar kept, dimmed
        from soundboard.ui.voice.voicebar import VoiceBar
        self.clean_bar = VoiceBar(self.clean, self.clean.is_on, effects=False)
        self.clean_bar.btn_tweak.setText(_("Edit"))   # (not a voice: "Edit voice" was wrong)
        self.clean_bar.btn_tweak.setToolTip(_("Input volume, sensitivity, noise suppression "
                                              "and gain control"))
        self.clean_bar.edit_wanted.connect(self._edit_clean)
        self._clean_paused = False
        self._show_clean_bar()

        # the voice changer. It always starts off (the voice you picked is kept):
        # left on from last time, it changed your mic the moment the app opened.
        # (Hear it on a voice: a sample in your headphones only)
        self.fx = VoiceFxPanel({**voicefx.clean_spec(fx_spec), "enabled": False},
                               play_sample=lambda data: engine.play(
                                   "__fx_voice_sample", data, 1.0, preview=True))
        self.fx.changed.connect(self._fx_changed)
        self.fx.test_asked.connect(lambda on: self._test_voice(self.fx, on))
        # Edit voice's folded effect cards: "fx.<type>" in the same list
        self.fx.set_folded(k[3:] for k in self._folded if k.startswith("fx."))
        self.fx.folds_changed.connect(self._fx_folds)
        self._section("fx", self.fx, self.fx.title, self.fx.head)

        # Speak another language (and the computer voice), AI voices.
        self.controller = SpeechController(engine, self.chain, lambda ev: None)
        self.speech = SpeechPanel(self.controller, speech or {}, self.modules)
        self.speech.changed.connect(self.speech_changed)
        self.speech.changed.connect(lambda _s: self._emit_active())   # the tab's picture
        self.speech.downloaded.connect(self._check_voices_need)   # its voice: readable yet?
        self.speech.clip_ready.connect(self.clip_ready)
        self.speech.live_changed.connect(lambda _on: self._emit_active())
        # AI voices: the live voice changer
        from soundboard.ui.voice.aivoicepanel import AiVoicePanel
        self.ai_controller = AiVoiceController(self.chain, lambda ev: None)
        saved = speech.get("ai") if isinstance(speech, dict) else None   # may be damaged
        self.ai = AiVoicePanel(self.ai_controller, saved, self.modules, engine)
        self.speech.ai_speaks = lambda: self.ai.is_on()
        self._voices_updated = False   # updated AI voices by itself for a language's voice
        self._check_voices_need()
        self._ai_voice = self.ai.s.get("voice")   # another one: no Effects on top (_ai_changed)
        self.ai.changed.connect(self._ai_changed)
        self.ai.changed.connect(lambda _s: self._update_bar())   # the chip names the voice
        self.ai.live_changed.connect(self._ai_live)
        self.ai.effects_wanted.connect(lambda: (usage.used("voice-effects"),
                                                self.fx.open_effects(self.ai.btn_effects)))
        self.fx.effects_button_menu(self.ai.btn_effects)
        # its Edit voice: the voice changer's window on that AI voice's own effects,
        # which run on its voice before the voice changer's (ui/voice/aivoicefx.py)
        self.ai_fx = aivoicefx.clean_all(self.speech.s.get("ai_fx"))
        self.chain.source_fx = voicefx.VoiceChain()
        self.ai_edit: aivoicefx.AiVoiceFx | None = None   # made the first time it opens
        self._ai_test_off = False      # Test voice started it: it goes off when that ends
        self._ai_test_paused = False   # ...and it was paused from its bar before that
        self.ai.edit_wanted.connect(self._edit_ai_voice)
        self.ai.voice_pictured.connect(self._ai_pictured)
        self._apply_ai_fx()
        self.ai.modules_changed.connect(self.rescan_modules)
        # an update that failed (or the AI voice switched off): the languages say so,
        # or their voice's update starts now
        self.ai.install_ended.connect(self._check_voices_need)
        self.ai.install_started.connect(self._ai_install_started)
        self.ai.live_changed.connect(lambda on: on or self._check_voices_need())
        self.ai._event.connect(lambda _ev: self._update_bar())   # starting -> on / failed
        # custom voices (a TTS server on this PC, voice packs): a button at the right
        # end of AI voices' head opens them (few people want them: no tab of their own)
        self.b_custom = QPushButton(_("Custom voices"))
        icons.set_icon(self.b_custom, "speech")
        self.b_custom.setToolTip(_("Your own voices: a TTS server on your PC (Kokoro, "
                                   "AllTalk…) or Piper voice packs"))
        self.b_custom.clicked.connect(self.speech.show_custom_voices)
        self.b_custom.setAccessibleName(_("Custom voices"))
        self._ai_card = self._section("ai", self.ai, self.ai.title, self.ai.head,
                                      end=self.b_custom)
        self._ai_card.installEventFilter(self)   # narrow: the button goes down to its icon
        net.on_change(self._ai_net_changed)
        self.speech.live_changed.connect(self._speech_live)
        self.speech.lang_changed.connect(self._emit_active)
        self._section("speak", self.speech, self.speech.title, self.speech.head)
        # the language's own bar, like the AI voice's, whoever speaks it
        from soundboard.ui.voice.voicebar import VoiceBar
        self._reader = ""          # who speaks the language: "read", "ai", "fx" or ""
        self.lang_bar = VoiceBar(self.speech, lambda: "lang" in self.on_keys())
        self.lang_bar.effects_wanted.connect(lambda: (
            usage.used("voice-effects"), self.fx.open_effects(self.lang_bar.btn_effects)))
        self.fx.effects_button_menu(self.lang_bar.btn_effects)
        self.lang_bar.edit_wanted.connect(self._edit_lang_voice)
        # a language's voice card on AI voices: speak that language ("": stop)
        self.ai.language_picked.connect(
            lambda code: self.speech.set_language(code) if code
            else self.speech.stop_translating())
        self._follow_offline()
        self.custom = CustomVoices(self, self.speech.custom_title, self.speech.custom_box,
                                   self.speech.servers.check)   # the voice servers, again
        self.speech.custom_wanted.connect(self._show_custom)
        # each voice server is a card on AI voices too: a click switches it, as its
        # switch in the dialog does
        self.speech.servers.changed.connect(lambda: self.ai.set_servers(
            [(r.cv, r.online, r.switch.isChecked()) for r in self.speech.servers.rows.values()]))
        self.ai.server_switched.connect(self.speech._server_switched)
        # Mixes: your saved mixes as cards, the last tab, there once you have one
        from soundboard.ui.voice.voicesetupsbar import SetupsBar
        self.setups_bar = SetupsBar(self.setups, self.current_setup, self.use_setup,
                                    self.setup_icon, self.setup_words, self.setup_parts,
                                    copy_code=self.copy_setup_code,
                                    import_code=self.fx.import_code)
        self._section("mixes", self.setups_bar, self.setups_bar.title,
                      end=self.setups_bar.head_tools)
        self.setups_bar.changed.connect(self._show_mixes_tab)
        self._tabs["mixes"].setVisible(bool(self.setups.setups))
        self.show_tab(self._tab if self._tabs[self._tab].isVisibleTo(self) else "fx")
        # the last in the row of tabs, and as tall as one: it sits level with them
        self.chk_light.setFixedHeight(self._tabs["fx"].sizeHint().height())
        self._tab_flow.addWidget(self.chk_light)
        # a voice as a line of text: one a friend sent, or what you have on, to send one
        self.btn_import_code = QPushButton(_("Import code"))
        icons.set_icon(self.btn_import_code, "download", "muted")
        self.btn_import_code.setToolTip(_("Add a voice someone sent you as a code (it starts "
                                          "with “OB”)"))
        self.btn_import_code.clicked.connect(lambda: self.fx.import_code())
        self.btn_export_code = QPushButton(_("Export code"))
        icons.set_icon(self.btn_export_code, "upload", "muted")
        self.btn_export_code.setToolTip(_("Copy the voice you have on as a short code to "
                                          "paste to a friend"))
        self.btn_export_code.clicked.connect(self.export_code)
        self.btn_export_code.hide()   # until a voice is on (_update_bar)
        self.btn_voice_design = QPushButton(_("AI"))
        icons.set_icon(self.btn_voice_design, "speech", "muted")
        self.btn_voice_design.setToolTip(_("Create a voice"))
        self.btn_voice_design.setAccessibleName(_("Create a voice"))
        self.btn_voice_design.clicked.connect(self._create_voice)
        if net.offline():   # it goes online (_follow_offline after; never show() here:
            self.btn_voice_design.hide()   # no parent yet, it would flash as a window)
        for b in (self.btn_voice_design, self.btn_import_code, self.btn_export_code):
            self._tab_flow.addWidget(b)   # (centred on the tabs' line)
        self.fx.take_code = self.take_code   # a code with an AI voice or a setup in it
        from soundboard.ui.store.storevoices import kind_name
        self.setups_bar.share = lambda n: self.share_asked.emit(f"{kind_name('setup')}: {n}")
        self.fx.share_asked.connect(lambda n: self.share_asked.emit(f"{kind_name('fx')}: {n}"))
        outer.insertWidget(0, self.speech.say_bar)   # on top: the bottom has the mixer
        # Keep navigation and switches above the scrolling voices in place when a
        # problem appears. The warning takes room from the scroll area, above the
        # pinned voice bars, rather than moving every control down from the top.
        from soundboard.ui.kit import oops
        self.oops = oops.OopsPanel(compact=True)
        self.oops.show_problem("", "", self.try_again)
        self.oops.hide()
        outer.addWidget(self.oops)
        self.oops.installEventFilter(self)
        # Save what's on, over the voices' bars while there's more than one voice to keep
        # together (the Mixes tab shows once there is a mix, with its own + card)
        self.save_mix_row = QWidget()
        save_line = QHBoxLayout(self.save_mix_row)
        save_line.setContentsMargins(0, 0, 0, 0)
        self.btn_save_mix = QPushButton(_("Save what's on"))
        icons.set_icon(self.btn_save_mix, "plus", "muted", size=16)
        self.btn_save_mix.setToolTip(_("Keep the voice changer voice, AI voice and language "
                                       "you have on now under a name: one click turns them "
                                       "all on again, and you can put it on sounds (Edit "
                                       "sound → Effects → Voice)"))
        self.btn_save_mix.clicked.connect(self.setups_bar._save)
        save_line.addWidget(self.btn_save_mix)
        save_line.addStretch(1)
        self.save_mix_row.hide()
        outer.addWidget(self.save_mix_row)
        self._moving_bars = False
        self._polished_pinned: dict[int, bool] = {}
        self._polish_timer = QTimer(self)
        self._polish_timer.setSingleShot(True)
        self._polish_timer.timeout.connect(self._polish_bars)
        # each voice that's on has its bar pinned under the cards, on every tab (the voice
        # changer's and an AI voice's both, when both are on): its Edit voice and Hear
        # it never scroll out of sight
        for _key, panel in self._barred():
            lay = panel.layout()
            assert lay is not None   # made in the panel's __init__
            lay.removeWidget(panel.picked)
            outer.addWidget(panel.picked)
            panel.picked.setProperty("pinned", True)
            self._polished_pinned[id(panel.picked)] = True
            panel.picked.installEventFilter(self)   # shown / hidden: _voices_room
            panel.show_picked_row(True)
        self._make_bar_controls()
        outer.addWidget(self.bar)
        for p in (self.fx, self.ai, self.speech):
            p.show_detailed()   # the big cards, that say what each one does
        self.fx.sound_list = lambda: [(m.id, m.name, list(m.tags)) for m in self.board_sounds()]
        self.chain.configure(self.fx.spec())
        self._update_backdrop(self.fx.spec())
        self._ai_effects_text()
        self._emit_active()
        # a flip while the tab was built (the loading screen runs queued signals during
        # its imports) came before the warning's panel: show what applies now
        self._refresh_problem(activating=bool(self._active))
        self._voices_seen = self._voices_now()

        # the voice changer's mic meter (only while the tab is showing)
        self._meter_timer = QTimer(self)
        self._meter_timer.timeout.connect(self._meter)
        appstate.slow_in_background(self, self._meter_timer, 50)   # behind a game

    def showEvent(self, e):
        super().showEvent(e)
        self.place_bars()   # (a fit does it first; this is in case none ran)
        self._polish_bars()
        self.room_changed.emit()
        self._meter_timer.start(appstate.interval(50))

    def hideEvent(self, e):
        super().hideEvent(e)
        self._meter_timer.stop()   # no wake-ups while another tab is showing

    def _meter(self):
        if self.isVisible():
            e = self.engine
            self.bar.set_level(e.level_mic if e.mic_stream is not None else None)
            self._ticks = getattr(self, "_ticks", 0) + 1
            if self._ticks % 20 == 1:       # the devices' delay: once a second is plenty
                delay = getattr(e, "device_delay", None)
                s = delay() if callable(delay) else None
                self.fx.set_device_delay(s * 1000 if isinstance(s, (int, float)) else None)

    def fit_steps(self):
        """What the main window may hide here when it gets small (ui/window/responsive.py)."""
        from soundboard.ui.window import responsive as r
        return [(50, "w", r.hide(self.speech.say_stop)),
                # a short window: the picked voice's bar scrolls with the voices (still
                # there, under them) rather than the window turning into the mini player
                # before the mixer goes: in their cards the bars are all still there
                (35, "h", self._pin_picked_off)]

    def _barred(self):
        """The cards with a picked voice's bar: (tab key, panel). Clean mic's first, as
        the sound goes through it."""
        bars = (("clean", self.clean_bar), ("fx", self.fx), ("ai", self.ai))
        lang = getattr(self, "lang_bar", None)   # (made after the other cards)
        return bars + (("lang", lang),) if lang is not None else bars

    def _show_mixes_tab(self):
        """The combos tab while you have one (or just deleted your last: its Undo is
        there until it runs out); then back to the voice changer."""
        has = bool(self.setups.setups) or self.setups_bar.undo_pending()
        self._tabs["mixes"].setVisible(has)
        if not has and self._tab == "mixes":
            self.show_tab("fx")

    def _pin_picked_off(self, compact: bool):
        """Pinned under the scrolling card, or (`compact`) at the end of its card (the
        voice changer's, AI voices' before More options), scrolling with it. Not while
        the tab's size doesn't count (Settings showing): each hop into Settings and back
        moved and restyled every bar twice for nothing, a 2 s freeze on a slower PC with
        a few voices on. The window puts the step back on the way out, or place_bars
        moves them before it measures."""
        self._bars_compact = compact
        if self._size_counts():
            self._move_bars(compact)

    def _size_counts(self) -> bool:
        """Whether the window's layout counts this tab's size: not under a part whose size
        is ignored (the tabs behind Settings, SettingsControl._board_counts)."""
        w = self.parentWidget()
        while w is not None:
            if w.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Ignored:
                return False
            w = w.parentWidget()
        return True

    def place_bars(self) -> bool:
        """The bars where the last fit step asked, if that was put off and the tab's size
        counts again. Whether any moved."""
        compact = getattr(self, "_bars_compact", None)
        if compact is None or not self._size_counts() or not any(
                bool(p.picked.property("pinned")) == compact for _key, p in self._barred()):
            return False
        self._move_bars(compact)
        return True

    def _move_bars(self, compact: bool):
        outer = self.layout()
        assert isinstance(outer, QVBoxLayout)
        moved = False
        self._moving_bars = True
        try:
            for _key, panel in self._barred():
                picked = panel.picked
                if bool(picked.property("pinned")) != compact:
                    continue
                own = panel.layout()
                assert isinstance(own, QVBoxLayout)
                outer.removeWidget(picked)
                own.removeWidget(picked)
                if compact:
                    at = own.indexOf(self.ai.btn_opts) if panel is self.ai else own.count()
                    own.insertWidget(at, picked)
                else:
                    outer.insertWidget(outer.indexOf(self.bar), picked)
                picked.setProperty("pinned", not compact)
                panel.show_picked_row(True)   # (in its card: shown with it)
                moved = True
        finally:
            self._moving_bars = False
        if moved and not self._polish_timer.isActive():
            # pinned only changes background/border-radius, not sizeHint; coalescing
            # skips full stylesheet re-polishing when fit() tries compact False -> True
            self._polish_timer.start(0)
        self._voices_room()
        touch(self._scroll)   # measured afresh: the fitter checks it fits now

    def _polish_bars(self):
        """Re-polish any picked bar whose pinned state changed since its last polish,
        once visible (deferred while hidden on another tab or mid-fit)."""
        if not self.isVisible():
            return
        for _key, panel in self._barred():
            picked = panel.picked
            want = bool(picked.property("pinned"))
            if self._polished_pinned.get(id(picked)) == want:
                continue
            picked.style().unpolish(picked)
            picked.style().polish(picked)
            self._polished_pinned[id(picked)] = want

    # what the voices keep while bars are pinned under them: the card's top and two
    # rows of voices. Three or four bars on took it all on a short window (560x700:
    # no voices left), so the bars go into their cards (fit_steps) before that
    VOICES_MIN_H = 440

    def _voices_room(self, *, warning_shown: bool | None = None):
        """The voices' minimum height: VOICES_MIN_H while a pinned bar shows, else none."""
        pinned = any(p.picked.property("pinned") and not p.picked.isHidden()
                     for _key, p in self._barred())
        h = self.VOICES_MIN_H if pinned else 0
        warning = getattr(self, "oops", None)
        if warning_shown is None:
            warning_shown = warning is not None and not warning.isHidden()
        if h and warning is not None and warning_shown:
            # The warning uses the lower part of the cards' existing room; it
            # must not make a short window taller or dislodge its bottom switches.
            outer = self.layout()
            assert outer is not None
            h = max(0, h - warning.height_for(self.width()) - outer.spacing())
        if self._scroll.minimumHeight() != h:
            self._scroll.setMinimumHeight(h)
            touch(self._scroll)
            self.room_changed.emit()

    def _fit_custom_button(self):
        """Custom voices as just its icon (the words in its tooltip) when the AI voices
        card is too narrow for its name beside the card's own, its switch and its pill."""
        b = self.b_custom
        card = self._ai_card.layout()
        assert card is not None
        top = card.itemAt(0)
        head = top.layout() if top is not None else None   # (_section's head row)
        assert head is not None
        words = _("Custom voices")
        text = b.text()
        b.setText(words)
        full = b.sizeHint().width()
        b.setText(text)
        items = (head.itemAt(i) for i in range(head.count()))
        others = [it.widget() for it in items if it is not None]
        need = sum(w.sizeHint().width() for w in others if w is not None and w is not b
                   and not w.isHidden()) + head.spacing() * head.count() + full
        m = card.contentsMargins()
        room = self._ai_card.width() - m.left() - m.right()
        b.setText(words if need <= room else "")

    def eventFilter(self, obj, e):
        if obj is getattr(self, "oops", None):
            if e.type() == QEvent.Type.Resize:
                self._voices_room()
            return super().eventFilter(obj, e)
        if obj is self._ai_card:
            if e.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self._fit_custom_button()
            return super().eventFilter(obj, e)
        if (e.type() in (QEvent.Type.Show, QEvent.Type.Hide)
                and not getattr(self, "_moving_bars", False)):
            self._voices_room()   # a bar came or went
        return super().eventFilter(obj, e)

    def stack_steps(self):
        return []   # one card at a time: nothing to stack when narrow

    def poll(self):
        """Call from the UI's status timer: surfaces effects the chain had to bypass,
        and the red strip while the voice is on but can't work."""
        errors = dict(self.chain.errors)   # the mic thread writes it
        if errors:
            self.fx.show_errors(errors)
        src_fx = self.chain.source_fx
        if src_fx is not None and src_fx.errors and self.ai_edit is not None:
            self.ai_edit.show_errors(dict(src_fx.errors))   # (the AI voice's own effects)
        self._refresh_problem()

    def _refresh_problem(self, *, activating: bool = False):
        """Use cached device state on activation; keep a brief reopen from flashing."""
        why = self.problem()
        # no mic for two polls in a row: a mic being reopened (a device switch) is
        # closed for a moment, and the strip shouldn't flash for that
        gone = why == self._no_mic_text()
        if activating:
            worker = getattr(self.engine, "devices", None)
            busy = getattr(worker, "busy", False)
            mic_error = getattr(self.engine, "errors", {}).get("mic")
            # No selected input is already a known failure. A named input with no
            # stream or error may just be opening on the device worker.
            pending = busy or bool(getattr(self.engine, "names", {}).get("mic"))
            self._no_mic_polls = 2 if gone and not pending else 0
            if busy and mic_error:
                why = ""   # the worker may still be about to clear the last failure
        else:
            self._no_mic_polls = getattr(self, "_no_mic_polls", 0) + 1 if gone else 0
        # once each time the strip comes up, not every poll while it shows
        usage.shown("voice-no-mic", gone and self._no_mic_polls >= 2)
        self._show_problem("" if gone and self._no_mic_polls < 2 else why)

    def problem(self) -> str:
        """Why the voice that's on isn't working (rich text), or "": the mic won't open,
        or an effect had to be turned off after an error."""
        if not self.is_active():
            return ""
        mic = getattr(self.engine, "errors", {}).get("mic", "")
        errors = dict(self.chain.errors)
        why = (_("Your mic couldn't be opened: {error}", error=mic) if mic
               else _("A voice effect stopped after an error: {error}",
                      error=next(iter(errors.values()))) if errors else "")
        if not why and getattr(self.engine, "mic_stream", True) is None:
            return VoicePanel._no_mic_text()   # unplugged or none: the voice has nothing to change
        return html.escape(why, quote=False)

    @staticmethod
    def _no_mic_text() -> str:
        return html.escape(_("No mic is open, so there's no voice to change. Plug one in, "
                             "or pick it in Settings → Audio."), quote=False)

    def _show_problem(self, why: str):
        if getattr(self, "oops", None) is None:
            return   # still being built: __init__ shows it once the panel is there
        if why == self._oops_for:
            return
        self._oops_for = why
        if why:
            self.oops.show_problem(_("Your voice couldn't be switched on"), why,
                                   self.try_again)
            # Qt can grow the window as soon as the warning is shown. Give it
            # the cards' room first, before its minimum size joins the layout.
            self._voices_room(warning_shown=True)
        self.oops.setVisible(bool(why))
        if not why:
            self._voices_room()

    def try_again(self):
        """Try again on the red strip: the effects once more, and the mic opened again
        (on a worker: opening a device never runs on the UI thread)."""
        self.chain.errors.clear()
        self.chain.configure(self.fx.spec())
        self.fx.show_errors({})
        eng = self.engine
        name = getattr(eng, "names", {}).get("mic")
        if ((getattr(eng, "errors", {}).get("mic") or getattr(eng, "mic_stream", True) is None)
                and hasattr(eng, "set_mic_device")):
            threading.Thread(target=lambda: eng.set_mic_device(name), daemon=True,
                             name="voice-retry-mic").start()
        self._show_problem("")   # back if it still can't (the next poll)

    def add_recordings(self, shelf):
        """The Recordings list (ui.clipshelf.ClipShelf, voice=True): what the bar's
        Record keeps, just above the bar. It hides itself while it's empty."""
        self.recordings = shelf
        outer = self.layout()
        assert isinstance(outer, QVBoxLayout)
        outer.insertWidget(outer.indexOf(self.bar), shelf)

    def shutdown(self):
        """Closing the app, or the tab switched off in Settings > Tabs. A download or
        install still running finishes quietly (busy.emit) or, a translation, stops."""
        self._meter_timer.stop()
        self.clean.shutdown()
        if getattr(self, "recordings", None) is not None:
            self.recordings.shutdown()
        self.speech.installs._dl_cancel = True
        self.ai.shutdown()
        self.controller.shutdown()
        self.backdrop.close()
        self.engine.voice_chain = None
