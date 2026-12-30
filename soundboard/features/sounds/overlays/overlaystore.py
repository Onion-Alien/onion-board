"""The Store tab's Overlays: ways to lay out the in-game overlay that people share
(overlayshare.py), a card with its picture each, and the Share a layout window, which can
also copy it as a share code."""
from __future__ import annotations

import html
import logging
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QGridLayout, QHBoxLayout, QLineEdit,
                               QPushButton, QVBoxLayout, QWidget)

from soundboard.core.reports import usage
from soundboard.features.sounds.overlays import overlayshare as share
from soundboard.features.sounds.overlays.overlaypicture import LayoutPicture
from soundboard.features.store.storerow import SoundRow
from soundboard.features.store.storeshare import error_text
from soundboard.i18n import _
from soundboard.online.network import net
from soundboard.online.services import store, storevoices as sv
from soundboard.ui.kit import busy, copying
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.panels.panel import HoverCard, hint_label
from soundboard.ui.kit.visuals import icons

if TYPE_CHECKING:
    from soundboard.features.sounds.overlays.overlaysettings import Look
    from soundboard.features.store.storetab import StoreTab
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

CARD_PICTURE = QSize(136, 122)
WINDOW_PICTURE = 210   # how tall it is in the window


class OverlayRow(SoundRow):
    """One shared layout's card: its picture, name and words, then the votes, Report and Add."""

    def __init__(self, s: share.SharedLook, tab: StoreTab, parent=None):   # noqa: D107
        HoverCard.__init__(self, parent)   # (not SoundRow's: there's no sound file)
        hooks = tab.overlays
        assert hooks is not None   # (only listed with them)
        self._build(s, tab, s.about or _("Shared by a player"), "",
                    _("Add it to your overlay's views. It shows your own sounds, "
                      "as many as you have on it now."), _("Report this layout"),
                    tile=LayoutPicture(hooks.mw.overlay, s.look, CARD_PICTURE))

    def _lay_card(self):
        for b in (self.btn_play, self.btn_stop, self.btn_queue):   # (nothing to hear)
            b.setParent(self)
            b.hide()
        g = QGridLayout(self)
        g.setContentsMargins(10, 10, 10, 10)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(4)
        assert self.tile is not None
        g.addWidget(self.tile, 0, 0, 5, 1, Qt.AlignmentFlag.AlignTop)
        g.addWidget(self.name, 0, 1)   # (a line of its own: beside the votes it was cut short)
        g.addWidget(self.meta, 1, 1, Qt.AlignmentFlag.AlignTop)
        g.setRowStretch(2, 1)
        for row, left, right in ((3, (self.btn_up, self.btn_down), self.btn_report),
                                 (4, (self.btn_add,), self.where)):
            line = QHBoxLayout()
            line.setSpacing(4)
            for b in left:
                line.addWidget(b)
            line.addStretch(1)
            line.addWidget(right)
            g.addLayout(line, row, 1)
        g.setColumnStretch(1, 1)


class OverlayHooks:
    """What the Store's Overlays (and the overlay editor's Share) need of the window."""

    def __init__(self, mw: MainWindow):
        self.mw = mw

    def browse(self, *asked) -> tuple[list[share.SharedLook], bool]:
        """A page of the shared layouts (overlayshare.browse; may take a moment)."""
        return share.browse(*asked)

    def row(self, s: share.SharedLook, tab: StoreTab, parent: QWidget) -> OverlayRow:
        """The card of one of them."""
        return OverlayRow(s, tab, parent)

    def shareable(self) -> list[tuple[str, str, Look]]:
        """The overlay's views that were laid out or had something taken off: (id, name,
        look)."""
        s = self.mw.overlay.s
        views = [("", _("Main view"), s), *((v.id, v.name, v) for v in s.views)]
        return [v for v in views if share.changed(v[2])]

    def take(self, shared: share.SharedLook, usage_name: str = "store-overlay-added") -> str:
        """`shared` as one more of your views, and a card that says so. Its id ("": there's
        no room for it)."""
        mw = self.mw
        view = share.new_view(mw.overlay, shared)
        if view is None:
            log.info("overlay layout not added: there are as many views as there can be")
            busy.toast(mw, html.escape(_("Your overlay has the most views there can be: "
                                         "delete one first.")), "warn")
            return ""
        d = mw.overlay.s.to_dict()
        d["views"].append(vars(view))
        mw.overlay.apply(d)
        mw.set_option("overlay", mw.overlay.s.to_dict())
        for tell in list(mw.overlay.listeners):   # (Settings, or the editor, show it)
            tell()
        log.info("overlay layout added as view %s", view.id)
        usage.used(usage_name)
        busy.toast(mw, html.escape(_("Added “{name}” to your overlay's views. Give it a hotkey "
                                     "to use it.", name=view.name)), "ok",
                   action=(_("Open"), lambda: self.open(view.id)))
        return view.id

    def open(self, view: str):
        """The overlay editor, on that view."""
        from soundboard.features.sounds.overlays.overlayeditor import open_editor
        page = open_editor(self.mw, "layout")
        if view in self.mw.overlay.view_ids():
            page.pick(view)
            for box in (page.view_box, page.steps, page):   # its longer name's room, before
                if (lay := box.layout()) is not None:       # it's first painted
                    lay.activate()

    def share(self, parent: QWidget, view: str = "") -> ShareLayoutDialog | None:
        """The Share a layout window, on `view`; with none changed, a line saying how to."""
        items = self.shareable()
        if not items:
            busy.toast(parent, html.escape(_("Lay out your overlay first: move its pieces, or "
                                             "take some off.")), "warn", 8000,
                       action=(_("Edit overlay"), lambda: self.open("")))
            return None
        cfg = self.mw.cfg
        new = not getattr(cfg, "store_id", "")
        dlg = ShareLayoutDialog(store.install_id(cfg), self.mw.overlay, items, parent, view)
        if new:
            self.mw._save_later()   # noqa: SLF001
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()
        return dlg


