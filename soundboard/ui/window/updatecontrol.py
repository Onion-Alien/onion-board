"""Onion Board's own updates in the main window: the check (and Onion Watch's), the
update card's states, the download with its progress and Cancel, installing it, and
What's new after an update.

MainWindow makes one ``UpdateControl`` (``MainWindow.updctl``) and sends it the
bridge's ``update`` / ``watch_update`` / ``update_progress`` / ``update_ready``
signals. Downloads run on workers (updates.py); everything here runs on the UI thread."""
from __future__ import annotations

import html
import logging
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QPushButton, QSystemTrayIcon
from shiboken6 import isValid as qt_valid

from engine.dsp import nativedsp
from engine.playback import nativeengine
from soundboard.core import tips
from soundboard.core.diagnostics import errors, exitwatch
from soundboard.core.upkeep import updates
from soundboard.core.reports import usage
from soundboard.online.network import net, netlog
from soundboard.control.api import remote
from soundboard.addons import autoupdate, watchaddon
from soundboard.i18n import _
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.window.controller import Controller
from soundboard.ui.kit.dialogs.crashdialog import free_dialog
from soundboard.win import traycalls

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

START_CHECK_S = 4.0   # how long the loading screen waits for GitHub's answer
START_DOWNLOAD_S = 30.0   # ...and for the download: a slower one goes on in the window
QUIET_MS = 60_000   # hidden in the tray, mid-game or in a call: look again this often
QUIET_TELL = 60     # ...and after this many looks, say once that it's ready


def _card(parent, title: str, text: str = "", *, subtitle: str = "", icon: str = "",
          tone: str = "info", width: int = modalframe.DIALOG_W, rich: bool = False):
    """An update box on the shared frame (kit/modalframe.py): `title`, a quieter
    `subtitle` under it, `text`; buttons go on with dlg.frame.add_button."""
    dlg = modalframe.ModalDialog(parent, title, icon=icon, tone=tone, width=width)
    if subtitle:
        dlg.frame.subtitle.setText(subtitle)
        dlg.frame.subtitle.setVisible(True)
    if text:
        dlg.frame.add_text(text, rich=rich)
    return dlg


def _answer(dlg) -> QPushButton | None:
    """Open `dlg` (modal) and free it once it's closed: the footer button that closed it,
    or None (Esc, the ✕, a click outside)."""
    picked: list[QPushButton] = []
    for b in dlg.frame.findChildren(QPushButton):
        if b is not dlg.frame.close_btn:
            b.clicked.connect(lambda _c=False, b=b: (picked.append(b), dlg.accept()))
    modalframe._opened(dlg)   # (tests answer it there, as they do modalframe.confirm's)
    dlg.exec()
    free_dialog(dlg)
    return picked[0] if picked else None


