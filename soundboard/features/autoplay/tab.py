"""The Autoplay tab. Cards that open in place, each with When, What
and Rules; a preset shows only what it needs until More options."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.features.autoplay import model, picture
from soundboard.features.autoplay.model import fmt
from soundboard.features.autoplay.card import AutoplayCard
from soundboard.features.autoplay.coming import ComingList
from soundboard.features.autoplay.parts import named, words
from soundboard.features.autoplay.presettiles import PresetTile, SoundWave, Tiles
from soundboard.features.autoplay.runner import Runner
from soundboard.features.autoplay.wording import presets, state
from soundboard.features.store.storelook import StoreBanner, fits, make_bun
from soundboard.ui.kit.appearance.restyled import measured
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import UndoBar, hint_label
from soundboard.ui.kit.controls.wrapbutton import WrapButton

Align = Qt.AlignmentFlag


class _CardArea(QScrollArea):
    """Reserve the scrollbar gutter even when all the cards fit."""

    def resizeEvent(self, event):
        # Qt sends this for the viewport, including when the bar appears.
        # Apply the same available width before laying out the page.
        body = self.widget()
        layout = body.layout() if body is not None else None
        if layout is not None:
            taken = self.width() - event.size().width()
            space = max(0, self.verticalScrollBar().sizeHint().width() - taken)
            layout.setContentsMargins(0, 0, 8 + space, 0)
        super().resizeEvent(event)
        # As the bar goes, Qt has widened the page before this: its size stays, and the new
        # margin waited for the next event. A paint before that drew every card 10 px too wide.
        if layout is not None:
            layout.activate()


class AutoplayTab(QWidget):
    to_triggers = Signal()

    def __init__(self, mw):
        super().__init__()
        self.run = Runner(mw)
        self.run.setParent(self)
        self.coming = ComingList(self.run)
        self.cards: list[AutoplayCard] = []
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 8, 0, 0)
        out.setSpacing(12)
        # the banner, as Community's: Bun, its name, what it's for, how many run, New
        self.top = StoreBanner()
        h = QHBoxLayout(self.top)
        h.setContentsMargins(14, 12, 14, 12)
        h.setSpacing(8)
        self.bun = make_bun(72)
        h.addWidget(self.bun, 0, Align.AlignVCenter)
        self.heading = QWidget()
        about = QVBoxLayout(self.heading)
        about.setContentsMargins(4, 0, 0, 0)
        about.setSpacing(2)
        about.addStretch(1)
        about.addWidget(named(big=True))
        self.tagline = hint_label(_("Play sounds on a schedule or after an event."))
        about.addWidget(self.tagline)
        about.addStretch(1)
        h.addWidget(self.heading, 1)
        self.count = words("", "pill")
        h.addWidget(self.count, 0, Align.AlignVCenter)
        self.stop_btn = WrapButton(_("Stop all"))
        self.stop_btn.setObjectName("danger")
        icons.set_icon(self.stop_btn, "stop", "danger_text", size=14)
        self.stop_btn.setMinimumHeight(36)
        self.stop_btn.clicked.connect(self.run.stop_all)
        h.addWidget(self.stop_btn, 0, Align.AlignVCenter)
        self.new = WrapButton(_("New autoplay"))
        self.new.setObjectName("primary")
        icons.set_icon(self.new, "plus", "on_accent", size=16)
        self.new.setMinimumHeight(36)
        self.new.clicked.connect(lambda: self._picker(not self.choosing))
        self.choosing = False
        h.addWidget(self.new, 0, Align.AlignVCenter)
        self.area = _CardArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        pv = QVBoxLayout(page)
        pv.setContentsMargins(0, 0, 0, 8)
        pv.setSpacing(8)
        self.empty = self._empty_page()
        pv.addWidget(self.empty, 1)
        self.list = QVBoxLayout()
        self.list.setSpacing(12)
        pv.addLayout(self.list)
        self.tail = QWidget()
        pv.addWidget(self.tail, 1)
        # in a frame that gives up the scroll bar's room (_CardArea): changing the page's own
        # margins drew a card off its place for a moment as the bar came and went
        frame = QWidget()
        QVBoxLayout(frame).addWidget(page)
        self.area.setWidget(frame)
        self.bar = QWidget()
        row = QHBoxLayout(self.bar)
        row.addWidget(self.top)
        # as wide as the cards, which leave the scroll bar its room
        scroll = self.area.verticalScrollBar()
        measured(scroll, lambda: row.setContentsMargins(0, 0, 8 + scroll.sizeHint().width(), 0))
        out.addWidget(self.bar)
        out.addWidget(self.area, 1)
        self.undo = UndoBar()
        self.undo.setParent(self)
        for a in self.run.items:   # (from the settings)
            self._card(a, False, len(self.cards))
        self.run.changed.connect(self.refresh)
        self.run.changed.connect(self.run.save)
        self.run.ticked.connect(self.tick)
        self.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_top()
        for c in self.cards:
            c.fit(self.width())

    def _fit_top(self):
        """The banner's parts that fit: a narrow one keeps its name and its buttons."""
        room = self.width() >= 640
        self.count.setVisible(room)
        self.tagline.setVisible(room)
        self.bun.setVisible(room and fits(self.width(), self.height()))
        self.heading.setVisible(room or self.stop_btn.isHidden())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.choosing:
            self._picker(False)
            self.new.setFocus()
        else:
            super().keyPressEvent(e)

    def showEvent(self, e):
        """The categories or sounds may have changed since: the cards show them."""
        super().showEvent(e)
        for c in self.cards:
            if c.opened:
                c.fill()
        self.refresh()

    def shutdown(self):
        self.run.stop_all()

    def drop_picture(self, pic: str):
        """Its file goes, unless another one (a duplicate) shows it too."""
        if pic and all(a.pic != pic for a in self.run.items):
            picture.drop(pic)

    def _empty_page(self) -> QWidget:
        """Nothing made yet: the presets to start from."""
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 12)
        v.setSpacing(8)
        v.addStretch(1)
        self.welcome = QWidget()   # (with cards the bar above has the name)
        w = QVBoxLayout(self.welcome)
        w.setContentsMargins(0, 0, 0, 0)
        w.setSpacing(8)
        w.addWidget(SoundWave())
        w.addWidget(named(), 0, Align.AlignHCenter)
        v.addWidget(self.welcome)
        s = hint_label(_("Choose a preset to customize."))
        s.setAlignment(Align.AlignCenter)
        v.addWidget(s)
        v.addSpacing(8)
        self.tiles = [PresetTile(*p) for p in presets()]
        for tile in self.tiles:
            tile.picked.connect(self.add_preset)
        box = self.presets = Tiles(self.tiles)
        wrap = QHBoxLayout()
        wrap.addStretch(0)
        wrap.addWidget(box, 1)
        wrap.addStretch(0)
        v.addLayout(wrap)
        scratch = QPushButton(_("Start from scratch"))
        icons.set_icon(scratch, "plus", size=16)
        scratch.setFixedHeight(36)
        scratch.clicked.connect(lambda: self.add_preset("scratch"))
        v.addSpacing(4)
        v.addWidget(scratch, 0, Align.AlignHCenter)
        v.addStretch(2)
        return page

    # ---- the list
    def _picker(self, show):
        self.choosing = show
        self.new.setText(_("Cancel") if show else _("New autoplay"))
        self.new.setObjectName("" if show else "primary")
        icons.set_icon(self.new, "close" if show else "plus", None if show else "on_accent",
                       size=16)
        self.new.style().unpolish(self.new)
        self.new.style().polish(self.new)
        self.refresh()
        if show:
            self.area.verticalScrollBar().setValue(0)
            self.tiles[0].setFocus()

    def add_preset(self, key: str) -> model.Autoplay:
        self._picker(False)
        a = model.preset(key)
        a.name = next((title for k, _icon, title, _tip in presets() if k == key),
                      _("New autoplay"))
        usage.used("autoplay-created")
        if key in usage.AUTOPLAY_PRESETS:
            usage.used(f"autoplay-preset-{key}")
        self.add(a)
        return a

    def add(self, a, opened=True, at=0):
        for c in self.cards:
            if opened and c.opened:
                c.open(False)
        self.run.items.insert(at, a)
        card = self._card(a, opened, at)
        self.run.changed.emit()
        if opened and at == 0:
            self.area.verticalScrollBar().setValue(0)
        return card

    def _card(self, a, opened, at) -> AutoplayCard:
        card = AutoplayCard(self, a, opened)
        card.toggled.connect(self._fold)
        card.fit(self.width())
        self.cards.insert(at, card)
        self.list.insertWidget(at, card)
        return card

    def _fold(self, card):
        on = not card.opened
        for c in self.cards:
            if c is not card and c.opened:
                c.open(False)
        card.open(on)
        if on:
            # Locate the header after the previous editor has collapsed.
            QTimer.singleShot(0, card, lambda: self.area.ensureWidgetVisible(card.foldbtn, 0, 32))

    def duplicate(self, a):
        usage.used("autoplay-duplicated")
        self.add(a.duplicate(), at=self.run.items.index(a) + 1)

    def delete(self, a):
        i = self.run.items.index(a)
        self.run.stop(a)
        self.run.items.pop(i)
        card = self.cards.pop(i)
        self.list.removeWidget(card)
        card.hide()
        card.deleteLater()
        if not self.cards:   # (the presets are the page now, with nothing to cancel)
            self._picker(False)
        self.run.changed.emit()
        self.undo.show_for(_("Deleted “{name}”", name=a.name), lambda: self.add(a, False, i),
                           lambda: self.drop_picture(a.pic))

    def tick(self):
        for c in self.cards:
            c.tick()

    def refresh(self):
        none, n = not self.cards, len(self.run.running())
        self.empty.setVisible(none or self.choosing)
        self.welcome.setVisible(none)
        self.tail.setVisible(not none and not self.choosing)
        self.bar.setVisible(not none)
        self.count.setText(_("Running: {n}", n=n) if n else _("Nothing running"))
        self.stop_btn.setVisible(n > 1)
        self._fit_top()
        self.presets.setMaximumWidth(760 if none else 16777215)   # (as wide as the cards)
        for c in self.cards:
            c.refresh()