class ShareLayoutDialog(QDialog):
    """Share how one of your overlay's views looks: pick it, name it, then Share, or copy it
    as a code for a friend (that needs no internet)."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose work
    _sent = Signal(str)   # "" when it went, else why not

    def __init__(self, install: str, ov, items: list[tuple[str, str, Look]], parent=None,
                 view: str = ""):
        super().__init__(parent)
        self.setWindowTitle(_("Share a layout"))
        self.install, self.items = install, items
        self._sent.connect(self._on_sent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = ModalFrame(_("Share a layout"),
                                _("Anyone can find it under Store → Overlays and add it to "
                                  "theirs. Only the layout is shared, never your sounds or "
                                  "hotkeys."), mascot="bun:picture",
                                close=False)   # (the window's own ✕)
        outer.addWidget(self.frame)
        v = self.frame.body
        v.setSpacing(8)
        self.pick = QComboBox()
        self.pick.setAccessibleName(_("Layout"))
        for _vid, name, _look in items:
            self.pick.addItem(name)
        self.pick.setCurrentIndex(next((i for i, it in enumerate(items) if it[0] == view), 0))
        self.pick.currentIndexChanged.connect(self._picked)
        v.addWidget(self.pick)
        self.pick.setVisible(len(items) > 1)   # (in the window first: shown alone, it flashed)
        self.picture = LayoutPicture(ov, items[0][2])
        self.picture.setFixedHeight(WINDOW_PICTURE)
        v.addWidget(self.picture)
        v.addSpacing(4)
        v.addWidget(hint_label(_("Name")))
        self.name = QLineEdit()
        self.name.setMaxLength(share.MAX_NAME)
        self.name.setAccessibleName(_("Name"))
        v.addWidget(self.name)
        v.addWidget(hint_label(_("Description (optional)")))
        self.about = QLineEdit()
        self.about.setMaxLength(share.MAX_ABOUT)
        self.about.setAccessibleName(_("Description (optional)"))
        v.addWidget(self.about)
        self.error = hint_label("")
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.hide()
        theme.set_tone(self.error, "error")
        v.addWidget(self.error)
        self.btn_code = QPushButton(_("Copy share code"))
        icons.set_icon(self.btn_code, "copy")
        self.btn_code.clicked.connect(self.copy_code)
        self.frame.footer.insertWidget(0, self.btn_code)
        self.btn_send = self.frame.add_button(_("Share"), primary=True)
        icons.set_icon(self.btn_send, "upload", "on_accent", "on_accent")
        self.btn_send.clicked.connect(self.send)
        self.frame.add_button(_("Cancel")).clicked.connect(self.reject)
        self.name.textChanged.connect(self._named)
        self._picked(self.pick.currentIndex())
        self.resize(520, self.sizeHint().height())
        fit.watch(self)

    def _why_not(self) -> str:
        """Why it can't go to the store now ("" = it can). A code always works."""
        if not net.allowed(store.FEATURE):
            return net.off_message(store.FEATURE)
        return store.down_share() if store.is_down() else ""

    def _named(self, _text: str = ""):
        shown, why = sv.plain(self.name.text(), share.MAX_NAME), self._why_not()
        self.btn_send.setEnabled(bool(shown) and not why)
        self.btn_send.setToolTip(why)
        self.btn_code.setEnabled(bool(shown))

    def _picked(self, i: int):
        self.picture.show_look(self.items[i][2])
        vid, name, _look = self.items[i]   # ("Main view" says nothing to anyone else)
        self.name.setText(sv.plain(name if vid else _("My overlay"), share.MAX_NAME))

    def copy_code(self) -> str:
        """The layout, under the name typed, as a share code on the clipboard."""
        code = share.share_code(self.name.text(), self.items[self.pick.currentIndex()][2])

        def done():
            log.info("overlay layout copied as a code")
            usage.used("overlay-code-shared")
            busy.flash(self.btn_code, _("✓ Copied"))
        copying.copy_text(code, self, done, btn=self.btn_code)
        return code

    def send(self):
        if self.btn_send.property("busy"):
            return
        busy.set_busy(self.btn_send, True)
        self.error.hide()
        install, name, about = self.install, self.name.text(), self.about.text()
        look = self.items[self.pick.currentIndex()][2]

        def run():
            try:
                share.share(install, name, about, look)
                busy.emit(self._sent, "")
            except Exception as e:  # noqa: BLE001 - said in the window, never a crash
                log.info("couldn't share an overlay layout: %s", e)
                busy.emit(self._sent, error_text(e))
        threading.Thread(target=run, daemon=True, name="store-share-overlay").start()

    def _on_sent(self, err: str):
        busy.set_busy(self.btn_send, False)
        if err:
            usage.used("store-overlay-failed")
            self.error.setText(err)
            self.error.show()
            return
        usage.used("store-overlay-shared")
        busy.toast(self.parentWidget() or self, html.escape(
            _("Shared “{name}”: it's in Store → Overlays now.", name=self.name.text())), "ok")
        self.accept()
