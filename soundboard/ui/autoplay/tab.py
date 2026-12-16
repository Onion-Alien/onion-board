"""The Autoplay tab. Cards that open in place, each with When, What
and Rules; a preset shows only what it needs until More options."""
from __future__ import annotations

import html
import random

from PySide6.QtCore import QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget)

from soundboard.sounds.tags import split_tag, sub_tag
from soundboard.ui.autoplay import model
from soundboard.ui.autoplay.model import (BUSY, DAYS, EVENTS, ORDER, PRESETS, RULE_MENU, RULES,
                                          WHEN, fmt)
from soundboard.ui.kit import icons, theme
from soundboard.ui.kit.modalframe import _MascotLabel
from soundboard.ui.kit.panel import (Flow, HoverCard, UndoBar, ViewToggle, bar, capped,
                                     hint_label, icon_button, icon_label, steady_number)
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.widgets import DropdownMenu

Align = Qt.AlignmentFlag
Dir = QBoxLayout.Direction


def clear(lay):
    while lay.count():
        it = lay.takeAt(0)
        if (w := it.widget()) is not None:
            w.hide()
            w.deleteLater()
        elif it.layout() is not None:
            clear(it.layout())


def words(text: str, name: str = "") -> QLabel:
    lbl = QLabel(text)
    if name:
        lbl.setObjectName(name)
    return lbl


def spin(value: int, hi: int, unit: str, done, lo: int = 1) -> QSpinBox:
    s = QSpinBox()
    s.setObjectName("stepper")
    s.setRange(lo, hi)
    s.setValue(value)
    s.setSuffix(unit)
    s.setFixedHeight(32)
    s.lineEdit().setTextMargins(6, 0, 0, 0)   # (a card's number box has no room of its own)
    s.valueChanged.connect(done)
    no_wheel(s)
    return s


def time_box(value: str, done) -> QLineEdit:
    t = QLineEdit(value)
    t.setInputMask("99:99")
    t.setFixedSize(64, 32)
    t.setAlignment(Align.AlignCenter)
    t.setAccessibleName("Time")

    def typed():
        v = QTime.fromString(t.text(), "HH:mm")
        if v.isValid():
            done(v.toString("HH:mm"))
        else:
            t.setText(value)
    t.editingFinished.connect(typed)
    return t


def filter_chip(text: str, on: bool, done, icon: str = "") -> QPushButton:
    b = QPushButton(text.replace("&", "&&"))
    b.setObjectName("filterchip")
    b.setCheckable(True)
    b.setChecked(on)
    if icon:
        icons.set_icon(b, icon, "muted", "on_accent", size=16)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(lambda: done(b.isChecked()))
    return b


def flow(gap: int = 6) -> tuple[QWidget, Flow]:
    w = QWidget()
    return w, Flow(w, gap=gap)


def line(*parts) -> QWidget:
    """Words and boxes that read as one sentence, wrapping when there's no room."""
    w, f = flow(8)
    for p in parts:
        if isinstance(p, str):
            p = QLabel(p)
            p.setMinimumHeight(32)
            p.setAlignment(Align.AlignVCenter)
        f.addWidget(p)
    return w


def art(icon: str) -> QLabel:
    pic = QLabel()
    pic.setObjectName("packart")
    pic.setFixedSize(40, 40)
    pic.setAlignment(Align.AlignCenter)
    icons.set_label_icon(pic, icon, "accent", size=20)
    return pic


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
        return ("Less than one sound an hour" if n < 1 else
                f"About {n} sound{'s' if n != 1 else ''} an hour")

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        T, w = theme.T, self.width()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(T["groove"]))
        p.drawRoundedRect(QRectF(0, 8, w, 4), 2, 2)
        p.setBrush(QColor(T["accent"]))
        for x in self.spots():
            p.drawEllipse(QRectF(6 + x * (w - 12) - 5, 5, 10, 10))
        f = self.font()
        f.setPointSizeF(8)
        p.setFont(f)
        p.setPen(QColor(T["muted"]))
        r = QRectF(0, 20, w, 18)
        for side, text in ((Align.AlignLeft, "Now"), (Align.AlignHCenter, self.about()),
                           (Align.AlignRight, "In 1 hour")):
            p.drawText(r, side | Align.AlignVCenter, text)