def chip(run: Runner, show, coming: ComingList):
    """The running autoplays in the Now playing row, on every tab: one by name with its
    countdown, the sound it plays next (a click lists them), its "next now" and its stop;
    several share one chip."""
    f = QFrame()
    f.setObjectName("chip")
    h = QHBoxLayout(f)
    h.setContentsMargins(4, 2, 2, 2)
    h.setSpacing(0)
    live = run.running()
    one = live[0] if len(live) == 1 else None
    name = QPushButton()
    name.setObjectName("chipname")
    name.setProperty("stopnext", True)
    icons.set_icon(name, "autoplay", "accent", size=16)
    name.setToolTip(_("Open Autoplay"))
    name.clicked.connect(show)
    h.addWidget(name)
    after = QPushButton()
    after.setObjectName("chipname")
    after.setProperty("stopnext", True)
    icons.set_icon(after, "list", "muted", size=16)
    after.setToolTip(_("See what plays next"))
    after.clicked.connect(lambda: one and coming.open(one, after, on_chip=True))
    after.hide()
    if one is not None:
        h.addWidget(after)
        coming.chip_made(after)

    def put_next():
        full = run.next_name(one) if one is not None else ""
        after.setVisible(bool(full))
        if full:
            short = after.fontMetrics().elidedText(full, Qt.TextElideMode.ElideRight, 160)
            text = _("Next: {name}", name=short).replace("&", "&&")
            if text != after.text():
                after.setText(text)

    def put():
        now = run.running()
        if not now:
            return
        put_next()
        if len(now) == 1:
            a = now[0]
            when = state(a)
            short = name.fontMetrics().elidedText(a.name, Qt.TextElideMode.ElideRight, 160)
            name.setText(f"{short} · {when}".replace("&", "&&"))
        else:
            left = [a.left for a in now if not a.now and not a.held
                    and a.when not in ("event", "nonstop")]
            text = _("Running: {n}", n=len(now))
            if left:
                text += " · " + _("Next in {time}", time=fmt(min(left)))
            name.setText(text)
    put()
    for icon, tip, fn in ((("next", _("Play next now"), lambda: run.next_now(one)),)
                          if one is not None else ()) + (
            ("stop", _("Stop autoplay"), run.stop_all),):
        b = QPushButton()
        b.setObjectName("chipstop")
        icons.set_icon(b, icon, "danger_text" if icon == "stop" else None, size=12)
        b.setFixedSize(24, 24)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.clicked.connect(fn)
        h.addWidget(b)
    return f, put
