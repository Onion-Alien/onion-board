"""The main window's tabs: which are on and shown (some need the internet), switching them
on and off from Settings > Tabs or their right-click menu, the More tabs menu for the
ones that are off, moving a tab's place, the keys that
step through tabs, and counting which tab was opened.

MainWindow makes one ``TabControl`` (``MainWindow.tabctl``); everything here runs on the
UI thread."""
from __future__ import annotations

import linecache
import logging
import sys
import time
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
import shiboken6
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget

from soundboard.control.hotkeys import winkeys
from soundboard.online.network import net
from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit import a11y
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.layout.focuschain import next_in_focus, previous_in_focus, release_on_delete
from soundboard.ui.kit.layout.layouts import delete_strays
from soundboard.ui.kit.layout.steps import WAITING, finish_making, polish_steps, run_for
from soundboard.ui.kit.dialogs.crashdialog import free_dialog
from soundboard.ui.kit.controls.hotkeypick import HotkeyDialog, pretty_key
from soundboard.ui.window import taboff
from soundboard.ui.window.taboff import LAZY_WAIT_MS, MIN_LOADING_S, STEP_S
from soundboard.ui.window.controller import Controller
from soundboard.ui.window.tabs.livedot import set_tab_live
from soundboard.ui.rail.tabinfo import TAB_INDEX, TAB_KEYS, TABS
from soundboard.ui.rail.railtabs import set_tab_new

if TYPE_CHECKING:
    # (the tabs' own code is imported when a tab is made: windowtabs._make_tab)
    from soundboard.features.triggers.triggerstab import TriggersTab
    from soundboard.features.voice.voicepanel import VoicePanel
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

# made only when first opened (a circle going round until then: taboff.TabLoading), so
# a board that never opens them never pays for them. Voice actions can also load the panel
# from another tab. Triggers stays ready so Onion Watch can run in the background.
LAZY = ("radio", "apps", "store", "pocket", "voice", "autoplay", "upnext")
# ...and when it's waiting on something (Radio's stations and map), it looks again this
# often, at most this long: then it comes on as it is (its own "finding stations" shows)
WAIT_MS = 16
READY_MAX_S = 10.0
# Release RAM puts these back to their circle when they're built but out of sight and
# idle (drop_idle_tabs): ~10-50 MB each that nothing else gives back. Made again, the
# way they were first made, when next opened. Voice only while nothing in it is on,
# paused, speaking or downloading (VoicePanel.can_unload).
DROPPABLE = {"store": "StoreTab", "radio": "RadioTab", "pocket": "PocketTab",
             "voice": "VoicePanel"}
# ...an automatic release only drops one left at least this long ago (a manual one,
# any): one used now and then isn't made again every few minutes
DROP_AFTER_S = 600.0
# ...but Voice, the biggest (20 MB and more, for a glance at it), only this long: it's made
# from what's saved, back as it was in under a second. The idle release
# (ResourceControl.idle_release: Voice, closed Settings and Edit sound, pictures) runs this
# long after a tab is left, one of those is closed or the window is hidden
IDLE_AFTER_S = 60.0

# a saved key (winkeys' names, by Windows key code) -> Qt's, for a tab's own key;
# letters, digits, F-keys and the numpad go by their ranges (qt_keys)
_QT_KEY = {0x20: Qt.Key.Key_Space, 0x0D: Qt.Key.Key_Return, 0x09: Qt.Key.Key_Tab,
           0x1B: Qt.Key.Key_Escape, 0x08: Qt.Key.Key_Backspace, 0x2D: Qt.Key.Key_Insert,
           0x2E: Qt.Key.Key_Delete, 0x24: Qt.Key.Key_Home, 0x23: Qt.Key.Key_End,
           0x21: Qt.Key.Key_PageUp, 0x22: Qt.Key.Key_PageDown, 0x26: Qt.Key.Key_Up,
           0x28: Qt.Key.Key_Down, 0x25: Qt.Key.Key_Left, 0x27: Qt.Key.Key_Right,
           0x13: Qt.Key.Key_Pause, 0x2C: Qt.Key.Key_Print, 0x91: Qt.Key.Key_ScrollLock,
           0x14: Qt.Key.Key_CapsLock, 0x90: Qt.Key.Key_NumLock, 0x5D: Qt.Key.Key_Menu,
           0xBA: Qt.Key.Key_Semicolon, 0xBB: Qt.Key.Key_Equal, 0xBC: Qt.Key.Key_Comma,
           0xBD: Qt.Key.Key_Minus, 0xBE: Qt.Key.Key_Period, 0xBF: Qt.Key.Key_Slash,
           0xC0: Qt.Key.Key_QuoteLeft, 0xDB: Qt.Key.Key_BracketLeft,
           0xDC: Qt.Key.Key_Backslash, 0xDD: Qt.Key.Key_BracketRight,
           0xDE: Qt.Key.Key_Apostrophe, 0xB3: Qt.Key.Key_MediaTogglePlayPause,
           0xB0: Qt.Key.Key_MediaNext, 0xB1: Qt.Key.Key_MediaPrevious,
           0xAF: Qt.Key.Key_VolumeUp, 0xAE: Qt.Key.Key_VolumeDown, 0xAD: Qt.Key.Key_VolumeMute}
