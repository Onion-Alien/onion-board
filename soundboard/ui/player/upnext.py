"""Up next over the player, right of what's playing: one chip with the names of the next
sounds, that opens the whole list in a pop-up card, each with its whole name (as wide as
the card allows, the rest in its tooltip), its ✕, and Clear for all of them.

Each row also has a grip to drag it to another place (among its own kind: web search /
link songs wait before the board's sounds) and a ▶ that plays it now."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QStyle, QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.i18n import _, ngettext
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels import panel
from soundboard.ui.kit.controls.elide import NameButton
from soundboard.ui.kit.panels.panellayouts import LIST_GAP
from soundboard.ui.kit.panels.panel import icon_button
from soundboard.ui.kit.layout.layouts import take_out, widgets_of
from soundboard.ui.kit.layout.steadyscroll import sided

POPUP_W = 400        # the list's card: narrow, a long name still fits most of itself
WHOSE_W = 200        # an autoplay's name beside the heading, cut past this
POPUP_ROWS = 9       # rows shown before the list scrolls
CHIP_H = 30          # as tall as the now-playing chips beside it
CHIP_PAD = 11        # its ends: 10 px inside its 1 px edge
CHIP_GAP = 6         # between its icon, its words and each name
NAMES = 12           # the row never has room for more names than this
NAME_CUTS = (240, 150)   # names are cut to these when more of them fit that way
NAME_FAIR = 110      # ...and the playing sound's own name is cut to leave this much of one
NAME_LEAST = 60      # one name cut shorter than this says nothing: how many wait does
ROW_H = 32           # a row: its 24 px ✕, margins and the 4 px gap

QUEUED = ("board", "links")   # the groups Clear empties; the others are autoplays'


@dataclass
class Waiting:
    """One waiting sound: its name, what clicking the name, its ▶ and its ✕ do, and
    `on_move(to)`: dragged to place `to` among the rows of its own `group`."""
    text: str
    on_click: Callable[[], object]
    on_x: Callable[[], object]
    on_play: Callable[[], object]
    on_move: Callable[[int], object]
    group: str = ""


class _Grip(QLabel):
    """A row's drag handle: press, drag up or down, let go. The popup moves the row
    as the mouse goes and says where it ended up."""

    def __init__(self, popup: UpNextPopup, row: QFrame):
        super().__init__()
        self._popup, self._row = popup, row
        icons.set_label_icon(self, "grip", "muted", size=14)
        self.setFixedWidth(16)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(_("Drag to change the order"))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._popup._drag_start(self._row)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self._popup._drag_move(e.globalPosition().toPoint())
        e.accept()

    def mouseReleaseEvent(self, e):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._popup._drag_end()
        e.accept()


LIST, FOLD = ("icon", "list", 14), ("icon", "fold_up", 12)


def _width(parts: Sequence[tuple[str, str, int]]) -> int:
    return 2 * CHIP_PAD + sum(w for *_x, w in parts) + CHIP_GAP * (len(parts) - 1)


class UpNextChip(QPushButton):
    """Up next, right of what's playing: a list icon, "Up next", the names of the next
    sounds, as many as fit, and how many more; a click, Enter or Space opens them all in
    a list. Always there: with nothing waiting it says so, without a fill. It takes the
    room the row leaves it (PillRow) and gives way first: fewer names, then only how many
    wait, then the icon and that number (`fit`). Drawn here, not made of labels: a label
    that comes or goes lays the whole player out again."""

    def __init__(self):
        super().__init__()
        self.setObjectName("upnextchip")
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(_("See everything waiting to play"))
        self.setAccessibleDescription(_("See everything waiting to play"))
        self.setFixedHeight(CHIP_H)
        self.names: tuple[str, ...] = ()
        self.waiting = 0          # sounds in the queue
        self.total: int | None = 0   # ...with an autoplay's to come (None: they never end)
        self._fits: dict = {}
        self.set_items((), 0, 0)

    def set_items(self, names: Sequence[str], waiting: int, total: int | None):
        """`names`: the next sounds in the order they play (the first few will do)."""
        self.names, self.waiting, self.total = tuple(names), waiting, total
        # its name for a screen reader: "Up next 3 waiting", or what an autoplay plays next
        self.said = (ngettext("{n} waiting", "{n} waiting", waiting) if waiting
                     else self.names[0] if self.names else _("Nothing waiting"))
        self.setAccessibleName(f"{_('Up next')} {self.said}")
        if self.property("empty") != (empty := not self.names):
            self.setProperty("empty", empty)
            self.style().unpolish(self)
            self.style().polish(self)
        self._fits.clear()
        self.updateGeometry()
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # a full row leaves it no room (0 px): Tab doesn't stop on what can't be seen
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self.width() > 0
                            else Qt.FocusPolicy.NoFocus)

    def changeEvent(self, e):
        self._fits.clear()   # (another font, theme or language)
        super().changeEvent(e)

    def _font(self, bold: bool) -> QFont:
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return f

    def fit(self, room: int) -> tuple[int, list[tuple[str, str, int]]]:
        """What it shows in `room` px: its width, and its parts (what, which, how wide)."""
        if room not in self._fits:
            if len(self._fits) > 64:   # (a window being resized)
                self._fits.clear()
            self._fits[room] = self._fit(room)
        return self._fits[room]

    def _text(self, kind: str, words: str) -> tuple[str, str, int]:
        return kind, words, QFontMetrics(self._font(kind == "title")).horizontalAdvance(words) + 1

    def _named(self, k: int, cut: int) -> list[tuple[str, str, int]]:
        """Its parts with the first `k` names, each cut at `cut` px (0: whole)."""
        fm = QFontMetrics(self._font(False))
        out = [LIST, self._text("title", _("Up next"))]
        for i, name in enumerate(self.names[:k]):
            if i:
                out.append(self._text("muted", "·"))
            out.append(self._text("name", fm.elidedText(
                name, Qt.TextElideMode.ElideRight, cut) if cut else name))
        if self.total is None:
            if not out[-1][1].endswith("…"):   # (a cut name says it already)
                out.append(self._text("muted", "…"))
        elif self.total > k:
            out.append(self._text("muted", _("+{n} more", n=self.total - k)))
        return [*out, FOLD]

    def _fit(self, room: int):
        self.ensurePolished()
        for k in range(len(self.names), 0, -1):   # as many as fit, as whole as they fit
            for cut in (0, *NAME_CUTS):
                parts = self._named(k, cut)
                if _width(parts) <= room:
                    return _width(parts), parts
        if self.names and (left := room - _width(self._named(1, 1)) + 1) >= NAME_LEAST:
            # (all the room: a cut name is a little narrower, and at that width none fits)
            return room, self._named(1, left)
        head = [LIST, self._text("title", _("Up next"))]
        said = [self.said] if self.waiting or not self.names else []
        count = [str(self.waiting)] if self.waiting else []
        for words in (said, count, []):
            parts = [*head, *(self._text("muted", t) for t in words), FOLD]
            if _width(parts) <= room:
                return _width(parts), parts
        parts = [LIST, self._text("title", count[0]) if count else FOLD]
        return _width(parts), parts

    def on_screen(self) -> bool:
        """The row shows it: no message has to say what's up next as well."""
        return self.isVisible() and self.width() > 0

    def one_name(self) -> int:
        """Its narrowest width that still says the next sound's name (0: there's none)."""
        return _width(self._named(1, NAME_FAIR)) if self.names else 0

    def least(self) -> int:
        """Its width at its smallest: the icon and how many wait."""
        return self.fit(0)[0]

    def shown(self) -> list[str]:
        """The words it shows now, in order."""
        return [what for kind, what, _w in self.fit(self.width())[1] if kind != "icon"]

    def sizeHint(self):
        return QSize(self.fit(10 ** 6)[0], CHIP_H)

    def minimumSizeHint(self):
        return QSize(self.least(), CHIP_H)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        x = CHIP_PAD
        for kind, what, w in self.fit(self.width())[1]:
            r = QStyle.visualRect(self.layoutDirection(), self.rect(),
                                  QRect(x, 0, w, self.height()))
            if kind == "icon":
                icons.icon(what, "muted").paint(p, QRect(r.x(), (r.height() - w) // 2, w, w))
            else:
                p.setFont(self._font(kind == "title"))
                p.setPen(QColor(theme.T["muted" if kind == "muted" else "text"]))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine
                           | Qt.TextFlag.TextDontClip, what)
            x += w + CHIP_GAP

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):   # Space is a button's own
            self.click()
            return
        super().keyPressEvent(e)


