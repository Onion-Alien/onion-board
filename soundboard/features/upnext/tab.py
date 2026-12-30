"""The Up next tab: what's playing now, what waits in the queue and what each running
autoplay plays next, in the order they play. The rows are the Up next pop-up's
(ui/player/upnext.py), in a page that stays open while the songs go by."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from soundboard.features.autoplay.coming import coming_items
from soundboard.features.autoplay.wording import state
from soundboard.features.store.storelook import fits, make_bun
from soundboard.i18n import _
from soundboard.ui.kit.controls.elide import ElideLabel, NameButton
from soundboard.ui.kit.layout.steadyscroll import SteadyScroll
from soundboard.ui.kit.layout.steps import finish
from soundboard.ui.kit.panels import panel
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.ui.kit.visuals import icons
from soundboard.ui.player.upnext import ROW_H, WaitingRows, scroll_kept

if TYPE_CHECKING:
    from soundboard.features.autoplay.model import Autoplay
    from soundboard.features.autoplay.runner import Runner

Align = Qt.AlignmentFlag


def _quiet(text: str) -> QLabel:
    """A list with nothing in it says so, as tall as one row: the cards under it stay put
    when a row comes."""
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setMinimumHeight(ROW_H - 4)
    return lbl


class NowRow(QFrame):
    """A sound that's playing (or paused): its name shows it in the player, and its ■."""

    def __init__(self, name: str, paused: bool, on_click: Callable[[], object],
                 on_stop: Callable[[], object]):
        super().__init__()
        self.setObjectName("chip")
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 2, 2, 2)
        h.setSpacing(6)
        pic = panel.icon_label("pause" if paused else "volume",
                               _("Paused") if paused else _("Now playing"),
                               "muted" if paused else "accent")
        h.addWidget(pic)
        self.name = NameButton(name)
        self.name.clicked.connect(on_click)
        h.addWidget(self.name, 1)
        stop = QPushButton()
        stop.setObjectName("chipstop")
        icons.set_icon(stop, "stop", "danger_text", size=12)
        stop.setFixedSize(24, 24)
        stop.setToolTip(_("Stop this sound"))
        stop.setAccessibleName(_("Stop this sound"))
        stop.clicked.connect(on_stop)
        h.addWidget(stop)


class AutoCard:
    """What one running autoplay plays next: its name, what it's doing, its rows."""

    def __init__(self, tab: UpNextTab, a: Autoplay):
        self.tab, self.a = tab, a
        self.name = ElideLabel()
        self.name.setObjectName("muted")
        self.state = QLabel()
        self.state.setObjectName("muted")
        self.card, v = panel.card(_("Autoplay"), icon="autoplay", beside=self.name,
                                  end=(self.state,))
        self.card.setProperty("rows", True)
        self.rows = WaitingRows(tab.area)
        v.addWidget(self.rows)

    def refresh(self, run: Runner) -> bool:
        """Its next sounds as they are now; False when none follow."""
        items = coming_items(run, self.a, self.tab.refresh)
        if self.name.text() != self.a.name:
            self.name.setText(self.a.name)
        self.rows.show_items(items)
        self.card.setVisible(bool(items))
        self.tick()
        return bool(items)

    def tick(self):
        text = state(self.a)
        if text != self.state.text():
            self.state.setText(text)