_QT_PAD = {0x6A: Qt.Key.Key_Asterisk, 0x6B: Qt.Key.Key_Plus, 0x6D: Qt.Key.Key_Minus,
           0x6E: Qt.Key.Key_Period, 0x6F: Qt.Key.Key_Slash}


def qt_keys(combo: str) -> QKeySequence | None:
    """'ctrl+shift+f5' as Qt's key sequence, or None for a key Qt can't take (a MIDI
    pad, a mouse button): a tab's key works only while the window is in front."""
    got = winkeys.parse(combo) if combo else None
    if got is None:
        return None
    mods, vk = got
    mod = Qt.KeyboardModifier.NoModifier
    for flag, m in ((winkeys.MOD_CONTROL, Qt.KeyboardModifier.ControlModifier),
                    (winkeys.MOD_ALT, Qt.KeyboardModifier.AltModifier),
                    (winkeys.MOD_SHIFT, Qt.KeyboardModifier.ShiftModifier),
                    (winkeys.MOD_WIN, Qt.KeyboardModifier.MetaModifier)):
        if mods & flag:
            mod |= m
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:   # digits, letters: the same codes
        key = Qt.Key(vk)
    elif 0x70 <= vk <= 0x87:
        key = Qt.Key(Qt.Key.Key_F1.value + vk - 0x70)
    elif 0x60 <= vk <= 0x69 or vk in _QT_PAD:
        mod |= Qt.KeyboardModifier.KeypadModifier
        key = Qt.Key(Qt.Key.Key_0.value + vk - 0x60) if vk <= 0x69 else _QT_PAD[vk]
    elif vk in _QT_KEY:
        key = _QT_KEY[vk]
    else:
        return None
    return QKeySequence(key | mod)


def _focus_back(was: QWidget | None):
    """Swapping a tab's page out made Qt hand the keyboard focus to the next control
    (the side bar's first button, drawn with its focus ring): give it back to `was`."""
    if (was is not None and shiboken6.isValid(was) and was.isVisible()
            and QApplication.focusWidget() is not was):
        was.setFocus(Qt.FocusReason.OtherFocusReason)


def _tab_order_after(before: QWidget, page: QWidget):
    """A page made after the window: Qt put its controls at the end of Tab's order, so
    Tab from the side rail skipped it. They go back where the page is (after `before`)."""
    chain: list[QWidget] = []
    w: QWidget | None = page
    while w is not None and (w is page or page.isAncestorOf(w)):   # (together, at the end)
        if w.focusPolicy() != Qt.FocusPolicy.NoFocus:
            chain.append(w)
        w = next_in_focus(w)
        if w is page:
            break
    for first, second in zip((before, *chain), chain):
        QWidget.setTabOrder(first, second)


