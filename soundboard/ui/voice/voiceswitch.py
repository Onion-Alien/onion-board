"""The Voice tab's on / off: the voice changer, AI voice and computer voice switched one
at a time or all together (with Undo), and the voice that's on saying the translated
lines. Mixed into VoicePanel (voicepanel.py)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import html

from PySide6.QtWidgets import QWidget

from soundboard.core import langnames, usage
from soundboard import voicefx
from soundboard.speech import spoken
from soundboard.speech import aivoice
from soundboard.speech import aivoicelist as avl
from soundboard.ui.kit import busy, modalframe
from soundboard.ui.voice import aivoicefx
from soundboard.ui.voice.aivoicecards import voice_icon
from soundboard.ui.voice.voicefxpanel import CUSTOM, DLG_ART
from soundboard.i18n import _, ngettext
from soundboard.ui.voice.voicecards import ORDER

if TYPE_CHECKING:
    class _Panel(QWidget):
        # what VoicePanel itself provides, for the type checker only
        def __getattr__(self, name: str) -> Any: ...
else:
    _Panel = object


class VoiceSwitch(_Panel):
    """VoicePanel's voices on and off."""

    def _fx_changed(self, spec: dict):
        if self.chain.errors:              # give a bypassed effect another go after an edit
            self.chain.errors.clear()      # (configure rebuilds; clear_errors() would twice)
        self.chain.configure(self.fx.chain_spec())
        self._update_backdrop(spec)
        self._ai_effects_text()
        self.fx.show_errors({})
        self.fx_changed.emit(spec)
        self._emit_active()

    def _test_voice(self, panel, on: bool):
        """Edit voice's Test voice: your changed voice in your headphones, your mic silent
        for others. No mic or no headphones to do it with: says so, and it stays off."""
        e = self.engine
        if on and (e.mic_stream is None or e.mon_stream is None):
            busy.toast(panel._parent(), html.escape(
                _("To test a voice, pick your mic and your headphones first.")), "warn")
            panel.btn_test.setChecked(False)
            return
        ai_test = panel is self.ai_edit
        if ai_test and on and not self._ai_can_test():
            panel.btn_test.setChecked(False)
            return
        if ai_test and not on:
            self._end_ai_test()      # the AI voice stopped before your mic can go out again
        e.voice_test = on
        if ai_test and on:
            self._begin_ai_test()    # your mic silent for others first

    def _ai_can_test(self) -> bool:
        """An AI voice can't start yet (still to download): says why, and no test."""
        ai = self.ai
        if ai.is_on() or ai.b_start.isEnabled():
            return True
        why = ai.b_start.toolTip()
        if why:
            busy.toast(self.ai_edit._parent(), html.escape(why), "warn")
        return False

    def _begin_ai_test(self):
        """Test voice on an AI voice that's off: it runs for the test, like the voice
        changer's test runs the voice on screen. Its switch still says off."""
        ai = self.ai
        if not ai.is_on():
            self._ai_test_off = True
            self._ai_test_paused = "ai" in self._back
            ai.use(self.ai_edit.voice_id)
        self._show_ai_power()

    def _end_ai_test(self):
        off, self._ai_test_off = self._ai_test_off, False
        paused, self._ai_test_paused = self._ai_test_paused, False
        if off:
            self.ai.stop()
            if paused:   # paused from its bar before the test: paused again
                self._back = [k for k in ORDER if k == "ai" or k in self._back]
                self._update_heads()
        self._show_ai_power()

    def _ai_power(self, on: bool):
        """The switch in an AI voice's Edit voice. During a test it says what stays
        once the test ends, and the voice keeps running until then."""
        ed = self.ai_edit
        if ed is None:
            return
        if ed.btn_test.isChecked():
            self._ai_test_off = not on
        elif on:
            self.ai.use(ed.voice_id)
        else:
            self.ai.stop()
        self._show_ai_power()

    def _show_ai_power(self):
        ed, ai = self.ai_edit, self.ai
        if ed is None:
            return
        ed.set_ai_on(ai.is_on() and not self._ai_test_off)
        ed.dlg_power.setEnabled(ai.is_on() or ai.b_start.isEnabled())
        ed.dlg_power.setToolTip(ai.b_start.toolTip())

    def stop_voice_test(self) -> bool:
        """Test voice off (the mic squealed through the speakers, or Stop all). True if
        it was on."""
        found = False
        for panel in (self.fx, self.ai_edit):
            if panel is not None and panel.btn_test.isChecked():
                panel.btn_test.setChecked(False)
                found = True
        return found

    def _update_backdrop(self, spec: dict):
        """Have the Background's loops made for these settings (a worker reads the board
        sounds from disk and renders them; nothing when it's off). They play on the AI
        voice too, with the voice changer off."""
        on = (spec.get("enabled") or self.ai.is_on()
              or getattr(self, "_reader", "") == "read")
        cfg = (spec.get("effects") or {}).get("backdrop") if on else None
        if cfg and cfg.get("on") and cfg.get("sounds"):
            metas = {m.id: m for m in self.board_sounds()}   # read here, on the UI thread
        else:
            metas = {}

        def load(sid: str):
            from soundboard.sounds import library
            m = metas.get(sid)
            return library.load_sound(m) if m is not None else None
        self.backdrop.update(cfg, load)

    def _ai_effects_text(self):
        """The other bars' Effects say what the voice changer's does (one list)."""
        text = self.fx.btn_effects.accessibleName() or _("Effects")
        for bar in (self.ai,):
            b = bar.btn_effects
            if b.text() != text:
                b.setText(text)
                b.setAccessibleName(text)
                bar._fit_picked()

    def board_changed(self):
        """Sounds were added, renamed or deleted: the Background's names and loops again."""
        if getattr(self.fx, "_editor_built", True):
            refresh = getattr(self.fx.rows.get("backdrop"), "refresh_names", None)
            if refresh is not None:
                refresh()
        self._update_backdrop(self.fx.spec())

    def _clean_changed(self, s: dict):
        self.speech.s["clean"] = s         # kept with the speech settings
        self.speech_changed.emit(dict(self.speech.s))
        self._show_clean_bar()             # (its preset's name)

    def _clean_live(self, on: bool):
        if on:                             # on again, from its card: no longer paused
            self._clean_paused = False
        self._update_heads()

    def _ai_changed(self, s: dict):
        if s.get("voice") != self._ai_voice:   # another AI voice: as with the voice changer's
            self._ai_voice = s.get("voice")
            self.fx.reset_effects()
        self.speech.s["ai"] = s            # kept with the speech settings
        self.speech_changed.emit(dict(self.speech.s))
        self._clean_with_voice()           # (another AI voice picked while it's on)
        self._apply_ai_fx()                # (another AI voice: its own effects)

    def _edit_ai_voice(self):
        """An AI voice's Edit voice (its bar, its card's right-click): the voice changer's
        Edit voice window on that AI voice's own effects and its pitch."""
        usage.used("voice-tweak")
        if self.ai_edit is None:
            ed = self.ai_edit = aivoicefx.AiVoiceFx(self.ai, self.ai.pitch_box, self.fx.store)
            ed.effects_changed.connect(self._ai_fx_edited)
            ed.save_asked.connect(self._save_ai_voice)
            ed.picture_asked.connect(self.ai.change_picture)
            ed.test_asked.connect(lambda on, p=ed: self._test_voice(p, on))
            ed.power_asked.connect(self._ai_power)
            ed.set_folded(self.fx._folded_fx)
        self._bind_ai_edit()
        self.ai_edit.open_tweak()

    def _bind_ai_edit(self):
        ed, vo = self.ai_edit, self.ai._voice()
        if ed is None:
            return
        vid = str(vo.get("id") or "")
        ed.bind(vid, str(vo.get("name") or ""), voice_icon(vo, DLG_ART) if vo else None,
                self.ai_fx.get(vid, {}))
        ed.set_ai_latency(aivoice.LATENCY_S)
        self._show_ai_power()

    def _ai_pictured(self, vid: str):
        """One of your AI voices got another picture: Edit voice shows it too."""
        ed = self.ai_edit
        if ed is not None and ed.voice_id == vid:
            vo = self.ai._voice()
            ed.set_picture(voice_icon(vo, DLG_ART) if vo else None)

    def _save_ai_voice(self):
        """An AI voice's Save as a voice: one of your own AI voices (AI voices > Mine)
        made from it, with the effects it has now, picked straight away."""
        ed, vo = self.ai_edit, self.ai._voice()
        if ed is None or not vo:
            return
        if not self.ai.can_make() or not vo.get("mix"):
            busy.toast(ed._parent(), html.escape(
                _("This voice can't be saved as one of your own.")), "warn")
            return
        if self.ai.store.full():
            busy.toast(ed._parent(), html.escape(ngettext(
                "⚠ You have {n} voice of your own already: delete it to make another.",
                "⚠ You have {n} voices of your own already: delete one to make another.",
                avl.MAX_VOICES).removeprefix("⚠ ")), "warn")
            return
        name = avl.clean_name(modalframe.ask_text(
            ed._parent(), _("Save as a voice"), _("Name"),
            avl.clean_name(_("My {voice}", voice=str(vo.get("name") or ""))),
            max_len=avl.MAX_NAME) or "")
        if not name:
            return
        effects = aivoicefx.only_on(ed.spec()["effects"])
        kept = self.ai.save_copy(vo, name)
        if kept is None:
            busy.toast(ed._parent(), html.escape(_("Couldn't save that voice.")), "warn")
            return
        usage.used("voice-saved")
        if effects:
            self._ai_fx_edited(kept["id"], effects)
        self.ai.pick(kept["id"])   # Edit voice moves to it (_apply_ai_fx)
        ed.saved_as(kept["name"])

    def _ai_fx_edited(self, vid: str, effects: dict):
        if effects:
            self.ai_fx[vid] = effects
        else:
            self.ai_fx.pop(vid, None)
        self.speech.s["ai_fx"] = {v: dict(e) for v, e in self.ai_fx.items()}
        self.speech_changed.emit(dict(self.speech.s))
        self._apply_ai_fx()

    def _apply_ai_fx(self):
        """The picked AI voice's own effects on the mic (they run on its voice alone),
        and how many are on, on its bar's Edit voice."""
        vid = self.ai.current_voice()
        effects = self.ai_fx.get(vid, {})
        fx = self.chain.source_fx
        fx.errors.clear()   # (an edit gives a bypassed effect another go)
        fx.configure(aivoicefx.chain_spec(effects))
        ed = self.ai_edit
        if ed is not None and ed.voice_id != vid:
            self._ai_test_off = False   # picked on purpose: it stays on after a test
            self._bind_ai_edit()   # another voice picked while its window is open
        n = len(effects)   # (Pitch & voice too: an AI voice has none of its own)
        text = (ngettext("Edit voice  ·  {n} on", "Edit voice  ·  {n} on", n) if n
                else _("Edit voice"))
        b = self.ai.btn_tweak
        if b.text() != text:
            b.setText(text)
            b.setAccessibleName(text)
            self.ai._fit_picked()

    def _ai_live(self, on: bool):
        if on:                             # one replacement for your voice at a time
            self.speech.livevoice.b_live.setChecked(False)
        self._update_backdrop(self.fx.spec())   # the Background plays on it too
        self._emit_active()
        self._show_ai_power()

    def _speech_live(self, on: bool):
        if on:
            self.ai.stop()
        self.controller.on_top = on       # the Effects play on the computer voice's lines
        self._update_backdrop(self.fx.spec())

    def stop_all(self):
        """The window's Stop all: the typed line stops, Test voice ends and every voice
        goes off (the voice changer, the AI voice, the computer voice and translating).
        What was on is remembered: Voices ON brings it back, but their bars and On Air
        card lines go (card_paused_keys), not left paused."""
        self.controller.stop_speaking()
        self._stopping_all = True   # Clean mic stays on, even one a voice switched on
        try:
            self.stop_voice_test()   # first: an AI voice on only for the test isn't remembered
            self.set_voices(False)
            self.speech.stop_translating()   # a language picked but not ready yet goes too
        finally:
            self._stopping_all = False
        self._stopped = set(self._back)
        # set_voices already drew them as paused: again, without them
        self._update_heads()
        self.live_tabs_changed.emit()

    def on_keys(self) -> list[str]:
        """What's changing your mic now, in the bar's order: "fx", "ai", "lang"."""
        keys = []
        if self.fx.btn_power.isChecked():
            keys.append("fx")
        if self.ai.is_on():
            keys.append("ai")
        if spoken.heard() and self.speech.translating() is not None:   # else no Languages tab
            keys.append("lang")
        return keys

    def voices_on(self) -> bool:
        """The Voices switch's state: something here is changing your mic."""
        return bool(self.on_keys())

    def paused_keys(self) -> list[str]:
        """The voices turned off one at a time (a chip, a bar's pause, the On Air card) or
        by the switch, waiting to be turned back on: "fx", "ai", "lang"."""
        return list(self._back)

    def card_paused_keys(self) -> list[str]:
        """paused_keys() without the ones Stop all turned off: those the On Air card
        drops instead of keeping in red."""
        return [k for k in self._back if k not in self._stopped]

    def back_keys(self) -> list[str]:
        """What Voices ON would turn on: what it turned off, else the voice changer
        with the voice picked on it (none after Reset: the voice changer is empty, or
        after its chip's ✕)."""
        return list(self._back) or ([] if self.fx.is_blank() or self._fx_forgot
                                    else ["fx"])

    def set_voices(self, on: bool):
        """The Voices switch. Off: every voice goes off, remembered with the grey ones
        already waiting. On: exactly those come back (nothing remembered: the voice
        changer with its picked voice)."""
        self._stopped = set()   # (stop_all sets it again after this)
        self._switching = True
        try:
            if not on:
                self.fx.cancel_wait()    # a voice still downloading stays off too
                keys = self.on_keys()
                if keys:                 # already all off: keep what's remembered
                    # the grey ones stay too (they were shown as coming back)
                    self._back = [k for k in ORDER if k in keys or k in self._back]
                    if "lang" in keys:
                        self._back_lang = self.speech.cb_lang.currentData() or ""
                # the language first: with the voice changer gone first, the language's
                # own voice took over for a moment and kept a (paused) bar
                for k in reversed(keys):
                    self.stop_one(k)
            elif not self.voices_on():
                keys = self.back_keys()
                self._back = []
                for k in keys:
                    self._turn_on(k)
        finally:
            self._switching = False
        self._update_heads()

    def toggle_voices(self) -> bool:
        """The Voices hotkey: flips the switch. True when voices are on now."""
        self.set_voices(not self.voices_on())
        return self.voices_on()

    def _master_flipped(self, on: bool):
        usage.used("voices-master")
        self.set_voices(on)

    def _turn_on(self, key: str):
        if key == "fx":
            self.fx.btn_power.setChecked(True)   # its toggled handler applies it
        elif key == "ai":
            self.ai.b_start.setChecked(True)
        elif key == "lang" and self._back_lang:
            i = self.speech.cb_lang.findData(self._back_lang)
            if i > 0:                    # (its language may have been removed since)
                self.speech.cb_lang.setCurrentIndex(i)

    def toggle_one(self, key: str):
        """A status bar chip clicked: that one goes off (remembered, its chip stays
        grey), or a grey one comes back on."""
        usage.used("voice-chip-toggle")
        if key == "clean":   # not a voice: Voices ON leaves it alone. Its bar's pause: off,
            on = not self.clean.is_on()   # the bar kept, dimmed, to turn it back on
            self._clean_paused = not on
            self.clean.set_on(on)
            self._update_heads()
            return
        before = self.on_keys()
        self._stopped.discard(key)   # paused by hand now: its line comes back, in red
        self._switching = True
        try:
            if key in before:
                if key == "lang":
                    self._back_lang = self.speech.cb_lang.currentData() or ""
                self._back = [k for k in ORDER if k == key or k in self._back]
                self.stop_one(key)
            else:
                self._back = [k for k in self._back if k != key]
                self._turn_on(key)
                # one replacement for your voice at a time: the one it pushed off goes grey
                pushed = [k for k in before if k not in self.on_keys()]
                self._back = [k for k in ORDER if k in self._back or k in pushed]
        finally:
            self._switching = False
        self._update_heads()

    def forget_one(self, key: str):
        """A chip's ✕: that one goes off, and Voices ON won't bring it back."""
        if key == "clean":
            self._clean_paused = False   # (its bar goes too)
            self.clean.set_on(False)
        # (else its chip came straight back as the voice ON turns on: a dead ✕)
        self._fx_forgot = self._fx_forgot or key == "fx"
        self._back = [k for k in self._back if k != key]
        if key in self.on_keys():
            self.stop_one(key)
        if key == "lang":   # paused, its own voice was kept as the reader: its bar stayed up
            self._sync_translate()
        self._update_heads()

    def clean_paused(self) -> bool:
        """Clean mic paused (its bar's pause, or its On Air card line): its bar stays,
        dimmed, to turn it back on."""
        return self._clean_paused and not self.clean.is_on()

    def reset_voices(self):
        """The bar's Reset: a fresh start. Every voice goes off and is forgotten (Voices
        ON won't bring any back) and the voice changer's effects are cleared; Undo puts
        it all back."""
        was = {"on": self.on_keys(), "back": list(self._back), "back_lang": self._back_lang,
               "lang": self.speech.cb_lang.currentData() or "", "fx": self.fx.snapshot(),
               "clean_by_voice": self.clean.by_voice()}
        self._switching = True
        try:
            self.controller.stop_speaking()
            for k in was["on"]:
                self.stop_one(k)
            self.speech.stop_translating()
            self._back, self._back_lang = [], ""
            self.fx.clear_mix()
        finally:
            self._switching = False
        self._update_heads()
        self.reset_undo.show_for(_("Voices reset"), lambda: self._unreset(was))

    def _unreset(self, was: dict):
        self._voices_seen = None         # Undo puts back, it picks nothing: Clean mic stays
        self._switching = True
        try:
            self.fx.restore(was["fx"])
            for k in was["on"]:
                if k == "lang":
                    self._back_lang = was["lang"]
                if k != "fx":            # restore() turned the voice changer back on
                    self._turn_on(k)
            self._back, self._back_lang = was["back"], was["back_lang"]
        finally:
            self._switching = False
            self._voices_seen = self._voices_now()
        if was["clean_by_voice"] and self._voices_seen:   # it went off with them: back too
            self.clean.set_on(True, by_voice=True)
        self._update_heads()

    def stop_one(self, key: str):
        """Just that one goes off, the others stay on."""
        if key == "fx":
            self.fx.btn_power.setChecked(False)   # its toggled handler applies it
        elif key == "ai":
            self.ai.stop()
        elif key == "lang":
            self.speech.stop_translating()

    def is_active(self) -> bool:
        """Something here is changing what others hear from your mic (a language on by
        itself too: its voice speaks for you)."""
        return (self.fx.btn_power.isChecked() or self.ai.is_on()
                or self.speech.translating() is not None)

    def _emit_active(self):
        self._sync_translate()
        self._update_heads()
        # only when it flips: every slider step lands here, and each send redraws the tab
        on = self.is_active()
        if on != self._active:
            self._active = on
            self.active_changed.emit(on)
            self._refresh_problem(activating=on)
        self._clean_with_voice()

    def _voices_now(self) -> dict:
        """The voices changing your mic, each with the one picked: {"fx": the voice
        changer's voice, "ai": the AI voice's id, "lang": the language spoken in}."""
        now = {}
        if self.fx.btn_power.isChecked():
            now["fx"] = self.fx.preset
        if self.ai.is_on():
            now["ai"] = self.ai.s.get("voice", "")
        m = self.speech.translating()
        if m is not None:
            now["lang"] = m.language
        return now

    def _clean_with_voice(self):
        """A voice turned on, or another one picked, whatever did it (its card, a hotkey,
        the tray, the remote control, Voices ON): Clean mic goes on with it (at its own
        strength), unless Settings says not to. Every voice off again: Clean mic goes
        off too, but only when it was a voice that switched it on (not by Stop all);
        switched on or off by hand, it's yours and stays as it is. Editing your own mix
        picks no voice."""
        seen = self._voices_seen
        if seen is None:
            return
        now = self._voices_now()
        self._voices_seen = now
        picked = any(k not in seen or (v != seen[k] and v != CUSTOM) for k, v in now.items())
        if picked and self.clean_with_voice():
            self.clean.set_on(True, by_voice=True)
        elif seen and not now and self.clean.by_voice() and not self._stopping_all:
            self.clean.set_on(False)

    # ---- Speak in: the voice that's on says the translated lines
    def _sync_translate(self):
        sp = self.speech
        lv = sp.livevoice
        m = sp.translating()
        fg = lv.b_live.isChecked()   # text-to-speech's own Start translates by itself
        who = ""
        if m is not None and not fg:
            if self.ai.is_on():
                who = "ai"
            elif self.fx.btn_power.isChecked():
                who = "fx"
            else:
                who = "read"           # nobody else: the language's own voice says it
        if who:
            self._reader = who      # (kept while it's paused: its bar stays, dimmed)
        elif m is None and "lang" not in self._back:
            self._reader = ""
        self.controller.on_top = who == "read"   # the Effects play on its lines
        self.ai_controller.set_dub(who == "ai")
        sp.ctl.dub = self.ai_controller if who == "ai" else None   # (typed in live.py)
        sp.ctl.fx_always = who == "fx"
        if who and not lv.bg_for:
            lv._bg_note("")               # "turn on a voice": one is on now
        lv.translate_for(who)
        if not lv.bg_for and not lv._bg_warning:
            lv._bg_note("")               # Said by says who speaks
        fx = self.fx.preset
        if self.ai.is_on():
            on = ("ai", self.ai.voice_title())
        elif self.fx.btn_power.isChecked():
            on = ("fx", _("My own mix") if fx == CUSTOM else voicefx.shown(fx))
        else:
            on = ("", "")
        sp.said_by(*on)
        self.ai.set_language_voices(self._language_voices(),
                                    m.language if who in ("read", "fx") and m else "")

    def _language_voices(self) -> list[dict]:
        """The downloaded languages' voices, as cards for the AI voices' Languages;
        none while the AI voices add-on can't read them (missing or too old)."""
        if self.speech.voices_need:
            return []
        langs = getattr(self.speech.ctl.tts, "languages", {})
        return [{"id": vid, "name": langnames.name(code, code), "language": code,
                 "about": _("{voice} reads your words in {language}. Pick it to speak "
                            "{language}.", voice=name.split(" (")[0],
                            language=langnames.name(code, code))}
                for vid, (_f, code, name) in sorted(langs.items(),
                                                    key=lambda kv: langnames.name(kv[1][1]))]
