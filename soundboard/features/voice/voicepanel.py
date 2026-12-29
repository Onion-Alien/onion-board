"""The Voice tab: lays out its cards (voice changer, AI voices, Languages) and the tab's
bottom bar. (Clean mic is the main window's, in Settings → Audio: it runs before them.)

The cards live in their own files: `VoiceFxPanel` (voicefxpanel.py), `SpeechPanel`
(speechpanel.py) and `AiVoicePanel` (aivoicepanel.py).
`VoicePanel` owns the chain wiring between them. Its methods live in four mixins beside
it: `voicecombos` (My voice combos), `voiceswitch` (voices on and off), `voicecards` (the
cards, tabs and status chips) and `voiceaddons` (finding add-ons, custom voices).
"""
from __future__ import annotations

import html
import threading
from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.addons import modules as mods
from soundboard.core.reports import usage
from soundboard.core.runtime import quitclock
from soundboard.voices import voicesetups
from engine.dsp import voicefx
from soundboard.online.network import net
from soundboard.speech.ai.aivoice import AiVoiceController
from soundboard.speech.realtime.live import SpeechController
from soundboard.ui.kit import a11y, appstate
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import Flow, UndoBar
from soundboard.ui.kit.layout.responsive import FitWidth
from soundboard.ui.kit.layout.steps import finish
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.features.voice.ai import aivoicefx
from soundboard.features.voice.speech.speechpanel import SpeechPanel
from soundboard.features.voice.effects.voicefxpanel import EffectRow, VoiceFxPanel
from soundboard.features.voice.voicestatus import VoiceStatusBar
from soundboard.i18n import _
# the tab's parts (callers import their names from here too)
from soundboard.features.voice.presets.voicecombos import VoiceCombos
from soundboard.features.voice.voiceswitch import VoiceSwitch
from soundboard.features.voice.presets.voicecards import (CARD_ICONS, ORDER, TAB_KEYS, TAB_NAMES,  # noqa: F401
                                            CardBadge, VoiceCards)
from soundboard.features.voice.addons.voiceaddons import CustomVoices, VoiceAddons

__all__ = ["VoicePanel", "VoiceFxPanel", "SpeechPanel", "EffectRow"]

