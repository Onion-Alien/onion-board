"""The main window's look: applying a theme to the whole window (and what it built ahead of
time), the Live colour, the background texture, lite mode, the live tab's tint, and painting
the onion logo.

MainWindow makes one ``ThemeControl`` (``MainWindow.themectl``); everything here runs on
the UI thread."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.win import shellicon, traycalls
from soundboard.ui.kit.appearance import theme
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit import lite
from soundboard.ui.window.appearance import themecover
from soundboard.ui.window.controller import Controller
from soundboard.features.settings.settingscontrol import free_dialog
from soundboard.ui.window.tabs.livedot import set_tint as set_live_tint
from soundboard.ui.bun.brand.logowidget import glow_icon

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow


class ThemeControl(Controller):
    """The theme and look of one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)

    def apply_theme(self, name: str):
        # a still of the window with Bun over it while every widget restyles: no frame
        # of a half-styled window, and it fades to the new theme (themecover.py)
        mw = self.mw
        achievements.add("themes", name)
        if name == "Bubblegum":
            achievements.at_least("bubblegum", 1)
        if name != mw.cfg.theme:
            achievements.theme_switched()
        with themecover.covered(mw, name) as covers:
            for cover in covers:
                if isinstance(cover, themecover.ThemeCover):
                    cover.anchor_card(mw.setctl._settings_dlg, name)
            self._apply_theme(name)

    def _apply_theme(self, name: str):
        mw = self.mw
        # A closed Settings is let go, not restyled or built again in the background: a
        # rebuild here ran its page builds into whatever came next (menus and clicks
        # froze for a few seconds after a switch). The next open builds it.
        kept = mw.setctl._settings_kept
        if kept is not None:
            mw.setctl._settings_kept = None
            QTimer.singleShot(0, kept, lambda: free_dialog(kept))
        mw.cfg.theme = theme.apply(QApplication.instance(), name)
        self.keep_limited()
        icons.retheme()
        mw.radio.retheme()
        mw.apps.retheme()
        mw.triggers.retheme()
        mw.download_bar.retheme()
        mw.mini_download_bar.retheme()
        mw.ytresults.retheme()
        mw.builder._paint_mini_bun()
        if mw.bunctl.bun_mode is not None:
            mw.bunctl.bun_mode.retheme()
        pp, mw._pp_icon = mw._pp_icon, None
        mw.playctl._set_pp_icon(pp or "play")
        mw._pill_long = ""   # forces _update_flow to repaint its icon
        mw.statusctl._mini_shown = None   # ...and the mini player's
        mw.statusctl._update_status()   # the hints and flow, in this theme's status colours
        mw.rail.refresh_output()   # its status icon is a copy of the pill's: redrawn
        self._paint_logo()
        mw.fitctl.theme_changed()
        mw._save_later()

    def keep_limited(self, save: bool = True):
        """The theme in use is a limited edition still on offer: theirs to keep."""
        if theme.keep(self.mw.cfg.theme):
            self.mw.cfg.kept_themes = sorted(theme.kept)
            if save:
                self.mw._save_later()

    def set_live_color(self, colour: str) -> bool:
        """The user's own highlight colour ("" = the theme's). Only what's drawn in it
        is restyled (quick); False when it's the colour in use already."""
        mw = self.mw
        if theme.valid_colour(colour) == theme.live_override:
            return False
        with themecover.blended(mw):   # (a fade from the old colour, not a swap)
            mw.set_option("live_color", theme.apply_live(QApplication.instance(), colour))
            icons.retheme_live()
            mw._pill_long = ""   # forces _update_flow to repaint its icon
            mw.statusctl._mini_shown = None   # ...and the mini player's
            mw.statusctl._update_status()
        return True

    def set_theme_texture(self, on: bool):
        """Textured (each theme's own pattern on the panels) or Plain (flat panels)."""
        mw = self.mw
        if on != mw.cfg.theme_texture:
            mw.set_option("theme_texture", on)
        on = on and not lite.on()   # (lite mode: kept for later, Plain till then)
        if on == theme.textures_on:
            return
        theme.textures_on = on
        self.apply_theme(mw.cfg.theme)

    def set_lite_mode(self, on: bool):
        """Lite mode (ui/kit/lite.py): animations, Bun's and the logo's idle moves and the
        textures off, at once; off again puts them back."""
        if on:
            achievements.at_least("lite_on", 1)   # (Zen)
        from soundboard.ui.bun.alive.bunnywidget import BunnyWidget
        mw = self.mw
        if on == lite.on():
            return
        mw.set_option("lite_mode", on)
        lite.set_on(on)
        mw.apply_light_voice()   # (Use less CPU follows it, unless picked by hand)
        BunnyWidget.lite_changed()
        mw.logo.lite_changed()
        mw.netctl._net_follow()   # (the On Air card's Lite mode line)
        setctl = mw.setctl
        for dlg in (setctl._settings_dlg, setctl._settings_kept):   # (switched from a toast)
            box = getattr(dlg, "lite_check", None)
            if box is not None and box.isChecked() != on:
                box.blockSignals(True)
                box.setChecked(on)
                box.blockSignals(False)
        textured = mw.cfg.theme_texture and not on
        if textured != theme.textures_on:
            theme.textures_on = textured
            self.apply_theme(mw.cfg.theme)
        mw.devctl.lite_block_soon()

    def suggest_lite(self):
        """A slower PC (lite.slow_pc): lite mode suggested once, in a toast with a
        button. Never switched on without that click."""
        mw = self.mw
        c = mw.cfg
        if c.lite_mode or c.lite_hint_done or not c.setup_done or not lite.slow_pc():
            return
        c.lite_hint_done = True
        usage.used("lite-suggested")
        mw._save_later()
        mw.toast(_("Onion Board can run lighter on this PC: Lite mode turns off the "
                   "animations. It's in Settings > General too."), ms=12_000,
                 action=(_("Turn on"), lambda: (usage.used("lite-suggested-on"),
                                                self.set_lite_mode(True))))

    def set_live_tab_tint(self, on: bool):
        mw = self.mw
        mw.set_option("live_tab_green", on)
        set_live_tint(mw.tabs, on)

    def _paint_logo(self):
        mw = self.mw
        mw.logo.update()   # it reads the theme colours itself
        # title bar + taskbar follow the theme too, and so do the taskbar's right-click
        # menu, a pin and the app's own Desktop / Start menu shortcuts (shellicon)
        # (they stay still while sound plays: only the header logo glows. Swapping
        # them made Windows redraw the taskbar button, which flickered its layers)
        icon = glow_icon(theme.T["accent"], theme.T["accent2"], 0.0)
        QApplication.setWindowIcon(icon)   # every window, dialogs too
        mw.setWindowIcon(icon)
        tray = getattr(mw, "tray", None)
        if tray is not None:
            traycalls.run(tray, lambda: tray.setIcon(icon))
        shellicon.follow_theme(mw, theme.T["accent"], theme.T["accent2"])
        shellicon.paint_background(mw, theme.T["bg"])   # fast resizes: no white edge
