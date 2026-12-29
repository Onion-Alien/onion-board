"""One autoplay's card in the Autoplay tab: it opens in place, with When, What and Rules; a
preset shows only what it needs until More options."""
from __future__ import annotations

import random
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QBoxLayout, QDialog, QFrame, QHBoxLayout, QLineEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.features.autoplay import model, picture
from soundboard.features.autoplay.model import RULES
from soundboard.features.autoplay.parts import (Options, chip_button, clear, filter_chip, flow,
                                                line, spin, time_box, words)
from soundboard.features.autoplay.soundpick import CategoryPicker, pick_sounds
from soundboard.features.autoplay.wording import (events, orders, pace, rules, schedules, state,
                                                  weekdays)
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panel import (Flow, HoverCard, hint_label, icon_button,
                                            icon_label, steady_number)
from soundboard.ui.kit.panels.panellabels import wraps
from soundboard.ui.kit.appearance.restyled import measured
from soundboard.ui.kit.widgets import DropdownMenu

if TYPE_CHECKING:
    from soundboard.features.autoplay.tab import AutoplayTab

Align = Qt.AlignmentFlag
Dir = QBoxLayout.Direction
WIDE = 1600   # a page this wide has the settings in two columns, each with room for all its choices
CHIPS = 12   # this many sounds picked one by one show as chips, then "+3"


class Hour(QWidget):
    """What the next hour could look like: a dot for each sound on a line."""

    def __init__(self, a: model.Autoplay):
        super().__init__()
        self.a = a
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def spots(self) -> list[float]:
        a, out = self.a, []
        for seed in range(40):   # (an hour with as many as the words under it say)
            rng, t, out = random.Random(seed), 0.0, []
            while len(out) < 400:
                t += rng.uniform(a.lo, a.hi) if a.when == "random" else a.gap
                if t > 60:
                    break
                out.append(t / 60)
            if len(out) == self.many():
                break
        return out

    def many(self) -> int:
        a = self.a
        return int(60 / ((a.lo + a.hi) / 2 if a.when == "random" else a.gap))

    def about(self) -> str:
        n = self.many()
        return _("Sounds per hour: ~{n}", n=n or "<1")

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        T, w = theme.T, self.width()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["groove"]))
        p.drawRoundedRect(QRectF(0, 9, w, 2), 1, 1)
        for minute in range(0, 61, 5):
            x = 6 + minute * (w - 12) / 60
            h = 12 if minute % 15 == 0 else 6
            p.drawRoundedRect(QRectF(x - 1, 10 - h / 2, 2, h), 1, 1)
        p.setBrush(QColor(T["accent"]))
        for x in self.spots():
            center = 6 + x * (w - 12)
            p.setOpacity(0.2)
            p.drawEllipse(QRectF(center - 8, 2, 16, 16))
            p.setOpacity(1)
            p.drawEllipse(QRectF(center - 4, 6, 8, 8))
        f = self.font()
        f.setPointSizeF(8)
        p.setFont(f)
        p.setPen(QColor(T["muted"]))
        r = QRectF(0, 20, w, 18)
        middle = self.about()
        start, end = _("Now"), _("In 1 hour")
        fm = p.fontMetrics()
        room = w - fm.horizontalAdvance(middle)
        if room > 2 * max(map(fm.horizontalAdvance, (start, end))) + 24:
            p.drawText(r, Align.AlignLeft | Align.AlignVCenter, start)
            p.drawText(r, Align.AlignRight | Align.AlignVCenter, end)
        p.drawText(r, Align.AlignCenter, middle)


def _retain_when_hidden(w: QWidget, on: bool):
    sp = w.sizePolicy()
    if sp.retainSizeWhenHidden() != on:
        sp.setRetainSizeWhenHidden(on)
        w.setSizePolicy(sp)