class UpNextTab(QWidget):
    def __init__(self, mw, steps: bool = False):
        """With `steps`, only begun: the rest is made a piece at a time by driving
        `build_steps` (kit.steps, a tab's first open)."""
        super().__init__()
        self.mw = mw
        self.whole = False
        self.autos: dict[int, AutoCard] = {}   # by the autoplay's id
        self._now: tuple = ()
        self._run: Runner | None = None
        gen = self._build()
        if steps:
            self.build_steps = gen
        else:
            finish(gen)

    def _build(self):
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 8, 0, 0)
        self.empty = QWidget()
        e = QVBoxLayout(self.empty)
        e.setSpacing(8)
        e.addStretch(1)
        self.bun = make_bun(96)
        e.addWidget(self.bun, 0, Align.AlignHCenter)
        yield
        title = QLabel(_("Nothing waiting"))
        title.setObjectName("helptitle")
        title.setAlignment(Align.AlignCenter)
        e.addWidget(title)
        hint = hint_label(_("Right-click a sound and pick Play next, or start an Autoplay. "
                            "What plays next shows up here, in order."))
        hint.setAlignment(Align.AlignCenter)
        e.addWidget(hint)
        e.addStretch(2)
        out.addWidget(self.empty, 1)
        yield
        self.area = SteadyScroll()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        self.v = v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 8)
        v.setSpacing(12)
        self.now_card, nv = panel.card(_("Now playing"), icon="volume")
        self.now_card.setProperty("rows", True)
        self.now_v = QVBoxLayout()
        self.now_v.setSpacing(4)
        nv.addLayout(self.now_v)
        self.silent = _quiet(_("Nothing playing"))
        nv.addWidget(self.silent)
        v.addWidget(self.now_card)
        yield
        self.count = QLabel()
        self.count.setObjectName("muted")
        self.clear = QPushButton(_("Clear"))
        self.clear.setObjectName("small")
        self.clear.setToolTip(_("Take everything out of the queue"))
        self.clear.clicked.connect(lambda: self.mw.playctl.clear_up_next())
        self.queue_card, qv = panel.card(_("Up next"), icon="list", beside=self.count,
                                         end=(self.clear,))
        self.queue_card.setProperty("rows", True)
        self.rows = WaitingRows(self.area)
        qv.addWidget(self.rows)
        self.none = _quiet(_("Nothing waiting"))
        qv.addWidget(self.none)
        v.addWidget(self.queue_card)
        v.addStretch(1)
        self.area.setWidget(page)
        out.addWidget(self.area, 1)
        yield
        self.whole = True
        self._fill()

    def shutdown(self):
        """Switched off: nothing of it runs by itself."""

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()   # (out of sight it doesn't follow)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.whole:
            self.bun.setVisible(fits(self.width(), self.height()))

    def refresh(self):
        """Something started, ended, was queued, moved or taken out."""
        if self.whole and self.isVisible():
            with scroll_kept(self.area, self._all_rows):
                self._fill()

    def _all_rows(self) -> list[QWidget]:
        return [r for c in (self, *self.autos.values()) for r in c.rows.rows]

    def _fill(self):
        ctl = self.mw.playctl
        now = tuple((sid, m.name if (m := self.mw.meta(sid)) else sid, paused)
                    for sid, paused in ctl.now_playing())
        items = ctl._up_next_items()
        self._fill_autos()
        autos = any(not c.card.isHidden() for c in self.autos.values())
        some = bool(now or items or autos)
        self.empty.setVisible(not some)
        self.area.setVisible(some)
        if now != self._now:
            self._fill_now(now)
        self.silent.setVisible(not now)
        self.rows.show_items(items)
        self.rows.setVisible(bool(items))
        self.none.setVisible(not items)
        self.queue_card.setVisible(bool(items) or not autos)
        self.count.setText(str(len(items)) if items else "")
        self.clear.setVisible(bool(items))

    def _fill_now(self, now: tuple):
        self._now = now
        ctl = self.mw.playctl
        while (at := self.now_v.takeAt(0)) is not None:
            if (w := at.widget()) is not None:
                w.hide()
                w.deleteLater()
        for sid, name, paused in now:
            self.now_v.addWidget(NowRow(name, paused, lambda __=False, s=sid: ctl.select(s),
                                        lambda __=False, s=sid: ctl._stop_one(s)))

    def _fill_autos(self):
        """A card for each autoplay that runs. They play by their own clocks, so each has
        its own list: one after the other would be an order that isn't there."""
        run: Runner | None = getattr(self.mw.autoplay, "run", None)
        if run is not self._run:   # (the Autoplay tab is made when it's first opened)
            self._run = run
            if run is not None:
                run.ticked.connect(self._tick)
        live = {a.id: a for a in run.running()} if run is not None else {}
        for key in [k for k in self.autos if k not in live]:
            card = self.autos.pop(key).card
            self.v.removeWidget(card)
            card.hide()
            card.deleteLater()
        for key, a in live.items():
            if key not in self.autos:
                self.autos[key] = AutoCard(self, a)
                self.v.insertWidget(self.v.count() - 1, self.autos[key].card)   # (the stretch)
            assert run is not None
            self.autos[key].refresh(run)

    def _tick(self):
        """An autoplay's countdown, while it's looked at."""
        if self.isVisible():
            for c in self.autos.values():
                c.tick()
