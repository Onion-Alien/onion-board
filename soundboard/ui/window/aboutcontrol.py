"""The main window's About menu (Bun's menu at the rail's foot, in three groups: the
community's pages, what the app uses, and the window: its size, Turn into Bun) and opening
those pages.

MainWindow makes one ``AboutControl`` (``MainWindow.aboutctl``); everything here runs on
the UI thread."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint
from PySide6.QtGui import QActionGroup

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.panels.panellabels import menu_section
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.widgets import DropdownMenu
from soundboard.ui.window.appearance.windowsizes import WindowSizes
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)


class AboutControl(Controller):
    """The About menu of one MainWindow (``mw``)."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self.sizes = WindowSizes(mw)
        self.size_menu: DropdownMenu | None = None   # App size's own menu, once opened

    def _show_about_menu(self):
        # (a foot button is checkable for Settings' "showing" fill: this one never is)
        mw = self.mw
        mw.btn_about.setChecked(False)
        # up from the rail's foot, its edge over Bun's (down, it ran off the window)
        m = mw.about_menu
        self._fill_about_menu()
        edge = 0 if not mw.isRightToLeft() else mw.btn_about.width() - m.sizeHint().width()
        m.popup(mw.btn_about.mapToGlobal(QPoint(edge, -m.sizeHint().height())))

    def _fill_about_menu(self):
        """Bun at the rail's foot: where to talk to us, what the app uses, the window.
        What's new is the version under the app's name."""
        mw = self.mw
        from soundboard.core.community import feedback
        m = mw.about_menu
        m.clear()
        menu_section(m, _("Community"))
        icons.set_icon(m.addAction(_("Join the Discord"), lambda: self._open_page(
            feedback.DISCORD_URL)), "discord")
        icons.set_icon(m.addAction(_("Send feedback"), self.ask_feedback), "edit")
        icons.set_icon(m.addAction(_("Report a problem"), self.ask_report), "warn")
        menu_section(m, _("Performance"))
        icons.set_icon(m.addAction(_("Resource monitor"), self.show_resources), "wave")
        icons.set_icon(m.addAction(_("Release RAM"), mw.resourcectl.quick_release), "reload")
        menu_section(m, _("Window"))
        icons.set_icon(m.addMenu(self._fill_size_menu()), "expand")
        icons.set_icon(m.addAction(_("Turn into Bun"), mw.bunctl.enter_bun_mode), "bun")

    def _fill_size_menu(self) -> DropdownMenu:
        """App size: the window's ready-made sizes, a tick on the one it has."""
        m = self.size_menu
        if m is None:   # (kept: clearing Bun's menu leaves a submenu behind each time)
            m = self.size_menu = DropdownMenu(_("App size"), self.mw.about_menu)
            self._size_group = QActionGroup(m)
        m.clear()
        now = self.sizes.current()
        for key, name in self.sizes.names():
            a = m.addAction(name, lambda k=key: self._use_size(k))
            a.setCheckable(True)
            a.setChecked(key == now)
            self._size_group.addAction(a)
        return m

    def _use_size(self, key: str):
        log.info("App size: %s", key)
        usage.used(f"window-size-{key}")
        self.sizes.use(key)

    def show_resources(self):
        self.mw.resourcectl.show_monitor(self.mw.btn_about, above=True)

    def ask_feedback(self):
        """*Send feedback*: "What would you improve?" (ui/kit/dialogs/feedbackdialog.py)."""
        mw = self.mw
        from soundboard.ui.kit.dialogs import feedbackdialog
        mw.show_from_tray()
        self.feedback_box = feedbackdialog.ask(mw.cfg, mw)

    def ask_report(self):
        """*Report a problem*: the app's own form (ui/kit/dialogs/reportdialog.py)."""
        mw = self.mw
        from soundboard.ui.kit.dialogs import reportdialog
        mw.show_from_tray()
        self.report_box = reportdialog.ask(mw.cfg, mw)

    def _open_page(self, url: str):
        mw = self.mw
        busy.open_url(url, window=mw, failed=_("Couldn't open your browser. The page is"))
