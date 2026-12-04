"""The AI voices card's sections: one per place the voices come from.

Each source of voices (Onion voices, Computer voices, more later) is a `SourceSection`
built the same way: its heading (an icon and the source's name, then at the far end a
status pill and a ⋯ menu with what's done to the add-on itself, Update and Remove),
one muted line saying what its voices do, then its own voices and controls under it.
An add-on that isn't set up yet shows a `GetBox` there: a picture, what it is and its
size, one Get button and the download's progress, the same box in every section.
They follow each other down the card, open at first. With voices installed the card is
far taller than the window, so each heading ends in a minimise arrow: a section someone
doesn't use folds to its heading line (its pill still says how it is), and stays folded
after a restart (AiVoicePanel saves which).
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLayout, QVBoxLayout, QWidget

from soundboard.i18n import _
from soundboard.ui.bun.bunpalette import H as BUN_H, W as BUN_W
from soundboard.ui.kit import busy, icons, theme
from soundboard.ui.kit.panel import Flow, heading_row, hint_label, icon_button
from soundboard.ui.kit.widgets import DropdownMenu, LoadingBar

log = logging.getLogger(__name__)

SECTION_GAP = 24   # px between two sources (more than the 12 between a source's parts)
ROBOT_H, ROBOT_PAD = 88, 14   # Robo-Bun in a GetBox (BunnyWidget's height and pad)
ART_W = round(ROBOT_H * BUN_W / BUN_H) + 2 * ROBOT_PAD + 20   # his width: every box's
ART_TILE = 64      # px: a section's picture when it isn't Robo-Bun    # picture column
ART_ICON = 32
PILL_H = 22        # px: the heading's status pill


def addon_status(module, ok: bool, working: bool) -> tuple[str, str]:
    """The pill an add-on's section shows: (words, tone). `module`: the add-on found on
    this PC or None, `ok`: it's set up and works, `working`: it's being set up now."""
    if working:
        return _("Setting up…"), "muted"
    if ok:
        return _("Ready"), "ok"
    if module is None:
        return _("Not installed"), "muted"
    if getattr(module, "broken", False):   # its Python is gone: Repair sets it up again
        return _("Needs repair"), "warn"
    return _("Not set up"), "warn"         # downloaded, its one-time install not done


def art_tile(icon: str) -> QLabel:
    """A section's picture in its GetBox: its icon on a soft accent tile."""
    lbl = QLabel()
    lbl.setObjectName("packart")   # a soft accent tile (themesheet.py)
    lbl.setFixedSize(ART_TILE, ART_TILE)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icons.set_label_icon(lbl, icon, "accent", ART_ICON)
    return lbl


class GetBox(QFrame):
    """An add-on that isn't set up yet: its picture, what it is, its Get button (and
    Repair, ...) and the download's progress, in an inner area. The same box in every
    section, so the picture, the words and the button line up from one to the next."""

    def __init__(self, art: QWidget):
        super().__init__()
        self.setObjectName("voicebox")
        row = self._row = QHBoxLayout(self)
        row.setContentsMargins(8, 8, 16, 8)
        row.setSpacing(16)
        # (its minimum is the words' and buttons', not the picture's: minimumSizeHint)
        row.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.art = art
        holder = self._holder = QWidget()
        holder.setFixedWidth(ART_W)
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.addWidget(art, 0, Qt.AlignmentFlag.AlignCenter)
        row.addWidget(holder, 0, Qt.AlignmentFlag.AlignVCenter)
        info = QVBoxLayout()
        info.setSpacing(10)
        # the words, the button and the progress stay together, centred beside the
        # picture (spread over its height they left a gap between words and button)
        info.addStretch(1)
        self.words = hint_label("")
        info.addWidget(self.words)
        # (they wrap in a narrow window; a layout, not a widget of its own, which would
        # cut off the Get button's glow at its edges)
        self.buttons = Flow(gap=8)
        info.addLayout(self.buttons)
        self.note = hint_label("")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.hide()
        info.addWidget(self.note)
        self.bar = LoadingBar()
        self.bar.hide()
        info.addWidget(self.bar)
        info.addStretch(1)
        self._info = info
        row.addLayout(info, 1)

    def add_button(self, b):
        self.buttons.addWidget(b)
        return b

    def _info_min(self) -> int:
        m = self._row.contentsMargins()
        return self._info.minimumSize().width() + m.left() + m.right()

    def minimumSizeHint(self) -> QSize:
        """As narrow as the words and buttons allow: the picture steps aside first."""
        return QSize(self._info_min(), super().minimumSizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        room = self._info_min() + ART_W + self._row.spacing()
        self._holder.setVisible(e.size().width() >= room)

    def start(self, note: str):
        """A download or install began: `note` says how far it is (set_note after)."""
        self.words.hide()   # ("Nothing is downloaded until you press Get": it is now)
        self.note.setText(note)
        self.note.show()
        self.bar.show()
        self.bar.start()

    def stop(self):
        self.words.show()
        self.bar.stop()
        self.bar.hide()
        self.note.hide()


class _Pill(QLabel):
    """The heading's status pill: it never holds the card wide (SourceSection hides it
    when the heading has no room)."""

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())


