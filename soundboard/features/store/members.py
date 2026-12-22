"""Member sound highlights and the current installation's private review history."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.core.userdata.trash import ago
from soundboard.i18n import _
from soundboard.online.services import store
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import section_label
from soundboard.ui.kit.controls.clamplabel import ClampLabel
from soundboard.features.store.storerow import BTN_H, GAP, ICON_W, SoundRow, cover_pixmap
from soundboard.features.store.storeshare import error_text

COVER = 84   # a highlight's cover (the strip's height: its cards' margins and this)


class Highlight(SoundRow):
    """Keep the same playback and Add actions as the grid, with room for the cover."""

    def _lay_sound(self):
        self.where.hide()       # (no room for these two here)
        self.btn_queue.hide()
        box = QHBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(12)
        image = QLabel()
        image.setPixmap(cover_pixmap(self.sound.cover or sum(map(ord, self.sound.id)) % 10 + 1,
                                     COVER))
        box.addWidget(image)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addWidget(self.name)
        words.addWidget(self.meta)
        # Play and Add, then the votes and Report, as on the cards below
        actions = QHBoxLayout()
        actions.setSpacing(GAP)
        self.btn_play.setText("")
        self.btn_play.setFixedSize(40, BTN_H)
        actions.addWidget(self.btn_play)
        actions.addWidget(self.btn_stop)
        for b in (self.btn_add, self.btn_up, self.btn_down, self.btn_report):
            b.setObjectName("storetool")
            b.setFixedHeight(BTN_H)
        self.btn_report.setProperty("quiet", False)
        self.btn_report.setFixedWidth(ICON_W)
        actions.addWidget(self.btn_add)
        actions.addStretch()
        actions.addWidget(self.btn_up)
        actions.addWidget(self.btn_down)
        actions.addWidget(self.btn_report)
        words.addLayout(actions)
        box.addLayout(words, 1)


class Highlights(QFrame):
    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.rows: list[Highlight] = []
        self.setObjectName("alttile")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 8, 12, 12)
        header = QHBoxLayout()
        header.addWidget(section_label(_("New from members")), 1)
        # (the filter chip above already says "Community uploads": this one is just "All")
        self.all = QPushButton(_("All"))
        self.all.setToolTip(_("Community uploads"))
        self.all.setAccessibleName(_("Community uploads"))
        icons.set_icon(self.all, "upload")
        self.all.clicked.connect(tab.show_members)
        header.addWidget(self.all)
        box.addLayout(header)
        # (as tall before its cards come as with them: the list below never moves)
        body = QWidget()
        body.setMinimumHeight(COVER + 22)   # (a card: its cover, margins and frame)
        # (its cards go one by one as it narrows, _fit: their width never holds the list's,
        # which was cut off on the right after a wide window was made narrow at once)
        self.setMinimumWidth(1)
        self.cards = QHBoxLayout(body)
        self.cards.setContentsMargins(0, 0, 0, 0)
        box.addWidget(body)
        self.answered = False   # the store said what's new (until then, its room is kept)
        # never squeezed by a long list under it (its cards' covers were cut by 2 px)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.hide()

    def fill(self, sounds):
        self.answered = True
        for r in self.rows:
            if r is self.tab._playing:
                self.tab._stop_preview()
            self.cards.removeWidget(r)
            r.hide()
            r.deleteLater()
        self.rows.clear()
        for sound in sounds:
            row = Highlight(sound, self.tab, self)
            row.set_where(store.cat_name(sound.cat), sound.created)
            self.rows.append(row)
            self.cards.addWidget(row, 1)
        self.fit_cards()

    def fit_cards(self):
        # (a card needs about 420 px for its cover, Play, Add, the votes and Report;
        # narrower, Add shows its picture only)
        count = max(1, self.width() // 420)
        for i, row in enumerate(self.rows):
            row.setVisible(i < count)
            row.compact(self.width() // count < 420)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_cards()


class Submissions(QDialog):
    received = Signal(object, str)

    def __init__(self, install: str, parent=None):
        super().__init__(parent)
        usage.used("store-submissions-opened")
        self.install = install
        self.offset = 0
        self.setWindowTitle(_("My submissions"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(500, 420)
        self.setMaximumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        frame = ModalFrame(self.windowTitle(), mascot="owl")
        frame.close_btn.clicked.connect(self.close)
        layout.addWidget(frame)
        frame.scroll_body()
        frame.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(8)
        frame.body.addLayout(self.rows)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        frame.body.addWidget(self.message)
        self.more = QPushButton()
        self.more.clicked.connect(self.load)
        frame.body.addWidget(self.more, 0, Qt.AlignmentFlag.AlignRight)
        self.received.connect(self.show_page)
        fit.watch(self)
        self.load()

    def load(self):
        self.more.hide()
        self.message.show()
        self.message.setText(_("Loading…"))
        install, offset, signal = self.install, self.offset, self.received

        def run():
            try:
                page = store.submissions(install, offset)
            except Exception as e:  # noqa: BLE001
                busy.emit(signal, None, error_text(e))
            else:
                busy.emit(signal, page, "")

        threading.Thread(target=run, daemon=True, name="store-history").start()

    def show_page(self, page, error):
        if page is None:
            self.message.setText(error)
            self.more.setText(_("Try again"))
            self.more.show()
            return
        items, more = page
        self.offset += len(items)
        if any(getattr(i, "status", "") == "live" for i in items):
            achievements.at_least("approved", 1)   # a share passed review
        self.message.setVisible(not self.offset)
        self.message.setText(_("No submissions yet"))
        self.more.setText(_("Show more"))
        self.more.setVisible(more)
        labels = {"live": _("Approved"), "pending": _("Pending"), "rejected": _("Rejected")}
        for item in items:
            card = QFrame()
            card.setObjectName("setcard")
            row = QHBoxLayout(card)
            picture = QLabel()
            picture.setPixmap(cover_pixmap(item.cover or 1, 44))
            row.addWidget(picture)
            words = QVBoxLayout()
            title = ClampLabel(item.name, lines=1)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            words.addWidget(title)
            time = QLabel(ago(item.created))
            time.setObjectName("hint")
            words.addWidget(time)
            row.addLayout(words, 1)
            badge = QLabel(labels[item.status])
            badge.setObjectName("pill")
            tones = {"live": "ok", "pending": "warn", "rejected": "error"}
            badge.setProperty("tone", tones[item.status])
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
            self.rows.addWidget(card)