class Progress(QWidget):
    """How much of the quiet is over."""

    def __init__(self):
        super().__init__()
        self.part = 0.0
        self.setFixedHeight(4)

    def set(self, part: float):
        self.part = min(1.0, max(0.0, part))
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["groove"]))
        p.drawRoundedRect(QRectF(self.rect()), 2, 2)
        if self.part > 0:
            p.setBrush(QColor(theme.T["accent"]))
            p.drawRoundedRect(QRectF(0, 0, max(4, self.width() * self.part), 4), 2, 2)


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
        top.addWidget(icon_label(icon, color="accent"))
        top.addWidget(QLabel(f"<b>{title}</b>"))
        top.addStretch(1)
        h.addLayout(top)
        self.hint = hint_label(hint)
        h.addWidget(self.hint)
        h.addStretch(1)
        self.row.addWidget(self.head)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        self.row.addLayout(self.body, 1)
        self.narrow(False)

    def narrow(self, on: bool):
        self.row.setDirection(Dir.TopToBottom if on else Dir.LeftToRight)
        self.head.setMinimumWidth(0 if on else 148)
        self.head.setMaximumWidth(16777215 if on else 148)
        self.hint.setVisible(not on)


class AutoplayCard(HoverCard):
    toggled = Signal(object)   # its fold

    def __init__(self, tab: AutoplayTab, a: model.Autoplay, opened: bool):
        super().__init__()
        self.setProperty("interactive", False)
        self.tab, self.a, self.run = tab, a, tab.run
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(10)
        h = QHBoxLayout()
        h.setSpacing(8)
        h.addWidget(art(a.icon))
        h.addSpacing(4)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.name = QLabel(f"<b>{html.escape(a.name)}</b>")
        self.edit = QLineEdit(a.name)
        self.edit.setMaxLength(40)
        self.edit.hide()
        self.edit.editingFinished.connect(self._renamed)
        self.said = hint_label("")
        self.under = hint_label("")   # the countdown, in a narrow card
        self.under.setWordWrap(False)
        self.under.hide()
        names.addStretch(1)
        for w in (self.name, self.edit, self.under, self.said):
            names.addWidget(w)
        names.addStretch(1)
        h.addLayout(names, 1)
        self.status = steady_number(QLabel(""), "Next in 00:00")
        h.addWidget(self.status)
        self.skip = icon_button("next", "Play the next one now")
        self.skip.clicked.connect(lambda: self.run.next_now(a))
        h.addWidget(self.skip)
        self.go = QPushButton("Start")
        self.go.setFixedSize(96, 36)
        self.go.clicked.connect(self._go)
        h.addWidget(self.go)
        self.more = icon_button("more", "Rename, duplicate or delete")
        self.more.clicked.connect(self._menu)
        h.addWidget(self.more)
        self.foldbtn = icon_button("fold", "Show its settings", size=14)
        self.foldbtn.clicked.connect(lambda: self.toggled.emit(self))
        h.addWidget(self.foldbtn)
        for b in (self.skip, self.more, self.foldbtn):
            b.setProperty("tight", True)
            b.setFixedSize(32, 32)
        v.addLayout(h)
        self.progress = Progress()
        v.addWidget(self.progress)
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
        self._narrow = self._slim = False
        self._look = None
        self.opened = False
        self.open(opened)

    # ---- its look
    def open(self, on: bool):
        self.opened = on
        self.body.setVisible(on)
        icons.set_icon(self.foldbtn, "fold_open" if on else "fold", size=14)
        self.foldbtn.setToolTip("Hide its settings" if on else "Show its settings")
        if on:
            self.fill()
        self.refresh()

    def refresh(self):
        """Its words, and its buttons for running or stopped."""
        a = self.a
        self.said.setText(a.sentence())
        self.skip.setVisible(a.running)
        self.status.setVisible(a.running and not self._slim)
        self.under.setVisible(a.running and self._slim)
        self.progress.setVisible(a.running and a.when not in ("event", "nonstop"))
        look = "danger" if a.running else "primary" if self.opened else "plain"
        if look != self._look:
            self._look = look
            word = "Stop" if a.running else "Start"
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
            self.status.setText(self.tab.state(a))
            self.under.setText(self.tab.state(a))
            self.progress.set(0 if a.now else 1 - a.left / a.total)

    def fit(self, width: int):
        """Shaped for a page `width` wide (not its own width: its parts side by side
        wouldn't let it get narrow enough to notice)."""
        on = width < 640
        if on != self._narrow:
            self._narrow = on
            for b in self.blocks:
                b.narrow(on)
        slim = width < 520
        if slim != self._slim:   # its countdown under its name, Start without its word
            self._slim = slim
            self.go.setFixedWidth(40 if slim else 96)
            self._look = None
            self.refresh()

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
        clear(self.parts)
        a = self.a
        self.blocks = ([self._what(), self._when()] if a.simple else
                       [self._when(), self._what(), self._rules()])
        for b in self.blocks:
            b.narrow(self._narrow)
            self.parts.addWidget(b)
        if a.simple:
            more = QPushButton("More options")
            more.setObjectName("fold")
            icons.set_icon(more, "fold", "muted", "text", size=12)
            more.setToolTip("Other ways to start, the order, limits")
            more.clicked.connect(lambda: self.put("simple", False))
            self.parts.addWidget(more, 0, Align.AlignLeft)

    def _when(self) -> Block:
        a = self.a
        b = Block("clock", "Quiet for" if a.simple else "When",
                  "The break before each sound." if a.simple else "What sets it off.")
        if not a.simple:
            w, f = flow()
            for key, icon, text in WHEN:
                f.addWidget(filter_chip(text, a.when == key,
                                        lambda _on, k=key: self.put("when", k), icon))
            b.body.addWidget(w)
        if a.when == "random":
            hour = Hour(a)

            def lo(v):
                a.lo = v
                if a.hi < v:
                    hi_box.setValue(v)
                hour.update()
                self.changed(False, True)

            def hi(v):
                a.hi = v
                if a.lo > v:
                    lo_box.setValue(v)
                hour.update()
                self.changed(False, True)
            lo_box, hi_box = spin(a.lo, 600, " min", lo), spin(a.hi, 600, " min", hi)
            b.body.addWidget(line("Between", lo_box, "and", hi_box))
            b.body.addWidget(hour)
        elif a.when == "same":
            hour = Hour(a)

            def gap(v):
                a.gap = v
                hour.update()
                self.changed(False, True)
            b.body.addWidget(line("Every", spin(a.gap, 600, " min", gap)))
            b.body.addWidget(hour)
        elif a.when == "nonstop":
            b.body.addWidget(hint_label("The next sound starts as soon as the last one ends."))
        elif a.when == "times":
            self._times(b)
        else:
            box = QComboBox()
            for key, (text, _said) in EVENTS.items():
                box.addItem(text, key)
            box.setCurrentIndex(box.findData(a.event))
            box.currentIndexChanged.connect(
                lambda _i: self.put("event", box.currentData(), False))
            no_wheel(box)
            b.body.addWidget(line(box))
            go = QPushButton("Open Triggers")
            icons.set_icon(go, "triggers", size=16)
            go.setFixedHeight(32)
            go.clicked.connect(self.tab.to_triggers.emit)
            b.body.addWidget(hint_label("For something on your screen, like a “YOU DIED”, "
                                        "use Triggers."))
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
            x = icon_button("close", "Remove this time", size=12)
            x.setProperty("tight", True)
            x.setFixedSize(24, 24)
            x.clicked.connect(lambda _=False, i=i: (a.times.pop(i), self.changed(wait=True)))
            h.addWidget(x)
            f.addWidget(one)
        add = QPushButton("Add a time")
        icons.set_icon(add, "plus", size=14)
        add.setFixedHeight(32)
        add.clicked.connect(lambda: (a.times.append("21:00"), self.changed(wait=True)))
        f.addWidget(add)
        b.body.addWidget(w)
        w, f = flow()
        for i, d in enumerate(DAYS):
            def flip(on, i=i):
                (a.days.append if on else a.days.remove)(i)
                self.changed(False, True)
            f.addWidget(filter_chip(d, i in a.days, flip))
        b.body.addWidget(w)

    def _what(self) -> Block:
        a = self.a
        b = Block("sounds", "Pick from" if a.simple else "What",
                  "One category, or as many as you like." if a.simple
                  else "Which sounds, in what order.")
        w, f = flow()

        def every(on):
            a.everything, a.picks = on, []
            self.changed()
        f.addWidget(filter_chip(f"Everything  {len(self.run.mw.cfg.sounds)}", a.everything,
                                every))
        chosen = []
        for cat, n, subs in self.run.counts():
            on = any(split_tag(p)[0] == cat for p in a.picks)

            def flip(now, cat=cat):
                a.everything = False
                a.picks = [p for p in a.picks if split_tag(p)[0] != cat] + ([cat] if now else [])
                self.changed()
            f.addWidget(filter_chip(f"{cat}  {n}", on, flip))
            if on and subs:
                chosen.append((cat, subs))
        b.body.addWidget(w)
        for cat, subs in chosen:   # a picked category's subcategories: all of it, or some
            w, f = flow()
            lbl = words(f"In {cat}:", "muted")
            lbl.setMinimumHeight(28)
            lbl.setAlignment(Align.AlignVCenter)
            f.addWidget(lbl)

            def whole(_on, cat=cat):
                a.picks = [p for p in a.picks if split_tag(p)[0] != cat] + [cat]
                self.changed()
            f.addWidget(filter_chip("All of it", cat in a.picks, whole))
            for s, n in subs:
                def part(on, cat=cat, tag=sub_tag(cat, s)):
                    a.picks = [p for p in a.picks if p not in (cat, tag)] + ([tag] if on else [])
                    if not any(split_tag(p)[0] == cat for p in a.picks):
                        a.picks.append(cat)
                    self.changed()
                f.addWidget(filter_chip(f"{s}  {n}", sub_tag(cat, s) in a.picks, part))
            b.body.addWidget(w)
        if not a.simple:
            t = ViewToggle(a.order, "Order", tuple((k, "", word, tip) for k, word, tip in ORDER))
            t.changed.connect(lambda k: self.put("order", k, False))
            t.setFixedHeight(34)
            b.body.addWidget(t, 0, Align.AlignLeft)
        b.body.addStretch(1)
        return b

    def _rules(self) -> Block:
        a = self.a
        b = Block("sliders", "Rules", "Limits, if you want any.")
        for key, value in list(a.rules.items()):
            icon, text, _start = RULES[key]
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(icon_label(icon))

            def put(v, key=key):
                a.rules[key] = v
                self.changed(False)
            parts: list = [text]
            if key == "busy":
                box = QComboBox()
                for k, text in BUSY.items():
                    box.addItem(text, k)
                box.setCurrentIndex(box.findData(value))
                box.currentIndexChanged.connect(lambda _i, box=box: put(box.currentData(), "busy"))
                no_wheel(box)
                parts.append(box)
            elif key in ("count", "time", "volume"):
                top, unit = {"count": (999, " sounds"), "time": (999, " min"),
                             "volume": (200, "%")}[key]
                parts.append(spin(value, top, unit, put))
            elif key == "hours":
                parts += [time_box(value[0], lambda v: put([v, a.rules["hours"][1]], "hours")),
                          "and",
                          time_box(value[1], lambda v: put([a.rules["hours"][0], v], "hours"))]
            row.addWidget(line(*parts), 1)
            if key == "busy":   # (always there: it always has an answer)
                b.body.addLayout(row)
                continue
            x = icon_button("close", "Remove this rule", size=12)
            x.setProperty("tight", True)
            x.setFixedSize(28, 28)
            x.clicked.connect(lambda _=False, k=key: (a.rules.pop(k), self.changed()))
            row.addWidget(x)
            b.body.addLayout(row)
        if len(a.rules) < len(RULES):
            add = QPushButton("Add a rule")
            icons.set_icon(add, "plus", size=14)
            add.setFixedHeight(32)
            add.clicked.connect(lambda: self.rule_menu().popup(
                add.mapToGlobal(add.rect().bottomLeft())))
            b.body.addWidget(add, 0, Align.AlignLeft)
        return b

    def rule_menu(self) -> DropdownMenu:
        m = DropdownMenu(self)
        for key, (icon, text, start) in RULES.items():
            if key not in self.a.rules:
                act = m.addAction(str(RULE_MENU.get(key, text)))
                icons.set_icon(act, icon)
                act.triggered.connect(lambda _=False, k=key, s=start: self.add_rule(k, s))
        return m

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
            self.error.setText(wrong)
            self.error.show()
            return
        self.error.hide()
        self.run.start(a)

    def _menu(self):
        m = DropdownMenu(self)
        for icon, text, fn in (("rename", "Rename", self._rename),
                               ("copy", "Duplicate", lambda: self.tab.duplicate(self.a)),
                               ("trash", "Delete", lambda: self.tab.delete(self.a))):
            act = m.addAction(text)
            icons.set_icon(act, icon)
            act.triggered.connect(fn)
        m.popup(self.more.mapToGlobal(self.more.rect().bottomLeft()))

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
        self.name.setText(f"<b>{html.escape(self.a.name)}</b>")
        self.name.show()
        self.run.changed.emit()


