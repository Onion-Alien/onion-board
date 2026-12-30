"""Up next above the pads: one chip, "Up next" and how many wait, that opens the whole
list in a pop-up card, each with its whole name (as wide as the card allows, the rest in
its tooltip), its ✕, and Clear for all of them. The row used to show five chips and
"+n more": the names were cut at 150 px and the ones past the fifth couldn't be reached
at all, so a 10th queued sound couldn't be taken out.

Each row also has a grip to drag it to another place (among its own kind: the board's
sounds play before web search / link songs) and a ▶ that plays it now. The rows
(`WaitingRows`) are the Up next tab's too (features/upnext/tab.py)."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.i18n import _, ngettext
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels import panel
from soundboard.ui.kit.controls.elide import NameButton
from soundboard.ui.kit.panels.panellayouts import LIST_GAP
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.layout.steadyscroll import sided

POPUP_W = 400        # the list's card: narrow, a long name still fits most of itself
WHOSE_W = 200        # an autoplay's name beside the heading, cut past this
POPUP_ROWS = 9       # rows shown before the list scrolls
CHIP_H = 30          # as tall as the now-playing chips beside it
ROW_H = 32           # a row: its 24 px ✕, margins and the 4 px gap
MANY = 60            # rows made at a time: more come as the list is scrolled down to them

@dataclass
class Waiting:
    """One waiting sound: its name, what clicking the name, its ▶ and its ✕ do, and
    `on_move(to)`: dragged to place `to` among the rows of its own `group`. `key`: which
    sound it is, so its row stays its row when the ones before it are gone."""
    text: str
    on_click: Callable[[], object]
    on_x: Callable[[], object]
    on_play: Callable[[], object]
    on_move: Callable[[int], object]
    group: str = ""
    key: str = ""

    def same(self) -> tuple[str, str]:
        return self.group, self.key or self.text


class _Grip(QLabel):
    """A row's drag handle: press, drag up or down, let go. The list moves the row
    as the mouse goes and says where it ended up."""

    def __init__(self, rows: WaitingRows, row: WaitingRow):
        super().__init__()
        self._rows, self._row = rows, row
        icons.set_label_icon(self, "grip", "muted", size=14)
        self.setFixedWidth(16)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(_("Drag to change the order"))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._rows.drag_start(self._row)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self._rows.drag_move(e.globalPosition().toPoint())
        e.accept()

    def mouseReleaseEvent(self, e):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._rows.drag_end()
        e.accept()


class UpNextChip(QPushButton):
    """The row's one Up next chip: a list icon, "Up next", how many wait ("3 waiting")
    and ^, one even 6 px apart and in one font (a button's own text and a smaller
    number made the gaps uneven, so they're labels inside it). A bare "3" read as
    everything, the sound playing too: it's only what waits (what plays has its own
    chip before it, the list the same 3). A button, so a screen reader says "button":
    a click, Enter or Space opens the list."""

    def __init__(self, count: int):
        super().__init__()
        self.setObjectName("upnextchip")
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(_("See everything waiting to play"))
        self.setAccessibleDescription(_("See everything waiting to play"))
        self.setFixedHeight(CHIP_H)
        h = QHBoxLayout(self)
        h.setContentsMargins(11, 0, 11, 0)   # 10 inside its 1 px edge, as the frame had
        h.setSpacing(6)
        pic = QLabel()
        icons.set_label_icon(pic, "list", "muted", size=14)   # a theme colour, kept on switch
        name = QLabel(_("Up next"))
        self.count = QLabel()
        self.count.setObjectName("muted")
        bold = name.font()
        bold.setWeight(QFont.Weight.DemiBold)   # the chips' names are 600 too
        for w in (name, self.count):
            w.setFont(bold)
        fold = QLabel()
        icons.set_label_icon(fold, "fold_up", "muted", size=12)
        for w in (pic, name, self.count, fold):
            h.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        self.set_count(count)

    def sizeHint(self):
        # a button's own hint is for its (empty) text: the labels' row is its size
        lay = self.layout()
        return lay.sizeHint() if lay is not None else super().sizeHint()

    def minimumSizeHint(self):
        return self.sizeHint()

    def set_count(self, n: int):
        self.count.setText(ngettext("{n} waiting", "{n} waiting", n))
        # its name for a screen reader: the words it shows, "Up next 3 waiting"
        self.setAccessibleName(f"{_('Up next')} {self.count.text()}")

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):   # Space is a button's own
            self.click()
            return
        super().keyPressEvent(e)


class WaitingRow(QFrame):
    """One waiting sound: its grip, its number, its name, ▶ and ✕. What they do is asked
    of `item`, which changes as the list does while the row stays."""

    def __init__(self, rows: WaitingRows, item: Waiting):
        super().__init__()
        self.item = item
        self.setObjectName("chip")
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 2, 2, 2)
        h.setSpacing(6)
        self.num = QLabel()
        self.num.setObjectName("muted")
        self.name = NameButton(item.text)
        self.name.clicked.connect(lambda: self.item.on_click())
        play = QPushButton()
        play.setObjectName("chipstop")
        play.setToolTip(_("Play it now"))
        play.setAccessibleName(_("Play it now"))
        icons.set_icon(play, "play", "accent", size=14)
        play.setFixedSize(24, 24)
        play.clicked.connect(lambda: self.item.on_play())
        x = QPushButton()
        x.setObjectName("chipstop")
        x.setToolTip(_("Take it out of the queue"))
        icons.close_button(x, 24)
        x.clicked.connect(lambda: self.item.on_x())
        h.addWidget(_Grip(rows, self))
        h.addWidget(self.num)
        h.addWidget(self.name, 1)
        h.addWidget(play)
        h.addWidget(x)

    def put(self, item: Waiting):
        self.item = item
        self.name.set_name(item.text)


class WaitingRows(QWidget):
    """The rows of what waits, numbered, inside the scrolling `area`. Given a new list, a
    sound still in it keeps its row, so nothing jumps or blinks as songs start and end,
    and a row in the hand stays there. A long list is made as it's scrolled down to."""

    def __init__(self, area: QScrollArea):
        super().__init__()
        self.area = area
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(4)
        self.v.addStretch(1)
        self.rows: list[WaitingRow] = []      # as they're shown
        self._order: list[WaitingRow] = []    # ...and as they play (a drag isn't let go yet)
        self._items: Sequence[Waiting] = ()
        self._limit = MANY
        self._drag: WaitingRow | None = None
        area.verticalScrollBar().valueChanged.connect(self._more)

    def from_the_top(self):
        """The list is opened afresh: its first rows only."""
        self._limit = MANY

    def show_items(self, items: Sequence[Waiting]):
        fewer = len(items) < len(self._items)
        self._items = items
        new = items[:self._limit]
        kept = self._kept(new, fewer)
        order = []
        for it, row in zip(new, kept):
            if row is None:
                row = WaitingRow(self, it)
            else:
                row.put(it)
            order.append(row)
        gone = set(self._order) - set(order)
        shown = list(order)
        if self._drag in gone:   # its turn came while it was in the hand
            self._drag = None
        if (drag := self._drag) is not None:   # it stays where it's held
            group = drag.item.group
            above = 0
            for r in self.rows:
                if r is drag:
                    break
                above += r not in gone and r.item.group == group
            shown.remove(drag)
            same = [i for i, r in enumerate(shown) if r.item.group == group]
            shown.insert(same[0] + min(above, len(same)) if same else order.index(drag), drag)
        for row in gone:
            self.rows.remove(row)
            self.v.removeWidget(row)
            row.hide()   # (or it's drawn once more, over the others)
            row.deleteLater()
        self._order = order
        self._place(shown)

    def _kept(self, new: Sequence[Waiting], fewer: bool) -> list[WaitingRow | None]:
        """The row each sound of `new` has already. The same sound can wait more than
        once: which of its rows is whose is told by the first one having started, or
        nothing before them having changed."""
        old = self._order
        for skip in ((1, 0) if fewer else (0,)):
            if old[skip:] and all(r.item.same() == it.same() for r, it in zip(old[skip:], new)):
                rows: list[WaitingRow | None] = [*old[skip:skip + len(new)]]
                return rows + [None] * (len(new) - len(rows))
        free: dict[tuple[str, str], list[WaitingRow]] = {}
        for r in reversed(old):
            free.setdefault(r.item.same(), []).append(r)
        return [f.pop() if (f := free.get(it.same())) else None for it in new]

    def _place(self, shown: list[WaitingRow]):
        """The rows in this order, numbered; one already in its place isn't touched."""
        wide = max(22, self.fontMetrics().horizontalAdvance(str(len(self._items))) + 2)
        for i, row in enumerate(shown):
            if i >= len(self.rows) or self.rows[i] is not row:
                if row in self.rows:
                    self.rows.remove(row)
                    self.v.removeWidget(row)
                self.rows.insert(i, row)
                self.v.insertWidget(i, row)
            row.num.setFixedWidth(wide)
            if row.num.text() != str(i + 1):
                row.num.setText(str(i + 1))

    def _more(self):
        """Scrolled near the last row made: the next ones."""
        if len(self._items) <= self._limit or not self.isVisible():
            return
        view = self.area.viewport()
        if self.mapTo(view, QPoint(0, self.height())).y() < 2 * view.height():
            self._limit += MANY
            self.show_items(self._items)

    # ---- dragging
    def drag_start(self, row: WaitingRow):
        self._drag = row

    def drag_move(self, gpos: QPoint):
        """The row follows the mouse, a place at a time, among its own group's rows
        (the list scrolls when the mouse goes past its top or bottom)."""
        row = self._drag
        if row is None:
            return
        view = self.area.viewport()
        at = view.mapFromGlobal(gpos).y()
        bar = self.area.verticalScrollBar()
        if at < 0:
            bar.setValue(bar.value() - ROW_H // 2)
        elif at > view.height():
            bar.setValue(bar.value() + ROW_H // 2)
        y = self.mapFromGlobal(gpos).y()
        same = [i for i, r in enumerate(self.rows) if r.item.group == row.item.group]
        # its place: after every other row of its group whose middle the mouse is below
        # (a group's rows are next to each other)
        to = same[0] + sum(1 for i in same if self.rows[i] is not row
                           and y > self.rows[i].y() + self.rows[i].height() // 2)
        shown = [r for r in self.rows if r is not row]
        shown.insert(to, row)
        if shown != self.rows:
            self._place(shown)

    def drag_end(self):
        """Let go: the row's new place goes to its list (which refills this one)."""
        row, self._drag = self._drag, None
        if row is None:
            return
        was, now = ([r for r in rows if r.item.group == row.item.group].index(row)
                    for rows in (self._order, self.rows))
        if now != was:
            row.item.on_move(now)


@contextmanager
def scroll_kept(area: QScrollArea, rows: Callable[[], Sequence[QWidget]]) -> Iterator[None]:
    """Whatever changes above what's on screen, the first of `rows` in sight that's still
    there afterwards stays where it was. A list at its top stays at its top."""
    bar, view = area.verticalScrollBar(), area.viewport()
    seen: list[tuple[QWidget, int]] = []
    if bar.value() > 0:
        for r in rows():
            y = r.mapTo(view, QPoint(0, 0)).y()
            if -r.height() < y < view.height():
                seen.append((r, y))
    yield
    if not seen:
        return
    now = rows()
    row, was = next(((r, y) for r, y in seen if r in now), (None, 0))
    if row is None:
        return
    w: QWidget | None = row   # the page at its new height now, not after a first paint
    while w is not None and w is not view:
        QApplication.sendPostedEvents(w, QEvent.Type.LayoutRequest.value)
        w = w.parentWidget()
    bar.setValue(bar.value() + row.mapTo(view, QPoint(0, 0)).y() - was)


class UpNextPopup(QWidget):
    """Everything waiting to play, in order. Escape or a click outside closes it; it
    stays open while sounds are taken out (`show_items` refills it in place)."""

    def __init__(self, parent: QWidget, on_clear: Callable[[], object] | None = None,
                 on_tab: Callable[[], object] | None = None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._outer = outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.count = QLabel()
        self.count.setObjectName("muted")
        self.clear = QPushButton(_("Clear"))
        self.clear.setObjectName("small")
        self.clear.setToolTip(_("Take everything out of the queue"))
        if on_clear is not None:
            self.clear.clicked.connect(on_clear)
        else:   # an autoplay's list never ends (hidden only: shown here, it's a window)
            self.clear.hide()
        self.clear.clicked.connect(self.close)
        close = icon_button("fold_open", _("Close"), size=14)
        close.clicked.connect(self.close)
        # the same list as a tab, which stays open
        self.to_tab = icon_button("expand", _("Open in a tab"), size=14)
        self.to_tab.clicked.connect(self.close)
        if on_tab is not None:
            self.to_tab.clicked.connect(on_tab)
        else:   # (hidden only, as Clear is)
            self.to_tab.hide()
        # the standard card (DESIGN: card recipe): its heading, and 14 px all round
        card, v = panel.card(_("Up next"), icon="list", beside=self.count,
                             end=(self.clear, self.to_tab, close))
        card.setProperty("popup", True)
        outer.addWidget(card)
        self.card = card
        self.list_area = QScrollArea()
        self.rows = WaitingRows(self.list_area)
        # 8 px between the rows and the scroll bar: a row's ✕ never touches it
        self.rows.v.setContentsMargins(sided(self.rows, 0, 0, LIST_GAP, 0))
        self.list_area.setWidgetResizable(True)
        self.list_area.setFrameShape(QFrame.Shape.NoFrame)
        self.list_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_area.setWidget(self.rows)
        v.addWidget(self.list_area)
        self.setFixedWidth(POPUP_W)
        self._anchor: QWidget | None = None

    def show_items(self, items: Sequence[Waiting], whose: str = ""):
        """Fill the list (again): every waiting sound, numbered, with its grip, ▶ and ✕.
        `whose`: the autoplay they belong to, said beside the heading for how many."""
        self.count.setText(self.count.fontMetrics().elidedText(
            whose, Qt.TextElideMode.ElideRight, WHOSE_W) if whose else str(len(items)))
        a = self._anchor
        win = a.window().width() if a is not None and qt_valid(a) else POPUP_W + 16
        self.setFixedWidth(max(240, min(POPUP_W, win - 16)))   # inside a narrow window
        with scroll_kept(self.list_area, lambda: self.rows.rows):
            self.rows.show_items(items)
        # as tall as its rows really are (no scroll bar for a few), up to POPUP_ROWS
        shown = self.rows.rows[:POPUP_ROWS]
        self.list_area.setFixedHeight(sum(r.sizeHint().height() for r in shown)
                                      + self.rows.v.spacing() * max(len(shown) - 1, 0))
        # its whole height (adjustSize caps a window at 2/3 of the screen, which
        # squeezed the heading of a long list on a small screen); the card's new size
        # first, or the longer list's (cached by this layout) keeps it tall, a gap over
        # the rows, when sounds are taken out with it open
        self.card.updateGeometry()
        self._outer.activate()
        self.resize(self.width(), self.sizeHint().height())
        self._place()

    def open_at(self, anchor: QWidget, items: Sequence[Waiting], whose: str = ""):
        self._anchor = anchor
        self.rows.from_the_top()
        self.show_items(items, whose)
        self.list_area.verticalScrollBar().setValue(0)   # from the top, every time
        self.show()
        self._place()

    def _place(self):
        """Above its chip, left edges lined up (right edges in a right-to-left
        language), kept inside the window and on its screen; below it when there's no
        room above."""
        a = self._anchor
        if a is None or not qt_valid(a) or not a.isVisible():
            return
        rtl = a.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = a.width() - self.width() if rtl else 0
        top = a.mapToGlobal(QPoint(x, 0))
        y = top.y() - self.height() - 6
        scr = fit.screen_room(a)
        if y < scr.top():
            y = a.mapToGlobal(QPoint(0, a.height())).y() + 6
        win = a.window().geometry()
        left, right = max(scr.left(), win.left()), min(scr.right(), win.right())
        x = max(left, min(top.x(), right - self.width()))
        self.move(x, y)
