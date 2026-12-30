"""The main window's life: the tray icon and its menu, quitting and restarting, Windows
ending the session, starting with Windows, and the usage count."""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from ctypes import c_uint, wintypes

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QSystemTrayIcon
from shiboken6 import isValid as qt_valid

from soundboard.ui.kit import slowsave
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.appearance import theme
from soundboard.core.runtime import quitclock
from soundboard.sounds import saving
from soundboard.core.startup import bootmark, earlystart
from soundboard.core.diagnostics import exitwatch
from soundboard.core.community import achievements
from soundboard.core.startup import autostart
from soundboard.control.hotkeys import adminfront
from soundboard.sounds import library
from soundboard.online.network import net
from soundboard.core.reports import usage, usagelog
from soundboard.ui.kit.dialogs import closeask
from soundboard.ui.kit.visuals import icons
from soundboard.ui.bun.brand.logowidget import glow_icon
from soundboard.i18n import _
from soundboard.win import traycalls

from soundboard.ui.window.taboff import VoiceLoading
from soundboard.ui.window.windowparts import WindowParts
log = logging.getLogger("soundboard.ui.window.mainwindow")

WM_CLOSE = 0x0010
_MSG_ID = wintypes.MSG.message.offset if sys.platform == "win32" else 0


def closing(message) -> bool:
    """From a window's nativeEvent: Windows (the ✕, the taskbar, another program) asks the
    window to close. Every Windows message passes here: one read of its id."""
    return (sys.platform == "win32"
            and c_uint.from_address(int(message) + _MSG_ID).value == WM_CLOSE)


def from_task_manager() -> bool:
    """Whether a close that just came is Task Manager's End task. It sends the same
    message as the taskbar, so: Task Manager is the window in front (after a click on our
    ✕ we are, after one on the taskbar it's the taskbar)."""
    return adminfront.exe_name(adminfront.front_pid()).lower() == "taskmgr.exe"


def say_after_closing(text: str):
    """A plain Windows message once the window has shut down: what went wrong with the last
    of it. On a thread of its own, so nothing in the closed window runs meanwhile."""
    log.warning("said after closing: %s", text)
    if sys.platform != "win32" or "pytest" in sys.modules:
        return
    import threading
    # MB_ICONERROR | MB_SETFOREGROUND
    box = threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(
        None, text, "Onion Board", 0x10 | 0x10000), name="lost-clip", daemon=True)
    box.start()
    box.join()


def start_copy(args: list[str]) -> None:
    """Start the app once more with `args`, on its own: it lives on when this copy ends.
    (Windows' way: Python refuses `creationflags` on any other system.)"""
    subprocess.Popen([sys.executable, *args],
                     creationflags=0x00000008 | 0x00000200,   # detached, own group
                     close_fds=True, env=earlystart.restart_env(net.own_env()))


class _LeftMenu(QMenu):
    """A menu in the tray's menu: the tray sits in the screen's bottom right, so it
    opens to the left of the menu it's in, like steps, instead of back over it. A click
    on a row does it without closing the menus: voices are tried one after another."""

    def mouseReleaseEvent(self, e):
        act = self.actionAt(e.position().toPoint())
        if act is not None and act.isEnabled() and act.menu() is None and not act.isSeparator():
            act.trigger()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        up = self.parentWidget()
        if isinstance(up, QMenu) and up.isVisible():
            x = up.geometry().left() - self.width()
            screen = fit.screen_room(self)
            if x >= screen.left():
                self.move(x, self.y())


def _voice_title(name: str) -> str:
    """What the voice changer's voice `name` is called on its card."""
    from engine.dsp import voicefx
    return voicefx.shown(name) if name in voicefx.PRESETS else name


def _sub(menu: QMenu, title: str) -> QMenu:
    sub = _LeftMenu(title, menu)
    menu.addMenu(sub)
    return sub


