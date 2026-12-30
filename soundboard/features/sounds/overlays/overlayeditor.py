"""The overlay editor: a page in Settings' place, opened from Settings → Overlay and the
Sounds tab's overlay icon (`open_editor`). Three tabs share its top bar:

- Layout: the overlay up close (overlaycanvas.py), laid out by hand, with the numbers of what's
  picked (overlaynumbers.py) and everything that can be on it (overlaypieces.py) beside it
- Sounds: the presets, the overlay's own sets of sounds (presetedit.py)
- Position: the overlay on your monitor, dragged to where it should open (overlaystage.py)

Layout and Position are for the view picked at the top. The first view is the overlay on its
own hotkey; more views show the same sounds their own way, each on a key of its own.

Changes apply at once. The layout has Undo, and deleting a view offers it. One that isn't the
usual one any more can be shared (the Share button beside Undo): on the store, or as a code
(overlayshare.py); the views' menu adds one from either."""
from __future__ import annotations

import copy
import html
import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QActionGroup, QPainter
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QStackedWidget, QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.cutcombo import CutCombo
from soundboard.ui.kit.controls.hotkeypick import HotkeyDialog, pretty_key
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.layout.focuschain import next_in_focus, previous_in_focus
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.ui.kit.panels.panel import PAGE_MAX_W, ViewToggle, icon_button
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.sounds.overlays.overlaysettings import (
    MAX_VIEWS, ONLY_TILES, OPACITY_MIN, PARTS, POSITIONS, PRESET_NAME_MAX, SCALE_MAX,
    SCALE_MIN, View, new_id, screen_choices)
from soundboard.features.sounds.overlays.overlaycanvas import Canvas, undo_key
from soundboard.features.sounds.overlays.overlaylayout import EXTRAS, TILES, WINDOW
from soundboard.features.sounds.overlays.overlaynumbers import Numbers
from soundboard.features.sounds.overlays.overlaypieces import NAMES, Pieces
from soundboard.features.sounds.overlays.overlaystage import Stage
from soundboard.features.sounds.overlays.presetedit import PresetsCard

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

PAGE_TOP = 18   # how far down a page starts, as Settings' do
BACK = 24       # the back arrow's button, as big as Settings'
SPOT = "spot"   # Position's "always the same spot": "custom", held by a corner
ON_TILES = ("bars", "badges", "names", "pictures", "empty")   # on each tile
SIDE_W, SIDE_H = 296, 340     # the panel beside the picture, or under it
BESIDE = 540                  # from this wide it's beside it
LOW = 560                     # a window lower than this gives it the bottom bars' room too
FIELD_W = 236                 # a control of the Position tab's, under its name
ONE_ROW = 700                 # from this wide the top bar is one row, if it all fits
UNDO_STEPS = 50
NAME_MAX = 24   # a view's name at the top, cut after this many letters


def _row(*widgets, gap: int = 8) -> QWidget:
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(gap)
    for w in widgets:
        row.addWidget(w)
    return box