class Block(QFrame):
    """One part of an autoplay: its name at the left (on top when narrow), its settings
    beside it."""

    def __init__(self, icon: str, title: str, hint: str):
        super().__init__()
        self.setObjectName("alttile")
        self.row = QBoxLayout(Dir.LeftToRight, self)
        self.row.setContentsMargins(14, 12, 14, 12)
        self.row.setSpacing(12)
        self.head = QWidget()
        h = QVBoxLayout(self.head)
        h.setContentsMargins(0, 4, 0, 0)
        h.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(icon_label(icon, color="accent_text"))
        heading = words(title, "pointtitle")
        heading.setWordWrap(True)
        top.addWidget(heading, 1)
        h.addLayout(top)
        self.hint = hint_label(hint)
        h.addWidget(self.hint)
        h.addStretch(1)
        self.row.addWidget(self.head)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        rest = QVBoxLayout()   # (taller than its settings: they stay together at the top)
        rest.addLayout(self.body)
        rest.addStretch(1)
        self.row.addLayout(rest, 1)
        self.narrow(False)

    def narrow(self, on: bool):
        self.row.setDirection(Dir.TopToBottom if on else Dir.LeftToRight)
        self.head.setMinimumWidth(0 if on else 124)
        self.head.setMaximumWidth(16777215 if on else 124)
        self.hint.setVisible(bool(self.hint.text()) and not on)


