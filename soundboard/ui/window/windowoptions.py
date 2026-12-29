"""The main window's settings changes: set_option and saving, the light voice switch, the
EQ, pad width, single click, and the master switch (set_sending)."""
from __future__ import annotations

import html
import logging

from engine.dsp import voicefx
from soundboard.core.diagnostics import errors
from soundboard.sounds import saving
from soundboard.ui.rail import sidebar
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.widgets import Pad
from soundboard.i18n import _

from soundboard.ui.window.windowparts import WindowParts
log = logging.getLogger("soundboard.ui.window.mainwindow")

QUIET_SAVE_MS = 10_000   # _save_quietly: where you were, saved at most this late
SAVE_AGAIN_MS = 5_000    # a save that failed is tried again this much later (_on_saved)
SAVE_TRIES = 3           # ...and shown once this many in a row failed
# set_option's log line: a slider sends many (debug run only); a proxy can hold a
# password and bridges are private: only that it changed
_SLIDERS = frozenset({"sound_vol", "mic_vol", "mon_vol", "obs_vol", "playing_background_opacity"})
_PRIVATE = frozenset({"net_proxy", "tor_bridges"})


def _log_option(attr: str, old, v, quiet: bool) -> None:
    say = log.debug if quiet or attr in _SLIDERS else log.info
    plain = isinstance(v, (bool, int, float, str, type(None))) and len(repr(v)) <= 80
    if plain and attr not in _PRIVATE:
        say("setting %s: %r -> %r", attr, old, v)
    else:   # a whole dict or list (speech, data...), or private: only that it changed
        say("setting %s changed", attr)


def _not_saved() -> str:
    return _("Couldn't save your settings, see the log in %APPDATA%\\OnionBoard.")


def _why_not_saved() -> str:
    """Why the last save failed, in plain words ("The disk is full."), or ""."""
    return errors.known(saving.last_error) if saving.last_error is not None else ""