class UpNextPopup(QWidget):
    """Everything waiting to play, in order. Escape or a click outside closes it; it
    stays open while sounds are taken out (`show_items` refills it in place)."""

    def __init__(self, parent: QWidget, on_clear: Callable[[], object] | None = None):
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
        self._can_clear = on_clear is not None
        self.clear.clicked.connect(self.close)
        close = icon_button("fold_open", _("Close"), size=14)
        close.clicked.connect(self.close)
        # the standard card (DESIGN: card recipe): its heading, and 14 px all round
        card, v = panel.card(_("Up next"), icon="list", beside=self.count,
                             end=(self.clear, close))
        card.setProperty("popup", True)
        outer.addWidget(card)
        self.card = card
        self.rows = QWidget()
        self.rows_v = QVBoxLayout(self.rows)
        # 8 px between the rows and the scroll bar: a row's ✕ never touches it
        self.rows_v.setContentsMargins(sided(self.rows, 0, 0, LIST_GAP, 0))
        self.rows_v.setSpacing(4)
        self.list_area = QScrollArea()
        self.list_area.setWidgetResizable(True)
        self.list_area.setFrameShape(QFrame.Shape.NoFrame)
        self.list_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_area.setWidget(self.rows)
        v.addWidget(self.list_area)
        self.none = panel.hint_label(_(
            "Right-click a sound and pick Play next, or start an Autoplay. What plays next "
            "shows up here, in order."))
        self.none.hide()
        v.addWidget(self.none)
        self.setFixedWidth(POPUP_W)
        self._anchor: QWidget | None = None
        self._rows: list[tuple[QFrame, QLabel, Waiting]] = []
        self._drag: tuple[QFrame, int] | None = None   # the row dragged, its place before

    def show_items(self, items: Sequence[Waiting], whose: str = ""):
        """Fill the list (again): every waiting sound, numbered, with its grip, ▶ and ✕.
        `whose`: the autoplay they belong to, said beside the heading for how many."""
        self._drag = None   # a row being dragged is gone with the rest
        self._rows = []
        gone = widgets_of(self.rows_v)
        while self.rows_v.count():
            take_out(self.rows_v)
        for w in gone:
            if w:
                w.setParent(None)
                w.deleteLater()
        self.count.setText(self.count.fontMetrics().elidedText(
            whose, Qt.TextElideMode.ElideRight, WHOSE_W) if whose else str(len(items) or ""))
        if self._can_clear:   # (an autoplay's own sounds aren't in the queue)
            self.clear.setVisible(any(it.group in QUEUED for it in items))
        self.list_area.setVisible(bool(items))
        self.none.setVisible(not items)
        a = self._anchor
        win = a.window().width() if a is not None and qt_valid(a) else POPUP_W + 16
        self.setFixedWidth(max(240, min(POPUP_W, win - 16)))   # inside a narrow window
        for i, it in enumerate(items):
            row = QFrame()
            row.setObjectName("chip")
            h = QHBoxLayout(row)
            h.setContentsMargins(4, 2, 2, 2)
            h.setSpacing(6)
            num = QLabel(str(i + 1))
            num.setObjectName("muted")
            num.setFixedWidth(22)
            name = NameButton(it.text)
            name.clicked.connect(it.on_click)
            play = QPushButton()
            play.setObjectName("chipstop")
            play.setToolTip(_("Play it now"))
            play.setAccessibleName(_("Play it now"))
            icons.set_icon(play, "play", "accent", size=14)
            play.setFixedSize(24, 24)
            play.clicked.connect(it.on_play)
            x = QPushButton()
            x.setObjectName("chipstop")
            x.setToolTip(_("Take it out of the queue"))
            icons.close_button(x, 24)
            x.clicked.connect(it.on_x)
            h.addWidget(_Grip(self, row))
            h.addWidget(num)
            h.addWidget(name, 1)
            h.addWidget(play)
            h.addWidget(x)
            self.rows_v.addWidget(row)
            self._rows.append((row, num, it))
        self.rows_v.addStretch(1)
        # as tall as its rows really are (no scroll bar for a few), up to POPUP_ROWS
        shown = [r for r, _n, _it in self._rows[:POPUP_ROWS]]
        self.list_area.setFixedHeight(sum(r.sizeHint().height() for r in shown)
                                      + self.rows_v.spacing() * max(len(shown) - 1, 0))
        # its whole height (adjustSize caps a window at 2/3 of the screen, which
        # squeezed the heading of a long list on a small screen); the card's new size
        # first, or the longer list's (cached by this layout) keeps it tall, a gap over
        # the rows, when sounds are taken out with it open
        self.card.updateGeometry()
        self._outer.activate()
        self.resize(self.width(), self.sizeHint().height())
        self._place()

    def _group_rows(self, group: str) -> list[QFrame]:
        return [r for r, _n, it in self._rows if it.group == group]

    def _drag_start(self, row: QFrame):
        hit = next((it for r, _n, it in self._rows if r is row), None)
        if hit is None:
            return
        self._drag = (row, self._group_rows(hit.group).index(row))

    def _drag_move(self, gpos: QPoint):
        """The row follows the mouse, a place at a time, among its own group's rows
        (the list scrolls when the mouse goes past its top or bottom)."""
        if self._drag is None:
            return
        row = self._drag[0]
        if not qt_valid(row):
            self._drag = None
            return
        area = self.list_area.viewport()
        at = area.mapFromGlobal(gpos).y()
        bar = self.list_area.verticalScrollBar()
        if at < 0:
            bar.setValue(bar.value() - ROW_H // 2)
        elif at > area.height():
            bar.setValue(bar.value() + ROW_H // 2)
        y = self.rows.mapFromGlobal(gpos).y()
        idx = next(i for i, (r, _n, _it) in enumerate(self._rows) if r is row)
        group = self._rows[idx][2].group
        same = [i for i, (r, _n, it) in enumerate(self._rows) if it.group == group]
        # its place: after every other row of its group whose middle the mouse is below
        # (a group's rows are next to each other)
        to = same[0] + sum(1 for i in same if i != idx
                           and y > self._rows[i][0].y() + self._rows[i][0].height() // 2)
        if to == idx:
            return
        self._rows.insert(to, self._rows.pop(idx))
        self.rows_v.removeWidget(row)
        self.rows_v.insertWidget(to, row)
        for i, (_r, num, _it) in enumerate(self._rows):
            num.setText(str(i + 1))

    def _drag_end(self):
        """Let go: the row's new place goes to its list (which refills this one)."""
        drag, self._drag = self._drag, None
        if drag is None or not qt_valid(drag[0]):
            return
        row, was = drag
        hit = next((it for r, _n, it in self._rows if r is row), None)
        if hit is None:
            return
        now = self._group_rows(hit.group).index(row)
        if now != was:
            hit.on_move(now)

    def open_at(self, anchor: QWidget, items: Sequence[Waiting], whose: str = ""):
        self._anchor = anchor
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
