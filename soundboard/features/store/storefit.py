"""How the Store tab fits its width (`StoreFit`, a mixin of StoreTab): the toolbar on one
row or two, *Share a sound* with or without its words, and as many cards a row as fit."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLayout, QLineEdit, QPushButton,
                               QScrollArea, QWidget)

from soundboard.online.services import store
from soundboard.i18n import _
from soundboard.features.store.storerow import SoundRow
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.layout.steadyscroll import sided

CARD_MIN_W = 400              # a voice card's narrowest (room for its words): as many across as fit
CARD_GAP = 8                  # between the cards
SOUND_MIN_W = 320             # Play and title above five actions
LIST_GAP = 8                  # between the cards and the scroll bar (DESIGN.md, *Breathing room*)
ONE_ROW = 720                 # a narrower tab puts the toolbar on two rows


# what the mixin gets from StoreTab, for the type checker only: at run time
# it is a plain class (StoreTab itself is the widget)
_Base = QWidget if TYPE_CHECKING else object


class StoreFit(_Base):
    """StoreTab's toolbar and card grid, as the tab's width changes."""
    if TYPE_CHECKING:
        _filter_row: QHBoxLayout
        _top_row: QHBoxLayout
        _bars: tuple[QHBoxLayout, QHBoxLayout]
        _cat_short: list[str]
        _cols: int
        _grid: QGridLayout
        _list_top: int | None
        _mode: str
        _need: tuple[int, int] | None
        _one_row: bool | None
        _rows: list[SoundRow]
        _share_words: bool
        btn_reload: QPushButton
        btn_share: QPushButton
        cat_pick: QComboBox
        list_area: QScrollArea
        mode_btns: dict[str, QPushButton]
        modes_box: QWidget
        search: QLineEdit
        sort_pick: QComboBox
        sources: dict[str, QPushButton]
        toolbar: QWidget

        def _fit_sources(self) -> None: ...

    def _hold_rows(self):
        """The rows stay where they are on screen when something above the tab comes or
        goes: the download bar opening for a played link pushed the list down, so the row
        just clicked slid away (it looked like a jump back up the list)."""
        # Only compensate for movement above the tab. Its own toolbar wrapping
        # during a resize must leave the first row fully visible.
        top = self.mapTo(self.window(), QPoint(0, 0)).y()
        was, self._list_top = getattr(self, "_list_top", None), top
        if was is not None and top != was and self.isVisible():
            sb = self.list_area.verticalScrollBar()
            sb.setMaximum(max(sb.maximum(), sb.value() + top - was))   # (its range catches up)
            sb.setValue(sb.value() + top - was)

    def _fit_toolbar(self):
        """One row when the tab is wide and every filter fits on the row under it with its
        words, else two."""
        room = self.width() - 28   # (the banner's side margins)
        full = self._share_full()
        self._mode_words(True)
        for chip in self.sources.values():
            chip.setText(chip.toolTip())   # (_fit_sources takes them off again)
        parts = [*self.sources.values(), self.cat_pick, self.sort_pick]
        need = sum(w.sizeHint().width() for w in parts) + 8 * (len(parts) + 1)
        self._lay_toolbar(self.width() >= ONE_ROW and room >= need)
        # the first of two rows, Sounds / Voices and Share, wanted 487 px with Share's
        # words: wider than the mini player's cut-off, so the window went mini on it
        words = bool(self._one_row) or room >= self._modes_w() + 8 + full
        # (its width from the start: set when the store first answered, Share grew where it was)
        if words != self._share_words or self.btn_share.minimumWidth() != (full if words else 0):
            self._share_words = words
            self._share_look()
        self._mode_words(bool(self._one_row) or room >= self._modes_w() + 8 + self._share_w(""))
        self._fit_sources()

    def _mode_words(self, on: bool):
        """Sounds, Voices and Overlays with their words, or (the narrowest) their icons only."""
        for b in self.mode_btns.values():
            b.setText(b.accessibleName() if on else "")
            b.setToolTip("" if on else b.accessibleName())

    def _share_label(self) -> str:
        return {"voices": _("Share a voice"),
                "overlays": _("Share a layout")}.get(self._mode, _("Share a sound"))

    def _share_look(self):
        """Share's words on it, or (narrow) its icon only with the words as its tooltip.
        Greyed out, saying why, while the store's server is down."""
        label = self._share_label()
        down = store.is_down()
        self.btn_share.setEnabled(not down)
        self.btn_share.setText(label if self._share_words else "")
        # as wide for Sounds as for Voices: the search and the category never shift
        self.btn_share.setMinimumWidth(self._share_full() if self._share_words else 0)
        self.btn_share.setToolTip(store.down_share() if down
                                  else "" if self._share_words else label)
        self.btn_share.setAccessibleName(label)

    def _share_w(self, text: str) -> int:
        """The Share button's width with `text` on it."""
        b = self.btn_share
        was = b.text()
        if was == text:
            return b.sizeHint().width()
        b.setText(text)
        w = b.sizeHint().width()
        b.setText(was)
        return w

    def _share_full(self) -> int:
        """The Share button's width with its words, the longest of the lists'."""
        return max(self._share_w(text) for text in (_("Share a sound"), _("Share a voice"),
                                                    _("Share a layout")))

    def _bar_room(self) -> int:
        """The scroll bar's width while it's hidden (0 while it shows): the room kept
        for it, so a short list's cards are as wide as a long one's."""
        bar = self.list_area.verticalScrollBar()
        return 0 if bar.isVisibleTo(self.list_area) else bar.sizeHint().width()

    def _keep_bar_room(self):
        inner = self.list_area.widget()
        lay = inner.layout() if inner is not None else None
        room = sided(self.list_area, 0, 0, LIST_GAP + self._bar_room(), 0)
        if lay is not None and lay.contentsMargins() != room:
            lay.setContentsMargins(room)
            lay.activate()   # (now: a frame drew the list wider for a moment)

    def _modes_w(self) -> int:
        """The lists' buttons side by side, as they are now."""
        shown = [b.sizeHint().width() for b in self.mode_btns.values()]
        return sum(shown) + 4 * max(0, len(shown) - 1)

    def _modes_least(self) -> int:
        """... with their icons only."""
        was = [(b, b.text()) for b in self.mode_btns.values()]
        for b, _text in was:
            b.setText("")
        least = self._modes_w()
        for b, text in was:
            b.setText(text)
        return least

    def _cat_floor(self) -> int:
        """The category dropdown's narrowest: room for the names in _cat_short (the
        default label). Longer categories are elided so the tab can still shrink."""
        cb = self.cat_pick
        whole = QComboBox.sizeHint(cb).width()   # (its words now, not the width it holds)
        names = [cb.itemText(i) for i in range(cb.count())]
        if not self._cat_short or not names:
            return whole
        fm = cb.fontMetrics()
        longest = max(fm.horizontalAdvance(t) for t in names)
        short = max(fm.horizontalAdvance(t) for t in self._cat_short)
        return whole - max(0, longest - short)

    def _lay_toolbar(self, one: bool):
        """The toolbar in one row (a wide tab: Share goes up by My submissions, the
        category down with the other filters), or two: Sounds / Voices and Share, then the
        search, the category and Refresh."""
        floor = self._cat_floor()
        self.cat_pick.setMinimumWidth(floor)
        # the box asks for the two rows' width, whichever is shown
        rows = (self._modes_least() + 8 + self._share_w(""),
                self.search.minimumSizeHint().width() + floor
                + self.btn_reload.sizeHint().width() + 16)
        self.toolbar.setMinimumWidth(max(rows))
        if one == self._one_row:
            return
        self._one_row = one
        moved = [w for w in (self.btn_share, self.cat_pick) if not w.isHidden()]
        for bar in self._bars:
            while bar.count():
                take_out(bar)   # (the widgets stay the card's; the stretch goes)
        self._top_row.removeWidget(self.btn_share)
        self._filter_row.removeWidget(self.cat_pick)
        first, second = self._bars[0], self._bars[0 if one else 1]
        first.addWidget(self.modes_box)
        if one:
            self._top_row.addWidget(self.btn_share)
            at = self._filter_row.indexOf(self.sort_pick)   # (before it, else last: it's under)
            self._filter_row.insertWidget(at, self.cat_pick)
        else:
            first.addStretch(1)
            first.addWidget(self.btn_share)
        second.addWidget(self.search, 1)
        if not one:
            second.addWidget(self.cat_pick)
        second.addWidget(self.btn_reload)
        # Qt hides a widget that moves to another card and shows it a frame later: the
        # row was painted without it, then its neighbours jumped aside
        for w in moved:
            w.show()

    # ------------------------------------------------------------------ the table
    def _fit_columns(self, force: bool = False, measured: bool = False):
        """As many cards a row as fit the list with their buttons' words (CARD_MIN_W
        each, or the widest card's smallest if other fonts make it wider). Not even one
        fits: every card shows their pictures only, as many a row as fit that way.
        Measured on every card at its widest, so longer words, other fonts or a link's
        Stop never cut a card off. `measured`: laid out again, `_need` is already right."""
        if not self._rows:
            return
        if force and not measured:
            self._need = None
        w = self.list_area.viewport().width() - LIST_GAP - self._bar_room()
        full, small = self._card_needs()
        compact = w < full
        minimum = SOUND_MIN_W if self._rows[0].line else CARD_MIN_W
        least = max(minimum, small if compact else full)
        cols = max(1, (w + CARD_GAP) // (least + CARD_GAP))
        if force or cols != self._cols:
            self._cols = cols
            for r in self._rows:
                self._grid.removeWidget(r)
            for i, r in enumerate(self._rows):
                self._grid.addWidget(r, i // cols, i % cols)
            for c in range(max(cols, self._grid.columnCount())):
                self._grid.setColumnStretch(c, 1 if c < cols else 0)
        # every card as wide as in a full row: a short list (2 cards in 4 columns) got
        # wider cards, as the empty columns' gaps went to them
        each = max(1, (w - CARD_GAP * (cols - 1)) // cols)
        for c in range(max(cols, self._grid.columnCount())):
            self._grid.setColumnMinimumWidth(c, each if c < cols else 0)
        for r in self._rows:
            r.setMaximumWidth(each)
            r.compact(compact)

    def _card_needs(self) -> tuple[int, int]:
        """(with words, pictures only): the widest card's smallest width, each card as wide
        as it gets (Play's longest word, a link's Stop out). Kept until the list changes."""
        if self._need is None:
            full = small = 0
            for r in self._rows:
                f, m = self._card_need(r)
                full, small = max(full, f), max(small, m)
            self._need = (full, small)
        return self._need

    def _card_need(self, r) -> tuple[int, int]:
        """One card's smallest width (with words, pictures only). About half of what a new
        card costs, so a list being made measures each as it comes (StoreTab._make_cards)."""
        full = 0
        r.ensurePolished()   # (its style's padding: a new card has none yet)
        was, text, hid = r._compact, r.btn_play.text(), r.btn_stop.isHidden()
        r.btn_stop.setHidden(r.btn_queue.isHidden())   # (only a link plays on)
        r.compact(True)
        small = self._needs(r)
        r.compact(False)
        for word in ("",) if r.line else (_("Play"), _("Pause"), _("Resume"), _("Stop")):
            r.btn_play.setText(word)   # (a line's Play never has words)
            full = max(full, self._needs(r))
        r.btn_play.setText(text)
        r.btn_stop.setHidden(hid)
        r.compact(was)
        return full, small

    @staticmethod
    def _needs(r) -> int:
        """The card's smallest width, as its buttons are now (its own frame included).
        Every layout in it is redone first: a card not shown yet keeps its old sizes."""
        lay = r.layout()
        if lay is None:
            return r.minimumSizeHint().width()
        for sub in [*r.findChildren(QLayout), lay]:
            sub.invalidate()
        return max(lay.minimumSize().width(), r.minimumSizeHint().width())