class WindowOptions(WindowParts):
    """MainWindow's option setters and saving (a mixin)."""

    def on_eq(self, gains, enabled, target, preset):
        c = self.cfg
        c.eq_enabled, c.eq_target, c.eq_preset, c.eq_gains = enabled, target, preset, list(gains)
        self.engine.eq_target = target
        self.engine.eq_gains = list(gains) if enabled else None
        self._save_later()

    # ------------------------------------------------------------------ settings
    def set_option(self, attr: str, v, quiet: bool = False):
        """Change one config value (mirrored onto the engine when it has the same
        attribute) and save shortly after. The small public surface the Settings
        window and dialogs use. `quiet`: only where you were (the open tab), saved
        with the next save or QUIET_SAVE_MS after (_save_quietly)."""
        old = getattr(self.cfg, attr, None)
        setattr(self.cfg, attr, v)
        if old != v:
            _log_option(attr, old, v, quiet)
        if attr in ("playing_background", "playing_background_opacity"):
            self.transctl._update_playing_background(self.engine.playing())
        if hasattr(self.engine, attr):
            setattr(self.engine, attr, v)
        if attr == "organize_by_source":   # where new sounds' files go
            from soundboard.sounds.soundfiles import files
            files.ORGANIZE_BY_SOURCE = bool(v)
        if attr == "data" and old != v:   # Low data mode off: FFmpeg may be got now
            self.ffctl.data_changed()
        if attr == "own_folders":
            from soundboard.sounds.soundfiles import files
            files.OWN_FOLDERS = set(v)
        if quiet:
            self._save_quietly()
        else:
            self._save_later()

    def _clean_mic_changed(self, s: dict):
        """Clean mic's settings, kept with the speech settings (as before it left the
        Voice tab, so older versions find them where they look)."""
        speech = self.cfg.speech if isinstance(self.cfg.speech, dict) else {}
        self.set_option("speech", {**speech, "clean": dict(s)})

    def _speech_changed(self, s: dict):
        """The Voice tab's speech settings: Clean mic's are the window's own (its copy
        there is from when the tab was made)."""
        self.set_option("speech", {**s, "clean": dict(self.clean_mic.s)})

    def light_voice_on(self) -> bool:
        """Use less CPU for the voice features: the switch's choice, or lite mode's."""
        c = self.cfg.light_voice
        return c == "on" or (c == "auto" and self.cfg.lite_mode)

    def apply_light_voice(self):
        """The effects (next mic block) and the Voice tab's switch follow
        light_voice_on(); the speech helpers take it at their next start."""
        on = self.light_voice_on()
        voicefx.set_light(on)
        v = getattr(self, "voice", None)   # (the tab can be off)
        if v is not None and hasattr(v, "set_light"):
            v.set_light(on)

    def set_light_voice(self, on: bool):
        """The Voice tab's Use less CPU switch: the user's own choice from now
        on, whatever lite mode says."""
        self.set_option("light_voice", "on" if on else "off")
        self.apply_light_voice()

    def _save_later(self):
        self._save_timer.start(100)   # short: a crash loses at most this much

    def _save_quietly(self):
        """Save what only says where you were (the open tab) with the next save, or
        QUIET_SAVE_MS after the first such change: saved 0.1 s after each, clicking
        through the tabs wrote the whole settings file every time. Quitting saves it."""
        if not self._quiet_save.isActive():
            self._quiet_save.start()

    def _save_now(self, then=None, first=None):
        """The debounced save: the settings are copied now and written on the saver's
        thread (library.Saver), then _on_saved says how it went. `then(ok)` is called on
        the UI thread once this copy (or a newer one) is written, or failed to be.
        `first()`: disk work to do on the saver's thread before it's written."""
        self._quiet_save.stop()   # (this copy has it)
        self._saver.cfg = self.cfg
        self._saver.save(then, first)

    def _on_saved(self, ok: bool):
        """A failure (disk full, another program has the file open) is logged by the
        writer. It's saved again every SAVE_AGAIN_MS until it works: nothing else would
        until the next change. Shown once, if SAVE_TRIES in a row failed: a file held for
        a few seconds sorts itself out. In the tray nobody would see it: the first try that
        fails with the window open says it."""
        for then, was_ok in self._saver.finished():   # _save_now(then)s now on disk (or not)
            try:
                then(was_ok)
            except Exception:  # noqa: BLE001 - one mustn't stop the report
                log.exception("after saving settings")
        if ok:
            self._save_failed_shown, self._save_fails = False, 0
            self._save_again.stop()
            return
        self._save_fails += 1
        if not self.cfg.read_only and not self._quitting:
            self._save_again.start()
        if ((self._save_fails >= SAVE_TRIES or self.cfg.read_only)
                and not self._save_failed_shown and self._toast_seen_now()):
            self._save_failed_shown = True
            self.toast(html.escape(f"{_not_saved()} {_why_not_saved()}".strip(), quote=False),
                       "error")

    def _toast_seen_now(self) -> bool:
        return self.bunctl.bun_up() or (self.isVisible() and not self.isMinimized())

    def _ok_to_quit_unsaved(self) -> bool:
        """Quitting while the newest changes may not be on the disk (saves are failing, or one
        is still trying): save them now, else ask whether to close and lose them."""
        if (self.cfg.read_only or not (self._save_fails or self._saver.busy())
                or self.cfg.save(0.5 if self._save_fails else None)):
            return True
        return modalframe.confirm(
            self, _("Your last changes aren't saved"),
            f"{_why_not_saved() or _not_saved()}\n\n"
            + _("If you close now, they're lost. Close anyway?"), _("Close anyway"),
            danger=True, keep_open=True)

    def on_level_toggle(self, b):
        self.set_option("level_volumes", b)
        for m in self.cfg.sounds:
            self.engine.set_gain(m.id, self.gain_for(m),
                                 mon_gain=self.gain_for(m, m.headphone_volume))

    def set_pad_width(self, w):
        self._pad_size_wait.stop()
        self.cfg.pad_width = w
        self.grid.set_pad_width(w)
        self._save_later()

    # ------------------------------------------------------------------ hotkeys
    def set_single_click(self, on: bool):
        """Settings -> General: one click on a pad plays it."""
        self.set_option("single_click", on)
        Pad.single_click = on

    def set_sending(self, on: bool):
        """The master switch, "Others hear": on (others hear your mic and whatever is
        live) or off (they hear nothing at all, or only your plain voice while your mic is
        sent and no voice changer is on: engine.mic_only). Everything keeps playing for
        you. Not saved: the app always opens live, so nobody's left wondering why they're
        silent."""
        self.engine.sending = on
        self.playctl.sending_changed(on)
        if self.btn_air.isChecked() != on:
            self.btn_air.setChecked(on)   # comes back here
            return
        # sending nowhere (or the send device is the headphones): Live doesn't claim
        # others hear you; muting still silences the stream output, if there is one
        others = self.routectl._main_name() is not None
        stream = bool(self.engine.names["obs"])
        voice = not on and others and self.engine.mic_only()
        self.btn_air.setProperty("voiceonly", voice)   # the rail's word: sidebar.names
        if voice:
            text = (_("Others hear only your mic"), _("Only your mic"), "")
        elif not on:
            text = (_("Muted: others hear nothing"), _("Muted"), "")
        elif others:
            text = (_("On: others hear you and your sounds"), _("On"), "")
        elif stream:
            text = (_("On: only the stream hears your sounds"), _("On"), "")
        else:
            text = (_("Only you hear sounds"), _("Only you"), "")
        # one short word ("On") on the open rail; the whole sentence leads its tooltip and
        # is what a screen reader says
        if voice:
            tip = _("Click to send your sounds again: right now others hear only your mic")
        elif not on:
            tip = _("Click so others hear you and your sounds again")
        elif others:
            tip = (_("Click to mute your sounds for others (Discord, the game, OBS…). Your "
                     "mic still goes out unless a voice changer is on. You still hear "
                     "everything"))
        elif stream:
            tip = (_("Nothing goes out to others, only to the stream output. Click to mute that "
                     "too (you still hear everything)"))
        else:
            tip = (_("Nothing goes out to others: pick where to send on the Setup tab (Send my "
                     "sounds to)"))
        if self._pill_good and self._pill_long:   # the hidden pill's "In your mic…"
            tip = f"{self._pill_long}\n{tip}"
        sidebar.put(self.btn_air, text[1], text[0], tip)
        if hasattr(self, "thumbbar"):
            self.thumbbar.set_live(on)
        if hasattr(self, "mini_air"):
            self.mini_air.setChecked(on)
            self.mini_air.setToolTip(self.btn_air.toolTip())