class Split(QWidget):
    """A picture with its panel beside it, or under it in a narrow window."""

    def __init__(self, main: QWidget, side: QWidget):
        super().__init__()
        self.main, self.side = main, side
        main.setParent(self)
        side.setParent(self)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(200, 260)

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        w, h = self.width(), self.height()
        if w >= BESIDE:
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            self.main.setGeometry(SIDE_W + 12 if rtl else 0, 0, w - SIDE_W - 12, h)
            self.side.setGeometry(0 if rtl else w - SIDE_W, 0, SIDE_W, h)
        else:
            low = min(SIDE_H, h // 2)
            self.main.setGeometry(0, 0, w, h - low - 12)
            self.side.setGeometry(0, h - low, w, low)


class Stack(QWidget):
    """A picture as big as the room there is, over a strip with its controls that's only as
    tall as they need."""

    def __init__(self, main: QWidget, side: QFrame, most, sized=None):
        """`most(width)`: how tall the picture gets any use of (0: nothing to show).
        `sized(height)`: told how tall it is."""
        super().__init__()
        self.main, self.side, self._most, self._sized = main, side, most, sized
        area = side.findChild(QScrollArea)
        page = area.widget() if area is not None else None
        around, inside = side.layout(), page.layout() if page is not None else None
        assert page is not None and around is not None and inside is not None
        self._around, self._inside = around, inside
        page.installEventFilter(self)   # another view: more or fewer controls
        main.setParent(self)
        side.setParent(self)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt
        return QSize(200, 260)

    def eventFilter(self, obj, ev):  # noqa: N802 - Qt
        if ev.type() == QEvent.Type.LayoutRequest:
            self.lay()
        return False

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        self.lay()

    def lay(self):
        w, h = self.width(), self.height()
        box = self._around.contentsMargins()
        low = self._inside.totalHeightForWidth(w - box.left() - box.right())
        low += box.top() + box.bottom() + 2
        most = self._most(w)
        self.main.setVisible(bool(most))
        if most:
            low = min(low, round(h * 0.55))
            tall = min(most, h - low - 12)
            self.main.setGeometry(0, 0, w, tall)
            self.side.setGeometry(0, tall + 12, w, low)
            if self._sized is not None:
                self._sized(tall)
        else:
            self.side.setGeometry(0, 0, w, min(low, h))


class OverlayEditor(QWidget):
    """The page. `mw`: the window it's in. The tab rail stays, and the player and mixer where
    there's room, and its Back and heading are where Settings has them: opening and closing
    it moves nothing."""

    def __init__(self, mw: MainWindow, tab: str = "layout"):
        super().__init__(mw)
        self.mw, self.ov = mw, mw.overlay
        self.setObjectName("root")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAccessibleName(_("Overlay editor"))
        self.view = ""           # the one picked here ("" = the first)
        self._percent: dict[QSlider, QLabel] = {}   # each slider's number
        self._was: list[tuple] = []        # (hidden, layout, size) before each change
        self._undone: list[tuple] = []
        v = self._page = QVBoxLayout(self)
        v.setSpacing(12)
        self._build_bar(v, tab)
        self.pages = QStackedWidget()
        self.page = {"layout": self._layout_page(), "sounds": self._sounds_page(),
                     "place": self._place_page()}
        for page in self.page.values():
            self.pages.addWidget(page)
        v.addWidget(self.pages, 1)
        self.ov.listeners.append(self._changed_outside)
        self._seen = self._watched()
        for w in self._seen:
            w.installEventFilter(self)
        mw.tabs.picked.connect(self.make_way)
        mw._content.currentChanged.connect(self.make_way)
        self._cover()
        self.refresh()

    # -------------------------------------------------------------- the top bar
    def _build_bar(self, v: QVBoxLayout, tab: str):
        self.leave = icon_button("back", _("Back"))
        self.leave.clicked.connect(self.close_editor)
        self.title = QLabel(_("Overlay editor"))
        self.title.setObjectName("pagetitle")
        self.tabs = ViewToggle(tab, _("Overlay editor"), choices=(
            ("layout", "", _("Layout"), ""), ("sounds", "", _("Sounds"), ""),
            ("place", "", _("Position"), "")))
        self.tabs.changed.connect(lambda __: self.refresh())
        self.back_btn = icon_button("undo", _("Undo"))
        self.back_btn.clicked.connect(lambda: self.step(1))
        self.again_btn = icon_button("redo", _("Redo"))
        self.again_btn.clicked.connect(lambda: self.step(-1))
        for b in (self.leave, self.back_btn, self.again_btn):
            b.setProperty("tight", True)
            b.setFixedSize(28, 28)
        self.leave.setFixedSize(BACK, BACK)
        self.share_btn = QPushButton()   # (only once there's something to share)
        self.share_btn.setAccessibleName(_("Share a layout"))
        self.share_btn.setToolTip(_("Share a layout"))
        icons.set_icon(self.share_btn, "upload")
        self.share_btn.clicked.connect(self.share)
        self.steps = _row(self.share_btn, self.back_btn, self.again_btn, gap=4)
        self.which = QPushButton()
        self.which.setToolTip(_("A view is how the overlay looks. Make more, each with its own "
                                "hotkey: they all show the same sounds."))
        self.which.clicked.connect(self._views_menu)
        self.key = QPushButton()
        self.key.clicked.connect(self.capture)
        icons.set_icon(self.key, "keyboard")
        self.view_box = _row(self.which, self.key)
        # hidden, each keeps its room: nothing moves
        for box in (self.steps, self.view_box, self.share_btn):
            keep = box.sizePolicy()
            keep.setRetainSizeWhenHidden(True)
            box.setSizePolicy(keep)
        # one row, or two in a narrow window
        self.top, self.low = QHBoxLayout(), QHBoxLayout()
        for row in (self.top, self.low):
            row.setSpacing(0)   # (the gaps are _lay_bar's)
            v.addLayout(row)
        self._one_row: bool | None = None

    def _lay_bar(self):
        side = self._page.contentsMargins()
        wide = self.width() - side.left() - side.right()
        parts = self.leave, self.title, self.tabs, self.steps, self.view_box

        def fits(word: str, row: tuple[QWidget, ...], gaps: int) -> bool:
            self.share_btn.setText(word)   # (its icon alone where there's no room for more)
            return sum(w.sizeHint().width() for w in row) + gaps <= wide
        one = wide >= ONE_ROW and fits("", parts, 50)
        self.title.setVisible(wide >= 560)
        if not fits(_("Share"), parts if one else (self.tabs, self.steps), 50 if one else 12):
            self.share_btn.setText("")
        if one == self._one_row:
            return
        self._one_row = one
        for row in (self.top, self.low):
            while row.count():
                row.takeAt(0)
        self.top.addWidget(self.leave)
        self.top.addSpacing(2)   # (the heading close after the arrow, as Settings' is)
        self.top.addWidget(self.title)
        under = self.top if one else self.low
        if one:
            self.top.addSpacing(24)
            self.top.addWidget(self.tabs)
        self.top.addSpacing(12)
        self.top.addStretch(1)
        if not one:
            self.low.addWidget(self.tabs)
            self.low.addSpacing(12)
            self.low.addStretch(1)
        under.addWidget(self.steps)
        self.top.addSpacing(12)
        self.top.addWidget(self.view_box)

    # -------------------------------------------------------------- the pages
    def _hint(self) -> QLabel:
        say = QLabel()
        say.setObjectName("hint")
        say.setTextFormat(Qt.TextFormat.PlainText)
        say.setWordWrap(True)
        say.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return say

    def _with_hint(self, picture: QWidget, say: QLabel) -> QWidget:
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(picture, 1)
        v.addWidget(say)
        return box

    def _layout_page(self) -> QWidget:
        self.canvas, self.pieces = Canvas(self.ov), Pieces()
        self.canvas.changed.connect(self._laid_out)
        self.canvas.scaled.connect(self._scaled)
        self.canvas.picked.connect(self._picked)
        self.canvas.removed.connect(self.toggle)
        self.canvas.undo.connect(self.step)
        self.pieces.toggled.connect(self.toggle)
        self.pieces.chosen.connect(self._choose)
        self.pieces.pulled.connect(self._pull)
        self.pieces.let_go.connect(self._let_go)
        self.numbers = Numbers()
        self.numbers.typed.connect(self._typed)
        self.numbers.slid.connect(self._size_cards)
        self.canvas.measured.connect(self._show_numbers)
        self.pieces.add_head(self.numbers)
        self.only = QPushButton(_("Only tiles"))
        self.only.setToolTip(_("Hides everything except the sounds' names and pictures"))
        self.only.clicked.connect(self._only_tiles)
        self.all = QPushButton(_("Start over"))
        self.all.setToolTip(_("Shows everything where it was at first"))
        self.all.clicked.connect(lambda: self._edit(hidden=[], layout=None))
        self.pieces.add_foot(self.only, self.all)
        say = self._hint()
        say.setText(_("Drag a piece to move it, or its handles to resize it (hold Ctrl to move "
                      "freely). Drag the overlay's sides to resize its window, or a corner to "
                      "make everything bigger or smaller."))
        return Split(self._with_hint(self.canvas, say), self.pieces)

    def _sounds_page(self) -> QWidget:
        self.presets = PresetsCard(self.ov, self.save)
        self.presets.setParent(self)   # (only its two halves show)
        self.presets.hide()
        board = QWidget()
        v = QVBoxLayout(board)
        v.setContentsMargins(sided(board, 16, 16, 8, 16))
        v.addStretch(1)
        v.addWidget(self.presets.board)
        v.addStretch(1)
        main = QFrame()
        main.setObjectName("setcard")
        box = QVBoxLayout(main)
        box.setContentsMargins(sided(main, 0, 0, 8, 0))
        box.addWidget(self._scroll(board))
        return Stack(main, self._panel(self.presets.controls),
                     lambda w: w * 9 if self.ov.preset() is not None else 0,
                     lambda h: self.presets.fill_height(h - 100))   # (its two lines of words)

    def _panel(self, *inside: QWidget) -> QFrame:
        """The panel under the picture, scrolled where it's too low for what's in it."""
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(sided(page, 0, 0, 8, 0))
        v.setSpacing(0)
        for w in inside:
            v.addWidget(w)
        v.addStretch(1)
        side = QFrame()
        side.setObjectName("setcard")
        box = QVBoxLayout(side)
        box.setContentsMargins(sided(side, 16, 16, 8, 16))
        box.addWidget(self._scroll(page))
        return side

    @staticmethod
    def _scroll(page: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(page)
        return area

    def _place_page(self) -> QWidget:
        self.stage = Stage(self.ov)
        self.stage.placed.connect(self._placed)
        self.stage.named.connect(lambda where: self._change(position=where))
        self.monitor, self.position = self._combo(_("Monitor")), self._combo(_("Position"))
        self.monitor.currentIndexChanged.connect(
            lambda i: self._change(monitor=self.monitor.itemData(i)))
        self.position.currentIndexChanged.connect(self._pick_position)
        self.scale, size_row = self._slider(_("Size"), SCALE_MIN, SCALE_MAX, "scale")
        self.back, back_row = self._slider(_("Background"), OPACITY_MIN, 100, "opacity")
        self.real = QPushButton(_("Show on screen"))
        self.real.setToolTip(_("Shows the overlay for a few seconds, to see how it looks; any "
                               "click or key closes it"))
        self.ov.preview_button(self.real, lambda: self.view, in_place=True)
        # the first view's are the builder's in Settings (a preset can have its own)
        self.looks = QPushButton(_("Appearance"))
        self.looks.setToolTip(_("Size, opacity and colours, in Settings → Overlay"))
        icons.set_icon(self.looks, "palette", size=16)
        self.looks.clicked.connect(self._to_looks)
        inside, fields = QWidget(), Flow(gap=12)
        v = QVBoxLayout(inside)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self.say = self._hint()
        v.addWidget(self.say)
        v.addLayout(fields)
        self.own_look = [self._field(_("Size"), size_row), self._field(_("Background"), back_row)]
        for box in (self._field(_("Monitor"), self.monitor),
                    self._field(_("Position"), self.position), *self.own_look):
            fields.addWidget(box)
        buttons = Flow(gap=8)
        buttons.addWidget(self.real)
        buttons.addWidget(self.looks)
        v.addLayout(buttons)
        return Stack(self.stage, self._panel(inside), lambda w: round(w * self.stage._tall()))

    @staticmethod
    def _field(name: str, widget: QWidget) -> QWidget:
        """A control under its name."""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        v.addWidget(QLabel(name))
        v.addWidget(widget)
        box.setFixedWidth(FIELD_W)
        return box

    def _combo(self, name: str) -> CutCombo:
        cb = CutCombo(whole_names=True)
        cb.setMinimumWidth(120)   # (a narrow window: cut with "…", not at the card's edge)
        cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        cb.setAccessibleName(name)
        no_wheel(cb)
        return cb

    def _slider(self, name: str, lo: int, hi: int, key: str) -> tuple[QSlider, QWidget]:
        box = QWidget()
        row, sl, val = QHBoxLayout(box), QSlider(Qt.Orientation.Horizontal), QLabel()
        row.setContentsMargins(0, 0, 0, 0)
        sl.setAccessibleName(name)
        sl.setRange(lo, hi)
        val.setFixedWidth(48)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setText(_("{percent}%", percent=lo))
        sl.valueChanged.connect(lambda x: self._slid(key, x))
        no_wheel(sl)
        row.addWidget(sl, 1)
        row.addWidget(val)
        self._percent[sl] = val
        return sl, box

    # -------------------------------------------------------------- show
    def refresh(self):
        """Show the tab picked, with everything as it is now."""
        tab = self.tabs.view()
        if self.view not in self.ov.view_ids():
            self.view = ""
        self.pages.setCurrentWidget(self.page[tab])
        self.view_box.setVisible(tab != "sounds")   # (the sounds are the same in every view)
        self.steps.setVisible(tab == "layout")
        self._show_view()
        if tab == "layout":
            self.canvas.show_view(self.view)
            self._show_pieces()
            self._show_steps()
        elif tab == "sounds":
            self.presets.refresh()
        else:
            self._show_place()

    def _changed_outside(self):
        """The overlay was dragged, or switched preset, in a game."""
        if self.canvas._drag is None:
            self.refresh()

    def _show_view(self):
        name, key = self._name(self.view), pretty_key(self.ov.view_key(self.view))
        self.share_btn.setVisible(self._shareable())
        short = name if len(name) <= NAME_MAX else name[:NAME_MAX - 1].rstrip() + "…"
        self.which.setText(short.replace("&", "&&") + " ▾")
        self.which.setAccessibleName(_("View: {name}", name=name))
        self.key.setText(key or _("Set hotkey"))
        self.key.setAccessibleName(_("{label} hotkey", label=name))
        if self._one_row is not None:   # (its name may leave less room)
            self._lay_bar()

    def _shareable(self) -> bool:
        """Is the view picked laid out its own way, or was anything taken off it?"""
        look = self.ov.look(self.view)
        return self.tabs.view() == "layout" and bool(look.layout or look.hidden)

    def _show_place(self):
        ov, look = self.ov, self.ov.look(self.view)
        self._fill(self.monitor, screen_choices(look.monitor), look.monitor)
        spots = [(value, label) for value, label in POSITIONS if value != "custom"]
        spots.append((SPOT, _("Always the same spot")))
        pinned = look.position == "custom" and bool(look.spot)
        if look.position == "custom" and not pinned:   # dragged there in an older version
            spots.append(("custom", dict(POSITIONS)["custom"]))
        self._fill(self.position, spots, SPOT if pinned else look.position)
        for sl, value in ((self.scale, ov.scale(self.view)), (self.back, ov.opacity(self.view))):
            sl.blockSignals(True)
            sl.setValue(value)
            sl.blockSignals(False)
            self._percent[sl].setText(_("{percent}%", percent=value))
        self.back.setEnabled("background" not in look.hidden)
        for val in self._percent.values():   # as tall as the lists, so the names are level
            val.setFixedHeight(self.position.sizeHint().height())
        for box in self.own_look:
            box.setVisible(bool(self.view))
        self.looks.setVisible(not self.view)
        self.stage.show_view(self.view)
        self.say.setText(_("It opens next to the mouse. Drag it to keep it in one spot instead.")
                         if look.position == "cursor" else
                         _("Drag the overlay to where it should open. It stays exactly there."))

    @staticmethod
    def _fill(cb: CutCombo, choices: list[tuple[str, str]], now: str):
        cb.blockSignals(True)
        if choices != [(cb.itemData(i), cb.itemText(i)) for i in range(cb.count())]:
            cb.clear()
            for value, label in choices:
                cb.addItem(label, value)
        cb.setCurrentIndex(max(0, cb.findData(now)))
        cb.blockSignals(False)

    def _name(self, view: str) -> str:
        look = self.ov.look(view)
        return look.name if isinstance(look, View) else _("Main view")

    def _show_pieces(self):
        """The list beside the canvas: what's on, and what's picked."""
        hidden, layout = set(self.ov.look(self.view).hidden), self.ov.look(self.view).layout
        extras = {d["id"] for d in layout or () if d["id"] in EXTRAS}
        face = self.canvas.face
        there = {part for part in NAMES if part in ON_TILES or part in (TILES, "background")
                 or self._can_show(face, part)}
        if TILES in hidden:
            there -= set(ON_TILES)
        self.pieces.show_pieces({p for p in PARTS if p not in hidden} | extras, there,
                                self.canvas.piece)

    def _picked(self, part: str):
        """Something else is picked on the canvas: its numbers, and its row in the list."""
        self._show_pieces()
        self._show_numbers()
        self.pieces.reveal(part)

    def _show_numbers(self):
        c = self.canvas
        self.numbers.show_numbers(c.piece, c.numbers(), c.limits(), c.face._on("background"))
        self.numbers.show_cards(c.cards())

    @staticmethod
    def _can_show(face, part: str) -> bool:
        """Could it show something, if it was on?"""
        ov = face.ov
        if part in ("page", "category", "do:prevpage", "do:nextpage", "flip"):
            follows = ov.preset() is None
            if part == "category":
                return follows and bool(ov.host.cfg.categories)
            return follows and (part == "page" or ov.pages() > 1)
        if part == "do:replay":
            return bool(ov.host.cfg.replay_hotkey)
        return part in EXTRAS or face._there(part)

    # -------------------------------------------------------------- in the window
    def _settings(self):
        """Settings, where it's the page under this one."""
        ctl = self.mw.setctl
        return ctl._settings_dlg if ctl.settings_open() else None

    def _watched(self) -> list[QWidget]:
        """What this page's place and its heading's follow."""
        out: list[QWidget] = [self.mw, self.mw._body, self.mw._content]
        if (dlg := self._settings()) is not None:
            out += [dlg.back_btn, dlg.page_title]
        return out

    def _cover(self):
        """Settings' place beside the rail, with the heading right where Settings' is, over
        the player and mixer too in a small window. The mini player has no rail: all of the
        window."""
        mw = self.mw
        if mw.fitctl.is_mini():
            self._page.setContentsMargins(16, 12, 16, 16)
            under = mw.centralWidget()
            self.setGeometry(under.geometry() if under is not None else mw.rect())
            return
        beside, page = mw._body, mw._content
        at = page.mapTo(beside, QPoint(0, 0))
        spare = max(0, page.width() - PAGE_MAX_W)   # (as every page: capped, centred)
        dlg = self._settings()
        if dlg is not None and dlg.back_btn.isVisible():
            back = dlg.back_btn
            middle = back.mapTo(beside, QPoint(0, 0)).y() + back.height() / 2
        else:
            middle = at.y() + PAGE_TOP + BACK / 2
        more = spare // 2 if self.isRightToLeft() else spare - spare // 2   # (an odd px)
        left = at.x() + more
        right = beside.width() - at.x() - page.width() + spare - more
        small = beside.height() < LOW or beside.width() - left - right < BESIDE
        tall = beside.height() if small else at.y() + page.height()
        low = 10 if small else 0
        self._page.setContentsMargins(left, self._page.contentsMargins().top(), right, low)
        self.setGeometry(QRect(beside.mapTo(mw, QPoint(0, 0)), QSize(beside.width(), tall)))
        self._lay_bar()
        top = max(0, round(middle - self.top.sizeHint().height() / 2))
        self._page.setContentsMargins(left, top, right, low)

    def eventFilter(self, obj, ev):  # noqa: N802 - Qt
        if ev.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show,
                         QEvent.Type.Hide) \
                or obj is self.mw and ev.type() == QEvent.Type.LayoutRequest:
            self._cover()
        return False

    def paintEvent(self, e):  # noqa: N802 - Qt
        p = QPainter(self)
        self.paint_bg(p, e.rect())
        p.end()

    def paint_bg(self, p: QPainter, rect):
        """The window's background, as it is under this page."""
        root = self.mw.centralWidget() or self
        at = root.mapFromGlobal(self.mapToGlobal(QPoint(0, 0)))
        theme.paint_window_bg(p, rect, QPointF(-at.x(), -at.y()), root.width(), root.height())

    def make_way(self, *_args):
        """Another page was asked for (a tab on the rail, Settings): this one goes."""
        if self.mw._overlay_editor is self:
            self.canvas.cancel()
            self.close_editor()

    def resizeEvent(self, e):  # noqa: N802 - Qt
        super().resizeEvent(e)
        self._lay_bar()

    def event(self, e):
        # the window's own keys (its tabs, search, paste) wait until this is closed
        if e.type() == QEvent.Type.ShortcutOverride:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):  # noqa: N802 - Qt
        e.accept()
        if e.key() == Qt.Key.Key_Escape:
            self.close_editor()
        elif self.tabs.view() == "layout" and (way := undo_key(e)):
            self.step(way)

    def focusNextPrevChild(self, forward: bool) -> bool:  # noqa: N802 - Qt
        """Tab stays on this page: what's under it can't be seen."""
        w = now = self.focusWidget() or self
        assert w is not None
        for __ in range(2000):
            # (the chain runs on through the window: focuschain keeps it from counting as
            # this page's, whose closing then took the tray menu's items with it)
            w = next_in_focus(w) if forward else previous_in_focus(w)
            if w is None or w is now:
                break
            if self.isAncestorOf(w) and w.isVisible() and w.isEnabled() \
                    and w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.focusProxy() is None:
                w.setFocus(Qt.FocusReason.TabFocusReason if forward
                           else Qt.FocusReason.BacktabFocusReason)
                return True
        return True

    def close_editor(self):
        if self.canvas._drag is not None:   # (Esc with a piece held puts it back)
            self.canvas.cancel()
            return
        self.mw.tabs.picked.disconnect(self.make_way)
        self.mw._content.currentChanged.disconnect(self.make_way)
        for w in self._seen:
            if qt_valid(w):
                w.removeEventFilter(self)
        if self._changed_outside in self.ov.listeners:
            self.ov.listeners.remove(self._changed_outside)
        self.hide()
        if self.mw._overlay_editor is self:
            self.mw._overlay_editor = None
        if (under := self.mw._content.currentWidget()) is not None:
            under.setFocus(Qt.FocusReason.OtherFocusReason)
        for tell in list(self.ov.listeners):   # Settings under it shows what changed
            tell()
        self.deleteLater()

    # -------------------------------------------------------------- the views
    def _views_menu(self):
        """The button with the view's name: pick another, make one, or change this one."""
        m = self.menu = QMenu(self)
        m.aboutToHide.connect(m.deleteLater)
        group = QActionGroup(m)
        for vid in self.ov.view_ids():
            key = pretty_key(self.ov.view_key(vid))
            text = self._name(vid).replace("&", "&&") + (f"\t{key}" if key else "")
            a = m.addAction(text, lambda i=vid: self.pick(i))
            a.setCheckable(True)
            a.setChecked(vid == self.view)
            group.addAction(a)
        m.addSeparator()
        new = m.addAction(_("New view"), self.add)
        icons.set_icon(new, "plus")
        if len(self.ov.s.views) >= MAX_VIEWS:
            new.setEnabled(False)
        code = m.addAction(_("Import a layout code"), self.import_code)
        icons.set_icon(code, "download")
        if self.mw.tabctl.tab_shown("store"):
            icons.set_icon(m.addAction(_("Layouts people shared"), self.browse), "store")
        m.addSeparator()
        if self.view:
            icons.set_icon(m.addAction(_("Rename view"), self.rename), "edit")
        if self.ov.view_key(self.view):
            icons.set_icon(m.addAction(_("Clear hotkey"), lambda: self.set_key("")), "keyboard")
        if self.view:
            icons.set_icon(m.addAction(_("Delete view"), self.delete), "trash")
        m.popup(self.which.mapToGlobal(self.which.rect().bottomLeft()))

    def capture(self):
        """A key for the view picked."""
        d = HotkeyDialog(self.mw.hotkeys, self)
        if d.exec() and d.result_combo:
            self.set_key(d.result_combo)
        else:
            self.mw.hkctl.register_hotkeys()   # capture paused them

    def set_key(self, combo: str):
        if self.view:
            self.mw.hkctl.set_view_hotkey(self.view, combo)
        else:
            self.mw.hkctl.set_global_hotkey("overlay_hotkey", combo)
        self.refresh()

    # -------------------------------------------------------------- change
    def save(self, d: dict):
        """The overlay's new settings, applied and written."""
        self.ov.apply(d)
        self.mw.set_option("overlay", self.ov.s.to_dict())

    def pick(self, view: str):
        if view != self.view:
            self._was, self._undone = [], []
        self.view = view
        self.refresh()

    def _change(self, **what):
        """Change the picked view's look, and save it."""
        d = self.ov.s.to_dict()
        target = next((v for v in d["views"] if v["id"] == self.view), d)
        if "scale" in what and not self.view:   # (a preset can have a size of its own)
            own = next((p for p in d["presets"] if p["id"] == d["preset"] and "scale" in p), d)
            own["scale"] = what.pop("scale")
        target.update(what)
        self.save(d)
        self.refresh()

    # ---- the canvas: each change can be undone, until another view is picked
    def _edit(self, **what):
        """Change what's on the overlay and where, remembering how it was."""
        self._was.append(self._now())
        del self._was[:-UNDO_STEPS]
        self._undone.clear()
        usage.used_once("overlay-laid-out")
        self._change(**what)

    def _now(self) -> tuple:
        look = self.ov.look(self.view)
        return list(look.hidden), copy.deepcopy(look.layout), self.ov.scale(self.view)

    def _laid_out(self, layout: list[dict]):
        """A piece, or the overlay's own box, was moved or resized on the canvas."""
        def box(of: list[dict] | None) -> tuple | None:
            return next(((d["w"], d["h"]) for d in of or () if d["id"] == WINDOW), None)
        if not self.canvas.piece and box(layout) != box(self.ov.look(self.view).layout):
            usage.used_once("overlay-window-sized")
            log.info("overlay editor: window resized to %s", box(layout) or "fit its pieces")
        self._edit(layout=layout)

    def _scaled(self, percent: int):
        """All of the overlay was made bigger or smaller."""
        usage.used_once("overlay-scaled")
        log.info("overlay editor: size %d%%", percent)
        self._edit(scale=percent)

    def _typed(self, numbers: dict):
        usage.used_once("overlay-numbers-typed")
        self.canvas.put(**numbers)
        self._show_numbers()   # (what it came to)

    def _size_cards(self, percent: int, done: bool):
        now = self.canvas.cards()
        if done and now is not None and (self.canvas._drag is not None or now[0] != percent):
            usage.used_once("overlay-card-size")
            log.info("overlay editor: card size %d%%", percent)
        self.canvas.size_cards(percent, done)

    def step(self, way: int):
        """Undo (1) or redo (-1)."""
        take, give = (self._was, self._undone) if way > 0 else (self._undone, self._was)
        if not take:
            return
        give.append(self._now())
        hidden, layout, scale = take.pop()
        self._change(hidden=hidden, layout=layout,
                     **({"scale": scale} if scale != self.ov.scale(self.view) else {}))

    def _show_steps(self):
        for b, steps in ((self.back_btn, self._was), (self.again_btn, self._undone)):
            if not steps and b.hasFocus():   # (a button that goes dead can't keep the keyboard)
                self.canvas.glass.setFocus()
            b.setEnabled(bool(steps))

    def _only_tiles(self):
        layout = self.ov.look(self.view).layout
        if layout is not None:
            layout = [d for d in layout if d["id"] not in EXTRAS]
        self._edit(hidden=list(ONLY_TILES), layout=layout)

    def toggle(self, part: str):
        """Take a piece off the overlay, or put it (back) on."""
        look = self.ov.look(self.view)
        if part in EXTRAS:
            layout = look.layout
            if any(d["id"] == part for d in layout or ()):
                self._edit(layout=[d for d in layout or () if d["id"] != part])
                return
            self._edit(layout=self.canvas.place(part))
        else:
            hidden = set(look.hidden) ^ {part}
            self._edit(hidden=[p for p in PARTS if p in hidden])
            if part in hidden:
                return
        self.canvas.pick(part)
        self.pieces.reveal(part)

    def _choose(self, part: str):
        """A click on a row of the list: pick it on the canvas (adding it first)."""
        if part in self.canvas._rects:
            self.canvas.pick(part)
        else:
            self.toggle(part)

    def _pull(self, part: str, at: QPointF):
        """A row dragged out of the list: over the canvas it's a piece of the overlay."""
        c, here = self.canvas, QPointF(self.canvas.mapFromGlobal(at))
        if c._drag is not None:
            c.drag(here)
        elif c.rect().contains(here.toPoint()):
            c.bring(part, here)

    def _let_go(self, at: QPointF):
        c = self.canvas
        if c._drag is None:
            return
        part, inside = c.piece, c.rect().contains(c.mapFromGlobal(at).toPoint())
        hidden = [p for p in self.ov.look(self.view).hidden if p != part]
        c.changed.disconnect()
        try:
            c.changed.connect(lambda layout: self._edit(hidden=hidden, layout=layout))
            c.drop(keep=inside)
        finally:
            c.changed.disconnect()
            c.changed.connect(self._laid_out)
        if not inside:
            self._show_pieces()

    def _slid(self, key: str, value: int):
        """Size or Background of a view that isn't the first."""
        if self.view:
            self._change(**{key: value})

    def _to_looks(self):
        """The first view's size and colours: the builder's Appearance, in Settings."""
        self.close_editor()
        self.mw.setctl.open_settings("overlay").ov_presets.appearance.setChecked(True)

    def _pick_position(self, i: int):
        value = self.position.itemData(i)
        if value == SPOT:   # right where it opens now
            if self.ov.look(self.view).spot is None \
                    or self.ov.look(self.view).position != "custom":
                self.stage.show_view(self.view)
                self.stage.pin_here()
        elif value != "custom":
            self._change(position=value)

    def _placed(self, rect: QRect, monitor: QRect):
        self.ov.pin(self.ov.look(self.view), monitor, rect)
        self.save(self.ov.s.to_dict())
        self.refresh()

    def _views(self, views: list[View], view: str):
        """These are the views now, with `view` picked."""
        d = self.ov.s.to_dict()
        d["views"] = [vars(v) for v in views]
        self.save(d)
        self.ov.host.hkctl.register_hotkeys()   # their keys came or went with them
        self._was, self._undone = [], []
        self.view = view
        self.refresh()

    def _ask(self, title: str, verb: str, text: str) -> str | None:
        return modalframe.ask_text(self, title, _("Name"), text, verb=verb,
                                   max_len=PRESET_NAME_MAX)

    def add(self) -> bool:
        """Another view that starts as the one showing, ready to edit. False: it wasn't named."""
        views = self.ov.s.views
        if len(views) >= MAX_VIEWS:
            return False
        name = self._ask(_("New view"), _("Create"), _("View {n}", n=len(views) + 2))
        if not name:
            return False
        look = {**self.ov.look(self.view).look_dict(), "scale": self.ov.scale(self.view),
                "opacity": self.ov.opacity(self.view)}
        v = View(id=new_id(self.ov.view_ids()), name=name, **look)
        self.tabs.set_view("layout")
        self._views([*self.ov.s.views, v], v.id)
        log.info("overlay view %s added (%d now)", v.id, len(self.ov.s.views))
        usage.used("overlay-view-added")
        return True

    # ---- shared layouts (overlayshare.py)
    def share(self):
        """The Share a layout window, on the view picked."""
        from soundboard.features.sounds.overlays.overlaystore import OverlayHooks
        OverlayHooks(self.mw).share(self.mw, self.view)

    def browse(self):
        """The Store tab's Overlays, in this page's place."""
        self.close_editor()
        self.mw.tabctl.show_store("overlays")

    def import_code(self) -> bool:
        """A share code someone sent, as one more view, picked."""
        from soundboard.features.sounds.overlays import overlayshare
        from soundboard.features.sounds.overlays.overlaystore import OverlayHooks
        from soundboard.voices.savedvoices import CodeError
        text = modalframe.ask_text(self, _("Import a layout code"),
                                   _("Paste the code someone sent you:"), verb=_("Import"))
        if text is None:
            return False
        try:
            shared = overlayshare.read_code(text)
        except CodeError as e:
            log.info("overlay layout code not read")
            usage.used("overlay-code-failed")
            busy.toast(self.mw, html.escape(str(e)), "warn")
            return False
        view = OverlayHooks(self.mw).take(shared, "overlay-code-imported")
        if view:
            self.tabs.set_view("layout")
            self.pick(view)
        return bool(view)

    def rename(self):
        look = self.ov.look(self.view)
        if not isinstance(look, View):
            return
        name = self._ask(_("Rename view"), _("Rename"), look.name)
        if name:
            self._change(name=name)

    def delete(self):
        gone = self.ov.look(self.view)
        if not isinstance(gone, View):
            return
        at = self.ov.s.views.index(gone)
        self._views([v for v in self.ov.s.views if v is not gone], "")
        log.info("overlay view %s deleted (%d left)", gone.id, len(self.ov.s.views))
        usage.used("overlay-view-deleted")

        def undo():
            views = list(self.ov.s.views)
            if len(views) < MAX_VIEWS and gone.id not in self.ov.view_ids():
                for slot in ("key", "pad"):
                    if (combo := getattr(gone, slot)) and self.mw.hkctl.key_taken(combo):
                        setattr(gone, slot, "")   # given to something since
                views.insert(at, gone)
                self._views(views, gone.id)
        busy.toast(self.mw, _("Deleted the view {name}.", name=html.escape(gone.name)),
                   "ok", action=(_("Undo"), undo))


def open_editor(mw: MainWindow, tab: str = "layout") -> OverlayEditor:
    """The editor, on `tab`."""
    now = mw._overlay_editor
    if now is not None and qt_valid(now):
        now.tabs.set_view(tab)
        now.refresh()
        return now
    if mw.fitctl.is_mini() or mw.bunctl.bun_up():   # no room: as Settings, the window grows
        mw.setctl.open_settings("overlay")
    page = mw._overlay_editor = OverlayEditor(mw, tab)
    log.info("overlay editor opened (%s)", tab)
    usage.used("overlay-editor-opened")
    page.show()
    page.raise_()
    page.canvas.glass.setFocus(Qt.FocusReason.OtherFocusReason)
    return page