class TabControl(Controller):
    """The tabs of one MainWindow (``mw``)."""
    LAZY = LAZY

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self._key_shortcuts: list[QShortcut] = []
        # LAZY tabs being made a piece at a time (_make_steps), and the ones done, waiting
        # to be put in (windowtabs._made_tab)
        self._making: dict[str, Generator] = {}
        self.made: dict[str, Any] = {}
        self._make_start: dict[str, tuple[float, float]] = {}   # (began, longest piece)
        self._opened_at: dict[str, float] = {}   # when each one's circle came up
        self._wanted: dict[str, list[Callable[[], None]]] = {}   # when_made's, called once in
        self._shown_key = ""                     # the tab on screen (note_tab)...
        self._left_at: dict[str, float] = {}     # ...and when each other one was left
        # where you were on the Voice tab when it was let go (VoicePanel.place)
        self._voice_place: tuple[list[tuple[str, str]], int] | None = None

    def _radio_live(self, on: bool):
        mw = self.mw
        achievements.live("radio", on)
        set_tab_live(mw.tabs, mw.tabs.indexOf(mw.radio_page), on,
                     mw.radio.live_tip(), "radio")

    def _focus_open_tab(self):
        """The window's first focus: the open tab's page (Ctrl+V on Sounds works at
        once). Left to Qt, a window shown with nothing focused focuses its first
        focusable widget as if Tab were pressed: the Sounds rail button, with its
        keyboard ring, whatever tab was open, so it looked like a second picked tab."""
        mw = self.mw
        if (fw := mw.focusWidget()) is not None and not mw.rail.isAncestorOf(fw):
            return   # something else has it already
        if (page := mw.tabs.currentWidget()) is not None:
            page.setFocus(Qt.FocusReason.OtherFocusReason)

    def tab_on(self, key: str) -> bool:
        """Whether a tab (taboff.KEYS) is switched on in Settings > Tabs."""
        mw = self.mw
        return key not in mw.cfg.tabs_off

    def needs_online(self, key: str) -> bool:
        """In Offline mode, whether a tab is of no use at all: Radio, Community, and
        Triggers until Onion Watch is installed (its page is only the Get button). Those
        are hidden, and + More tabs doesn't offer them."""
        mw = self.mw
        if not net.offline():
            return False
        if key in ("radio", "store"):
            return True
        if key == "triggers":
            has = getattr(mw.triggers, "has_addon", None)   # (switched off: a stand-in)
            if has is not None:
                return not has()
            from soundboard.addons import watchaddon
            return watchaddon.installed() is None and watchaddon.local_zip() is None
        if key == "pocket":   # until Onion Pocket is installed, its page is only Get
            from soundboard.addons import pocketaddon
            return pocketaddon.installed() is None and pocketaddon.local_zip() is None
        return False

    def tab_shown(self, key: str) -> bool:
        """Whether a tab is in the tab bar: switched on, and of use (needs_online)."""
        return self.tab_on(key) and not self.needs_online(key)

    def _more_tab_keys(self) -> list[str]:
        """The tabs + More tabs offers: switched off, and of use (not Radio offline)."""
        return [k for k in taboff.KEYS if not self.tab_on(k) and not self.needs_online(k)]

    def _update_more_tabs(self):
        self.mw.btn_more_tabs.setVisible(bool(self._more_tab_keys()))

    def _fill_more_tabs(self, menu: QMenu):
        """+ More tabs: a card for each tab that's switched off, with what it's good
        for (click: it's added and opened), then Settings > Tabs to pick them all."""
        mw = self.mw
        from soundboard.ui.window.tabs import moretabs
        off = [(k, *TABS[TAB_INDEX[k]]) for k in self._more_tab_keys()]
        self._more_added = False
        usage.used("more-tabs-opened")
        moretabs.fill(menu, off, self._add_from_more, lambda: mw.setctl.show_settings("tabs"))

    def _more_tabs_hidden(self):
        """+ More tabs closed: counted when nothing was added (a pick's triggered
        signal comes after the menu hides, so this looks once that's through)."""
        def check():
            if not getattr(self, "_more_added", True):
                usage.used("more-tabs-closed")
            self._more_added = True
        QTimer.singleShot(0, check)

    def _add_from_more(self, key: str):
        self._more_added = True
        usage.used(f"more-tabs-added-{key}")
        self._add_tab(key)

    def _add_tab(self, key: str):
        mw = self.mw
        self.set_tab_on(key, True)
        mw.tabs.setCurrentIndex(TAB_INDEX[key])

    def open_up_next(self):
        """The Up next pop-up's Open in a tab: its tab, added to the rail if it's off."""
        usage.used("upnext-tab-opened")
        log.info("Up next opened in its tab (%s)",
                 "it was there" if self.tab_on("upnext") else "added")
        self._add_tab("upnext")

    def tab_menu(self, i: int) -> QMenu:
        mw = self.mw
        key = TAB_KEYS[i]
        menu = QMenu(mw)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        if mw.tipctl._tab_info_at(i) is not None:
            menu.addAction(icons.icon("info"), _("About this tab"),
                           lambda: mw.tipctl._show_tab_info(i))
            menu.addSeparator()
        if key in taboff.KEYS:
            act = menu.addAction(icons.icon("offline"), _("Hide this tab"))
            act.triggered.connect(lambda: self.hide_tab(key))
        else:
            act = menu.addAction(icons.icon("check"), _("This tab is always shown"))
            act.setEnabled(False)
        menu.addSeparator()
        menu.addAction(icons.icon("settings"), _("Choose tabs in Settings"),
                       lambda: mw.setctl.show_settings("tabs"))
        # the key that jumps here: Ctrl+1... clash with pads' keys, so it can be changed
        menu.addSeparator()
        combo = self.tab_key(key)
        if combo:
            hk = menu.addMenu(icons.icon("keyboard"), _("Hotkey: {hotkey}",
                                                        hotkey=pretty_key(combo)))
            hk.addAction(icons.icon("keyboard"), _("Change"), lambda: self.set_tab_key(key))
            hk.addAction(icons.icon("trash"), _("Remove hotkey"),
                         lambda: self.set_tab_key(key, ""))
        else:
            menu.addAction(icons.icon("keyboard"), _("Set hotkey"),
                           lambda: self.set_tab_key(key))
        return menu

    def _shown_buttons(self) -> list:
        mw = self.mw
        return [b for b in mw.rail.buttons
                if b.index < mw.tabs.count() and mw.tabs.isTabVisible(b.index)]

    def tab_key(self, key: str, n: int | None = None) -> str:
        """The combo that jumps to tab `key` ("" = none): its own (Config.tab_keys), or
        Ctrl+its place among the shown tabs on the rail (`n`, from 1) up to 9, unless
        another tab took that one."""
        mw = self.mw
        if key in mw.cfg.tab_keys:
            return mw.cfg.tab_keys[key]
        if n is None:
            n = next((n for n, b in enumerate(self._shown_buttons(), 1)
                      if b.index == TAB_INDEX[key]), None)
        combo = f"ctrl+{n}" if n and n <= 9 else ""
        if mw.cfg.number_keys == "ctrl":   # Ctrl+1... types a sound's number then
            return ""
        return "" if combo in mw.cfg.tab_keys.values() else combo

    def bind_tab_keys(self):
        """Ctrl+1... jump to the tabs by their places on the rail and the tabs' own keys
        to theirs, while the window is in front; made again when a key changes."""
        mw = self.mw
        for sc in self._key_shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._key_shortcuts = []
        own = {k: c for k, c in mw.cfg.tab_keys.items() if c and k in TAB_INDEX}
        for k, combo in own.items():
            seq = qt_keys(combo)
            if seq is not None:
                self._key_shortcuts.append(QShortcut(
                    seq, mw, activated=lambda k=k: self._open_tab(k)))  # pyright: ignore[reportCallIssue]  # signal keyword
        for n in range(1, 10):
            if f"ctrl+{n}" not in own.values() and mw.cfg.number_keys != "ctrl":
                self._key_shortcuts.append(QShortcut(
                    QKeySequence(f"Ctrl+{n}"), mw,  # pyright: ignore[reportCallIssue]  # signal keyword
                    activated=lambda n=n: self._ctrl_number(n)))
        mw.rail.key_for = lambda i, n: pretty_key(self.tab_key(TAB_KEYS[i], n))
        mw.rail.sync()

    def _ctrl_number(self, n: int):
        """Ctrl+n: the n-th shown tab, unless it has a key of its own instead."""
        shown = self._shown_buttons()
        if n <= len(shown) and TAB_KEYS[shown[n - 1].index] in self.mw.cfg.tab_keys:
            return
        self._go_tab(n - 1, absolute=True)

    def _open_tab(self, key: str):
        b = next((b for b in self._shown_buttons() if b.index == TAB_INDEX[key]), None)
        if b is not None:
            usage.used("tab-keys")
            b.click()

    def show_store(self, mode: str):
        """The Store tab, on one of its lists ("sounds", "voices" or "overlays")."""
        self.mw.tabs.setCurrentIndex(TAB_INDEX["store"])
        page = self.load_tab("store")
        if hasattr(page, "set_mode"):   # (switched off: a stand-in)
            page.set_mode(mode)

    def set_tab_key(self, key: str, combo: str | None = None):
        """Tab `key`'s own key (asks for it unless given; "" = none, not even Ctrl+n).
        One key opens one tab: another tab that had it loses it."""
        mw = self.mw
        if combo is None:
            d = HotkeyDialog(mw.hotkeys, mw, pads=False, in_app=_(
                "Opens this tab while Onion Board is in front.\nEsc = cancel."))
            combo = d.result_combo if d.exec() and d.result_combo else None
            free_dialog(d)
            mw.hkctl.register_hotkeys()   # the capture paused them
            if combo is None:
                return
        keys = {k: c for k, c in mw.cfg.tab_keys.items() if not combo or c != combo}
        keys[key] = combo
        mw.set_option("tab_keys", keys)
        usage.used("tab-key-set")
        self.bind_tab_keys()

    def hide_tab(self, key: str):
        """Hide a tab from its right-click menu, saying where to get it back."""
        mw = self.mw
        self.set_tab_on(key, False)
        usage.used(f"tab-hidden-{key}")
        mw.toast(_("{tab} hidden. Bring it back with + More tabs or Settings > Tabs.",
                     tab=TABS[TAB_INDEX[key]][0]))

    def mark_store_new(self):
        """A "New" pill on the Store tab until it's first opened (Config.store_seen):
        people who never looked in it find it; once opened, never again."""
        mw = self.mw
        i = TAB_INDEX["store"]

        def seen(cur: int):
            if cur != i:
                return
            mw.tabs.currentChanged.disconnect(seen)
            mw.set_option("store_seen", True)
            set_tab_new(mw.tabs, i, False)
        if mw.cfg.store_seen:
            return
        set_tab_new(mw.tabs, i, True)
        mw.tabs.currentChanged.connect(seen)
        seen(mw.tabs.currentIndex())

    def _tab_live(self, key: str, on: bool):
        """The live badge on the Voice, Triggers or Apps tab (Store has none)."""
        mw = self.mw
        achievements.live(key, on)   # (voice and apps count time: Settings > Achievements)
        if key in ("store", "pocket", "autoplay", "upnext"):
            return
        page = getattr(mw, key)
        if key == "voice":   # the active voice's picture, when there is one
            set_tab_live(mw.tabs, TAB_INDEX[key], on,
                         _("● ON: others hear your changed / computer voice"), page.tab_icon())
        elif key == "triggers":
            set_tab_live(mw.tabs, TAB_INDEX[key], on, _("● ON: watching your screen"),
                         "triggers")
        else:
            set_tab_live(mw.tabs, TAB_INDEX[key], on, page.live_tip(), "apps")

    def set_tab_on(self, key: str, on: bool):
        """Settings > Tabs: switch a tab off (what it was doing stops, it's shut down
        and hidden, and it isn't made again, even at the next start) or back on (made
        afresh and shown)."""
        mw = self.mw
        if key not in taboff.KEYS or self.tab_on(key) == on:
            return
        off = [k for k in mw.cfg.tabs_off if k != key]
        mw.set_option("tabs_off", off if on else [*off, key])
        i = TAB_INDEX[key]
        if not on and mw.tabs.currentIndex() == i:
            mw.tabs.move_to(0)   # (Settings, where this is done, stays up)
        if key == "radio":
            mw.netctl._radio_follow_switch()
        else:
            self._swap_tab(key)
        mw.tabs.setTabVisible(i, self.tab_shown(key))
        self._update_more_tabs()
        log.info("tab %s switched %s", key, "on" if on else "off")
        if on:   # once per install, sent now (usage.py: a daily count could be a day off)
            usage.step(mw.cfg, f"added-{key}-tab")
        mw.tab_switched.emit(key, on)

    def load_tab(self, key: str):
        """The `key` tab, made now if it's still the circle going round (LAZY): the real
        one, or what stands in while it's switched off."""
        mw = self.mw
        old = getattr(mw, key)
        if not isinstance(old, taboff.TabLoading):
            return old
        making = self._making.pop(key, None)
        if making is not None:   # being made a piece at a time: the rest now
            finish_making(making)
        t0 = time.perf_counter()
        focused = QApplication.focusWidget()   # the circle (it's the open page) or other
        held = focused is not None and (focused is old or old.isAncestorOf(focused))
        before = previous_in_focus(old)   # where its page is in Tab's order: the
        while (before is not None and before is not old       # last control before it
               and before.focusPolicy() == Qt.FocusPolicy.NoFocus):
            before = previous_in_focus(before)
        if key == "radio":
            mw.netctl._radio_follow_switch(now=True)
        else:
            self._swap_tab(key, now=True)
        new = getattr(mw, key)
        # removing the circle that held the focus moved it to the next control: the
        # side bar's Sounds button, with a focus ring while this tab is open
        _focus_back(new if held else focused)
        if hasattr(mw.fitctl, "_fit"):   # fits kept for the old page's sizes are stale
            mw.fitctl._fit.changes += 1
        if before is not None:
            _tab_order_after(before, new)
        for w in (new, *new.findChildren(QWidget)):   # names for icon-only buttons
            if isinstance(w, a11y.KINDS):              # (as the window's at the start)
                a11y.label(w)
        # the source of the modules this tab imported (resourcemonitor.release_ram says
        # why it's kept): let go now, before what's made next lands around it and pins it
        linecache.clearcache()
        took = (time.perf_counter() - t0) * 1000
        began = self._make_start.pop(key, None)
        if began is None:
            log.info("%s tab made on first open in %.0f ms", key, took)
        else:
            log.info("%s tab made on first open in %.0f ms, a piece at a time "
                     "(the longest %.0f ms, putting it in %.0f ms)", key,
                     (time.perf_counter() - began[0]) * 1000, began[1] * 1000, took)
        self._tell_wanted(key)
        return new

    def note_tab(self, i: int):
        """The tab switched to `i`: the one before it was left now (drop_idle_tabs)."""
        if self._shown_key:
            self._left_at[self._shown_key] = time.monotonic()
        self._shown_key = TAB_KEYS[i] if 0 <= i < len(TAB_KEYS) else ""
        if (res := getattr(self.mw, "resourcectl", None)) is not None:
            res.idle_soon()   # dropped once it's been left a while

    def loaded(self, key: str) -> bool:
        """Exclude disabled pages and the spinner used before first open."""
        tab = getattr(self.mw, key, None)
        if key in DROPPABLE:
            return type(tab).__name__ == DROPPABLE[key]
        if key in ("apps", "voice", "autoplay", "upnext"):
            return not isinstance(tab, taboff.TabOff)
        return self.tab_on(key)

    def background_tabs(self) -> list[str]:
        """Loaded, disposable pages other than the one on screen, even if busy."""
        return [key for key in DROPPABLE
                if self.loaded(key) and self.mw.tabs.currentIndex() != TAB_INDEX[key]]

    def can_unload(self, key: str) -> bool:
        if key not in self.background_tabs() or key in self._making or key in self.made:
            return False
        tab = getattr(self.mw, key)
        if key == "radio":
            recorder = getattr(tab, "recorder", None)
            return not (tab.is_active() or (recorder is not None and recorder.recording))
        if key == "voice":
            return tab.can_unload()
        if any(d.isVisible() for d in tab.findChildren(QDialog)):   # Share, half filled in
            return False
        return not getattr(tab, "_busy", None)   # Community adds and votes

    def drop_idle_tabs(self, left_for: float = 0.0, *, only: str | None = None) -> list[str]:
        """Release RAM: each built Store, Radio, Pocket and Voice tab that isn't the one
        open and isn't doing anything (a station playing or recording, a sound being
        added or voted on, a voice on, paused or speaking), left at least `left_for` seconds
        ago, goes back to its circle (taboff.TabLoading) and is made again when next
        opened. Their widgets, the
        Radio map's pictures and the lists they hold were kept until the app closed."""
        now, dropped = time.monotonic(), []
        focused = QApplication.focusWidget()
        for key in DROPPABLE:
            if (only is not None and key != only) or not self.can_unload(key):
                continue
            wait = min(left_for, IDLE_AFTER_S) if key == "voice" else left_for
            if now - self._left_at.get(key, float("-inf")) < wait:
                continue
            release_on_delete(getattr(self.mw, key))
            if key == "radio":
                self._drop_radio()
            else:
                if key == "voice":
                    self._voice_place = self.mw.voice.place()
                self._swap_tab(key)
            dropped.append(key)
        if dropped:
            _focus_back(focused)   # a release never moves the keyboard focus
            log.info("Release RAM: %s tab(s) back to their circle until opened",
                     ", ".join(dropped))
        return dropped

    def _drop_radio(self):
        """The Radio tab (nothing playing) back to its circle: like Settings' switch
        off and on again (NetControl._radio_follow_switch), without the off."""
        mw = self.mw
        old = mw.radio
        old.shutdown()
        if hasattr(mw.fitctl, "_fit"):   # undone while the old tab's widgets still exist
            mw.fitctl._fit.remove(mw._radio_steps)
        mw.radio = mw._make_radio()
        mw.radio_page.removeWidget(old)
        old.deleteLater()
        if hasattr(mw.fitctl, "_fit"):
            mw._radio_steps = mw.radio.fit_steps()
            mw.fitctl._fit.extend(mw._radio_steps)
            if mw.isVisible():
                mw.fitctl._refit()

    def when_made(self, key: str, then: Callable[[], None]) -> bool:
        """Something out of sight needs the `key` tab (a phone's request): made a piece at
        a time, as an opened one is, and `then` is called once it's in. False, and `then`
        never called: nothing to wait for (it's made, or switched off)."""
        if key not in self.LAZY or not isinstance(getattr(self.mw, key, None),
                                                  taboff.TabLoading):
            return False
        self._wanted.setdefault(key, []).append(then)
        if key not in self._making and key not in self.made:
            self._making[key] = self._make_steps(key)
            QTimer.singleShot(0, self.mw, lambda: self._first_step(key))
        return True

    def in_turn(self, key: str, do: Callable[[], None]):
        """`do` something with the `key` tab: now, or after all that still waits for it to
        be made (when_made). Stop all before it was in stopped nothing, and what had been
        asked for just before then started."""
        if key in self._wanted:
            self._wanted[key].append(do)
        else:
            do()

    def _tell_wanted(self, key: str):
        """What waited for the tab, in the order it was asked for. Now, not in a moment:
        whoever made load_tab hurry (a phone's request) comes after them."""
        for then in self._wanted.pop(key, []):
            try:
                then()
            except Exception as e:  # noqa: BLE001 - (reported as any other) the rest go on
                sys.excepthook(type(e), e, e.__traceback__)

    def _open_lazy(self, i: int):
        """A tab opened: one not made yet (LAZY) shows its circle for a moment, then is
        made a piece at a time (_make_steps), its circle turning in between."""
        mw = self.mw
        key = TAB_KEYS[i] if 0 <= i < len(TAB_KEYS) else ""
        loading = getattr(mw, key, None)
        if (key in self.LAZY and isinstance(loading, taboff.TabLoading)
                and key not in self._making and key not in self.made):
            self._making[key] = self._make_steps(key)
            self._opened_at[key] = time.perf_counter()
            # begun once the circle is on screen, or after a moment if no frame comes
            # (a hidden or minimised window draws nothing)
            go = lambda: QTimer.singleShot(0, mw, lambda: self._first_step(key))  # noqa: E731
            if loading.drawn:
                go()
            else:
                loading.painted.connect(go, Qt.ConnectionType.SingleShotConnection)
            QTimer.singleShot(LAZY_WAIT_MS, mw, lambda: self._first_step(key))

    def _first_step(self, key: str):
        if key not in self._make_start:   # (not begun yet: the circle's frame or the wait)
            self._step(key)

    def _make_steps(self, key: str):
        """Make the `key` tab a piece at a time, then style it (Qt does that for the whole
        tab the first time it's shown, in one go) a few widgets at a time, in the place
        it's shown in, still hidden. It's put in by load_tab."""
        mw = self.mw
        tab = yield from mw._new_tab(key)   # (on its own: nothing reaches it half-made)
        yield
        yield from polish_steps(tab)
        self.made[key] = tab   # (wanted at once from here on: load_tab puts it in as it is)
        prepare = getattr(tab, "prepare", None)
        if prepare is not None:   # Radio: its stations and map, behind the circle too
            page = mw.radio_page if key == "radio" else getattr(mw, key)
            until = time.perf_counter() + READY_MAX_S
            for piece in prepare(page.size()):
                if piece is WAITING and time.perf_counter() > until:
                    log.info("%s tab: still waiting after %.0f s, shown as it is", key,
                             READY_MAX_S)
                    return
                yield piece

    def _step(self, key: str):
        """The next pieces of a tab being made (_make_steps), for about STEP_S; once it's
        all made, it's put in place of its circle."""
        mw = self.mw
        making = self._making.get(key)
        if making is None or mw._shut_down:
            return
        start = time.perf_counter()
        self._make_start.setdefault(key, (start, 0.0))
        try:
            done = run_for(making, STEP_S)
        except Exception:   # (reported as any other) opening the tab again tries again,
            for d in (self._making, self._make_start, self._opened_at, self.made):
                d.pop(key, None)   # where its circle would have gone round for good
            self._tell_wanted(key)   # (they try it themselves, and say what's wrong)
            raise
        began, longest = self._make_start[key]
        self._make_start[key] = (began, max(longest, time.perf_counter() - start))
        # (what Radio still waits for, a request doesn't need. Switched off meanwhile, there's
        # no circle to put it in place of: made to its end, then let go, _put_in)
        if (key in self._wanted and key in self.made
                and isinstance(getattr(mw, key), taboff.TabLoading)):
            self.load_tab(key)
            return
        if done is not True:
            QTimer.singleShot(WAIT_MS if done is WAITING else 0, mw, lambda: self._step(key))
            return
        self._making.pop(key, None)
        left = MIN_LOADING_S - (time.perf_counter() - self._opened_at.pop(key, 0.0))
        if left > 0 and isinstance(getattr(mw, key), taboff.TabLoading):
            QTimer.singleShot(int(left * 1000), mw, lambda: self._put_in(key))
        else:
            self._put_in(key)

    def _put_in(self, key: str):
        """A tab made behind its circle (_step) put in its place."""
        mw = self.mw
        if mw._shut_down:
            return
        if isinstance(getattr(mw, key), taboff.TabLoading):
            self.load_tab(key)
        else:   # switched off while it was made
            self._tell_wanted(key)
            self._make_start.pop(key, None)
            tab = self.made.pop(key, None)
            if tab is not None:
                tab.shutdown()
                delete_strays(tab)
                tab.deleteLater()

    def _swap_tab(self, key: str, now: bool = False):
        """Put a freshly made `key` tab (or its stand-in) in place of the one there:
        made at once with `now`, else (LAZY) when it's first opened."""
        mw = self.mw
        i, old = TAB_INDEX[key], getattr(mw, key)
        if key == "triggers":
            old.cancel_pending()   # sounds still waiting out a trigger's wait
        old.shutdown()   # first: a new Voice tab sets the engine's voice chain
        steps = mw.fitctl._tab_steps.pop(key, []) if hasattr(mw.fitctl, "_fit") else []
        if steps:
            mw.fitctl._fit.remove(steps)
        new = mw._make_tab(key, now=now)
        setattr(mw, key, new)
        bar = mw.tabs.tabBar()
        text, tip, name = mw.tabs.tabText(i), mw.tabs.tabToolTip(i), bar.accessibleTabName(i)
        cur = mw.tabs.currentIndex()
        with QSignalBlocker(mw.tabs):   # no tab change saved, no status rewritten
            mw.tabs.removeTab(i)
            mw.tabs.insertTab(i, new, text)
            mw.tabs.setTabToolTip(i, tip)
            bar.setAccessibleTabName(i, name)
            mw.tabs.setCurrentIndex(cur)
        mw.rail.sync()
        icons.set_tab_icon(mw.tabs, i, key)
        delete_strays(old)
        old.deleteLater()
        self._tab_live(key, False)
        if key == "triggers":
            mw.load_triggers()
        if hasattr(mw.fitctl, "_fit"):
            if key in ("voice", "triggers"):
                tab = cast("VoicePanel | TriggersTab | taboff.TabOff", new)
                mw.fitctl._tab_steps[key] = tab.fit_steps()
                mw.fitctl._fit.extend(mw.fitctl._tab_steps[key])
            if key == "voice":
                voice = cast("VoicePanel | taboff.TabOff", new)
                mw.fitctl._stack_cols = (*mw.fitctl._stack_cols[:1], *voice.stack_steps())
            if not now or mw.isVisible():   # (hidden, a fit measures nothing real)
                mw.fitctl._refit()
        if key == "voice" and now and self._voice_place is not None and self.tab_on(key):
            place, self._voice_place = self._voice_place, None
            cast("VoicePanel", new).put_place(place)
        if key == "voice":   # the On Air card's lines for the old one's voices go with it
            mw.netctl._net_follow()

    def _count_tab(self, i: int):
        mw = self.mw
        if 0 <= i < len(TABS):
            usage.tab_opened(mw.cfg, TAB_KEYS[i])

    def _go_tab(self, n: int, absolute: bool = False):
        """The n-th tab on the rail (`absolute`), or the one n steps from this one."""
        mw = self.mw
        shown = [b for b in mw.rail.buttons if b.isVisible()]
        if not shown:
            return
        usage.used("tab-keys")
        if absolute:
            if n < len(shown):
                shown[n].click()
            return
        cur = next((k for k, b in enumerate(shown) if b.index == mw.tabs.currentIndex()), 0)
        shown[(cur + n) % len(shown)].click()