class AutoplayCard(HoverCard):
    toggled = Signal(object)   # its fold

    def __init__(self, tab: AutoplayTab, a: model.Autoplay, opened: bool):
        super().__init__()
        self.setProperty("interactive", False)
        self.tab, self.a, self.run = tab, a, tab.run
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(10)
        self._head = h = QHBoxLayout()
        h.setSpacing(8)
        self.foldbtn = icon_button("fold", _("Show settings"), size=14)
        self.foldbtn.clicked.connect(lambda: self.toggled.emit(self))
        h.addWidget(self.foldbtn)
        self.art = picture.PictureTile(a.icon, a.pic)
        self.art.picked.connect(self._picture)
        h.addWidget(self.art)
        h.addSpacing(4)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.name = words(wraps(a.name), "tabcardtitle")
        self.name.setWordWrap(True)
        self.edit = QLineEdit(a.name)
        self.edit.setAccessibleName(_("Rename"))
        self.edit.setMaxLength(40)
        self.edit.hide()
        self.edit.editingFinished.connect(self._renamed)
        self.said = hint_label("")
        self.said.setTextFormat(Qt.TextFormat.PlainText)
        self.under = hint_label("")   # the countdown, in a narrow card
        self.under.setProperty("tone", "ok")
        self.under.hide()
        names.addStretch(1)
        for w in (self.name, self.edit, self.under, self.said):
            names.addWidget(w)
        names.addStretch(1)
        for label in (self.name, self.said, self.under):
            if self.isRightToLeft():   # (an English name too, not off at the far side)
                label.setAlignment(Align.AlignRight | Align.AlignAbsolute | Align.AlignVCenter)
            label.setCursor(Qt.CursorShape.PointingHandCursor)
        h.addLayout(names, 1)
        self.status = steady_number(words("", "pill"), _("Next in {time}", time="00:00"))
        self.status.setProperty("on", True)
        self.status.setMinimumHeight(26)
        self.status.setAlignment(Align.AlignCenter)
        _retain_when_hidden(self.status, True)
        h.addWidget(self.status, 0, Align.AlignVCenter)
        self.list = icon_button("list", _("See what plays next"))
        self.list.clicked.connect(lambda: tab.coming.open(a, self.list))
        _retain_when_hidden(self.list, True)
        h.addWidget(self.list)
        self.skip = icon_button("next", _("Play next now"))
        self.skip.clicked.connect(lambda: self.run.next_now(a))
        _retain_when_hidden(self.skip, True)
        h.addWidget(self.skip)
        self.go = QPushButton(_("Start"))
        self.go.setFixedHeight(36)
        self.go.setMinimumWidth(96)
        self.go.clicked.connect(self._go)
        h.addWidget(self.go)
        self.more = icon_button("more", _("More options"))
        self.more.clicked.connect(self._menu)
        h.addWidget(self.more)
        for b in (self.list, self.skip, self.more, self.foldbtn):
            b.setProperty("tight", True)
            b.setFixedSize(32, 32)
        v.addLayout(h)
        self._progress_on = False
        self._progress_part = 0.0
        self.error = hint_label("")
        self.error.setProperty("tone", "error")
        self.error.hide()
        v.addWidget(self.error)
        self.body = QWidget()
        self.parts = QVBoxLayout(self.body)
        self.parts.setContentsMargins(0, 2, 0, 2)
        self.parts.setSpacing(8)
        v.addWidget(self.body)
        self.blocks: list[Block] = []
        self.modes: Options | None = None   # its When choices
        self._narrow = self._slim = self._wide = False
        self.columns: QBoxLayout | None = None
        self._look = None
        self.opened = False
        self.open(opened)
        measured(self.go, self._size_go)   # measure with the play or stop icon in place

    # ---- its look
    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.childAt(event.position().toPoint()) in (self.name, self.said, self.under)):
            self.foldbtn.click()
            return
        super().mouseReleaseEvent(event)

    def open(self, on: bool):
        self.opened = on
        self.body.setVisible(on)
        icons.set_icon(self.foldbtn, "fold_open" if on else "fold", size=14)
        tip = _("Hide settings") if on else _("Show settings")
        self.foldbtn.setToolTip(tip)
        self.foldbtn.setAccessibleName(tip)
        if on:
            self.fill()
        self.refresh()

    def refresh(self):
        """Its words, and its buttons for running or stopped."""
        a = self.a
        sounds = self.run.mw.cfg.sounds
        selection = (_("All sounds") if a.everything else a.what(sounds)
                     if a.picks or a.single(sounds) else _("No selection"))
        said = [selection, pace(a)]
        if len(a.pool(sounds)) != 1:   # (one sound has no order)
            said.append(orders()[a.order][0])
        self.said.setText(wraps("  ·  ".join(said)))
        self.skip.setVisible(a.running)
        self.list.setVisible(not self._slim and bool(self.run.coming(a)))   # (else in ⋯)
        self.status.setVisible(a.running and not self._slim)
        if not a.running:
            self.status.setText("")
        self.under.setVisible(a.running and self._slim)
        progress_on = a.running and a.when not in ("event", "nonstop")
        if progress_on != self._progress_on:
            self._progress_on = progress_on
            self.update()
        look = "danger" if a.running else "primary" if self.opened else "plain"
        if look != self._look:
            self._look = look
            word = _("Stop") if a.running else _("Start")
            self.go.setText("" if self._slim else word)
            self.go.setAccessibleName(word)
            self.go.setToolTip(word if self._slim else "")
            icons.set_icon(self.go, "stop" if a.running else "play",
                           {"danger": "danger_text", "primary": "on_accent"}.get(look),
                           size=14)
            self.go.setObjectName("" if look == "plain" else look)
            self.go.style().unpolish(self.go)
            self.go.style().polish(self.go)
        self.tick()

    def tick(self):
        a = self.a
        if a.running:
            status = state(a)
            self.status.setText(status)
            self.under.setText(status)
            part = min(1.0, max(0.0, 0.0 if a.now else 1 - a.left / a.total))
            if part != self._progress_part:
                self._progress_part = part
                if self._progress_on:
                    self.update(self._progress_rect().toAlignedRect())

    def _progress_rect(self) -> QRectF:
        lay = self.layout()
        m = lay.contentsMargins() if lay is not None else None
        left = m.left() if m is not None else 14
        right = m.right() if m is not None else 14
        top = self._head.geometry().bottom() + 5
        return QRectF(left, top, max(0, self.width() - left - right), 4)

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self._progress_on:
            return
        r = self._progress_rect()
        if r.width() <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["groove"]))
        p.drawRoundedRect(r, 2, 2)
        if self._progress_part > 0:
            p.setBrush(QColor(theme.T["accent"]))
            fill_w = max(4.0, r.width() * self._progress_part)
            p.drawRoundedRect(QRectF(r.left(), r.top(), fill_w, 4), 2, 2)

    def _size_go(self):
        if self._slim:
            self.go.setMinimumWidth(40)
            self.go.setMaximumWidth(40)
            return
        self.go.setMinimumWidth(0)
        self.go.setMaximumWidth(16777215)
        old_name, old_text = self.go.objectName(), self.go.text()
        w = 96
        # The collapsed Start button has a different border and font.
        for name, word in (("", _("Start")), ("primary", _("Start")), ("danger", _("Stop"))):
            self.go.setObjectName(name)
            self.go.style().unpolish(self.go)
            self.go.style().polish(self.go)
            self.go.setText(word)
            w = max(w, self.go.sizeHint().width())
        self.go.setObjectName(old_name)
        self.go.style().unpolish(self.go)
        self.go.style().polish(self.go)
        self.go.setText(old_text)
        self.go.setFixedWidth(w)

    def fit(self, width: int):
        """Shaped for a page `width` wide (not its own width: its parts side by side
        wouldn't let it get narrow enough to notice)."""
        shape = width < 640, width >= WIDE
        if shape != (self._narrow, self._wide):
            self._narrow, self._wide = shape
            self._shape()
        slim = width < 660
        if slim != self._slim:   # its countdown under its name, Start without its word
            self._slim = slim
            _retain_when_hidden(self.status, not slim)
            _retain_when_hidden(self.list, not slim)
            self._size_go()
            self._look = None
            self.refresh()

    def _shape(self):
        if self.columns is not None:
            self.columns.setDirection(Dir.LeftToRight if self._wide else Dir.TopToBottom)
        for b in self.blocks:
            b.narrow(self._narrow or self._wide)

    # ---- its settings
    def changed(self, again: bool = True, wait: bool = False):
        self.error.hide()
        if wait:   # (its When: a running one waits anew)
            self.run.rewait(self.a)
        self.run.changed.emit()
        if again:   # after this click is done: its button goes with the old settings
            QTimer.singleShot(0, self, self.fill)

    def put(self, key, value, again=True):
        setattr(self.a, key, value)
        self.changed(again, key in ("when", "event"))

    def fill(self):
        at = QApplication.focusWidget()
        old = self.modes
        choosing = at is not None and old is not None and old.isAncestorOf(at)
        clear(self.parts)
        self.blocks = [self._what(), self._when()]
        if not self.a.simple:
            self.blocks.append(self._rules())
        # one under the other, or (wide) the last one beside the rest
        box, left = QWidget(), QWidget()
        self.columns = QBoxLayout(Dir.TopToBottom, box)
        first = QVBoxLayout(left)
        for lay in (self.columns, first):
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
        for block in self.blocks[:-1]:
            first.addWidget(block)
        self.columns.addWidget(left, 1)
        self.columns.addWidget(self.blocks[-1], 1)
        self._shape()
        # Adding to a visible layout queues show() for later. A pending repaint
        # can otherwise draw an empty card before the new sections appear.
        self.parts.addWidget(box)
        box.show()
        more = QPushButton(_("More options") if self.a.simple else _("Fewer options"))
        more.setObjectName("fold")
        icons.set_icon(more, "fold" if self.a.simple else "fold_open", "muted", "text", size=12)
        more.clicked.connect(lambda: self.put("simple", not self.a.simple))
        self.parts.addWidget(more, 0, Align.AlignLeft)
        more.show()
        if choosing and self.modes is not None:   # (the keyboard stays on the choice it just made)
            self.modes.buttons[self.a.when].setFocus()

    def _when(self) -> Block:
        a = self.a
        b = Block("clock", _("Schedule"), "")
        labels = schedules()
        details = {"random": _("Every {lo}–{hi} min", lo=a.lo, hi=a.hi),
                   "same": _("Every {n} min", n=a.gap),
                   "times": _("Choose times and days of the week."),
                   "nonstop": _("Play back to back."),
                   "event": events()[a.event]}
        modes = Options([(k, icon, labels[k], details[k]) for k, icon, _name in model.WHEN],
                        a.when, lambda k: self.put("when", k))
        self.modes = modes
        b.body.addWidget(modes)
        unit = " " + _("min")
        if a.when == "random":
            hour = Hour(a)

            def lo(v):
                a.lo = v
                if a.hi < v:
                    hi_box.setValue(v)
                modes.buttons[a.when].set_detail(pace(a))
                hour.update()
                self.changed(False, True)

            def hi(v):
                a.hi = v
                if a.lo > v:
                    lo_box.setValue(v)
                modes.buttons[a.when].set_detail(pace(a))
                hour.update()
                self.changed(False, True)
            lo_box, hi_box = spin(a.lo, 600, unit, lo), spin(a.hi, 600, unit, hi)
            b.body.addWidget(line(lo_box, "–", hi_box))
            b.body.addWidget(hour)
        elif a.when == "same":
            hour = Hour(a)

            def gap(v):
                a.gap = v
                modes.buttons[a.when].set_detail(pace(a))
                hour.update()
                self.changed(False, True)
            b.body.addWidget(line(spin(a.gap, 600, unit, gap)))
            b.body.addWidget(hour)
        elif a.when == "nonstop":
            return b
        elif a.when == "times":
            self._times(b)
        else:
            def trigger(key):
                self.put("event", key, False)
                modes.buttons["event"].set_detail(pace(a))

            symbols = {"game": "gamepad", "mic": "mic", "talk": "speech", "play": "play"}
            b.body.addWidget(Options([(k, symbols[k], text, "") for k, text in events().items()],
                                     a.event, trigger))
            if self.run.mw.tabctl.tab_shown("triggers"):
                go = QPushButton(_("Open Triggers"))
                icons.set_icon(go, "triggers", size=16)
                go.setFixedHeight(32)
                go.clicked.connect(self.tab.to_triggers.emit)
                b.body.addWidget(hint_label(_("Use Triggers for events on your screen.")))
                b.body.addWidget(go, 0, Align.AlignLeft)
        b.body.addStretch(1)
        return b

    def _times(self, b: Block):
        a = self.a
        w, f = flow(8)
        for i, t in enumerate(a.times):
            one = QWidget()
            h = QHBoxLayout(one)
            h.setContentsMargins(0, 0, 4, 0)
            h.setSpacing(0)

            def put(v, i=i):
                a.times[i] = v
                self.changed(False, True)
            h.addWidget(time_box(t, put))
            x = icon_button("close", _("Remove time"), size=12)
            x.setProperty("tight", True)
            x.setFixedSize(24, 24)
            x.clicked.connect(lambda checked=False, i=i: (a.times.pop(i), self.changed(wait=True)))
            h.addWidget(x)
            f.addWidget(one)
        add = QPushButton(_("Add time"))
        icons.set_icon(add, "plus", size=14)
        add.setFixedHeight(32)
        add.clicked.connect(lambda: (a.times.append("21:00"), self.changed(wait=True)))
        f.addWidget(add)
        b.body.addWidget(w)
        w, f = flow()
        for i, d in enumerate(weekdays()):
            def flip(on, i=i):
                (a.days.append if on else a.days.remove)(i)
                self.changed(False, True)
            f.addWidget(filter_chip(d, i in a.days, flip))
        b.body.addWidget(w)

    def _what(self) -> Block:
        a = self.a
        one = len(a.pool(self.run.mw.cfg.sounds)) == 1   # (nothing to put in order)
        b = Block("sounds", _("Sounds"), orders()[a.order][1] if a.simple and not one else "")
        w, f = flow()

        def every(on):
            a.everything, a.picks, a.ids = on, [], []
            self.changed()
        f.addWidget(filter_chip(f"{_('All sounds')}  {len(self.run.mw.cfg.sounds)}", a.everything,
                                every, "sounds"))

        def categories():
            dlg = CategoryPicker(self, self.run.counts(), a.picks)
            if dlg.exec() == QDialog.DialogCode.Accepted and set(dlg.ids()) != set(a.picks):
                a.picks = dlg.ids()
                a.everything = False
                self.changed()
            dlg.deleteLater()

        label = _("Categories") + (f"  {len(a.picks)}" if a.picks else "")
        choose = chip_button(label, "folder")
        choose.clicked.connect(categories)
        f.addWidget(choose)
        sounds = self.run.mw.cfg.sounds
        single = a.single(sounds)

        def choose_sounds():
            ids = pick_sounds(self, sounds, a.ids)
            if ids is not None and set(ids) != {m.id for m in single}:
                a.ids = ids
                a.everything = a.everything and not ids
                self.changed()

        add = chip_button(_("Pick sounds"), "plus")
        add.clicked.connect(choose_sounds)
        add.setEnabled(bool(sounds))
        f.addWidget(add)
        b.body.addWidget(w)
        if a.picks or single:
            w, f = flow()
            for tag in a.picks[:3]:
                def remove(_on, tag=tag):
                    self.put("picks", [p for p in a.picks if p != tag])
                chip = filter_chip(tag, True, remove, "close")
                chip.setAccessibleDescription(_("Remove from this autoplay"))
                f.addWidget(chip)
            if len(a.picks) > 3:
                more = chip_button(f"+{len(a.picks) - 3}")
                more.setToolTip(_("Categories"))
                more.clicked.connect(categories)
                f.addWidget(more)
            self._singles(f, single, choose_sounds)
            b.body.addWidget(w)
        if not a.simple and not one:
            symbols = {"shuffle": "shuffle", "random": "repeat", "order": "list"}
            choices = [(k, symbols[k], *pair) for k, pair in orders().items()]
            b.body.addWidget(Options(choices, a.order, lambda k: self.put("order", k, False)))
        b.body.addStretch(1)
        return b

    def _singles(self, f: Flow, single, pick):
        def drop(sid):
            self.put("ids", [s for s in self.a.ids if s != sid])

        for m in single[:CHIPS]:
            chip = filter_chip(m.name, True, lambda _on, sid=m.id: drop(sid), "close")
            chip.setAccessibleName(m.name)
            chip.setAccessibleDescription(_("Remove from this autoplay"))
            chip.setToolTip(_("Remove from this autoplay"))
            f.addWidget(chip)
        if len(single) > CHIPS:
            more = chip_button(f"+{len(single) - CHIPS}")
            more.setToolTip(_("Pick sounds"))
            more.clicked.connect(pick)
            f.addWidget(more)

    def _rules(self) -> Block:
        a = self.a
        b = Block("sliders", _("Rules"), "")
        for key, value in list(a.rules.items()):
            icon, text = RULES[key][0], rules()[key]
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(icon_label(icon))

            def put(v, key=key):
                a.rules[key] = v
                self.changed(False)
            parts: list = [text]
            if key == "busy":
                row.addWidget(hint_label(text), 1)
                b.body.addLayout(row)
                choices = [("wait", "pause", _("Wait"), _("Play when it ends.")),
                           ("skip", "next", _("Skip"), _("Miss this turn.")),
                           ("over", "layers", _("Play over it"), _("Play both together."))]
                b.body.addWidget(Options(choices, value, put))
                continue
            elif key in ("count", "time", "volume", "quiet"):
                top, unit = {"count": (999, ""), "time": (999, " " + _("min")),
                             "quiet": (999, " " + _("min")),
                             "volume": (200, "%")}[key]
                parts.append(spin(value, top, unit, put))
            elif key == "hours":
                parts += [time_box(value[0], lambda v: put([v, a.rules["hours"][1]], "hours")),
                          "–",
                          time_box(value[1], lambda v: put([a.rules["hours"][0], v], "hours"))]
            row.addWidget(line(*parts), 1)
            x = icon_button("close", _("Remove rule"), size=12)
            x.setProperty("tight", True)
            x.setFixedSize(28, 28)
            x.clicked.connect(lambda checked=False, k=key: (a.rules.pop(k), self.changed()))
            row.addWidget(x)
            b.body.addLayout(row)
        if len(a.rules) < len(RULES):
            w, f = flow(8)
            for key, (icon, _text, _start) in RULES.items():
                if key not in a.rules:
                    add = chip_button(rules()[key], icon)
                    add.setAccessibleDescription(_("Add rule"))
                    add.clicked.connect(lambda checked=False, k=key: self.add_rule(k))
                    f.addWidget(add)
            b.body.addWidget(hint_label(_("Add rule")))
            b.body.addWidget(w)
        return b

    def add_rule(self, key, start=None):
        self.a.rules[key] = RULES[key][2] if start is None else start
        self.changed()

    # ---- its buttons
    def _go(self):
        a = self.a
        if a.running:
            self.run.stop(a)
            return
        wrong = a.wrong(self.run.mw.cfg.sounds)
        if wrong:
            if not self.opened:
                self.toggled.emit(self)
            self.error.setText({
                "Pick at least one category or sound first.": _("Pick a category or sound."),
                "There are no sounds in what you picked.": _("No sounds in this selection."),
                "Add at least one time first.": _("Add a time."),
                "Pick at least one day first.": _("Pick a day."),
            }.get(wrong, wrong))
            self.error.show()
            return
        self.error.hide()
        self.run.start(a)

    def _menu(self):
        m = DropdownMenu(self)
        if self._slim and self.run.coming(self.a):   # (no room for its button)
            act = m.addAction(_("See what plays next"))
            icons.set_icon(act, "list")
            act.triggered.connect(lambda: self.tab.coming.open(self.a, self.more))
        for icon, text, fn in (("rename", _("Rename"), self._rename),
                               ("image", _("Change picture"), self.art.open_menu),
                               ("copy", _("Duplicate"), lambda: self.tab.duplicate(self.a)),
                               ("trash", _("Delete"), lambda: self.tab.delete(self.a))):
            act = m.addAction(text)
            icons.set_icon(act, icon)
            act.triggered.connect(fn)
        m.popup(self.more.mapToGlobal(self.more.rect().bottomLeft()))

    def _picture(self, pic: str):
        old, self.a.pic = self.a.pic, pic
        self.art.show_pic(pic)
        self.run.changed.emit()
        self.tab.drop_picture(old)

    def _rename(self):
        self.name.hide()
        self.edit.setText(self.a.name)
        self.edit.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def _renamed(self):
        if self.edit.isHidden():
            return
        self.edit.hide()
        self.a.name = self.edit.text().strip() or self.a.name
        self.name.setText(wraps(self.a.name))
        self.name.show()
        self.run.changed.emit()
