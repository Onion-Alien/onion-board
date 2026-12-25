"""The Languages card's text-to-speech: saying a typed line, saving it as a sound, the
computer voices and their settings. Mixed into SpeechPanel (speechpanel.py)."""
from __future__ import annotations

import logging
import html
import threading
import time
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QDialog, QToolButton, QWidget)

from soundboard.core.community import achievements
from soundboard.core import langnames
from soundboard.core.reports import usage
from soundboard.speech.voices import customvoices, tts
from soundboard.ui.kit import busy
from soundboard.features.voice.speech import saybig, sayhistory
from soundboard.ui.kit.widgets import widget_at
from soundboard.core.diagnostics import errors
from soundboard.i18n import _, ngettext

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    class _Panel(QWidget):
        # what SpeechPanel itself provides, for the type checker only
        def __getattr__(self, name: str) -> Any: ...
else:
    _Panel = object

SAY_CLIP_MAX = 5000   # characters of copied text said at once (a whole page is minutes)
READER_MAX = 18       # characters of the voice's name on the Say bar's Read by


def short_name(name: str) -> str:
    """A voice's name cut to fit the Say bar (the tooltip has all of it)."""
    return name if len(name) <= READER_MAX else name[:READER_MAX - 1].rstrip() + "…"


class SpeechSay(_Panel):
    """SpeechPanel's text to speech."""

    # ---- text to speech
    def _warm_for_a_line(self, *_):
        """A line is being typed (or the live voice starts): start Windows speech now,
        not when the line is said. With the voice list remembered from the last run it
        isn't running yet, and starting it takes ~2 s."""
        t = self.ctl.tts
        if (self._warming or getattr(t, "running", True)
                or self.ctl.speaker.voice.startswith(customvoices.PREFIX)):
            return
        self._warming = True

        def work():
            try:
                busy.emit(self._voices, t.warm_up(), t.error)
            finally:
                self._warming = False
        threading.Thread(target=work, name="tts-warmup", daemon=True).start()

    def _remember_voices(self):
        """Keep the list the speech helper gave (with the Windows voices it was for) in
        the settings, so the next launch needn't start the helper to list them."""
        listed = getattr(self.ctl.tts, "listed", None)
        if not listed or not self._voice_fp:
            return
        names, langs = listed
        entry = tts.remember_voices(names, langs, self._voice_fp)
        if self.s.get(tts.VOICE_CACHE) != entry:
            self.s[tts.VOICE_CACHE] = entry
            self.changed.emit(dict(self.s))

    def _say(self):
        text = self.ed.text().strip()
        if not text:   # as Save as sound says it: the box is where the line goes
            busy.flash(self.b_say, _("Type a line first"), 1600)
            self.ed.setFocus()
            return
        self.say_line(text)
        self.ed.clear()

    def say_line(self, text: str, src: str = "typed", remember: bool = True):
        """Speak `text` (the Say button, the long-text box, a hotkey, or the control
        API's /api/say; `src` says which, for the history). While a language is on
        and talking, it's said in that language and its voice, as what you say out
        loud is. A line said again from the history (`remember` False) is already
        in it, so it gets no second row."""
        usage.used("text-to-speech")   # the name only (usage.py)
        if (self.translating() is None
                and str(self.cb_voice.currentData() or "").startswith("pockettts:")):
            achievements.bump("clip_lines")   # read in a clip's voice (Pocket TTS)
        if self.translating() is None or not self.ctl.say_translated(text):
            self.ctl.say(text)
        self._log_said(text)
        self._last_said = text
        self._recall = -1
        if not remember:
            return
        sayhistory.add_line(self.history, text, src)
        self.s[sayhistory.HISTORY_KEY] = list(self.history)
        self.changed.emit(dict(self.s))
        pop = self._history_pop
        if pop is not None and pop.isVisible():
            pop.show_lines(self.history)

    def say_clipboard(self, src: str = "clipboard") -> str:
        """Say what's on the clipboard (the "Say what I copied" hotkey, /api/say?
        clipboard=1). Long text is said a line at a time. "" when there's no text."""
        lines = saybig.lines_of(QGuiApplication.clipboard().text()[:SAY_CLIP_MAX])
        for ln in lines:
            self.say_line(ln, src)
        return "\n".join(lines)

    def say_again(self, src: str = "api") -> str:
        """The last line said, said again ("" when nothing was). A line said again from
        the history adds no row, so the newest row is only the answer when nothing's
        been said yet in this run."""
        if not self.history:
            return ""
        text = self._last_said or self.history[-1]["text"]
        self.say_line(text, src, remember=False)
        return text

    # ---- the history, the long-text box and the quick box
    def open_history(self):
        if self._history_pop is None:
            self._history_pop = sayhistory.SayHistoryPopup(self.window(), sayhistory.Actions(
                say=self._say_again_from_history, edit=self._edit_line, copy=self._copy_line,
                save=self._save_line, clear=self._clear_history))
        self._history_pop.open_at(self.ed, self.history)

    def open_big(self):
        if self._big_pop is None:
            self._big_pop = saybig.SayBigPopup(self.window(), self.say_line,
                                               self.ctl.stop_speaking)
        self._big_pop.open_at(self.ed, self.ed.text().strip())
        self.ed.clear()

    def open_quick(self):
        """The Quick-type box hotkey: a small box on top of whatever's in front."""
        if self._quick is None:
            from soundboard.control.hotkeys import winkeys
            self._quick = saybig.QuickSayBox(lambda t: self.say_line(t, "quick"),
                                             winkeys.to_front, winkeys.front_window)
        self._quick.pop()

    def _say_again_from_history(self, text: str):
        self.say_line(text, remember=False)

    def _edit_line(self, text: str):
        self.ed.setText(text)
        self.ed.setFocus()

    def _copy_line(self, text: str):
        QGuiApplication.clipboard().setText(text)

    def _clear_history(self):
        self.history.clear()
        self.s[sayhistory.HISTORY_KEY] = []
        self.changed.emit(dict(self.s))

    def _recall_line(self, step: int) -> bool:
        """Up / Down in the bar's box: the lines said before, as in a chat box. Down
        past the newest gives an empty box. False when there's nothing to go to."""
        if not self.history:
            return False
        n = len(self.history)
        i = (n if self._recall < 0 else self._recall) - step
        if i >= n:
            self._recall = -1
            self.ed.clear()
            return True
        i = max(0, i)
        self._recall = i
        self.ed.setText(self.history[i]["text"])
        return True

    def reader_name(self) -> str:
        """The computer voice reading typed lines, as the voice list names it."""
        if self.cb_voice.isEnabled() or self.cb_voice.currentData():
            return self.cb_voice.currentText()
        return _("Windows default")   # (still loading, or speech isn't working)

    def show_reader(self, *_a):
        """The Say bar's Read by names the voice picked now."""
        name = self.reader_name()
        b = self.b_reader
        b.setAccessibleName(_("Read by: {voice}", voice=name))
        b.setToolTip(_("{voice} reads what you type (an AI voice or the voice changer, "
                       "when one is on, changes it too). Click to pick another voice.",
                       voice=name))
        self._reader_texts = (_("Read by: {voice}", voice=short_name(name)),
                              short_name(name), "")
        self._fit_say_bar()

    def _fit_say_bar(self):
        """Narrower and narrower, the box beside them keeping room for "Type here":
        Read by loses its words, then its name (its icon stays: the tooltip says the
        rest), then Save as sound shows just its +, so the box isn't cut to its first
        letters."""
        b, ed, r = self.b_keep, self.ed, self.b_reader
        lay = self.say_bar.layout()
        if lay is None:
            return
        word = _("Save as sound")
        texts = getattr(self, "_reader_texts", ("", "", ""))
        m = lay.contentsMargins()
        gaps = lay.spacing() * max(lay.count() - 1, 0)
        need = ed.fontMetrics().horizontalAdvance(_("Type here")) + 64
        # ...and the box's own icons at its end (history, long text)
        need += sum(t.sizeHint().width() for t in ed.findChildren(QToolButton))
        # their floor is their icon alone: with their words they held the whole tab
        # wider than the window could go, so this never got the narrower width to fit
        # to (and while another tab shows, this bar isn't fitted: Save as sound's words
        # held the window off the mini size there)
        hint_b = self._hints_for(b)
        hint_r = self._hints_for(r)
        for btn, hint in ((r, hint_r), (b, hint_b)):
            floor = hint("")
            if btn.minimumWidth() != floor:
                btn.setMinimumWidth(floor)
        # the other buttons' widths, once (Say, Stop: their text doesn't change here)
        rest = sum(w.sizeHint().width()
                   for w in (widget_at(lay, i) for i in range(lay.count()))
                   if w is not None and w not in (ed, b, r) and not w.isHidden())
        room = self.say_bar.width() - m.left() - m.right() - rest - gaps
        steps = [(word, t) for t in texts] + [("", texts[-1])]
        want = steps[-1]
        for keep, read in steps:
            others = ((0 if b.isHidden() else hint_b(keep))
                      + (0 if r.isHidden() else hint_r(read)))
            if room - others >= need:
                want = (keep, read)
                break
        if (b.text(), r.text()) != want:   # changed only when it must (no resize loop)
            b.setText(want[0])
            r.setText(want[1])

    def _hints_for(self, btn):
        """A button's width for a text, without setting it: each text is measured once
        (its text set, then put back), so a fit that changes nothing sets no text. A
        set text asks the bar for a new layout pass, which fitted it again: measuring
        by setting texts every time kept it running on every pass of the event loop.
        The widths are forgotten when the shown text's own width changes (a new theme,
        font or size)."""
        caches = self.__dict__.setdefault("_say_hints", {})
        held = btn.text()
        now = btn.sizeHint().width()
        cache = caches.setdefault(id(btn), {})
        if cache.get(held) != now:
            cache.clear()
            cache[held] = now

        def hint(text: str) -> int:
            if text not in cache:
                btn.setText(text)
                cache[text] = btn.sizeHint().width()
                btn.setText(held)
            return cache[text]
        return hint

    def _save_line(self, text: str = ""):
        """Save as sound: `text` (a history row's), else the typed line, else the last
        one said, spoken into a pad."""
        text = text or self.ed.text().strip() or self._last_said
        if not text:
            busy.flash(self.b_keep, _("Type a line first"), 1600)
            return
        busy.set_busy(self.b_keep, True)
        name = " ".join(text.split())[:40]

        def work():
            try:
                data, err = self.ctl.render_line(text), ""
            except Exception as e:  # noqa: BLE001 - said under the bar
                data, err = None, errors.plain(e)
            busy.emit(self._line_saved, data, name, err)
        threading.Thread(target=work, name="tts-save", daemon=True).start()

    def _line_done(self, data, name: str, err: str):
        if data is None:
            self.clip_done(err)
            return
        self.clip_ready.emit(data, name)   # the window saves it, and says so (clip_done)

    def clip_done(self, error: str, _sound=None):
        """The line is a sound now, or couldn't be made or saved as one."""
        busy.set_busy(self.b_keep, False)
        if error:
            self._tts_error(_("Couldn't save that line: {error}", error=error))
        else:
            busy.flash(self.b_keep, _("✓ Added to Sounds"), 1800)

    def _log_said(self, text: str):
        self.said_log.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")
        bar_ = self.said_log.verticalScrollBar()
        bar_.setValue(bar_.maximum())

    def _fill_voices(self, voices: list, error: str, quiet: bool = False):
        self.cb_voice.blockSignals(True)
        self.cb_voice.clear()
        self.cb_voice.addItem(_("Windows default"), "")
        for name in voices:   # custom, clip and language voices only, never Windows' own
            if name.startswith(customvoices.NOT_WINDOWS):
                self.cb_voice.addItem(customvoices.label(name), name)
        found = self.cb_voice.findData(self.s["voice"])
        self._voice_standin = found < 0
        self.cb_voice.setCurrentIndex(max(0, found))
        self.cb_voice.setEnabled(bool(voices))
        self.cb_voice.blockSignals(False)
        self.show_reader()
        # speak in the voice the list shows: a saved voice that's been uninstalled
        # shows as "Windows default", and asking for it would fail every line
        self.ctl.speaker.voice = self.cb_voice.currentData() or ""
        if not error:
            self._remember_voices()
        m = self._lang()
        voice = self._voice_for(m) if m is not None else ""
        self.installs.voices_loaded(len(voices), error, m is None or bool(voice))
        if self.ctl.live and m is not None and voice and self.ctl.live_voice != voice:
            # talking already: switch to the new voice now, no restart needed
            self.ctl.live_voice = voice
            short = customvoices.label(voice)
            self.livevoice.lbl_state.setText(_("✓ {language} voice found: {voice} speaks from the "
                                               "next line on.", language=langnames.of(m),
                                               voice=short))
        self._refresh_translation()
        problems = getattr(self.ctl.tts, "problems", [])
        custom = getattr(self.ctl.tts, "custom", {})
        servers = [v for v in custom.values() if v.url]
        self.servers.set_servers(servers, self.cb_voice.currentData() or "")
        others = len(custom) - len(servers)   # the servers have their own rows
        self.lbl_custom.setText("\n".join(f"⚠ {p}" for p in problems) if problems else
                                ngettext("{n} custom voice loaded.", "{n} custom voices loaded.",
                                         others) if others else "")
        self.lbl_custom.setVisible(bool(self.lbl_custom.text()))
        if error and not quiet:
            self._tts_error(_("Text-to-speech isn't available: {error}",
                              error=errors.plain(error)))
        self.lang_changed.emit()   # the AI voices' Languages cards follow the voices
        self.tell_if_waiting()

    def show_custom_voices(self):
        """Open custom voices (VoicePanel's dialog, from AI voices)."""
        self.custom_wanted.emit()

    def _add_voice_server(self):
        """Add a voice server: its voices, found and ticked (voiceaddserver), each saved
        as a .json in the voices folder, so each is a card on AI voices."""
        from soundboard.features.voice.addons.voiceaddserver import AddServerDialog
        dlg = AddServerDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved:
            busy.toast(self, _("✓ Added: loading the voices…"), "ok")
            self.installs._recheck_voices_asked()

    def _tts_error(self, msg: str):
        busy.toast(self, html.escape(msg), "error")

    def _voice_picked(self, *_):
        self._voice_standin = False   # the user chose this one
        self._settings_edited()
        self.servers.sync(self.cb_voice.currentData() or "")

    def _server_switched(self, voice: str, on: bool):
        """A voice server's switch: on, it's the computer voice; off, Windows' is."""
        i = self.cb_voice.findData(voice if on else "")
        if i < 0 or i == self.cb_voice.currentIndex():
            self.servers.sync(self.cb_voice.currentData() or "")
            return
        self.cb_voice.setCurrentIndex(i)   # saves it, and the other switches go off

    def _remove_server(self, cv):
        """Remove: the .json goes now, Undo puts it back (DESIGN: no "Are you sure?")."""
        path = cv.file or customvoices.server_path(cv.name)
        try:
            kept = path.read_bytes()
            path.unlink()
        except OSError as e:
            log.warning("custom voice %s not removed: %s", cv.id, e)
            self._tts_error(_("Couldn't remove it: {error}", error=errors.plain(e)))
            return
        was_on = self.cb_voice.currentData() == cv.id
        log.info("custom voice %s removed (was on: %s)", cv.id, was_on)

        def undo():
            log.info("custom voice %s: remove undone", cv.id)
            try:
                path.write_bytes(kept)
            except OSError as e:
                log.warning("custom voice %s not put back: %s", cv.id, e)
                self._tts_error(_("Couldn't put it back: {error}", error=errors.plain(e)))
                return
            if was_on:
                self.s["voice"] = cv.id   # picked again once it's loaded
            self.installs._recheck_voices_asked()
        if was_on:
            self.cb_voice.setCurrentIndex(0)   # Windows' voice speaks from now on
        busy.toast(self, _("Removed “{name}”", name=html.escape(cv.name)), "ok",
                   action=(_("Undo"), undo))
        self.installs._recheck_voices_asked()

    def _settings_edited(self, *_):
        if not self._voice_standin:
            self.s["voice"] = self.cb_voice.currentData() or ""
            self.ctl.speaker.voice = self.s["voice"]
        self.s.update(rate=self.sl_rate.value(),
                      model=self.cb_model.currentData(),
                      spoken=self.ed_lang.text().strip().lower(),
                      mute_real_voice=self.chk_mute.isChecked(),
                      voice_fx=self.chk_fx.isChecked(),
                      # Don't translate keeps the last language (older versions show
                      # it picked, switched off)
                      translate=self.cb_lang.currentData() or self.s["translate"],
                      translate_on=bool(self.cb_lang.currentData()))
        self.ctl.speaker.rate = self.s["rate"]
        self.ctl.set_mute_real_voice(self.s["mute_real_voice"])
        if self.ctl.live and not self.livevoice.bg_for:
            self.ctl.set_replace(self.s["mute_real_voice"])
        self.ctl.voice_fx = self.s["voice_fx"]
        self.changed.emit(dict(self.s))
