"""The Settings page of the main window: opening it on a page (in the window's place, never a
pop-up), growing the mini player to fit it, closing it and keeping it for next time when
nothing it shows has changed.

MainWindow makes one ``SettingsControl`` (``MainWindow.setctl``); everything here runs on
the UI thread."""
from __future__ import annotations

import logging
import time
from collections.abc import Generator
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget
from shiboken6 import isValid as qt_valid

from soundboard.control.api import remote
from soundboard.ui.window.controller import Controller
from soundboard.ui.kit.layout.steps import finish, polish_steps, run_for
from soundboard.ui.window.taboff import LAZY_WAIT_MS, MIN_LOADING_S, STEP_S, TabLoading
from soundboard.ui.kit.dialogs.crashdialog import free_dialog as _free_dialog, rehome_crash_reports
from soundboard.features.setup.cardhome import give_back
from soundboard.ui.kit import lite

if TYPE_CHECKING:
    from soundboard.features.settings.settings import SettingsDialog
    from soundboard.features.sounds.editor.dialogs import EditDialog
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

SETTINGS_ROOM = QSize(480, 520)   # what Settings opened from the mini player grows it to
REBUILD_MS = 2000   # after a Settings that can't be kept closes, a new one is made ahead


class SettingsLoading(TabLoading):
    """The tabs' loading circle, in the tabs' place while Settings is made."""

    def __init__(self):
        super().__init__("settings")
        self.begun = False   # Settings is being made


def _holds_focus(w: QWidget) -> bool:
    """The keyboard focus is in `w`."""
    fw = QApplication.focusWidget()
    return fw is not None and w.isAncestorOf(fw)


def _polish(w: QWidget, size=None):
    """Style a hidden widget and its children now, and lay it out at `size` (Qt waits
    for the first show for both)."""
    w.ensurePolished()
    for c in w.findChildren(QWidget):
        c.ensurePolished()
    if size is not None:
        w.resize(size)
    for lay in [c.layout() for c in (w, *w.findChildren(QWidget))]:
        if lay is not None:
            lay.activate()



def free_dialog(dlg):
    """A closed Settings (or Edit sound) freed, Setup's Your mic card home first if it
    was still visiting (it stays in a closed Settings until Setup shows: cardhome)."""
    give_back(dlg)
    _free_dialog(dlg)

