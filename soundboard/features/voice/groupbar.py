"""The bar over the voice cards on the Voice changer, AI voices and Languages tabs:
which group shows (a dropdown) and a search box, the same
shape and the same places on all three so they line up when you switch tabs.
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import (QBoxLayout, QHBoxLayout, QLineEdit, QPushButton, QSizePolicy,
                               QStyle, QStyleOptionButton, QStylePainter, QVBoxLayout, QWidget)

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import ViewToggle
from soundboard.ui.kit.widgets import DropdownMenu, fit_placeholder
from soundboard.features.voice.presets.voicetiles import MAX_COLS, TILE_GAP

BAR_H = 32        # px: the dropdown and the search box (26 + 2 * 3)
PICK_MIN_W = 190  # px: the dropdown's width, so the search box starts in one place
PICK_NARROW = 120  # px: its least, in a narrow window (the name ends in "…")
PICK_PAD = 8      # px: its icon from the left edge, level with the search box's magnifier
# the library (add_library): its cards and its group buttons
CARD_W = 284        # px: a library card at its narrowest (the row holds as many as fit)
CHIPS_MIN_W = 490   # px: narrower, the group buttons give way to the dropdown
SIDE_MIN_W = 720    # px: from here a list has its group buttons down its left side
SIDE_MAX_W = 210    # px: ...at most this wide
TOGGLE_NARROW = 440  # px: narrower, the Cards / List switch goes compact
QWIDGETSIZE_MAX = 16777215   # (Qt's "no maximum")
SEARCH_MAX = 80   # letters: no voice name comes close; a huge paste stops here instead of
                  # sorting every card again for each of thousands of letters


class PickButton(QPushButton):
    """The group dropdown's button. Its icon and name are drawn here, PICK_PAD from the
    left edge: with a menu arrow and text-align:left, Qt put the icon 3 px from the edge
    whatever the style sheet's padding said."""

    def paintEvent(self, _e):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        icon, text = self.icon(), opt.text
        opt.icon, opt.text = QIcon(), ""
        p = QStylePainter(self)
        p.drawControl(QStyle.ControlElement.CE_PushButton, opt)   # the box and its arrow
        sz = self.iconSize()
        x = PICK_PAD
        if not icon.isNull():
            p.drawPixmap(x, (self.height() - sz.height()) // 2,
                         icon.pixmap(sz, self.devicePixelRatioF()))
            x += sz.width() + 3   # the name starts where the search box's words do
        p.setPen(opt.palette.buttonText().color())
        p.drawText(QRect(x, 0, self.width() - x - 28, self.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                   | Qt.TextFlag.TextShowMnemonic, text)
        p.end()


class GroupBar(QWidget):
    """`groups`: (key, name, icon) in menu order; a line goes after Favorites.
    `count(key)` says how many a group holds (shown in the menu, worked out as it opens);
    `hints`: the search box's grey words, longest first; `tip`: the dropdown's tooltip.
    `picked(key)` when a group is chosen, `searched(text)` as the search box changes.
    `add_library` turns it into a voice library's bar (cards or a list, group buttons);
    `tune(key)` is then a card's Edit voice button, for the panel beside the cards."""
    picked = Signal(str)
    searched = Signal(str)
    tune = Signal(str)

    def __init__(self, groups: list[tuple[str, str, str]],
                 count: Callable[[str], int], hints: tuple[str, ...], tip: str):
        super().__init__()
        self._names = {k: t for k, t, _i in groups}
        self._icons = {k: i for k, t, i in groups}
        self._count = count
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)

        b = self.button = PickButton()
        b.setObjectName("voicepick")
        b.setFixedHeight(BAR_H)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tip = tip   # the button's tip ("Which voices show")
        m = self.menu = DropdownMenu(b)
        m.setObjectName("voicepickmenu")
        self._acts: dict[str, QAction] = {}
        ag = QActionGroup(self)
        ag.setExclusive(True)
        for key, text, icon in groups:
            a = QAction(text.replace("&", "&&"), m)
            a.setCheckable(True)
            icons.set_icon(a, icon, "accent" if icon == "star_filled" else None)
            a.triggered.connect(lambda __=False, k=key: self._chosen(k))
            ag.addAction(a)
            m.addAction(a)
            self._acts[key] = a
            if key == "favs":
                m.addSeparator()
        m.aboutToShow.connect(self._counts)
        b.setMenu(m)
        h.addWidget(b, 0)

        s = self.search = QLineEdit()
        s.setObjectName("voicesearch")
        s.setFixedHeight(BAR_H)
        s.setMaxLength(SEARCH_MAX)
        fit_placeholder(s, *hints)
        s.setAccessibleName(hints[-1])
        icons.set_icon(s.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition),
                       "search", "muted")   # (follows the theme)
        icons.clear_button(s)
        s.textChanged.connect(lambda t: self.searched.emit(t.strip()))
        # once a search, not once a letter typed (cleared: the next one counts)
        s.textEdited.connect(lambda t: usage.shown("voice-search", bool(t.strip())))
        s.textChanged.connect(lambda t: t.strip() or usage.shown("voice-search", False))
        h.addWidget(s, 1)

        self._key: str | None = None
        self.library: ViewToggle | None = None   # add_library's
        self.links: dict[str, QPushButton] = {}  # ...group buttons
        self._fit_button()
        self.set_group(groups[0][0])

    def add_library(self, layout: QBoxLayout, grid,
                    refit: Callable[[], None]):
        """Make this a voice library's bar: a Cards / List switch after the search box,
        and the groups as buttons, over the cards or down the side of a list, `grid`
        (put in `layout` here). The dropdown stays for the groups that don't fit and
        for narrow windows. `refit()` lays the cards out again (the panel's
        `_fit_width`, which asks `columns`)."""
        self.library = ViewToggle()
        row = self.layout()
        assert row is not None
        row.addWidget(self.library)
        self.library.changed.connect(lambda _view: refit())
        self.filters = QWidget()
        self.filters.hide()  # first resize chooses the buttons that fit
        self.strip = QHBoxLayout(self.filters)
        self.strip.setContentsMargins(0, 0, 0, 0)
        self.strip.setSpacing(5)
        for key, name in self._names.items():
            button = QPushButton(name.replace("&", "&&"))
            button.setObjectName("filterchip")
            button.setCheckable(True)
            button.setChecked(key == self._key)
            button.clicked.connect(lambda _on=False, k=key: self._chosen(k))
            self.links[key] = button
            self.strip.addWidget(button)
        self.strip.addStretch()
        self.body = QVBoxLayout()
        self.body.addWidget(self.filters)
        self.body.addLayout(grid, 1)
        layout.addLayout(self.body)

    def columns(self, width: int) -> int:
        """Lay the library out for `width` px and say how many cards a row: one for a
        list. Only after add_library."""
        assert self.library is not None
        listing = self.library.view() == "list"
        side = listing and width >= SIDE_MIN_W
        self.library.set_compact(width < TOGGLE_NARROW)
        across, down = QBoxLayout.Direction.LeftToRight, QBoxLayout.Direction.TopToBottom
        self.body.setDirection(across if side else down)
        self.strip.setDirection(down if side else across)
        self.filters.setVisible(side or (not listing and width >= CHIPS_MIN_W))
        # a row of buttons sized for the last width must never stop the window shrinking
        self.filters.setSizePolicy(QSizePolicy.Policy.Preferred if side
                                   else QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.filters.setMaximumWidth(SIDE_MAX_W if side else QWIDGETSIZE_MAX)
        room = width - 16
        for button in self.links.values():
            room -= button.sizeHint().width() + self.strip.spacing()
            button.setVisible(side or room >= 0)
        # the dropdown: for a list over the cards, a narrow window and groups that didn't fit
        self.button.setVisible(not side and (listing or width < CHIPS_MIN_W or room < 0))
        if listing:
            return 1
        return max(1, min(MAX_COLS, (width + TILE_GAP) // (CARD_W + TILE_GAP)))

    def _fit_button(self):
        """As wide as the longest group name needs (icon, words, arrow), at least
        PICK_MIN_W: the button keeps one width whichever group shows. A narrow window
        gives it up to 40 % of the bar, so the search box keeps room to type."""
        fm = self.button.fontMetrics()
        words = max(fm.horizontalAdvance(t) for t in self._names.values())
        self._pick_w = max(PICK_MIN_W, words + 18 + 8 + 24 + 28)
        w = self._pick_w if self.width() <= 0 else min(
            self._pick_w, max(PICK_NARROW, int(self.width() * 0.4)))
        self.button.setFixedWidth(w)
        self._show_name()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_button()

    def _show_name(self):
        """The group's name on the button, ending in "…" when the button is narrow."""
        if self._key is None:
            return
        name = self._names[self._key]
        room = self.button.width() - 18 - 8 - 24 - 28
        shown = self.button.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, room)
        self.button.setText(shown.replace("&", "&&"))
        self.button.setToolTip(name if shown != name else self._tip)

    def _counts(self):
        """The menu's numbers, right-aligned in its shortcut column."""
        for key, a in self._acts.items():
            n = self._count(key)
            a.setText(f"{self._names[key].replace('&', '&&')}\t{n}")

    def _chosen(self, key: str):
        self.set_group(key)
        self.picked.emit(key)

    def set_group(self, key: str):
        """Show `key` as the chosen group (no signal)."""
        if key not in self._acts:
            return
        self._key = key
        for k, link in self.links.items():
            link.setChecked(k == key)
        self._acts[key].setChecked(True)
        b = self.button
        self._show_name()
        b.setAccessibleName(self._names[key])
        icon = self._icons[key]
        icons.set_icon(b, icon, "accent" if icon == "star_filled" else None, size=16)

    def choose(self, key: str):
        """Pick a group as a click in the menu would."""
        self._acts[key].trigger()

    def text(self) -> str:
        return self.search.text().strip()

    def matches(self, *words: str) -> bool:
        """Whether a card with these words (its name, its key) fits the search."""
        t = self.text().casefold()
        return not t or any(t in w.casefold() for w in words if w)


def no_match(label, found: str, shown) -> None:
    """The "nothing matches" line under the bar: shown while a search finds no card."""
    label.setVisible(bool(found) and not shown)
    if found and not shown:
        if len(found) > 40:
            found = found[:39] + "…"
        label.setText(_("Nothing matches “{text}”.", text=found))