class PresetTile(HoverCard):
    picked = Signal(str)

    def __init__(self, key, icon, title, text):
        super().__init__()
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(title)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 14, 14, 14)
        h.setSpacing(12)
        h.addWidget(art(icon), 0, Align.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(4)
        v.addWidget(QLabel(f"<b>{title}</b>"))
        v.addWidget(hint_label(text))
        v.addStretch(1)
        h.addLayout(v, 1)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.picked.emit(self.key)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(e)


class Tiles(QWidget):
    """The presets, two by two, or one under the other."""

    def __init__(self, tiles):
        super().__init__()
        self.rows = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        for i in range(0, len(tiles), 2):
            r = QBoxLayout(Dir.LeftToRight)
            r.setSpacing(12)
            for t in tiles[i:i + 2]:
                r.addWidget(t, 1)
            v.addLayout(r)
            self.rows.append(r)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        for r in self.rows:
            r.setDirection(Dir.TopToBottom if self.width() < 560 else Dir.LeftToRight)


class AutoplayTab(QWidget):
    to_triggers = Signal()

    def __init__(self, mw):
        super().__init__()
        self.run = model.Runner(mw)
        self.cards: list[AutoplayCard] = []
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 8, 0, 0)
        out.setSpacing(12)
        # the page's bar: New, how many run, Stop all of them
        self.top, h = bar()
        self.new = QPushButton("New autoplay")
        icons.set_icon(self.new, "plus", size=16)
        self.new.setFixedHeight(36)
        self.new.clicked.connect(lambda: self.new_menu().popup(
            self.new.mapToGlobal(self.new.rect().bottomLeft())))
        h.addWidget(self.new)
        h.addStretch(1)
        self.count = words("", "muted")
        h.addWidget(self.count)
        self.stop_btn = QPushButton("Stop autoplays")
        icons.set_icon(self.stop_btn, "stop", "danger_text", size=14)
        self.stop_btn.setFixedHeight(36)
        self.stop_btn.clicked.connect(self.run.stop_all)
        h.addWidget(self.stop_btn)
        out.addWidget(self.top)
        self.area = QScrollArea()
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
        self.list.setSpacing(8)
        pv.addLayout(self.list)
        self.tail = QWidget()
        pv.addWidget(self.tail, 1)
        self.area.setWidget(capped(page))
        out.addWidget(self.area, 1)
        self.area.verticalScrollBar().rangeChanged.connect(   # cards 8 px off the bar
            lambda _lo, hi: pv.setContentsMargins(0, 0, 8 if hi else 0, 8))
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
        for c in self.cards:
            c.fit(self.width())

    def showEvent(self, e):
        """The categories or sounds may have changed since: the open card shows them."""
        super().showEvent(e)
        for c in self.cards:
            if c.opened:
                c.fill()

    def _empty_page(self) -> QWidget:
        """Nothing made yet: the presets to start from."""
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 12)
        v.setSpacing(8)
        v.addStretch(1)
        v.addWidget(_MascotLabel("bun", page), 0, Align.AlignHCenter)
        t = words("Let the board play by itself", "helptitle")
        t.setAlignment(Align.AlignCenter)
        v.addWidget(t)
        s = hint_label("Pick a start. You can change everything after.")
        s.setAlignment(Align.AlignCenter)
        v.addWidget(s)
        v.addSpacing(8)
        self.tiles = [PresetTile(*p) for p in PRESETS]
        for tile in self.tiles:
            tile.picked.connect(self.add_preset)
        box = Tiles(self.tiles)
        box.setMaximumWidth(760)
        wrap = QHBoxLayout()
        wrap.addStretch(0)
        wrap.addWidget(box, 1)
        wrap.addStretch(0)
        v.addLayout(wrap)
        scratch = QPushButton("Start from scratch")
        scratch.setProperty("quiet", True)
        scratch.clicked.connect(lambda: self.add_preset("scratch"))
        v.addSpacing(4)
        v.addWidget(scratch, 0, Align.AlignHCenter)
        v.addStretch(2)
        return page

    def state(self, a: model.Autoplay) -> str:
        if a.now or a.when == "nonstop" and not a.held:
            return "Playing now"
        if a.held:
            return {"sound": "Waiting its turn", "hours": f"Waits for {a.rules['hours'][0]}"
                    if "hours" in a.rules else "", "game": "Waiting for a game",
                    "talking": "Waiting for you to finish"}[a.held]
        return "Listening" if a.when == "event" else f"Next in {fmt(a.left)}"

    # ---- the list
    def new_menu(self) -> DropdownMenu:
        m = DropdownMenu(self)
        for key, icon, title, _t in PRESETS:
            act = m.addAction(title)
            icons.set_icon(act, icon)
            act.triggered.connect(lambda _=False, k=key: self.add_preset(k))
        m.addSeparator()
        act = m.addAction("Start from scratch")
        icons.set_icon(act, "plus")
        act.triggered.connect(lambda: self.add_preset("scratch"))
        return m

    def add_preset(self, key: str) -> model.Autoplay:
        a = model.preset(key)
        self.add(a)
        return a

    def add(self, a, opened=True, at=0):
        for c in self.cards:
            if opened and c.opened:
                c.open(False)
        self.run.items.insert(at, a)
        card = self._card(a, opened, at)
        self.run.changed.emit()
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

    def duplicate(self, a):
        self.add(self.run.copy(a), at=self.run.items.index(a) + 1)

    def delete(self, a):
        i = self.run.items.index(a)
        self.run.stop(a)
        self.run.items.pop(i)
        card = self.cards.pop(i)
        self.list.removeWidget(card)
        card.hide()
        card.deleteLater()
        self.run.changed.emit()
        self.undo.show_for(f"Deleted “{a.name}”", lambda: self.add(a, False, i))

    def tick(self):
        for c in self.cards:
            c.tick()

    def refresh(self):
        none, n = not self.cards, len(self.run.running())
        self.empty.setVisible(none)
        self.tail.setVisible(not none)
        self.top.setVisible(not none)
        self.count.setText(f"{n} running" if n else "Nothing running")
        self.stop_btn.setVisible(n > 1)
        for c in self.cards:
            c.refresh()


def chip(run: model.Runner, show):
    """The running autoplays in the Now playing row, on every tab: one by name with its
    countdown, its "next now" and its stop; several share one chip."""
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
    name.setToolTip("Open Autoplay")
    name.clicked.connect(show)
    h.addWidget(name)

    def put():
        now = run.running()
        if not now:
            return
        if len(now) == 1:
            a = now[0]
            when = ("waiting" if a.held else "playing" if a.now or a.when == "nonstop" else
                    "listening" if a.when == "event" else f"next in {fmt(a.left)}")
            name.setText(f"{a.name} · {when}".replace("&", "&&"))
        else:
            left = [a.left for a in now if not a.now and a.when not in ("event", "nonstop")]
            name.setText(f"{len(now)} running" + (f" · next in {fmt(min(left))}" if left else ""))
    put()
    for icon, tip, fn in ((("next", "Play the next one now", lambda: run.next_now(one)),)
                          if one is not None else ()) + (
            ("stop", "Stop autoplay", run.stop_all),):
        b = QPushButton()
        b.setObjectName("chipstop")
        icons.set_icon(b, icon, "danger_text" if icon == "stop" else None, size=12)
        b.setFixedSize(24, 24)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.clicked.connect(fn)
        h.addWidget(b)
    return f, put