class WindowLife(WindowParts):
    """MainWindow's tray, quit, restart, autostart and usage count (a mixin)."""

    # ------------------------------------------------------------------ tray
    _tray_asked: dict[str, object]   # the last click on a voice there, by kind (_tray_do)
    _tray_waits: dict[str, str]      # what those clicks picked, until the Voice tab is in
    _tray_ai_names: dict[str, str]   # the starred AI voices' names

    def _init_tray(self):
        """The tray icon: closing the window keeps the app (and its hotkeys) running
        there, unless turned off in Settings. No tray (some desktops): close quits."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        t = self.tray = QSystemTrayIcon(self)   # (its picture and tooltip: _look, below)
        menu = QMenu(self)
        icons.set_icon(menu.addAction(_("Open Onion Board"), self.show_from_tray), "sounds")
        icons.set_icon(menu.addAction(_("Stop everything"), self.playctl.stop_all), "stop")
        self._tray_bun = menu.addAction(self.builder._bun_icon(), _("Turn into Bun"),
                                        self.bunctl.tray_bun)
        menu.aboutToShow.connect(self._name_tray_bun)
        self._tray_voices = _sub(menu, _("Voice changer"))
        icons.set_icon(self._tray_voices.menuAction(), "wave")
        self._tray_voices.aboutToShow.connect(self._fill_tray_voices)
        menu.addSeparator()
        # the Discord opens in the browser (feedback.py), the forms here
        from soundboard.core.community import feedback
        icons.set_icon(menu.addAction(_("Join the Discord"), lambda: self.aboutctl._open_page(
            feedback.DISCORD_URL)), "discord")
        icons.set_icon(menu.addAction(_("Send feedback"), self.aboutctl.ask_feedback), "edit")
        icons.set_icon(menu.addAction(_("Report a problem"), self.aboutctl.ask_report), "warn")
        menu.addSeparator()
        icons.set_icon(menu.addAction(_("Quit"), self.quit_app), "stop")
        t.setContextMenu(menu)
        t.activated.connect(self._on_tray)
        t.messageClicked.connect(self.show_from_tray)

        def _look():
            t.setIcon(glow_icon(theme.T["accent"], theme.T["accent2"], 0.0))
            t.setToolTip(self.title)
        traycalls.show(t, _look)
        QApplication.setQuitOnLastWindowClosed(False)

    def _fill_tray_voices(self):
        """The tray's Voice changer menu: Clean mic (the Voice tab on or not); Favorites,
        with the voices you
        starred on the Voice tab in two menus, Voice changer and AI voices (one of
        each can be on: picking one swaps it, picking the ticked one turns it off);
        what's on now as plain rows; and the switch for the voices. Made each time it
        opens, so it's never out of date."""
        m = self._tray_voices
        m.clear()
        clean = self.clean_mic
        a = m.addAction(_("Clean mic"), lambda: (usage.used("tray-clean-mic"),
                                                 self._tray_clean_mic(),
                                                 self._sync_tray_voices()))
        a.setCheckable(True)
        a.setChecked(clean.is_on())
        a.setEnabled(clean.ok)
        rows = self._tray_rows = {"clean": a, "fx": [], "ai": []}
        if not self.tabctl.tab_on("voice"):
            m.addAction(_("The Voice tab is switched off")).setEnabled(False)
            return
        favs, stars = self._tray_favorites()
        names = self._tray_ai_names = dict(stars)
        fx_now, ai_now = self._tray_on_now()
        fav_menu = _sub(m, _("Favorites"))
        if favs:
            sub = _sub(fav_menu, _("Voice changer"))
            for n in favs:
                # (an "&" in a name shows as itself: Qt reads one as a shortcut marker)
                a = sub.addAction(_voice_title(n).replace("&", "&&"),
                                  lambda n=n: self._tray_pick_voice(n))
                a.setCheckable(True)
                a.setChecked(fx_now == n)
                rows["fx"].append((a, n))
        if stars:
            sub = _sub(fav_menu, _("AI voices"))
            for v, name in names.items():
                a = sub.addAction(name.replace("&", "&&"),
                                  lambda v=v: self._tray_pick_ai_voice(v))
                a.setCheckable(True)
                a.setChecked(ai_now == v)
                rows["ai"].append((a, v))
        if not favs and not stars:
            fav_menu.addAction(_("Star voices on the Voice tab to list them here")
                               ).setEnabled(False)
        # what's on now: words, not rows to click (hidden when nothing is on)
        rows["fx_now"] = m.addAction("")
        rows["fx_now"].setEnabled(False)
        rows["ai_now"] = m.addAction("")
        rows["ai_now"].setEnabled(False)
        m.addSeparator()
        rows["power"] = m.addAction("", lambda: (
            usage.used("tray-voice-toggle"),
            self._tray_voice_power(not any(self._tray_on_now()))))
        self._sync_tray_voices()

    def _tray_clean_mic(self):
        """The tray's Clean mic: on, or off once its question says so."""
        clean = self.clean_mic
        if not clean.is_on():
            clean.set_on(True)
        elif clean.ask_off(self):
            clean.set_on(False)

    def _tray_favorites(self) -> tuple[list[str], list[tuple[str, str]]]:
        """The starred voices still there: the voice changer's, and the AI voices' (id,
        name). The Voice tab not made yet: from what it would read, it isn't made for a
        look at the menu."""
        if isinstance(self.voice, VoiceLoading):
            from engine.dsp import voicefx
            from soundboard.features.sounds.editor.editcontrol import saved_favorites
            from soundboard.voices import savedvoices
            favs, speech = saved_favorites(self.cfg.voice_fx), self.cfg.speech
            known = set(voicefx.PRESETS) | set(savedvoices.Store().voices) if favs else set()
            stars = saved_favorites(speech.get("ai") if isinstance(speech, dict) else None)
        else:
            fx, ai = self.voice.fx, self.hkctl._ai_panel()
            favs, known = fx.favorites, fx.voice_names()
            stars = ai.favorites if ai is not None else []
        ai_names = ({vo["id"]: str(vo.get("name") or vo["id"])
                     for vo in self.hkctl.ai_voices()} if stars else {})
        return [n for n in favs if n in known], [(v, ai_names[v]) for v in stars
                                                 if v in ai_names]

    def _tray_on_now(self) -> tuple[str, str]:
        """The voice changer's voice and the AI voice that are on, "" for none. The Voice tab
        not made yet: the ones picked here that wait for it."""
        if isinstance(self.voice, VoiceLoading):
            return self._tray_waits.get("fx", ""), self._tray_waits.get("ai", "")
        fx, ai = self.hkctl._voice_fx(), self.hkctl._ai_panel()
        return (fx.preset if fx is not None and fx.btn_power.isChecked() else "",
                (ai.current_voice() or "") if ai is not None and ai.is_on() else "")

    def _tray_do(self, kind: str, voice: str, do: Callable[[], None]):
        """Carry out a click in the tray's voice menu: `voice` of the voice changer (`kind`
        "fx") or the AI voices ("ai") goes on, "" off. The Voice tab not made yet: a piece
        at a time first, the window goes on meanwhile; of several clicks the last counts."""
        asked = self._tray_asked[kind] = object()

        def go():
            if self._tray_asked.get(kind) is asked:
                self._tray_waits.pop(kind, None)
                do()
                self._sync_tray_voices()
        if self.tabctl.when_made("voice", go):
            self._tray_waits[kind] = voice
            self._sync_tray_voices()
        else:
            go()

    def _tray_pick_voice(self, name: str):
        usage.used("tray-voice-pick")
        if self._tray_on_now()[0] == name:
            self._tray_do("fx", "", lambda: self.hkctl._set_voice(False))
        else:
            self._tray_do("fx", name, lambda: self.hkctl.pick_voice(name))

    def _tray_pick_ai_voice(self, voice: str):
        usage.used("tray-ai-voice-pick")
        if self._tray_on_now()[1] == voice:
            self._tray_do("ai", "", self._tray_ai_off)
        else:
            self._tray_do("ai", voice, lambda: self.hkctl.pick_ai_voice(voice))

    def _tray_ai_off(self):
        ai = self.hkctl._ai_panel()
        if ai is not None:
            ai.stop()

    def _sync_tray_voices(self):
        """The Voice changer menus' ticks and words as they are now: the menus stay open
        when a row is clicked, so they're brought up to date in place."""
        rows = getattr(self, "_tray_rows", None)
        if rows:
            rows["clean"].setChecked(self.clean_mic.is_on())
        if not rows or "power" not in rows or not self.tabctl.tab_on("voice"):
            return   # (filled with the tab switched off: Clean mic only)
        fx_now, ai_now = self._tray_on_now()
        for a, n in rows["fx"]:
            a.setChecked(fx_now == n)
        for a, v in rows["ai"]:
            a.setChecked(ai_now == v)
        now = rows["fx_now"]
        now.setVisible(bool(fx_now))
        if fx_now:
            now.setText(_("Voice changer: {voice}", voice=_voice_title(fx_now)).replace(
                "&", "&&"))
        now = rows["ai_now"]
        now.setVisible(bool(ai_now))
        if ai_now:
            now.setText(_("AI voice: {voice}", voice=self._tray_ai_names.get(ai_now)
                          or self.hkctl._ai_name(ai_now)).replace("&", "&&"))
        rows["power"].setText(_("Turn voices off") if fx_now or ai_now
                              else _("Turn on the voice changer"))

    def _tray_voice_power(self, on: bool):
        """The tray's on / off: on is the voice changer (as its hotkey), off is every
        voice that changes your mic (the voice changer and the AI voice). Clean mic has
        its own tick and stays as it is."""
        if not on:
            self._tray_do("ai", "", self._tray_ai_off)
        preset = self.cfg.voice_fx.get("preset") if isinstance(self.cfg.voice_fx, dict) else ""
        self._tray_do("fx", (preset if isinstance(preset, str) and preset else "Custom")
                      if on else "", lambda: self.hkctl._set_voice(on))

    def tray_bun_item(self) -> QAction | None:
        """The tray menu's Bun item, or None: no tray, or PySide counts the item as
        deleted (Tab in the overlay editor, then closing it, did that: focuschain.py). A
        theme change that ran into that stopped halfway, the rest of the window left in the
        old colours."""
        item = getattr(self, "_tray_bun", None)
        if item is None:
            return None
        if qt_valid(item):
            return item
        self._tray_bun = None
        menu = self.tray.contextMenu() if self.tray is not None else None
        log.warning("the tray menu's Bun item is gone (its menu: %s items)",
                    len(menu.actions()) if menu is not None else "no")
        return None

    def _name_tray_bun(self):
        """The tray's Bun item says what it does now: Bun up, it brings the window back."""
        item = self.tray_bun_item()
        if item is None:
            return
        item.setText(_("Back to the board") if self.bunctl.bun_up()
                               else _("Turn into Bun"))

    def _on_tray(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_from_tray()

    # ------------------------------------------------------------------ Bun mode
    def show_from_tray(self):
        self.bunctl._bun_away()
        if self.isMinimized():   # back the way it was: showNormal() un-maximised it
            self.showMaximized() if self.cfg.window_maximized else self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def can_hide(self) -> bool:
        """Whether the window may start hidden (--tray): only with a tray icon to get
        it back, and once the setup guide is done."""
        return self.tray is not None and traycalls.shown(self.tray) and self.cfg.setup_done

    def _ask_how_to_close(self) -> bool:
        """The first ✕ ever: keep running in the tray, or close fully? True while that
        question is up (the window stays until it's answered). Its answer is the Close
        to tray setting, so it's asked once, and never when the window isn't showing
        (a quit from the tray, the installer, Windows signing out). Nor while Windows has
        no screen at all (every monitor off, unplugged or changing for a moment): nobody
        could see it, and a dialog can't measure a screen then. The window just goes to
        the tray, and the question waits for the next ✕."""
        if self.cfg.close_asked or not self.isVisible() or QApplication.primaryScreen() is None:
            return False
        if self._close_ask is None:
            if self.isMinimized():   # a question on a minimised window can't be seen
                self.showMaximized() if self.cfg.window_maximized else self.showNormal()
            self._close_ask = closeask.CloseAskDialog(self)
            self._close_ask.finished.connect(self._close_answered)
            self._close_ask.open()
        else:
            self._close_ask.raise_()
        return True

    def _close_answered(self, answer: int):
        self._close_ask = None
        if answer == closeask.CANCELLED or self._shut_down:
            return   # changed their mind, or the app quit meanwhile
        self.set_option("close_asked", True)
        usage.used("close-ask-quit" if answer == closeask.QUIT else "close-ask-keep")
        if answer == closeask.QUIT:
            self.set_option("tray", False)
        self.close()

    def quit_app(self):
        self._quitting = True
        self.close()

    @staticmethod
    def restart_args() -> list[str]:
        """The arguments the app starts again with (after sys.executable): this run's,
        minus the one-off ones, plus this copy's pid for the new one to wait on."""
        skip = {autostart.TRAY_ARG, "--resume-setup"}
        args = [a for a in sys.argv[1 if getattr(sys, "frozen", False) else 0:]
                if a not in skip]
        if "--restart-after" in args:   # restarted before: drop the old pid
            i = args.index("--restart-after")
            del args[i:i + 2]
        return [*args, "--restart-after", str(os.getpid())]

    def after_clips(self, then: Callable[[], object]) -> bool:
        """For what ends this app from outside if it takes long to close (the installer, a
        new copy): recordings that are running end, and `then()` is called once they and
        any others being saved are. False if there are none: then the caller goes on."""
        for tab in (self.apps, self.radio):
            finish = getattr(tab, "finish_recording", None)   # (not on a tab not made yet)
            if finish is not None:
                finish()
        return slowsave.after(then)

    def restart_app(self):
        """Quit and start again (a reset or restore point runs at start-up: see
        soundboard.core.userdata.reset). The new copy waits for this one to be gone first."""
        for w in QApplication.topLevelWidgets():   # Settings, the guide
            if isinstance(w, QDialog) and w.isVisible():
                w.reject()
        if self.after_clips(self.restart_app):   # (the new copy only waits 30 s for this one)
            return
        try:
            start_copy(self.restart_args())
        except Exception:   # noqa: BLE001 - whatever it was, the window has to say it
            log.exception("couldn't start the app again")
            self.toast(_("Close Onion Board and open it again to finish."), "warn")
            return
        self.quit_app()

    def _on_session_end(self, _manager=None):
        """Windows is logging off, shutting down, or an installer / updater asked the
        app to close (the Restart Manager sends the same message). Closing then really
        quits: hiding to the tray would veto it, and an upgrade run while the app is
        open would fail with "Setup was unable to close all applications"."""
        self._quitting = self._session_ending = True
        exitwatch.closed_by_windows()   # ended before the quit finishes: not a crash
        bootmark.clear(library.APP_DIR)   # still starting up: not a start that failed

    def set_autostart(self, on: bool) -> bool:
        return autostart.set_enabled(on, self.cfg.autostart_hidden)

    def set_autostart_hidden(self, hidden: bool):
        self.set_option("autostart_hidden", hidden)
        autostart.refresh(hidden)

    # ------------------------------------------------------------------ usage count
    def send_usage(self):
        """The anonymous daily usage count, if it's due and switched on (usage.py)."""
        usagelog.flush(self.cfg)
        usage.maybe_send(self.cfg, self.bridge.counted.emit, app_dir=library.APP_DIR)

    def _usage_counted(self, apply):
        """A usage count went: here, on the UI thread that also adds to them, its
        stats_* are cleared (only what it sent) and saved."""
        apply()
        self._save_later()

    def _remember_usage(self):   # features used and time open, for the next daily count
        usage.open_tick(self.cfg)
        usage.remember(self.cfg)

    def _count_at_quit(self):   # what waits for the next count goes with this quit (usage.at_quit)
        usagelog.ended(self.cfg)
        if quitclock.hurried():   # no time to hear it arrived: it'd be counted twice
            return
        self._quit_count = usage.at_quit(self.cfg, app_dir=library.APP_DIR)

    def _send_count_at_quit(self):   # once it's in the saved settings: see usage.at_quit
        going = getattr(self, "_quit_count", None)
        if going is not None:
            going.start()

    def _finish_count_at_quit(self):   # waits at most usage.QUIT_WAIT_S, all told
        going, self._quit_count = getattr(self, "_quit_count", None), None
        if going is not None and going.finish():
            # the settings are saved already (cfg.save, before this): only what was just
            # counted comes out, so a locked file isn't waited for all over again
            self.cfg.save(quitclock.left(saving.CONFIG_LOCK_WAIT_S))

    def tick_usage(self):   # every usage.OPEN_TICK_S: how long the app has been open
        usage.open_tick(self.cfg)
        cfg = self.cfg
        try:
            self._tick_achievements()
        except Exception:   # a check's bug never stops the usage tick
            log.exception("achievements tick")
        if achievements.tick(tor=net.mode() == net.TOR, offline=net.offline(),
                             hotkeys=sum(1 for m in cfg.sounds if m.hotkey),
                             sounds=len(cfg.sounds),
                             longest=max((m.duration for m in cfg.sounds), default=0),
                             shortest=min((m.duration for m in cfg.sounds if m.duration > 0),
                                          default=0),
                             tabs=len(cfg.categories),
                             looping=[s for s in self.engine.playing()
                                      if s in {m.id for m in cfg.sounds if m.loop}]):
            self._save_later()

    def _tick_achievements(self):
        """What the usage tick checks for achievements: Autoplay's longest run, Clean
        mic and voices in use (timed between ticks), pictured sounds, kept themes."""
        run = getattr(getattr(self, "autoplay", None), "run", None)
        if run is not None:
            achievements.at_least("autoplay_run_s",
                                  max((a.ran for a in run.running()), default=0))
        mic = bool(self.engine.mic_live())
        clean = getattr(self, "clean_mic", None)
        achievements.timed("clean_s", mic and clean is not None and clean._cleaning())
        voice = getattr(self, "voice", None)
        fx = getattr(voice, "fx", None)
        talking = mic and voice is not None and hasattr(voice, "is_active") and voice.is_active()
        achievements.timed("hear_self_s", talking and bool(self.engine.mic_check))
        on = fx.preset if talking and fx is not None and fx.btn_power.isChecked() else ""
        for name, stat in achievements.VOICE_TIME.items():
            achievements.timed(stat, on == name)
        speech = getattr(voice, "speech", None)
        lang = speech.translating() if mic and speech is not None else None
        achievements.timed("english_s", lang is not None and lang.language == "en")
        achievements.at_least("pictured", sum(1 for m in self.cfg.sounds if m.image))
        if any(n in theme.kept and not theme.on_offer(n) for n in theme.LIMITED):
            achievements.at_least("limited_kept", 1)
        if not getattr(self, "_sized_library", False) and not achievements.got("gigabyte_club"):
            self._sized_library = True   # once a run, off the window's thread
            import threading
            from soundboard.sounds.storage import space
            threading.Thread(target=lambda: achievements.at_least("library_bytes", space.used()),
                             name="achievements-size", daemon=True).start()

    def _shut_engine(self):   # (half a second even at the quit's limit: devices close)
        self.engine.shutdown(quitclock.left(5.0, least=0.5))

    def _mark_stopped(self):
        usage.mark_stopped(library.APP_DIR)
        exitwatch.stopped()