PLACE_MS = 1000   # put_place's scroll place is held this long while the cards settle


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
        """AI: describe a voice; its effects go on as your own mix, Edit voice open on
        Advanced with what the AI says it made."""
        from soundboard.features.voice.effects.voicedesigndialog import VoiceDesignDialog

        usage.used("voice-describe-opened")
        dialog = VoiceDesignDialog(self)
        dialog.accepted.connect(lambda: self.fx.use_made(dialog.mix, dialog.summary))
        dialog.open()

    def show_computer_voices(self) -> bool:
        """The voices that read typed lines: AI voices' Computer voices shown. False when
        the AI voices tab isn't there (Offline mode with nothing installed)."""
        if not self._tabs["ai"].isVisibleTo(self):
            return False
        self.show_tab("ai", asked=True)
        self.ai._pick_tab("computer", save=True)
        return True

    def _show_custom(self):
        """Custom voices: Computer voices shown (its server cards live there), then the
        dialog under its Add voices card (no tab: the window's middle)."""
        self.show_computer_voices()
        self.custom.open_by(self.ai.add_tile)

    def set_light(self, on: bool):
        """Show Use less CPU as on or off (the main window decides; no signal)."""
        self.chk_light.blockSignals(True)
        self.chk_light.setChecked(bool(on))
        self.chk_light.blockSignals(False)

    def __init__(self, engine, fx_spec: dict | None = None, speech: dict | None = None,
                 chain: voicefx.VoiceChain | None = None, steps: bool = False):
        """`chain`: the main window's (Clean mic runs on it too); without one, its own.
        With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, a tab's first open)."""
        super().__init__()
        gen = self._build(engine, fx_spec, speech, chain)
        if steps:
            self.build_steps = gen
        else:
            finish(gen)

    def _build(self, engine, fx_spec: dict | None, speech: dict | None,
               chain: voicefx.VoiceChain | None):
        self.engine = engine
        self._active = None              # last is_active() sent out (active_changed)
        # the warning shown (_show_problem): its panel is made further down, but a
        # signal can already flip the voice on while the tab is still being built
        self._oops_for = ""
        self._own_chain = chain is None
        self.chain = chain if chain is not None else voicefx.VoiceChain()
        engine.voice_chain = self.chain
        # the Background's loops (changed built-in sounds, board sounds), made on a
        # worker and handed straight to the chain
        from engine.dsp.voicefx import backdrop
        self.backdrop = backdrop.Maker(self.chain.set_beds)
        # the board's sounds (library.SoundMeta), for the Background: set by the main window
        self.board_sounds: Callable[[], list] = list
        self.modules = mods.discover()
        mods.load_effects(self.modules)
        yield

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
        self._stopping_all = False   # Stop all at work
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
        # put_place's scroll place, until the cards are laid out tall enough to hold it
        self._place_y: int | None = None
        scroll.verticalScrollBar().rangeChanged.connect(lambda _lo, _hi: self._scroll_back())
        scroll.verticalScrollBar().actionTriggered.connect(lambda _a: self._place_done())
        page = FitWidth()   # the voice changer fits itself to the width (_fit_width)
        body = QWidget()
        # the full width, in line with the Say bar above (the cards fill it: the voice
        # changer with more voices a row, the rest with their own rows)
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(body)
        self._body = body
        pv = QVBoxLayout(body)
        pv.setContentsMargins(sided(body, 0, 4, 8, 12))   # left edge in line with the download bar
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
        from soundboard.features.voice.voicedrawer import VoiceDrawer
        outer.addWidget(scroll, 1)
        self.drawer = VoiceDrawer(self, scroll.viewport())

        # the voice changer. It always starts off (the voice you picked is kept):
        # left on from last time, it changed your mic the moment the app opened.
        # (Hear it on a voice: a sample in your headphones only)
        self.fx = VoiceFxPanel({**voicefx.clean_spec(fx_spec), "enabled": False},
                               play_sample=lambda data: engine.play(
                                   "__fx_voice_sample", data, 1.0, preview=True), steps=True)
        yield from self.fx.build_steps
        del self.fx.build_steps
        self.fx.changed.connect(self._fx_changed)
        self.fx.test_asked.connect(lambda on: self._test_voice(self.fx, on))
        # Edit voice's folded effect cards: "fx.<type>" in the same list
        self.fx.set_folded(k[3:] for k in self._folded if k.startswith("fx."))
        self.fx.folds_changed.connect(self._fx_folds)
        self._section("fx", self.fx, self.fx.title, self.fx.head)
        yield

        # Speak another language (and the computer voice), AI voices.
        self.controller = SpeechController(engine, self.chain, lambda ev: None)
        self.speech = SpeechPanel(self.controller, speech or {}, self.modules, steps=True)
        yield from self.speech.build_steps
        del self.speech.build_steps
        self.speech.changed.connect(self.speech_changed)
        self.speech.changed.connect(lambda _s: self._emit_active())   # the tab's picture
        self.speech.downloaded.connect(self._check_voices_need)   # its voice: readable yet?
        self.speech.clip_ready.connect(self.clip_ready)
        self.speech.live_changed.connect(lambda _on: self._emit_active())
        # AI voices: the live voice changer
        yield
        from soundboard.features.voice.ai.aivoicepanel import AiVoicePanel
        yield
        self.ai_controller = AiVoiceController(self.chain, lambda ev: None)
        saved = speech.get("ai") if isinstance(speech, dict) else None   # may be damaged
        self.ai = AiVoicePanel(self.ai_controller, saved, self.modules, engine, steps=True)
        yield from self.ai.build_steps
        del self.ai.build_steps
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
        # which run on its voice before the voice changer's (features/voice/ai/aivoicefx.py)
        self.ai_fx = aivoicefx.clean_all(self.speech.s.get("ai_fx"))
        self.chain.source_fx = voicefx.VoiceChain()
        self.ai_edit: aivoicefx.AiVoiceFx | None = None   # made the first time it opens
        self._ai_test_off = False      # Test voice started it: it goes off when that ends
        self._ai_test_paused = False   # ...and it was paused from its bar before that
        self.fx.bar.tune.connect(lambda key: self.drawer.reveal(key, False))
        self.ai.bar.tune.connect(lambda key: self.drawer.reveal(key, True))
        self.ai._tab_group.buttonClicked.connect(self.drawer.dismiss)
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
        yield
        self._ai_card = self._section("ai", self.ai, self.ai.title, self.ai.head)
        yield
        self.speech.live_changed.connect(self._speech_live)
        self.speech.lang_changed.connect(self._emit_active)
        self._section("speak", self.speech, self.speech.title, self.speech.head)
        yield
        # the language's own bar, like the AI voice's, whoever speaks it
        from soundboard.features.voice.voicebar import VoiceBar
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
        yield
        self.custom = CustomVoices(self, self.speech.custom_title, self.speech.custom_box,
                                   self.speech.servers.check)   # the voice servers, again
        self.destroyed.connect(self.custom.deleteLater)   # (it belongs to the window)
        self.speech.custom_wanted.connect(self._show_custom)
        # the Say bar's Read by: the voices to pick from (no AI voices tab: the dialog)
        self.speech.voices_wanted.connect(
            lambda: self.show_computer_voices()
            or self.custom.open_by(self.speech.b_reader))
        # each voice server is a card on AI voices too: a click switches it, as its
        # switch in the dialog does
        self.speech.servers.changed.connect(lambda: self.ai.set_servers(
            [(r.cv, r.online, r.switch.isChecked()) for r in self.speech.servers.rows.values()]))
        self.ai.server_switched.connect(self.speech._server_switched)
        # the voices downloaded on AI voices' Computer voices: the same, and a download
        # lists them again
        self.ai.computer.picked.connect(self.speech._server_switched)
        self.ai.computer.voices_changed.connect(self.speech.installs._recheck_voices)
        # Pocket TTS's clip voices: their cards switch the typed lines' voice the same way
        clips = self.ai.sec_clips
        clips.switched.connect(self.speech._server_switched)
        clips.voices_changed.connect(self.speech.installs._recheck_voices)
        # the card of the voice reading typed lines lit: when Read by changes, and when
        # the voices load (that fills Read by with its signals off, so a voice picked
        # before a restart needs this to light its card)
        self.speech.cb_voice.currentIndexChanged.connect(lambda _i: self._light_reader())
        self.speech.lang_changed.connect(self._light_reader)
        self._light_reader()
        self.ai.custom_wanted.connect(lambda: self.custom.open_by(self.ai.add_tile))   # its + card
        yield
        # Mixes: your saved mixes as cards, the last tab, there once you have one
        from soundboard.features.voice.presets.voicesetupsbar import SetupsBar
        self.setups_bar = SetupsBar(self.setups, self.current_setup, self.use_setup,
                                    self.setup_icon, self.setup_words, self.setup_parts,
                                    copy_code=self.copy_setup_code,
                                    import_code=self.fx.import_code)
        self._section("mixes", self.setups_bar, self.setups_bar.title,
                      end=self.setups_bar.head_tools)
        self.setups_bar.changed.connect(self._show_mixes_tab)
        self._tabs["mixes"].setVisible(bool(self.setups.setups))
        yield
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
        # Describe a voice (the AI makes a voice changer mix): a card on the voice
        # changer's cards. Custom voices: AI voices' Computer voices, its Add voices card
        self.fx.design_wanted.connect(self._create_voice)
        for b in (self.btn_import_code, self.btn_export_code):
            self._tab_flow.addWidget(b)   # (centred on the tabs' line)
        yield
        self.fx.take_code = self.take_code   # a code with an AI voice or a setup in it
        import soundboard.features.store.storetab  # noqa: F401 - the first half of the next
        yield
        from soundboard.features.store.storevoices import kind_name
        yield
        self.setups_bar.share = lambda n: self.share_asked.emit(f"{kind_name('setup')}: {n}")
        self.fx.share_asked.connect(lambda n: self.share_asked.emit(f"{kind_name('fx')}: {n}"))
        outer.insertWidget(0, self.speech.say_bar)   # on top: the bottom has the mixer
        yield
        # Keep navigation and switches above the scrolling voices in place when a
        # problem appears. The warning takes room from the scroll area, above the
        # pinned voice bars, rather than moving every control down from the top.
        from soundboard.ui.kit.dialogs import oops
        self.oops = oops.OopsPanel(compact=True)
        self.oops.show_problem("", "", self.try_again)
        self.oops.hide()
        outer.addWidget(self.oops)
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
                                       "sound → Advanced → Effects → Voice)"))
        self.btn_save_mix.clicked.connect(self.setups_bar._save)
        save_line.addWidget(self.btn_save_mix)
        save_line.addStretch(1)
        self.save_mix_row.hide()
        outer.addWidget(self.save_mix_row)
        # each voice that's on has its bar pinned under the cards, on every tab (Clean mic,
        # the voice changer, an AI voice and a language, when on): its Edit voice and
        # pause/stop controls stay visible at the bottom even at minimum height
        for _key, panel in self._barred():
            lay = panel.layout()
            assert lay is not None   # made in the panel's __init__
            lay.removeWidget(panel.picked)
            outer.addWidget(panel.picked)
            panel.picked.setProperty("pinned", True)
            panel.picked.installEventFilter(self)   # shown / hidden: room_changed
            panel.show_picked_row(True)
        self._make_bar_controls()
        outer.addWidget(self.bar)
        for p in (self.fx, self.ai, self.speech):
            yield
            p.show_detailed()   # the big cards, that say what each one does
        yield
        self.fx.sound_list = lambda: [(m.id, m.name, list(m.tags)) for m in self.board_sounds()]
        self.chain.configure(self.fx.spec())
        self._update_backdrop(self.fx.spec())
        self._ai_effects_text()
        self._emit_active()
        # a flip while the tab was built (the loading screen runs queued signals during
        # its imports) came before the warning's panel: show what applies now
        self._refresh_problem(activating=bool(self._active))

        # the voice changer's mic meter (only while the tab is showing)
        self._meter_timer = QTimer(self)
        self._meter_timer.timeout.connect(self._meter)
        appstate.slow_in_background(self, self._meter_timer, 50)   # behind a game
        # last, as it needs every widget here, and once now: a switch can have been
        # flipped while the tab was still being made
        net.on_change(self._ai_net_changed)
        self._ai_net_changed()

    def showEvent(self, e):
        super().showEvent(e)
        self.room_changed.emit()
        self._meter_timer.start(appstate.interval(50))
        if self._place_y is not None:
            QTimer.singleShot(PLACE_MS, self, self._place_done)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._meter_timer.stop()   # no wake-ups while another tab is showing

    def _light_reader(self):
        """The computer or clip voice card reading typed lines now: lit, the rest not."""
        voice = self.speech.cb_voice.currentData() or ""
        self.ai.computer.set_current(voice)
        self.ai.sec_clips.sync(voice)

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
        """What the main window may hide here when it gets small (ui/kit/layout/responsive.py)."""
        from soundboard.ui.kit.layout import responsive as r
        steps: list[r.Step] = [(50, "w", r.hide(self.speech.say_stop))]
        recs = getattr(self, "recordings", None)
        if recs is not None:
            def shut(tight: bool):
                recs.set_tight(tight)
                r.touch(recs)
            # a list of old takes goes before the window would become the mini player
            steps.append((45, "h", shut))
        return steps

    def _barred(self):
        """The cards with a picked voice's bar: (tab key, panel), as the sound goes
        through them."""
        bars = (("fx", self.fx), ("ai", self.ai))
        lang = getattr(self, "lang_bar", None)   # (made after the other cards)
        return bars + (("lang", lang),) if lang is not None else bars

    def _show_mixes_tab(self):
        """The combos tab while you have one (or just deleted your last: its Undo is
        there until it runs out); then back to the voice changer."""
        has = bool(self.setups.setups) or self.setups_bar.undo_pending()
        self._tabs["mixes"].setVisible(has)
        if not has and self._tab == "mixes":
            self.show_tab("fx")

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self.room_changed.emit()   # a bar came or went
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
        self.oops.setVisible(bool(why))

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

    def clip_done(self, error: str, sound=None):
        """The window made a sound of the line sent with clip_ready, or couldn't."""
        self.speech.clip_done(error, sound)

    def add_recordings(self, shelf):
        """The Recordings list (ui.clipshelf.ClipShelf, voice=True): what the bar's
        Record keeps, just above the bar. It hides itself while it's empty."""
        self.recordings = shelf
        outer = self.layout()
        assert isinstance(outer, QVBoxLayout)
        outer.insertWidget(outer.indexOf(self.bar), shelf)
        shelf.installEventFilter(self)   # shown / hidden, or folded: room_changed
        shelf.title.toggled.connect(self.room_changed)

    def place(self) -> tuple[list[tuple[str, str]], int]:
        """Where you are on the page: the group and search each list of voices shows, and
        how far down it's scrolled. Kept while the tab is let go (TabControl) for put_place:
        plain words and a number, nothing that holds on to the page."""
        y = self._place_y
        return ([(p._group, p.bar.text()) for p in (self.fx, self.ai, self.speech)],
                self._scroll.verticalScrollBar().value() if y is None else y)

    def put_place(self, place: tuple[list[tuple[str, str]], int]):
        """The page made again, as `place` found the last one. A list that's shorter by now
        is just scrolled as far as it goes."""
        lists, y = place
        for panel, (group, search) in zip((self.fx, self.ai, self.speech), lists, strict=True):
            if group != panel._group:
                panel.show_group(group)
            if search:
                panel.bar.search.setText(search)
        self._place_y = y or None
        self._scroll_back()
        if self.isVisible():   # (else once it's shown: showEvent)
            QTimer.singleShot(PLACE_MS, self, self._place_done)

    def _scroll_back(self):
        if self._place_y is not None:
            self._scroll.verticalScrollBar().setValue(self._place_y)

    def _place_done(self):
        """Laid out, scrolled by hand or sent to a card: the page stays where it is now."""
        self._place_y = None

    def can_unload(self) -> bool:
        """Release RAM may put this tab back to its circle: nothing here changes what
        others hear, speaks, runs a live voice, downloads, trains a voice, or has a
        window open, no line is typed but not said yet, and no voice is paused: only this
        tab knows which one its On Air card line, the Voices switch and its key bring back."""
        if self._back:
            return False
        if self.is_active() or self.controller.live or self.controller.speaker.busy:
            return False
        if self.ai_controller.running or self.speech.installs._dl_busy is not None:
            return False
        if self.speech.ed.text().strip():
            return False
        trained = self.ai.sec_trained
        if trained.control.busy():   # (shutdown would stop it)
            return False
        # Edit voice and Train a voice belong to the app's window, not to this tab
        windows = [p.dlg for p in (self.fx, self.ai_edit)
                   if p is not None and p._editor_built]
        if trained.wizard is not None and qt_valid(trained.wizard):
            windows.append(trained.wizard)
        return not any(d.isVisible() for d in (*windows, *self.findChildren(QDialog)))

    def shutdown(self):
        """Closing the app, or the tab switched off in Settings > Tabs. A download or
        install still running finishes quietly (busy.emit) or, a translation, stops."""
        self._meter_timer.stop()
        if getattr(self, "recordings", None) is not None:
            self.recordings.shutdown()
        self.speech.installs.shutdown()
        self.ai.shutdown()
        self.controller.shutdown(wait=quitclock.quitting())
        self.backdrop.close()
        if self._own_chain:
            self.engine.voice_chain = None
        else:   # the window's: Clean mic goes on cleaning, the voices are gone
            self.chain.voices_off()
