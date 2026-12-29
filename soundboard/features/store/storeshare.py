"""The Store tab's *Share a sound* window (`ShareDialog`): a file or a link, then a thank-you."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from soundboard.core.community import achievements
from soundboard.ui.kit.visuals.art import ART_DIR
from soundboard.core.diagnostics import errors
from soundboard.core.reports import usage
from soundboard.online.services import store
from soundboard.i18n import _
from soundboard.ui.kit.dialogs import filewindow
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit import busy, wheelguard
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.panels.panel import hint_label

log = logging.getLogger("soundboard.features.store.storetab")


def error_text(e: BaseException) -> str:
    """A failed store call in words: the store's own message, else the error made plain."""
    return str(e) if isinstance(e, store.StoreError) else errors.plain(e)


MASCOT_COVERS = range(1, 19)   # the covers with Bun or Hoot on them (Mascot)


def cover_grid(parent: QWidget) -> tuple[QButtonGroup, QGridLayout]:
    """The pictures a share can have, ten a row, the first one picked: their buttons
    (each one's id is its cover) and the grid they're in."""
    covers, grid = QButtonGroup(parent), QGridLayout()
    grid.setSpacing(8)
    for i in range(1, store.COVERS + 1):
        btn = QPushButton()
        btn.setCheckable(True)
        btn.setFixedSize(44, 44)
        btn.setIcon(QIcon(str(ART_DIR / f"store-{i}.png")))
        btn.setIconSize(QSize(36, 36))
        btn.setStyleSheet("padding: 0;")
        btn.setToolTip(_("Cover {n}", n=i))
        btn.setAccessibleName(btn.toolTip())
        covers.addButton(btn, i)
        btn.setChecked(i == 1)
        grid.addWidget(btn, (i - 1) // 10, (i - 1) % 10)
    grid.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    return covers, grid


class ShareDialog(QDialog):
    """Share a sound with the store: a file (name it, agree it's yours to give away as
    CC0) or a link to a video or sound site (only the link is kept). Two pages: the
    form, then "Thanks, it'll show once it's checked". `link` (and `name`) open it on
    the link, filled in: a sound of yours downloaded from one."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose work
    _sent = Signal(str)   # worker -> UI: the error, "" when it went

    def __init__(self, install: str, parent=None, link: str = "", name: str = ""):
        super().__init__(parent)
        self.install = install
        self.mode = "file"
        self.path = ""
        self.sent = False   # shared: the thanks page is up
        self._closed = False
        self.setWindowTitle(_("Share a sound"))
        self.setMaximumWidth(576)
        self._sent.connect(self._on_sent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # the shared frame: Bun and the title on top (the thanks page changes it)
        self.frame = ModalFrame(_("Share a sound with everyone"), mascot="bun:share_sound",
                                close=False)
        lay.addWidget(self.frame)
        self.form = QWidget()
        self.frame.body.addWidget(self.form)
        v = QVBoxLayout(self.form)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        # a file or a link: two choice tiles, the picked one in the accent
        modes = QHBoxLayout()
        modes.setSpacing(8)
        self.mode_btns: dict[str, QPushButton] = {}
        for key, text, icon in (("file", _("A file"), "folder"), ("link", _("A link"), "link")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            icons.set_icon(b, icon, "text", "on_accent")
            b.clicked.connect(lambda _c=False, k=key: self.set_mode(k))
            modes.addWidget(b)
            self.mode_btns[key] = b
        modes.addStretch(1)
        v.addLayout(modes)
        # Measure both sources at the current width, including wrapped hints.
        source = QGridLayout()
        source.setSpacing(v.spacing())
        self.file_hint = hint_label(
            _("MP3, OGG, WAV or FLAC, up to 4 MB. It shows in the store once it's been "
              "checked."))
        self.link_hint = hint_label(
            _("A YouTube, TikTok, SoundCloud or other video link. Only the link is kept: "
              "whoever adds it gets it from that site. It shows once it's been checked."))
        source.addWidget(self.file_hint, 0, 0)
        source.addWidget(self.link_hint, 0, 0)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName("hint")
        self.error.hide()
        source.addWidget(self.error, 0, 0)
        self.file_box = QWidget()
        pick = QHBoxLayout(self.file_box)
        pick.setContentsMargins(0, 0, 0, 0)
        pick.setSpacing(8)
        self.btn_file = QPushButton(_("Choose a file"))
        icons.set_icon(self.btn_file, "folder")
        self.btn_file.clicked.connect(self.choose)
        pick.addWidget(self.btn_file)
        self.file_lbl = QLabel(_("No file picked"))
        self.file_lbl.setObjectName("hint")
        self.file_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.file_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        pick.addWidget(self.file_lbl, 1)
        source.addWidget(self.file_box, 1, 0)
        self.link = QLineEdit(link)
        self.link.setPlaceholderText(_("Paste a link: https://www.youtube.com/watch?v=…"))
        self.link.setAccessibleName(_("Link"))
        self.link.textChanged.connect(self._ready)
        source.addWidget(self.link, 1, 0)
        v.addLayout(source)
        self.name = QLineEdit()
        self.name.setMaxLength(60)
        self.name.setPlaceholderText(_("Name (what it is)"))
        self.name.setAccessibleName(_("Name"))
        self.name.textChanged.connect(self._ready)
        details = QHBoxLayout()
        name_label = QLabel(_("Name"))
        name_label.setBuddy(self.name)
        details.addWidget(name_label)
        details.addWidget(self.name, 1)
        self.category = CutCombo()
        self.category.setAccessibleName(_("Category"))
        self.category.addItem(_("Category"), "")
        for key in store.SITE_CATS:
            self.category.addItem(store.cat_name(key), key)
        wheelguard.snug_combo(self.category)
        details.addWidget(self.category)
        v.addLayout(details)
        self.covers, covers = cover_grid(self)
        v.addLayout(covers)
        self.tags = QLineEdit()
        self.tags.setMaxLength(200)
        self.tags.setPlaceholderText(_("Tags, with commas (optional): meme, horn, game"))
        self.tags.setAccessibleName(_("Tags"))
        self.tags.textChanged.connect(self._ready)
        v.addWidget(self.tags)
        self.agree = QCheckBox(_("This sound is mine to give away"))
        self.agree.toggled.connect(self._ready)
        v.addWidget(self.agree)
        self.terms = terms = hint_label(_(
            "I made or recorded it myself, and I give it away as CC0: anyone may use it for "
            "anything, for free. No songs, clips from shows or games, or other people's "
            "sounds: those are removed.") + " " + _(
            "Is a sound in the store yours? Email {email} and it comes down.",
            email=store.CONTACT))
        terms.setContentsMargins(sided(terms, 26, 0, 0, 4))   # under the box's text, not its tick
        terms.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)   # the email
        v.addWidget(terms)
        # Keep the shared rows and footer still when the file consent disappears.
        for widget in (self.file_hint, self.link_hint, self.file_box, self.link, self.agree, terms):
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            widget.setSizePolicy(policy)
        self.btn_send = self.frame.add_button(_("Share"), primary=True)
        self.btn_send.clicked.connect(self.send)
        self.btn_cancel = self.frame.add_button(_("Cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        if name:
            self.name.setText(name[:60])
        self.set_mode("link" if link else "file")
        fit.watch(self)

    def set_mode(self, mode: str):
        """Share a file, or a link."""
        self.mode = "link" if mode == "link" else "file"
        is_link = self.mode == "link"
        self.mode_btns[self.mode].setChecked(True)
        self.file_box.setVisible(not is_link)
        self.agree.setVisible(not is_link)
        self.terms.setVisible(not is_link)
        self.link.setVisible(is_link)
        self._ready()

    def sizeHint(self) -> QSize:
        return QSize(564, super().sizeHint().height())

    def choose(self):
        path = filewindow.open_file(
            self, _("Choose a sound to share"), str(Path.home()),
            _("Sounds") + " (*.mp3 *.ogg *.wav *.flac)")
        if path:
            self.set_file(path)

    def set_file(self, path: str):
        self.path = path
        self.file_lbl.setText(Path(path).name)
        self.file_lbl.setToolTip(path)
        if not self.name.text().strip():
            self.name.setText(Path(path).stem.replace("_", " ")[:60])
        why = store.check_file(path)
        self._show_error(why)
        self._ready()

    def _show_error(self, text: str):
        # Show feedback in the hint row, where it stays visible on short screens.
        self.file_hint.setVisible(not text and self.mode == "file")
        self.link_hint.setVisible(not text and self.mode == "link")
        self.error.setText(text)
        self.error.setVisible(bool(text))
        if text:
            from soundboard.ui.kit.appearance import theme
            theme.set_tone(self.error, "error")

    def _ready(self):
        if not hasattr(self, "btn_send"):   # (still being built)
            return
        shown = self.name.text().strip()
        self.setWindowTitle(_("Share a sound: {name}", name=shown) if shown else _("Share a sound"))
        # a name or tags the store would refuse say so as they're typed
        words = store.check_words(self.name.text(), self.tags.text())
        if self.mode == "link":
            url = self.link.text().strip()
            ok = bool(store.link_ok(url) and self.name.text().strip() and not words)
            why = words or _("Paste a link and name it first")
            # a pasted link the store won't take says so at once
            self._show_error(words if not url or store.link_ok(url) else _(
                "The store takes links to YouTube, TikTok, SoundCloud and other video "
                "and sound sites."))
        else:
            bad_file = store.check_file(self.path) if self.path else ""
            ok = bool(self.path and self.name.text().strip() and self.agree.isChecked()
                      and not bad_file and not words)
            why = words or _("Pick a file, name it and tick the box first")
            self._show_error(bad_file or words)
        busy.set_busy(self.btn_send, not ok)   # greyed until it can go (never disabled)
        self.btn_send.setToolTip("" if ok else why)

    def send(self):
        if busy.is_busy(self.btn_send):
            return
        release = busy.hold(self.btn_send, _("Sharing…"))
        self._release = release
        cover, cat = self.covers.checkedId(), self.category.currentData()
        self._cover = cover
        path, name, tags, install = self.path, self.name.text(), self.tags.text(), self.install
        link = self.link.text().strip() if self.mode == "link" else ""

        def run():
            try:
                if link:
                    store.share_link(install, link, name, tags, cover, cat)
                else:
                    store.upload(install, path, name, tags, cover, cat)
                busy.emit(self._sent, "")
            except Exception as e:  # noqa: BLE001
                log.info("couldn't share a sound: %s", e)
                busy.emit(self._sent, error_text(e))
        threading.Thread(target=run, daemon=True, name="store-share").start()

    def _on_sent(self, err: str):
        if self._closed:
            return
        self._release()
        if err:
            self._show_error(err)
            return
        usage.used("store-shared")
        if getattr(self, "_cover", 0) in MASCOT_COVERS:
            achievements.at_least("mascot_cover", 1)
        self.sent = True
        self.frame.heading.setText(_("Thanks for sharing!"))
        self.frame.subtitle.setText(_("It shows in the store once it's been checked, "
                                      "usually within a few days."))
        self.frame.subtitle.show()
        self.form.hide()
        if self.frame.body_scroll is not None:
            self.frame.body_scroll.hide()
        self.btn_send.hide()
        self.btn_cancel.hide()
        self.frame.add_button(_("Done"), primary=True).clicked.connect(self.accept)
        QTimer.singleShot(0, self, self._shrink)

    def _shrink(self):
        """Fit the thank-you message after the layout updates."""
        fit.shrink(self, fit.needed_height(self, self.width()))

    def done(self, r: int):
        self._closed = True
        super().done(r)
