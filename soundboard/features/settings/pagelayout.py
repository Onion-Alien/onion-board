"""What a Settings page is laid out with: cards and options side by side while there's
room, explanations folded away behind a button, and the Sections menu."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint
from PySide6.QtWidgets import QBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import info_button, paint_once_settled

if TYPE_CHECKING:
    from soundboard.features.settings.settings import SettingsDialog

HALF_MIN_W = 380   # px: narrower than this, half a row is too cramped for a card


class SettingsPage(QWidget):
    """A page whose short, related cards share a row while there's room for both, and
    stack when there isn't."""

    def __init__(self):
        super().__init__()
        self._rows: list[QBoxLayout] = []

    def _row(self, layout: QBoxLayout) -> QBoxLayout:
        row = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        row.setSpacing(12)
        layout.addLayout(row)
        self._rows.append(row)
        return row

    def pair(self, layout: QBoxLayout, *cards: QWidget):
        """Finished cards as one row of `layout`, equally wide."""
        row = self._row(layout)
        for card in cards:
            inside = card.layout()
            assert isinstance(inside, QVBoxLayout)
            # as tall as the one beside it: the room left over goes under what's in it,
            # not between its heading and its first control
            inside.addStretch(1)
            row.addWidget(card, 1)

    def option_pair(self, layout: QBoxLayout) -> tuple[QVBoxLayout, QVBoxLayout]:
        """Two columns in one card's `layout`, for an option each."""
        row = self._row(layout)
        columns = QVBoxLayout(), QVBoxLayout()
        for column in columns:
            column.setSpacing(6)
            half = QVBoxLayout()
            half.addLayout(column)
            half.addStretch(1)   # (as in pair)
            row.addLayout(half, 1)
        return columns

    def _arrange(self):
        margins = self.contentsMargins()
        if (lay := self.layout()) is not None:
            margins = lay.contentsMargins()
        room = self.width() - margins.left() - margins.right()
        for row in self._rows:
            halves = [it.minimumSize().width() for i in range(row.count())
                      if (it := row.itemAt(i)) is not None]
            need = sum(max(HALF_MIN_W, w) for w in halves) + row.spacing()
            direction = (QBoxLayout.Direction.LeftToRight if room >= need
                         else QBoxLayout.Direction.TopToBottom)
            if row.direction() != direction:
                row.setDirection(direction)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._arrange()

    def event(self, e):
        done = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:
            self._arrange()   # a wider font or longer words: the same width may not do
        return done


def fold_away(button: QPushButton, text: QLabel):
    """`button` shows and hides `text`, hidden to start. A search looks through it too,
    so it opens every one (open_folds)."""
    button.setCheckable(True)
    button.setProperty("folds", text)
    text.hide()
    button.toggled.connect(lambda _on: paint_once_settled(button))   # before it grows
    button.toggled.connect(text.setVisible)


def info_fold(text: QLabel) -> QPushButton:
    """The ⓘ beside a card's heading that folds its explanation away (fold_away)."""
    button = info_button(_("Details"))
    # (open, it sits on a plain grey, not on the accent an icon changes colour for)
    icons.set_icon(button, "info", "text", "text", size=16)
    fold_away(button, text)
    return button


def open_folds(page: QWidget, searching: bool):
    """While `searching`, every folded text shows, without its button; after it, each is
    as its button left it."""
    for button in page.findChildren(QPushButton):
        if (text := button.property("folds")) is not None:
            text.setVisible(searching or button.isChecked())
            button.setVisible(not searching)


class SectionsButton(QPushButton):
    """Jumps to a heading on a page that scrolls. Audio has tabs of its own instead."""

    def __init__(self, dlg: SettingsDialog):
        super().__init__(_("Sections"), dlg)
        self.dlg = dlg
        self.setObjectName("small")
        self.setProperty("quiet", True)
        self.setAccessibleName(_("Sections"))
        self.setToolTip(_("Sections"))
        icons.set_icon(self, "list", size=16)
        self._menu = QMenu(self)
        self._menu.aboutToShow.connect(self.fill)
        self.setMenu(self._menu)

    def set_narrow(self, narrow: bool):
        self.setText("" if narrow else _("Sections"))

    def sync(self, *_range):
        """Shown only while the page scrolls (and a search has found something)."""
        i = self.dlg.tabs.currentIndex()
        if not 0 <= i < len(self.dlg._page_keys):
            return
        scrolls = self.dlg._tab_area(i).verticalScrollBar().maximum() > 0
        self.setVisible(scrolls and self.dlg._page_keys[i] != "audio"
                        and not self.dlg.tabs.isHidden())

    def fill(self):
        """The headings showing right now: Offline mode, a filter or a search can change
        them while the page is open."""
        self._menu.clear()
        i = self.dlg.tabs.currentIndex()
        page = self.dlg._tab_page(i)
        if page is None:
            return
        bar = self.dlg._tab_area(i).verticalScrollBar()
        headings = []
        for label in page.findChildren(QLabel):
            title = label.property("section_title") or (
                label.text() if label.objectName() == "section" else "")
            if title and label.isVisibleTo(page):
                at = label.mapTo(page, QPoint())
                headings.append((at.y(), at.x(), title))
        above = self.dlg.CARD_MARGINS[1] + 8   # the card's top edge, and a little air
        for n, (y, _x, title) in enumerate(sorted(headings)):
            top = max(0, y - above) if n else 0
            self._menu.addAction(title.replace("&", "&&")).triggered.connect(
                lambda _checked=False, top=top: bar.setValue(top))