class UpdateControl(Controller):
    """The update check, card, download and install for one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.release: updates.Release | None = None   # a newer version, once found
        self._update_file: Path | None = None   # its downloaded, checked installer
        self._downloading = False
        self._update_got = (0, 0)     # bytes downloaded, of how many (0: not known)
        self._update_cancel = False   # Cancel was clicked: the download stops at its next chunk
        self._update_err = ""         # why the last try failed ("" = it didn't)
        self._update_detail = ""      # what went wrong, for Copy error
        self._update_fails = 0        # failed tries in a row: from 2, Copy error
        self._update_box: modalframe.ModalDialog | None = None   # "Downloading…" open over it
        self._whats_new_later: bool | None = None   # What's new waits for the window
        # the check as the app starts is on: a newer version it finds installs itself
        # (until that check is answered, or the settling one it asks for afterwards)
        self._auto = False
        self.start_checked = False   # update_at_start had GitHub's answer
        self._auto_install = False   # this download was started by itself: install it too
        self._next_start = False     # it was too slow for the loading screen: installs next time
        self._quiet_tries = 0        # _install_hidden: how often it wasn't a good moment
        self._installing = False     # the installer is being started (start_install's thread)
        self.repair_stuck = False    # the last Repair changed nothing (_repair_failed)
        self._addons_auto = False    # the start's check: newer add-ons install themselves
        self._early: dict | None = None   # check_early's answer ("rel"/"err"), once asked
        self._early_done: threading.Event | None = None   # ...set when it's in
        self._early_at = 0.0         # when check_early asked (time.monotonic())

    def check_updates(self, force: bool = False, why: str = "", launch: bool = False):
        """Look for a newer release on a thread (see updates.py). Without `force` only
        if the box is ticked, and at most every hour. `why`: the click that asked,
        for Network activity (none: the app's own timer). `launch`: the check as the
        app starts, whatever the hour; what it finds installs itself (_can_auto)."""
        mw = self.mw
        if not force and not mw.cfg.update_check:
            return

        due = force or launch or time.time() - mw.cfg.update_checked >= updates.EVERY_S
        if launch:
            self._auto = True
            why = why or "Update check as the app starts"
        why = why or "Automatic update check (at most every hour)"
        netlog.cause(updates.FEATURE, why)
        netlog.cause(watchaddon.FEATURE, f"{why}: Onion Watch add-on")
        self._addons_auto = False
        if launch:   # alongside the app's own (Onion Watch: run() below asks)
            self.check_addons_at_start(why, watch=False)

        def run():
            try:
                rel, err = updates.check(mw.cfg, force=force, launch=launch), ""
            except Exception as e:  # noqa: BLE001 - offline etc.
                rel, err = None, errors.plain(e)
            busy.emit(mw.bridge.update, rel, err, force, owner=mw)
            if not due:   # the Onion Watch add-on next, once it's installed (else nothing asked)
                return worker.SKIP
            offer = watchaddon.check_update()
            return worker.SKIP if offer is None else offer
        # (nothing waits on the add-on's answer)
        worker.start(run, mw.bridge.watch_update, "update-check", error=worker.SKIP,
                   owner=mw)

    def check_at_start(self):
        """The check once the window is up (app.py): the app's own and the add-ons',
        or only the add-ons' when update_at_start already had GitHub's answer behind
        the loading screen (that answer went to the card)."""
        if not self.start_checked:
            self.check_updates(launch=True)
        elif self.mw.cfg.update_check:
            self.check_addons_at_start()

    def check_addons_at_start(self, why: str = "Update check as the app starts",
                              watch: bool = True):
        """The start's check for newer add-ons, on threads: the ones that install their
        updates (autoupdate.py) and, with `watch`, Onion Watch (installs itself the same
        way, else its tab offers it). check_updates(launch=True) runs it with
        watch=False (its own thread asks for Onion Watch); check_at_start runs it alone
        when update_at_start already had the app's answer."""
        mw = self.mw
        self._addons_auto = autoupdate.wanted(mw.cfg)
        if self._addons_auto:
            netlog.cause(autoupdate.FEATURE, f"{why}: add-ons that install their updates")
            worker.start(autoupdate.check, mw.bridge.addons_update, "addons-update-check",
                         error=worker.SKIP, owner=mw)
        if not watch:
            return
        netlog.cause(watchaddon.FEATURE, f"{why}: Onion Watch add-on")

        def ask_watch():
            offer = watchaddon.check_update()
            return worker.SKIP if offer is None else offer
        worker.start(ask_watch, mw.bridge.watch_update, "watch-update-check",
                     error=worker.SKIP, owner=mw)

    def _on_update(self, rel, err: str, asked: bool):
        mw = self.mw
        mw._save_later()   # update_checked
        auto = self._auto and not asked
        if updates.recheck_s > 0:   # the newest is still settling: offer it once it has
            QTimer.singleShot(round(updates.recheck_s * 1000), mw, self.check_updates)
        else:   # (the start's check isn't over until then)
            self._auto = False
        busy = self._downloading or self._update_file is not None
        if rel is not None and not busy:
            if self.release is None or self.release.version != rel.version:
                self._update_err, self._update_fails = "", 0   # a new version: a fresh start
            self.release = rel
            self._show_update_state()
            if mw.tray is not None and not mw.isVisible():
                traycalls.say(
                    mw.tray, "Onion Board", _("Important fix: {fix}", fix=rel.urgent) if rel.urgent
                    else _("Version {version} is out.", version=rel.version),
                    QSystemTrayIcon.MessageIcon.Warning if rel.urgent
                    else QSystemTrayIcon.MessageIcon.Information,
                    8000)
            mw.alertctl._show_urgent()
            if auto and self._can_auto(rel):
                self._auto = False
                self.download_update(auto=True)
        mw.update_done.emit(rel, err)   # for the Settings window's "Check now"
        if asked and rel is not None:
            self.show_update()

    def _start_wanted(self) -> bool:
        """The check as the app starts asks GitHub at all: ticked, an installed copy."""
        cfg = self.mw.cfg
        return bool(cfg.update_check and cfg.update_auto and updates.can_install()
                    and net.allowed(updates.FEATURE))

    def check_early(self) -> None:
        """update_at_start's question to GitHub, asked as soon as the settings are loaded
        (MainWindow.__init__, the network set up): its answer comes in while the window
        is built (a few seconds on a slower PC) instead of after it, when the loading
        screen used to wait up to START_CHECK_S more for it. Not for a start into the
        tray (no loading screen: the check after the window is up asks)."""
        from soundboard.core.startup.autostart import TRAY_ARG
        if TRAY_ARG in sys.argv or not self._start_wanted():
            return
        netlog.cause(updates.FEATURE, "Update check as the app starts")
        got: dict = {}
        done = threading.Event()
        cfg = self.mw.cfg

        def check():
            try:
                got["rel"] = updates.check(cfg, launch=True)
            except Exception as e:  # noqa: BLE001 - offline etc.: open as usual
                got["err"] = errors.plain(e)
            finally:
                done.set()
        self._early, self._early_done, self._early_at = got, done, time.monotonic()
        worker.start(check, name="update-start-check")

    def update_at_start(self) -> bool:
        """As the app starts, behind the loading screen (splash): is a newer version
        out? Then download it there, the percentage under Bun, and start its installer.
        True when the installer was started: the app closes instead of opening, and the
        installer opens the new version ("Updated to X" on its loading screen). Waits
        START_CHECK_S at most for GitHub's answer and START_DOWNLOAD_S for the download:
        a slower one carries on in the window (_carry_on) and installs the next time the
        app starts. Anything else (nothing new, offline, unticked, from source) opens the
        app as usual, and the check's answer goes to _on_update."""
        mw = self.mw
        cfg = mw.cfg
        if not self._start_wanted():
            return False
        from soundboard.ui.bun.brand import splash
        if self._early is None or self._early_done is None:   # not asked yet (check_early)
            self.check_early()
        got, done = self._early, self._early_done
        self._early = self._early_done = None   # one answer for one start
        if got is None or done is None:   # (into the tray: check_early doesn't ask)
            return False
        # START_CHECK_S from when it was asked: the window's build already waited for it
        end = self._early_at + START_CHECK_S
        if not done.is_set():
            splash.set_status(_("Checking for updates…"))
        if not self._wait_for(done, lambda: time.monotonic() > end):
            splash.set_status()
            return False   # GitHub is slow: the check after the window is up asks again
        self.start_checked = True
        rel = got.get("rel")
        if rel is None or not self._can_auto(rel):
            splash.set_status()
            # nothing new, or one to offer on the card; one still settling is asked
            # for again (_on_update) and installs itself in the window then
            self._auto = rel is None
            QTimer.singleShot(0, mw, lambda: self._on_update(rel, "", False))
            return False
        usage.maybe_send(cfg, one=usage.update_event(rel.version))
        netlog.cause(updates.FEATURE,
                     f"Installing Onion Board {rel.version} by itself (found as the app started)")
        text = _("Updating to {version}…", version=rel.version)
        splash.set_status(text, 0.0)
        slow = threading.Event()   # the loading screen stopped waiting for it
        end = time.monotonic() + START_DOWNLOAD_S

        def progress(done, total):
            got["bytes"] = (done, total)
            if total and not slow.is_set():
                splash.set_status(_("Updating to {version}… {pct}%", version=rel.version,
                                    pct=min(done * 100 // total, 100)), done / total)

        def fetch():
            try:
                got["path"] = updates.download(rel, progress, slow.is_set)
            except Exception as e:  # noqa: BLE001 - open as usual, offered on the card
                got["error"] = e
                log.info("the update at start didn't download: %s", e)
        if not self._wait(fetch, lambda: time.monotonic() > end, "update-start-download"):
            slow.set()   # it stops at its next chunk, and _carry_on's goes on from there
            splash.set_status()
            log.info("the update at start is slow (%s bytes of %s): opening the app",
                     *got.get("bytes", (0, rel.size)))
            self._carry_on(rel, got.get("bytes", (0, rel.size or 0)))
            return False
        path = got.get("path")
        if path is None:
            if (error := got.get("error")) is not None:
                self._remember_failure(rel.version, "download", updates.failure_reason(error))
                usage.used("update-download-failed")
            splash.set_status()
            QTimer.singleShot(0, mw, lambda: self._on_update(rel, "", False))
            return False
        splash.set_status(_("Installing Onion Board {version}…", version=rel.version), 1.0)
        self.release, self._update_file = rel, path
        usage.used("update-auto")
        cfg.update_pending = rel.version
        cfg.save()
        # before it starts: the installer can close the app before start_install is back
        exitwatch.closed_by_windows()
        failed = []

        def start():
            try:
                updates.start_install(path, rel.sha256, rel.version)
            except Exception as e:  # noqa: BLE001 - the app opens with the card instead
                failed.append(e)
        # on a thread, the loading screen moving: Windows checks a freshly downloaded
        # installer before it runs it, which can take a while
        self._wait(start, lambda: False, "update-start-install")
        if failed:
            log.warning("couldn't start the update installer: %s", failed[0])
            self._launch_failed(rel, failed[0])
            exitwatch.staying()
            cfg.update_pending = ""
            cfg.save()
            splash.set_status()
            QTimer.singleShot(0, mw, lambda: self._on_update(rel, "", False))
            return False
        log.info("installing %s as the app starts", rel.version)
        return True

    def _carry_on(self, rel, got: tuple[int, int]) -> None:
        """update_at_start's download was too slow to wait for: go on with it behind the
        window (from where it stopped), the card showing how far it is. It never restarts
        the app by itself then: it installs the next time the app starts, or on a click."""
        self._auto = False
        self.mw._save_later()   # update_checked
        self.release = rel   # (not _on_update: the window isn't up, so it'd tell the tray)
        self.download_update(next_start=True)
        if self._downloading:
            self._on_update_progress(*got)

    @staticmethod
    def _wait(fn, give_up, name: str) -> bool:
        """Run `fn` on a thread, keeping the loading screen moving and the control API
        answering (Windows' own loading screen handles no events: remote.answer_waiting),
        until it's done (True) or `give_up()` (False; the thread is left to finish on
        its own)."""
        done = threading.Event()

        def body():
            try:
                fn()
            finally:
                done.set()
        worker.start(body, name=name)   # (Thread.start can wait for good: worker.start)
        return UpdateControl._wait_for(done, give_up)

    @staticmethod
    def _wait_for(done: threading.Event, give_up) -> bool:
        """_wait's loop: until `done` is set (True) or `give_up()` (False)."""
        from soundboard.ui.bun.brand import splash
        while not done.is_set():
            if give_up():
                return False
            splash.pump()
            remote.answer_waiting()
            done.wait(0.03)
        return True

    def _can_auto(self, rel) -> bool:
        """Install `rel` by itself: ticked in Settings > Updates, an installed copy (not
        from source), and not a version that failed a moment ago (_remember_failure)."""
        cfg = self.mw.cfg
        return (cfg.update_auto and cfg.update_check and updates.can_install()
                and bool(rel.asset_url) and not self._cooling_down(rel.version)
                and rel.version != cfg.update_pending   # (it just failed: after_update says so)
                and net.allowed(updates.FEATURE))

    def _on_watch_update(self, offer):
        """A newer Onion Watch (check_updates): its Triggers tab offers it, and an
        urgent one gets the banner too, on that tab only (_urgent_now)."""
        mw = self.mw
        if self._addons_auto and autoupdate.wanted_watch(mw.cfg):
            mw.triggers.auto_update(offer)   # (it offers Update itself if that fails)
            return
        mw.triggers.offer_update(offer)
        if offer.urgent:
            mw.watch_offer = offer
            mw.alertctl._show_urgent()

    def _on_addons_update(self, found: autoupdate.Found):
        """The start's check found newer add-ons (autoupdate.check): they install
        themselves, each the way its own Update button does it. AI voices waits while
        one of its voices is on and the voice trainer while a voice trains (the next start has
        another go), and a downloaded
        language still missing its voice gets it. Which ones, the check's thread found out:
        no file is looked at here, where a slow disk would hold up the window."""
        mw = self.mw
        if not autoupdate.wanted(mw.cfg):
            return
        if found.pocket is not None:
            offer = found.pocket
            mw.pocket_offer = None   # the Pocket tab: nothing to offer once it's in
            netlog.cause(autoupdate.FEATURE, "Installing a newer Onion Pocket by itself")
            worker.start(lambda: autoupdate.install_pocket(offer), name="onion-pocket-auto")
        if found.ai is None and found.trainer is None and not found.voiceless:
            return
        # their panels are on the Voice tab: not made yet, it's made a piece at a time first
        # (in one go it held the window for 7-10 s on a slower PC)
        if not mw.tabctl.when_made("voice", lambda: self._update_voice_addons(found)):
            self._update_voice_addons(found)

    def _update_voice_addons(self, found: autoupdate.Found):
        """_on_addons_update's part on the Voice tab, once that's there (switched off, or it
        couldn't be made: nothing, the next start has another go)."""
        mw = self.mw
        if not autoupdate.wanted(mw.cfg):   # (unticked while the tab was made)
            return
        voice = getattr(mw, "voice", None)
        ai = getattr(voice, "ai", None)
        if found.ai is not None and ai is not None and hasattr(ai, "auto_update"):
            netlog.cause(autoupdate.FEATURE, "Installing a newer AI voices add-on by itself")
            ai.auto_update()
        trained = getattr(ai, "sec_trained", None)
        if found.trainer is not None and trained is not None:
            netlog.cause(autoupdate.FEATURE, "Installing a newer voice trainer by itself")
            trained.auto_update(found.trainer)
        installs = getattr(getattr(voice, "speech", None), "installs", None)
        if found.voiceless and installs is not None and hasattr(installs, "auto_get_voice"):
            installs.auto_get_voice(found.voiceless)

    def _failures_for(self, version: str) -> tuple[int, float]:
        """(failed tries of `version`, when it may try by itself again)."""
        try:
            tries, again = self.mw.cfg.update_failures[version]
            return int(tries), float(again)
        except (KeyError, TypeError, ValueError):   # none, or a config edited by hand
            return 0, 0.0

    def _cooling_down(self, version: str) -> bool:
        """It failed a moment ago: no new try by itself yet (a click always may)."""
        return time.time() < self._failures_for(version)[1]

    def _remember_failure(self, version: str, stage: str, reason: str) -> None:
        tries = min(self._failures_for(version)[0] + 1, 1000)
        kept = self.mw.cfg.update_failures
        kept.pop(version, None)   # back in as the newest
        # an installer that didn't finish closes the app each time: an hour at least
        delay = updates.retry_delay(tries + (stage == "restart"))
        kept[version] = [tries, time.time() + delay]
        while len(kept) > 8:
            kept.pop(next(iter(kept)))
        self.mw._save_now()
        updates.report_failure("board", version, stage, reason)

    def _launch_failed(self, rel, e: BaseException) -> None:
        """The installer didn't start: count it, and fetch it again if the file is bad."""
        reason = updates.failure_reason(e)
        self._remember_failure(rel.version, "launch", reason)
        usage.used("update-install-failed")
        if reason in ("file-missing", "hash-mismatch"):
            self._update_file = None

    def show_update(self):
        """The update pill was clicked: what's new, and what can be done about it."""
        mw = self.mw
        if self._update_file is not None:
            self.install_update()
            return
        rel = self.release
        if rel is None or self._downloading:
            return
        from soundboard import __version__
        # (wide: the release notes read on fewer lines; the buttons widen it past that)
        box = _card(mw, _("Important fix available") if rel.urgent else _("Update available"),
                    subtitle=_("Onion Board {version} is out (you have {current}).",
                               version=rel.version, current=__version__),
                    icon="warn" if rel.urgent else "download",
                    tone="warn" if rel.urgent else "info", width=600)
        info = (_("<p><b>Important fix:</b> {fix}</p>", fix=html.escape(rel.urgent))
                if rel.urgent else "")
        info += html.escape(rel.notes).replace("\n", "<br>") if rel.notes else ""
        installable = updates.can_install() and bool(rel.asset_url)
        if installable:
            info += _("<p>Update now downloads it in the background (about 180 MB); you "
                      "choose when the app restarts to install it. Your sounds and "
                      "settings stay as they are.</p>")
        elif not updates.can_install():
            info += _("<p>This copy runs from source: update it with <code>git pull</code>.</p>")
        if info:
            box.frame.add_text(f"<p>{info}</p>", rich=True)
        f = box.frame
        get = f.add_button(_("Update now") if installable else _("Open the download page"),
                           primary=True)
        f.add_button(_("Later"))
        # an urgent fix can't be skipped for good, only put off
        skip = None if rel.urgent else f.add_button(_("Skip this version"))
        page = f.add_button(_("Release page"), left=True) if installable else None
        box.focus_first(get)
        clicked = _answer(box)
        if clicked is get and installable:
            self.download_update()
        elif clicked is get or (page is not None and clicked is page):
            QDesktopServices.openUrl(QUrl(rel.url))
        elif skip is not None and clicked is skip:
            mw.set_option("update_skip", rel.version)
            self.release = None
            self._show_update_state()

    # ---- Onion Board's own update: one state, shown on the card, the urgent bar and
    # in Settings > Updates in the same words
    def _update_pct(self) -> int:
        done, total = self._update_got
        return min(done * 100 // total, 100) if total else 0

    def _update_words(self) -> tuple[str, str, str, str]:
        """(state, title, hint, tip) for the update as it is now; state "" when
        there's none."""
        rel = self.release
        if rel is None:
            return "", "", "", ""
        if self._downloading:
            done, total = self._update_got
            mb = 1024 * 1024
            hint = (_("{done} of {total} MB", done=done // mb, total=max(1, round(total / mb)))
                    if total else _("{done} MB", done=done // mb))
            return ("downloading", _("Downloading {pct}%", pct=self._update_pct()), hint,
                    _("Downloading Onion Board {version}: click to see how far it is, "
                      "or to cancel.", version=rel.version))
        if self._update_err:
            return ("failed", _("Couldn't update"), _("Click to try again"),
                    _("Updating to Onion Board {version} didn't work: {rstrip}.",
                      version=rel.version, rstrip=self._update_err.rstrip(".")))
        if self._update_file is not None:
            return ("ready", _("Restart to update"), "",
                    _("Onion Board {version} is downloaded, click to install it",
                      version=rel.version))
        return ("available", _("Update to {version}", version=rel.version), "",
                _("Onion Board {version} is out, click for details", version=rel.version))

    def update_status(self) -> str:
        """The update's state in one line (Settings > Updates): the card's words."""
        state, title, hint, tip = self._update_words()
        if state == "failed":
            return tip   # (with the reason)
        return " · ".join(filter(None, (title, hint)))

    def _show_update_state(self):
        """The card (and the urgent bar, Settings, a Downloading box) say where the
        update is."""
        mw = self.mw
        state, title, hint, tip = self._update_words()
        if not state:
            mw.btn_update.hide()
        else:
            mw.btn_update.set_state(state, title, hint, tip,
                                      pct=self._update_pct() if state == "downloading" else None,
                                      copy=state == "failed" and self._update_fails >= 2)
            mw.btn_update.show()
        box = self._update_box
        if box is not None and qt_valid(box):
            box.frame.subtitle.setText(self._update_box_text())
        mw.alertctl._show_urgent()
        mw.update_state.emit()

    def _update_clicked(self):
        """The update card: the next step from where it is."""
        if self._downloading:
            self._update_info()
        elif self._update_err:
            self.download_update()   # "Couldn't update, try again"
        else:
            self.show_update()

    def _update_box_text(self) -> str:
        rel = self.release
        done, total = self._update_got
        mb = 1024 * 1024
        if total:
            return _("Downloading Onion Board {version}: {done} of {total} MB ({pct}%).",
                     version=rel.version if rel else "", done=done // mb,
                     total=max(1, round(total / mb)), pct=self._update_pct())
        return _("Downloading Onion Board {version}: {done} MB so far.",
                 version=rel.version if rel else "", done=done // mb)

    def _update_info(self):
        """Clicked while it downloads: how far it is, and a way to stop it."""
        mw = self.mw
        if self._update_box is not None or self.release is None:
            return   # (never a second one)
        box = _card(mw, _("Downloading the update"),
                    _("You can keep using Onion Board meanwhile. When it's done, the button "
                      "says Restart to update."),
                    subtitle=self._update_box_text(), icon="download")
        box.focus_first(box.frame.add_button(_("Keep going"), primary=True))
        stop = box.frame.add_button(_("Cancel download"), left=True)
        self._update_box = box
        clicked = _answer(box)
        self._update_box = None
        if clicked is stop and self._downloading:
            self.cancel_update()

    def cancel_update(self):
        """Stop the download (updates.download checks between chunks)."""
        if self._downloading:
            self._update_cancel = True

    def _copy_update_error(self):
        """Copy error: what went wrong, where, for the user to send to the developer."""
        mw = self.mw
        usage.used("update-copy-error")
        QApplication.clipboard().setText(self._update_detail or self._update_err)
        mw.toast(_("Error details copied: paste them into a message to the developer."),
                   "ok")

    def _update_report(self, rel, err: str, trace: str = "", step: str = "download") -> str:
        """Copy error's text: everything needed to find the cause, nothing private
        beyond what the error itself says."""
        from datetime import UTC, datetime

        from soundboard import __version__
        from soundboard.core.diagnostics.applog import windows_name
        done, total = self._update_got
        lines = [
            f"Onion Board update failed ({step}), try {self._update_fails + 1}",
            f"From {__version__} to {rel.version}",
            f"Windows: {windows_name()}  frozen: {bool(getattr(sys, 'frozen', False))}",
            f"Time (UTC): {datetime.now(UTC):%Y-%m-%d %H:%M:%S}",
            f"URL: {rel.asset_url}",
            f"File: {updates.installer_path(rel)}",
            f"Got: {done} of {total or rel.size or '?'} bytes",
            f"Error: {err}",
        ]
        if trace:
            lines += ["", trace.strip()]
        return "\n".join(lines)

    def download_update(self, auto: bool = False, next_start: bool = False):
        """Fetch the new version's installer on a thread (updates.download). `auto`:
        found as the app started, it installs itself once it's here (_on_update_ready).
        `next_start`: the loading screen's download going on (_carry_on), counted then."""
        mw = self.mw
        rel = self.release
        if rel is None or self._downloading:
            return
        if not net.allowed(updates.FEATURE):   # switched off since it was found
            mw.toast(html.escape(net.off_message(updates.FEATURE)), "warn")
            return
        self._auto_install, self._next_start = auto, next_start
        if auto:
            mw.toast(_("Onion Board {version} is out: downloading it now. The app restarts "
                       "by itself to install it when it's done.", version=rel.version),
                     "ok", 8000)
        self._downloading = True
        self._update_cancel = False
        self._update_err = ""
        self._update_got = (0, rel.size or 0)
        netlog.cause(updates.FEATURE,
                     f"Installing Onion Board {rel.version} by itself (found as the app started)"
                     if auto or next_start
                     else f"You clicked to download Onion Board {rel.version}")
        if not next_start:
            usage.maybe_send(mw.cfg, one=usage.update_event(rel.version))
        self._show_update_state()
        last = [-1]

        def progress(done, total):
            pct = min(done * 100 // total, 100) if total else done // (1024 * 1024)
            if pct != last[0]:
                last[0] = pct
                mw.bridge.update_progress.emit(done, total)

        def failed(e):   # never leave the card stuck
            import traceback
            self._update_reason = updates.failure_reason(e)
            self._update_detail_next = "".join(traceback.format_exception(e, limit=8))
            return None, errors.plain(e)
        self._update_detail_next = ""
        self._update_reason = "unknown"
        worker.start(lambda: (updates.download(rel, progress,
                                             lambda: mw._shut_down or self._update_cancel),
                            ""),
                   mw.bridge.update_ready, "update-download", error=failed, owner=mw)

    def repair(self):
        """Repair, on the card about one of the app's own files missing or damaged: the
        newest version, downloaded and installed over this one (the same one, mostly). A
        copy that can't install itself gets the download page."""
        mw = self.mw
        if self._downloading or self._installing:
            return
        usage.used("app-repair")
        if not updates.can_install():
            QDesktopServices.openUrl(QUrl(updates.RELEASES))
            return
        netlog.cause(updates.FEATURE, "You clicked Repair")
        from soundboard import __version__

        def find():
            try:
                rel = updates.latest()
            except OSError as e:   # no internet: theirs to put right, not an error of ours
                raise updates.UpdateError(errors.plain(e), updates.failure_reason(e)) from e
            if rel is None or not rel.asset_url or updates.newer(__version__, rel.version):
                raise updates.UpdateError(_("the download failed"), "no-release")
            return rel
        mw.impctl._on_worker(find, self._on_repair, "repair-check")

    def _on_repair(self, rel, e):
        mw = self.mw
        if rel is None:
            # (its card is gone, and the next one only comes at the next start)
            action = (_("Try again"), self.repair)
            if getattr(e, "reason", "") == "no-release":
                action = (_("Open the download page"),
                          lambda: QDesktopServices.openUrl(QUrl(updates.RELEASES)))
            mw.tell(_("Couldn't update"), errors.plain(e), "error", action=action)
            return
        if self._downloading or self._installing:
            return
        self.release, self._update_file = rel, None
        self._update_err, self._update_fails = "", 0
        self.download_update()

    def _on_update_progress(self, done, total):
        mw = self.mw
        if self._downloading and qt_valid(mw):
            self._update_got = (int(done), int(total or 0))
            self._show_update_state()

    def _on_update_ready(self, path, err: str):
        mw = self.mw
        if not qt_valid(mw) or mw._shut_down:
            return
        self._downloading = False
        auto, self._auto_install = self._auto_install, False
        box, self._update_box = self._update_box, None
        if box is not None and qt_valid(box):
            box.reject()   # the Downloading box: done, one way or the other
        rel = self.release
        if rel is None:
            return
        if path is None and self._update_cancel:   # Cancel: back to "Update to …"
            self._update_cancel = False
            usage.used("update-cancelled")
            self._update_got = (0, 0)
            self._show_update_state()
            return
        if path is None:
            self._update_detail = self._update_report(rel, err,
                                                      getattr(self, "_update_detail_next", ""))
            self._update_fails += 1
            self._update_err = errors.plain(err) or _("the download failed")
            usage.used("update-download-failed")
            self._remember_failure(rel.version, "download", self._update_reason)
            self._show_update_state()
            if self._next_start:   # nobody asked for it: the card says so, no message
                return
            url = rel.url
            mw.tell(_("Couldn't update"),
                      _("Onion Board {version} couldn't be downloaded: {rstrip}.",
                        version=rel.version, rstrip=errors.plain(err).rstrip('.')), "error",
                      action=(_("Open the download page"),
                              lambda: QDesktopServices.openUrl(QUrl(url))))
            return
        self._update_file = path
        self._update_err, self._update_fails = "", 0
        self._show_update_state()
        if self._next_start:
            return   # too slow for the loading screen: the card says it, or the next start
        if mw.tray is not None and not mw.isVisible():
            if auto and self._in_tray():
                self._quiet_tries = 0
                self._install_hidden()
            else:   # maybe mid-game: don't pop a question, just say so
                self._say_ready(rel)
            return
        if QApplication.activeModalWidget() is not None:
            return   # something else is open: the card says Restart to update
        # installing itself: not over a sound that's playing (then it asks, as always)
        self.install_update(ask=not (auto and not mw.engine.playing()))

    def _say_ready(self, rel):
        tray = self.mw.tray
        if tray is None:
            return
        traycalls.say(tray, "Onion Board", _("Version {version} is ready to install: "
                                             "open Onion Board and click Restart to "
                                             "update.", version=rel.version), ms=8000)

    def _in_tray(self) -> bool:
        """Only the tray icon shows: no window, no floating Bun."""
        mw = self.mw
        return mw.tray is not None and not mw.isVisible() and not mw.bunctl.bun_up()

    def _install_hidden(self):
        """Started into the tray with the update here: install it with nothing on screen,
        once no game, sound or call would notice. People who start it with Windows and
        only use the hotkeys never open the window, so waiting for a click there left
        them on the old version for good. The window opened meanwhile: the card has it."""
        mw = self.mw
        if (not qt_valid(mw) or mw._shut_down or self._update_file is None
                or self._installing or not mw.cfg.update_auto or not self._in_tray()):
            return
        if mw.engine.playing() or tips.fullscreen_in_front():
            self._on_quiet(False)
            return
        from engine.capture import appaudio
        worker.start(lambda: not appaudio.someone_talking(), mw.bridge.update_quiet,
                     "update-quiet-check", error=lambda e: True, owner=mw)

    def _on_quiet(self, quiet: bool):
        """_install_hidden's answer: install it, or look again in a minute."""
        mw = self.mw
        if not qt_valid(mw) or mw._shut_down or self.release is None or not self._in_tray():
            return
        if quiet and not mw.engine.playing():
            self.install_update(ask=False)
            return
        self._quiet_tries += 1
        if self._quiet_tries == QUIET_TELL:
            self._say_ready(self.release)
        QTimer.singleShot(QUIET_MS, mw, self._install_hidden)

    def install_update(self, ask: bool = True):
        """Ask (unless not `ask`: installing by itself, _on_update_ready), then close
        the app and let the downloaded installer replace it (it opens the app again
        when it's done)."""
        mw = self.mw
        rel, path = self.release, self._update_file
        if rel is None or path is None:
            return
        if not ask:
            log.info("installing %s by itself", rel.version)
            usage.used("update-auto")
            self._start_install(rel, path)
            return
        box = _card(mw, _("Install the update"),
                    _("Onion Board closes, installs the new version and opens again by itself, "
                      "usually within a minute. Sounds that are playing stop."),
                    subtitle=_("Onion Board {version} is ready. Restart now to install it?",
                               version=rel.version), icon="download")
        now = box.frame.add_button(_("Restart now"), primary=True)
        box.frame.add_button(_("Later"))
        box.focus_first(now)
        clicked = _answer(box)
        if clicked is not now:
            usage.used("update-later")
            return
        self._start_install(rel, path)

    def _start_install(self, rel, path: Path):
        mw = self.mw
        if self._installing:
            return
        if not path.is_file():   # removed meanwhile: fetch it again
            self._update_file = None
            self.download_update()
            return
        if mw.after_clips(lambda: self._start_install(rel, path)):   # (it ends the app)
            return
        mw.cfg.update_pending = rel.version
        mw.cfg.save()
        # before it starts: the installer closes the app as soon as it runs, which can be
        # before start_install is back. Ended that way, it's no crash or freeze to count
        exitwatch.closed_by_windows()
        self._installing = True

        def failed(e):
            import traceback
            return rel, e, traceback.format_exc(limit=8)
        # on a thread: Windows checks a freshly downloaded installer before it runs it,
        # and the window stayed frozen meanwhile (for good, when that check hung)
        hidden = self._in_tray()   # then the new version starts there too
        worker.start(lambda: (rel, updates.start_install(path, rel.sha256, rel.version, hidden),
                              ""),
                   mw.bridge.update_started, "update-start-install", error=failed, owner=mw)

    def _on_update_started(self, rel, e, trace: str):
        """start_install's answer: started (None), so the app quits; else what it raised."""
        mw = self.mw
        self._installing = False
        if e is None:
            mw.quit_app()
            return
        log.warning("couldn't start the update installer: %s", e)
        exitwatch.staying()
        mw.cfg.update_pending = ""
        mw._save_later()
        self._update_detail = self._update_report(rel, errors.plain(e), trace, "install")
        self._update_fails += 1
        self._update_err = errors.plain(e)
        self._launch_failed(rel, e)
        self._show_update_state()   # "Couldn't update", click to try again
        mw.tell(_("Couldn't update"),
                  _("The installer couldn't be started ({e}). You can download it "
                    "from the release page instead.", e=errors.plain(e)), "error",
                  action=(_("Open the download page"),
                          lambda: QDesktopServices.openUrl(QUrl(updates.RELEASES))))

    def after_update(self):
        """At start: remove downloaded installers and, the first time after an update
        was started, say whether it worked; then What's new, once per version."""
        mw = self.mw
        pending, mw.cfg.update_pending = mw.cfg.update_pending, ""
        updates.cleanup_later()   # off the UI thread: a scanner can hold it
        if self._next_start and self._downloading:   # (_carry_on; the window is up now)
            mw.toast(_("The update is downloading slowly, so it carries on in the background. "
                       "It installs the next time you open Onion Board."), "ok", 8000)
        from soundboard import __version__
        if pending:
            mw._save_later()
            if not updates.finished(pending):
                self._update_failed(pending)
                return
            if self._repair_failed(pending):
                return
            mw.cfg.update_failures.pop(pending, None)
            log.info("updated to %s", __version__)
        self.whats_new(updated=bool(pending))

    def show_whats_new(self):
        """The header's version, clicked: the newest release's notes, any time."""
        mw = self.mw
        from soundboard.features.setup.guides import whatsnew
        dlg = whatsnew.WhatsNewDialog(mw, [whatsnew.current()])
        dlg.exec()
        page = dlg.page
        free_dialog(dlg)
        if page:
            mw.setctl.show_settings(page)

    def whats_new(self, updated: bool = False):
        """What's new in this version (whatsnew.py), if they haven't seen it: once,
        as a toast whose button opens it. Waits while the window is in the tray
        or the setup guide is about to run. `updated`: the app updated itself."""
        mw = self.mw
        from soundboard import __version__
        from soundboard.features.setup.guides import whatsnew
        if not mw.cfg.setup_done:   # the guide comes first; this waits for next time
            return
        if not mw.isVisible():   # started with Windows, in the tray: when it's opened
            self._whats_new_later = updated
            return
        notes = whatsnew.unseen(mw.cfg.whats_new_seen)
        if updates.newer(__version__, mw.cfg.whats_new_seen or "0"):
            mw.cfg.whats_new_seen = __version__
            mw._save_later()
        if notes:
            usage.used("whats-new-shown")
            mw.toast(_("Onion Board is up to date: version {version}.", version=__version__),
                     "ok", 10000,
                     action=(_("What's new"), lambda: self._open_whats_new(notes, updated)))
            return
        if not updated:
            return
        url = f"https://github.com/{updates.REPO}/releases/tag/v{__version__}"
        mw.toast(_("Onion Board is up to date: version {version}.", version=__version__),
                   "ok", 10000,
                   action=(_("What's new"), lambda: QDesktopServices.openUrl(QUrl(url))))

    def _open_whats_new(self, notes, updated: bool):
        """The toast's What's new button: the window, with its button to the settings."""
        mw = self.mw
        from soundboard.features.setup.guides import whatsnew
        dlg = whatsnew.WhatsNewDialog(mw, notes, updated)
        dlg.exec()
        page = dlg.page
        free_dialog(dlg)
        if page:
            usage.used("whats-new-page")
            mw.setctl.show_settings(page)

    def _repair_failed(self, pending: str) -> bool:
        """The same version was put over itself (Repair) and its file still doesn't load:
        an installer that stopped is said on the file's card, not as "up to date"."""
        mw = self.mw
        if not (nativeengine.failed() or nativedsp.FAULT):
            return False
        why = updates.install_failure()
        if why == "installed-elsewhere":   # it finished: the plain card says what's wrong
            return False
        log.warning("the repair of %s didn't finish: %s", pending, why)
        self.repair_stuck = True
        self._remember_failure(pending, "restart", why)
        mw._tell_engine_failed()
        return True

    def _update_failed(self, pending: str):
        mw = self.mw
        from soundboard import __version__
        log.warning("the update to %s didn't finish (still %s)", pending, __version__)
        usage.used("update-didnt-finish")
        self._remember_failure(pending, "restart", updates.install_failure())
        box = _card(mw, _("The update didn't finish"),
                    _("Onion Board {pending} wasn't installed; this is still {version}. You "
                      "can download it from its page and run it yourself.",
                      pending=pending, version=__version__), icon="warn", tone="warn")
        page = box.frame.add_button(_("Open the download page"), primary=True)
        box.frame.add_button(_("Close"))
        logb = (box.frame.add_button(_("Show the install log"), left=True)
                if updates.INSTALL_LOG.is_file() else None)
        box.focus_first(page)
        clicked = _answer(box)
        if clicked is page:
            QDesktopServices.openUrl(QUrl(updates.RELEASES))
        elif logb is not None and clicked is logb:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(updates.INSTALL_LOG)))