class SourceSection(QWidget):
    """One source of voices on the AI voices card: `body` takes its voices and controls.
    `end`: more parts at the far end of the heading, before its pill, ⋯ menu and
    minimise arrow."""
    folded = Signal(bool)   # the minimise arrow was clicked: folded now, or open

    def __init__(self, title: str, icon: str, words: str, end=()):
        super().__init__()
        self._title_text = title
        self.pill = _Pill()
        self.pill.setObjectName("pill")
        # (as tall as its 10 px corners need: Qt draws a shorter one square)
        self.pill.setMinimumHeight(PILL_H)
        self.pill.hide()
        self.more = icon_button("more", _("More options"))
        self.more.setFixedSize(28, 28)
        self.more.hide()
        self.menu = DropdownMenu(self.more)
        self.menu.setToolTipsVisible(True)
        self.more.clicked.connect(self._open_menu)
        self.fold = icon_button("fold_up", "")
        self.fold.setFixedSize(28, 28)
        self.fold.clicked.connect(lambda: self.set_folded(not self.is_folded(), user=True))
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        row, self.title, _marks = heading_row(
            title, icon, end=(*end, self.pill, self.more, self.fold))
        v.addLayout(row)
        # the words and the body: what folds away
        self.inside = QWidget()
        iv = QVBoxLayout(self.inside)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(4)
        self.words = hint_label(words)
        iv.addWidget(self.words)
        iv.addSpacing(8)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        iv.addLayout(self.body)
        v.addWidget(self.inside)
        self._tip_fold()

    # ------------------------------------------------------------ minimise
    def is_folded(self) -> bool:
        return self.inside.isHidden()

    def set_folded(self, on: bool, user: bool = False):
        """Fold the section to its heading line (`on`) or open it; `user`: the arrow was
        clicked, so `folded` tells the panel to save it."""
        if on == self.is_folded():
            return
        self.inside.setVisible(not on)
        icons.set_icon(self.fold, "fold_open" if on else "fold_up")
        self._tip_fold()
        if user:
            self.folded.emit(on)

    def _tip_fold(self):
        tip = (_("Show {section}", section=self._title_text) if self.is_folded() else
               _("Minimise {section}", section=self._title_text))
        self.fold.setToolTip(tip)
        self.fold.setAccessibleName(tip)

    # ------------------------------------------------------------ the heading's end
    def set_status(self, text: str = "", tone: str = ""):
        """The pill at the heading's end ("" hides it): "ok", "warn" or "muted"."""
        self.pill.setText(text)
        theme.set_tone(self.pill, tone)
        self._place_pill()

    def _place_pill(self):
        """Shown when it has words and the heading has room for it (in a narrow window
        the title keeps its place; the section's own words say the same)."""
        if not self.pill.text():
            self.pill.hide()
            return
        parts = [self.title, self.pill, self.fold] + (
            [self.more] if not self.more.isHidden() else [])
        need = sum(w.sizeHint().width() for w in parts) + 18 + 8 * len(parts)
        self.pill.setVisible(self.width() >= need or not self.isVisible())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self._place_pill()

    def add_action(self, icon: str, text: str, slot: Callable[[], object],
                   tip: str = "") -> QAction:
        """An item of the ⋯ menu (Update, Remove): the ⋯ shows while one of them does."""
        a = QAction(text.replace("&", "&&"), self.menu)
        icons.set_icon(a, icon)
        if tip:
            a.setToolTip(tip)
        a.triggered.connect(lambda _checked=False: slot())
        a.changed.connect(self._sync_more)
        self.menu.addAction(a)
        self._sync_more()
        return a

    def _sync_more(self):
        self.more.setVisible(any(a.isVisible() for a in self.menu.actions()))
        self._place_pill()

    def _open_menu(self):
        at = self.more.rect().bottomRight() if not self.isRightToLeft() else \
            self.more.rect().bottomLeft()
        pos = self.more.mapToGlobal(at + QPoint(0, 1))
        if not self.isRightToLeft():
            pos -= QPoint(self.menu.sizeHint().width(), 0)
        self.menu.popup(pos)

    def removing(self, go: Callable[[], object], done: Callable[[], object],
                 after: Callable[[], object]):
        """Remove the add-on (`go`, on the UI thread like before): the pill says so
        meanwhile, then `done` (the toast, the rescan) if it worked, `after` either way
        (the section's own pill and buttons again)."""
        if not self.more.isEnabled():
            return   # already removing: a second pick mustn't start it twice
        self.set_status(_("Removing…"), "muted")
        self.more.setEnabled(False)

        def run():
            ok = False
            try:
                go()
                ok = True
            except Exception:  # noqa: BLE001 - say so, and the menu comes back
                log.exception("removing an add-on failed")
                busy.toast(self, _("Didn't work, try again"), "error")
            finally:
                self.more.setEnabled(True)
            if ok:
                done()
            after()
        QTimer.singleShot(0, run)