class SettingsControl(Controller):
    """The Settings page of one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        # windows beside the board, not over it: the one Settings, and an Edit
        # sound for each sound being edited
        self._settings_dlg: SettingsDialog | None = None
        self._spare_editor: EditDialog | None = None   # a closed one, reused (edit)
        self._settings_kept: SettingsDialog | None = None   # closed Settings, reused
        self._settings_kept_print = None
        # a Settings being made behind the circle (show_settings): its pieces still to
        # do, the circle in the tabs' place (gone if you went back to one) and its page
        self._making: Generator | None = None
        self._cover: SettingsLoading | None = None
        self._cover_page: str | None = None
        self._asked_at = 0.0

    def open_settings(self, page: str | None = None):
        """Settings as a page in the window, in the tabs' place (the rail stays, its
        cog selected): they apply as they change, and sounds and hotkeys keep working
        while it's up. [Done], Escape or any tab on the rail goes back to the tab you
        were on. Asked for again while up: the same page, on `page` if one is named."""
        mw = self.mw
        if mw._overlay_editor is not None:   # (it lies over this page)
            mw._overlay_editor.make_way()
        if self._making is not None:   # wanted at once: the rest of it now
            making, self._making = self._making, None
            finish(making)
        # asked for from Bun (his menu, a toast's button): the window comes back first,
        # or the page opened in a window nobody could see
        if mw.bunctl.bun_up():
            mw.bunctl.leave_bun_mode(False)
        dlg = self._settings_dlg
        fresh = dlg is None or not qt_valid(dlg)
        if dlg is not None and not fresh:
            if page:
                dlg.show_page(page)
        else:
            same = self._kept_is_same()
            dlg, self._settings_kept = self._settings_kept, None
            # nothing it shows changed since it closed: the same one, as it was left
            if dlg is not None and same:
                dlg.counting = True   # (one made ahead counts from its first real open)
                dlg.show_page(page or "audio")
                if getattr(dlg, "dev_combos", None):
                    dlg.audio._sync_devices()
            else:
                if dlg is not None and qt_valid(dlg):
                    free_dialog(dlg)
                from soundboard.features.settings.settings import SettingsDialog
                dlg = SettingsDialog(mw, page or "audio", lazy=True)
                dlg.finished.connect(lambda _r, d=dlg: self._settings_closed(d))
            self._settings_dlg = dlg
            mw._content.addWidget(dlg)
        mw._content.setCurrentWidget(dlg)
        mw.fitctl._fit_body_top()
        self._opening_settings = True   # (_refit: not closed again for being too small)
        try:
            mw.transctl._show_transport(refit=False)
            self._board_counts(False)
            if mw.fitctl.is_mini():
                self._grow_for_settings()
        finally:
            self._opening_settings = False
        mw.rail.select_foot(mw.gear)
        mw.newctl.follow()   # (Sounds out of sight, or back)
        # (Escape is for it now; fresh, not the back arrow: the mini player's swap
        # handed the focus on to it, ringed)
        if fresh or not _holds_focus(dlg):
            dlg.categories.setFocus(Qt.FocusReason.OtherFocusReason)
        self._uncover()
        return dlg

    # ---- made behind the loading circle
    def _kept_is_same(self) -> bool:
        """The closed Settings kept can be opened as it is (nothing it shows changed)."""
        dlg = self._settings_kept
        return (dlg is not None and qt_valid(dlg)
                and self._settings_print() == self._settings_kept_print)

    def show_settings(self, page: str | None = None):
        """The cog (or a link to a page) clicked: open_settings, but one that isn't made
        yet shows the tabs' loading circle and is made a piece at a time behind it, where
        the window stood still for half a second on a slower PC. Nothing is returned: it
        may not be up yet."""
        mw = self.mw
        if self._cover is not None:
            self._cover_page = page or self._cover_page
            return
        up = self._settings_dlg is not None and qt_valid(self._settings_dlg)
        if (up or not mw.isVisible() or mw.bunctl.bun_up() or mw.fitctl.is_mini()
                or (self._making is None and self._kept_is_same())):
            self.open_settings(page)   # made already, or no room here for the circle
            return
        self._cover_page = page
        self._asked_at = time.perf_counter()
        self._cover = cover = SettingsLoading()
        mw._content.addWidget(cover)
        mw._content.setCurrentWidget(cover)
        cover.setFocus(Qt.FocusReason.OtherFocusReason)   # (not left on the page hidden)
        mw.transctl._show_transport(refit=False)   # (as Settings: it doesn't go later)
        mw.rail.select_foot(mw.gear)
        mw.newctl.follow()
        if self._making is not None:   # (left while it was made, and back)
            return
        self._making = self._make_steps(page or "audio")

        def begin():   # once the circle is on screen, or after a moment if no frame comes
            if not cover.begun:
                cover.begun = True
                self._step()
        cover.painted.connect(lambda: QTimer.singleShot(0, mw, begin),
                              Qt.ConnectionType.SingleShotConnection)
        QTimer.singleShot(LAZY_WAIT_MS, mw, begin)

    def _make_steps(self, page: str):
        """A closed Settings on `page`, made and styled a piece at a time, then kept for
        open_settings (with what it shows from before: a change meanwhile makes another)."""
        shows = self._settings_print()
        from soundboard.features.settings.settings import SettingsDialog
        yield
        dlg = SettingsDialog(self.mw, page, lazy=True, count=False, steps=True)
        dlg.hide()
        try:
            yield from dlg.build_steps
        except Exception:
            dlg.deleteLater()
            raise
        del dlg.build_steps
        dlg.finished.connect(lambda _r: self._settings_closed(dlg))
        yield from polish_steps(dlg)
        self._settings_kept, self._settings_kept_print = dlg, shows

    def _step(self):
        """The next pieces of the Settings being made; all made, it's opened, unless you
        went back to a tab meanwhile (it's kept for the next click)."""
        mw = self.mw
        if self._making is None or mw._shut_down:
            return
        try:
            done = run_for(self._making, STEP_S)
        except Exception:   # (reported as any other) the next click tries again
            self._making = None
            self._uncover()
            raise
        if done is not True:
            QTimer.singleShot(0, mw, self._step)
            return
        self._making = None
        left = MIN_LOADING_S - (time.perf_counter() - self._asked_at)
        QTimer.singleShot(max(0, int(left * 1000)), mw, self._put_in)

    def _put_in(self):
        if self._cover is not None and not self.mw._shut_down:
            self.open_settings(self._cover_page)

    def _uncover(self):
        """The circle gone; Settings not up in its place: back to the tab it was on."""
        mw = self.mw
        cover, self._cover = self._cover, None
        if cover is not None:
            if mw._content.currentWidget() is cover:
                mw._content.setCurrentWidget(mw._tabs_area)
                mw.transctl._show_transport(refit=False)
                mw.rail.select_foot(None)
                mw.newctl.follow()
                mw.tabs.currentWidget().setFocus(Qt.FocusReason.OtherFocusReason)
            mw._content.removeWidget(cover)
            cover.deleteLater()

    def open_audio(self, tab: str):
        """Settings → Audio on one of its tabs (AudioTabs.keys)."""
        dlg = self.open_settings("audio")
        dlg.audio_tabs.open_tab(tab)
        return dlg

    def _board_counts(self, on: bool):
        """The tabs hidden behind Settings don't count towards the room the window
        needs (a stack takes its widest page's): the board needs 464 px, Settings fits
        in less, so a 440 px window stayed the mini player with Settings out of sight."""
        mw = self.mw
        policy = QSizePolicy.Policy.Preferred if on else QSizePolicy.Policy.Ignored
        mw._tabs_area.setSizePolicy(policy, policy)
        if hasattr(mw.fitctl, "_fit"):
            mw.fitctl._refit(hop=True)

    def _grow_for_settings(self):
        """Settings asked for from the mini player: the window grows to the smallest
        size that shows them (SETTINGS_ROOM, or what the window needs), on the screen."""
        mw = self.mw
        from soundboard.ui.kit.layout import fit
        screen = fit.screen_room(mw)
        for _try in range(4):
            size = mw._pages.size()
            need = mw.fitctl._fit.fit(size).expandedTo(SETTINGS_ROOM)
            if (not mw.fitctl.is_mini() and size.width() >= need.width()
                    and size.height() >= need.height()):
                break
            grow = need.expandedTo(size) - size
            w, h = mw.width() + grow.width(), mw.height() + grow.height()
            mw.resize(min(w, screen.width()), min(h, screen.height()))
            mw.fitctl._refit()

    def settings_open(self) -> bool:
        mw = self.mw
        dlg = self._settings_dlg
        return dlg is not None and qt_valid(dlg) and mw._content.currentWidget() is dlg

    def settings_up(self) -> bool:
        """Settings, or the loading circle in its place, is what's showing."""
        return self._cover is not None or self.settings_open()

    def close_settings(self):
        """Back from Settings to the tabs, as [Done] does (nothing to undo: it's live)."""
        self._uncover()   # (still being made: kept for the next click)
        if self.settings_open() and self._settings_dlg is not None:   # (settings_open checked)
            self._settings_dlg.accept()

    def _settings_closed(self, dlg):
        mw = self.mw
        if self._settings_dlg is dlg:
            self._settings_dlg = None
        had_focus = getattr(dlg, "had_focus", False) or _holds_focus(dlg)
        mw._content.setCurrentWidget(mw._tabs_area)
        mw._content.removeWidget(dlg)
        mw.fitctl._fit_body_top()
        mw.transctl._show_transport(refit=False)
        self._board_counts(True)
        mw.rail.select_foot(None)
        mw.newctl.follow()   # (Sounds out of sight, or back)
        if had_focus:   # (not left on a page that's gone)
            mw._focus_sounds_page(mw.tabs.currentIndex())
            if not _holds_focus(mw._tabs_area):
                mw.tabs.currentWidget().setFocus(Qt.FocusReason.OtherFocusReason)
        mw.resourcectl.idle_soon()   # kept a minute (a search built every page: 24 MB)
        if self._settings_reusable(dlg):   # opened again as it is: no 100-300 ms rebuild
            # (pages with live state shown: each built afresh when it's shown again)
            dlg.mark_stale(mw.SETTINGS_LIVE_PAGES)
            rehome_crash_reports(dlg)
            old, self._settings_kept = self._settings_kept, dlg
            self._settings_kept_print = self._settings_print()
            if old is not None and old is not dlg and qt_valid(old):
                QTimer.singleShot(0, lambda: free_dialog(old))
        else:   # freed once its finished signal is over (deleting it inside that crashed)
            QTimer.singleShot(0, lambda: free_dialog(dlg))
            # built again while nothing's going on, or every later open built Settings
            # from scratch (80-140 ms, seconds on a busy PC)
            # (its first page only, as at start: the rest are built when clicked)
            QTimer.singleShot(REBUILD_MS, self._prebuild_settings)
        mw.hkctl.register_hotkeys()   # in case a capture was cancelled

    @staticmethod
    def _settings_reusable(dlg) -> bool:
        return qt_valid(dlg) and not dlg.search_box.text()

    def _settings_print(self) -> str:
        """What a kept Settings shows: the config (less what it doesn't show) and the
        device lists. Anything else changed since it closed: a new one is built."""
        mw = self.mw
        from dataclasses import fields
        c = mw.cfg
        state = {f.name: getattr(c, f.name) for f in fields(c)
                 if f.name not in mw.SETTINGS_PRINT_SKIP and not f.name.startswith("stats_")}
        state["radio"] = bool(c.radio.get("count_plays"))   # (the one thing it shows of it)
        for key, cb in (("~mic", mw.cb_mic), ("~mon", mw.cb_mon), ("~route", mw.cb_route)):
            state[key] = (
                [cb.itemData(i) for i in range(cb.count())], cb.currentIndex())
        # the remote add-ons (Add-ons' Onion Pocket row): got or removed on its tab
        state["~remote"] = [(i.id, i.version, id(a)) for i, a in
                            getattr(getattr(mw, "remctl", None), "remote_addons", [])]
        return repr(sorted(state.items()))

    def preload_dialogs(self):
        """A Settings (its first page) and an Edit sound made now, closed, so the first
        click of the cog or Edit opens at once (each takes 100-300 ms). Not run at start:
        they'd wait in RAM. Lite mode: neither."""
        if lite.on():
            return
        self._prebuild_settings()
        remote.answer_waiting()   # a Stream Deck press meanwhile: between the two
        self.prebuild_editor()

    def prebuild_editor(self):
        """A closed Edit sound made ahead (~250 ms, ~1 s on a slower PC), unless one is
        kept or open already (closing it keeps it), there's no sound to show, or the
        window is going. Behind the loading screen, or the theme cover."""
        mw = self.mw
        if (self._spare_editor is not None or mw.editctl._editors or not mw.cfg.sounds
                or getattr(mw, "_quitting", False) or not qt_valid(mw)):
            return
        d = mw.editctl._new_editor(mw.cfg.sounds[0], "sound")
        d.hide()
        _polish(d)
        self._spare_editor = d

    def _prebuild_settings(self):
        """A closed Settings made ahead (its first page; the rest when clicked),
        unless one is up or kept already, or the window is going. Lite mode: never
        (built on its first open)."""
        mw = self.mw
        if (lite.on() or self._settings_dlg is not None or self._settings_kept is not None
                or getattr(mw, "_quitting", False) or not qt_valid(mw)):
            return
        from soundboard.features.settings.settings import SettingsDialog
        dlg = SettingsDialog(mw, "audio", lazy=True, count=False)   # counted when opened
        dlg.hide()
        dlg.finished.connect(lambda _r, d=dlg: self._settings_closed(d))
        _polish(dlg, mw._content.size())
        self._settings_kept, self._settings_kept_print = dlg, self._settings_print()

    def _drop_spare_dialogs(self) -> bool:
        """Free closed dialogs when the resource monitor asks for memory back. True: there
        were some."""
        some = False
        for attr in ("_spare_editor", "_settings_kept"):
            d = getattr(self, attr, None)
            setattr(self, attr, None)
            if d is not None and qt_valid(d):
                free_dialog(d)
                some = True
        return some
