"""The Autoplay tab. Cards that open in place, each with When, What
and Rules; a preset shows only what it needs until More options."""
from __future__ import annotations

import random

from PySide6.QtCore import QLocale, QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget)

from soundboard.core import usage
from soundboard.i18n import _, current
from soundboard.features.autoplay import model, picture
from soundboard.features.autoplay.model import RULES, fmt
from soundboard.features.autoplay.runner import Runner
from soundboard.features.autoplay.soundpick import CategoryPicker, pick_sounds
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.dialogs.modalframe import _MascotLabel
from soundboard.ui.kit.panels.panel import (Flow, HoverCard, UndoBar, ViewToggle, bar, capped,
                                     hint_label, icon_button, icon_label, steady_number)
from soundboard.ui.kit.panels.panellabels import beta_tag, wraps
from soundboard.ui.kit.appearance.restyled import measured
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.kit.widgets import DropdownMenu
from soundboard.ui.kit.controls.wrapbutton import WrapButton

Align = Qt.AlignmentFlag
CHIPS = 12   # this many sounds picked one by one show as chips, then "+3"
Dir = QBoxLayout.Direction


def presets():
    return (
        ("silence", "ear", _("Break the silence"), _("Play a sound after a random pause.")),
        ("all", "shuffle", _("Shuffle everything"), _("Play your whole board without repeats.")),
        ("times", "clock", _("At set times"), _("Choose times and days of the week.")),
        ("event", "star", _("On an event"), _("React to a full-screen app, your mic or a sound.")),
    )


def schedules():
    return {"random": _("Random pause"), "same": _("Fixed pause"), "times": _("At set times"),
            "nonstop": _("Non-stop"), "event": _("On an event")}


def events():
    return {"game": _("A full-screen app opens"), "mic": _("I turn on my mic in Onion Board"),
            "talk": _("I stop talking"), "play": _("I play a sound")}


def orders():
    return {"shuffle": (_("Shuffle"), _("Play each sound once before repeating.")),
            "random": (_("Random"), _("Allow repeats.")),
            "order": (_("In order"), _("Follow board order."))}


def rules():
    return {"busy": _("If a sound is playing"), "count": _("Sound limit"),
            "time": _("Time limit"), "hours": _("Active hours"),
            "game": _("Only with a full-screen app"), "talking": _("Pause while I talk"),
            "ears": _("Headphones only"), "volume": _("Volume")}


def weekdays():
    locale = QLocale(current())
    return [locale.dayName(i, QLocale.FormatType.ShortFormat) for i in range(1, 8)]


def pace(a):
    if a.when == "random":
        return _("Every {lo}–{hi} min", lo=a.lo, hi=a.hi)
    if a.when == "same":
        return _("Every {n} min", n=a.gap)
    if a.when == "event":
        return events()[a.event]
    if a.when == "nonstop":
        return _("Non-stop")
    days = sorted(a.days)
    label = (_("Every day") if len(days) == 7 else _("Weekdays") if days == list(range(5))
             else _("Weekends") if days == [5, 6] else
             ", ".join(weekdays()[i] for i in days) or _("Pick a day."))
    return " · ".join([label, ", ".join(sorted(a.times)) or _("Add a time.")])


def stop_message(text):
    # Split the runner's notification after the name, which can itself contain quotes.
    name, sep, reason = text.removeprefix("“").rpartition("” stopped: ")
    if not sep:
        return text
    if reason.startswith("there are no sounds"):
        return _("“{name}” stopped. No sounds available.", name=name)
    return _("“{name}” stopped. Check your audio device in Setup.", name=name)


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
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        lbl.setObjectName(name)
    return lbl


def named() -> QWidget:
    """The tab's name with its Beta tag."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(8)
    h.addWidget(words(_("Autoplay"), "helptitle"))
    h.addWidget(beta_tag(_("Autoplay is new and still changing.")), 0, Align.AlignVCenter)
    return box


def spin(value: int, hi: int, unit: str, done, lo: int = 1) -> QSpinBox:
    s = QSpinBox()
    s.setObjectName("stepper")
    s.setRange(lo, hi)
    s.setValue(value)
    s.setKeyboardTracking(False)   # (typing "15" mustn't go 1 first: it moved the other box)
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
    t.setAccessibleName(_("Time"))
    t.setLayoutDirection(Qt.LayoutDirection.LeftToRight)

    def typed():
        nonlocal value
        v = QTime.fromString(t.text(), "HH:mm")
        if v.isValid():
            value = v.toString("HH:mm")
            done(value)
        else:
            t.setText(value)
    t.editingFinished.connect(typed)
    return t


def _chip_button(text: str, icon: str = "") -> QPushButton:
    b = QPushButton(text.replace("&", "&&"))
    b.setObjectName("filterchip")
    if len(text) > 20:
        # Keep the sound count visible even with an unusually long category name.
        def fit_label():
            shown = b.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, 230)
            b.setText(shown.replace("&", "&&"))
            b.setToolTip(text if shown != text else "")
        b.setAccessibleName(text)
        measured(b, fit_label)
    if icon:
        icons.set_icon(b, icon, "muted", "on_accent", size=16)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def filter_chip(text: str, on: bool, done, icon: str = "") -> QPushButton:
    b = _chip_button(text, icon)
    b.setCheckable(True)
    b.setChecked(on)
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
    icons.set_label_icon(pic, icon, "accent_text", size=22)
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
        self.row.addLayout(self.body, 1)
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
            label.setCursor(Qt.CursorShape.PointingHandCursor)
        h.addLayout(names, 1)
        self.status = steady_number(words("", "pill"), _("Next in {time}", time="00:00"))
        self.status.setProperty("on", True)
        self.status.setMinimumHeight(26)
        self.status.setAlignment(Align.AlignCenter)
        _retain_when_hidden(self.status, True)
        h.addWidget(self.status, 0, Align.AlignVCenter)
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
        for b in (self.skip, self.more, self.foldbtn):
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
        self._narrow = self._slim = False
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
            status = self.tab.state(a)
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
        on = width < 640
        if on != self._narrow:
            self._narrow = on
            for b in self.blocks:
                b.narrow(on)
        slim = width < 660
        if slim != self._slim:   # its countdown under its name, Start without its word
            self._slim = slim
            _retain_when_hidden(self.status, not slim)
            self._size_go()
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
        self.blocks = [self._what(), self._when()]
        if not self.a.simple:
            self.blocks.append(self._rules())
        # Adding to a visible layout queues show() for later. A pending repaint
        # can otherwise draw an empty card before the new sections appear.
        for block in self.blocks:
            block.narrow(self._narrow)
            self.parts.addWidget(block)
            block.show()
        more = QPushButton(_("More options") if self.a.simple else _("Fewer options"))
        more.setObjectName("fold")
        icons.set_icon(more, "fold" if self.a.simple else "fold_open", "muted", "text", size=12)
        more.clicked.connect(lambda: self.put("simple", not self.a.simple))
        self.parts.addWidget(more, 0, Align.AlignLeft)
        more.show()

    def _when(self) -> Block:
        a = self.a
        b = Block("clock", _("Schedule"), schedules()[a.when])
        w, f = flow()
        labels = schedules()
        for key, icon, _label in model.WHEN:
            f.addWidget(filter_chip(labels[key], a.when == key,
                                    lambda _on, k=key: self.put("when", k), icon))
        b.body.addWidget(w)
        unit = " " + _("min")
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
            lo_box, hi_box = spin(a.lo, 600, unit, lo), spin(a.hi, 600, unit, hi)
            b.body.addWidget(line(lo_box, "–", hi_box))
            b.body.addWidget(hour)
        elif a.when == "same":
            hour = Hour(a)

            def gap(v):
                a.gap = v
                hour.update()
                self.changed(False, True)
            b.body.addWidget(line(spin(a.gap, 600, unit, gap)))
            b.body.addWidget(hour)
        elif a.when == "nonstop":
            return b
        elif a.when == "times":
            self._times(b)
        else:
            box = QComboBox()
            for key, text in events().items():
                box.addItem(text, key)
            box.setCurrentIndex(box.findData(a.event))
            box.currentIndexChanged.connect(
                lambda _i: self.put("event", box.currentData(), False))
            no_wheel(box)
            b.body.addWidget(line(box))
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
        b = Block("sounds", _("Sounds"), "" if one else orders()[a.order][1])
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
        choose = _chip_button(label, "folder")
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

        add = _chip_button(_("Pick sounds"), "plus")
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
                more = _chip_button(f"+{len(a.picks) - 3}")
                more.setToolTip(_("Categories"))
                more.clicked.connect(categories)
                f.addWidget(more)
            self._singles(f, single, choose_sounds)
            b.body.addWidget(w)
        if not a.simple and not one:
            choices = tuple((k, "", word, tip) for k, (word, tip) in orders().items())
            order = ViewToggle(a.order, _("Sounds"), choices)
            order.setFixedHeight(34)
            for button in order.buttons.values():
                measured(button, lambda b=button: b.setFixedWidth(b.sizeHint().width()))

            def pick(key):
                b.hint.setText(orders()[key][1])
                self.put("order", key, False)
            order.changed.connect(pick)
            if order.full_width() <= 320:
                b.body.addWidget(order, 0, Align.AlignLeft)
            else:
                # Languages with long labels need a control that fits one choice.
                combo = QComboBox()
                for k, _icon, word, _tip in choices:
                    combo.addItem(word, k)
                combo.setCurrentIndex(combo.findData(a.order))
                combo.currentIndexChanged.connect(lambda _i: pick(combo.currentData()))
                no_wheel(combo)
                b.body.addWidget(combo, 0, Align.AlignLeft)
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
            more = _chip_button(f"+{len(single) - CHIPS}")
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
                box = QComboBox()
                for k, text in (("wait", _("Wait")), ("skip", _("Skip")),
                                ("over", _("Play over it"))):
                    box.addItem(text, k)
                box.setCurrentIndex(box.findData(value))
                box.currentIndexChanged.connect(lambda _i, box=box: put(box.currentData(), "busy"))
                no_wheel(box)
                parts.append(box)
            elif key in ("count", "time", "volume"):
                top, unit = {"count": (999, ""), "time": (999, " " + _("min")),
                             "volume": (200, "%")}[key]
                parts.append(spin(value, top, unit, put))
            elif key == "hours":
                parts += [time_box(value[0], lambda v: put([v, a.rules["hours"][1]], "hours")),
                          "–",
                          time_box(value[1], lambda v: put([a.rules["hours"][0], v], "hours"))]
            row.addWidget(line(*parts), 1)
            if key == "busy":   # (always there: it always has an answer)
                b.body.addLayout(row)
                continue
            x = icon_button("close", _("Remove rule"), size=12)
            x.setProperty("tight", True)
            x.setFixedSize(28, 28)
            x.clicked.connect(lambda checked=False, k=key: (a.rules.pop(k), self.changed()))
            row.addWidget(x)
            b.body.addLayout(row)
        if len(a.rules) < len(RULES):
            add = QPushButton(_("Add rule"))
            icons.set_icon(add, "plus", size=14)
            add.setFixedHeight(32)
            add.clicked.connect(lambda: self.rule_menu().popup(
                add.mapToGlobal(add.rect().bottomLeft())))
            b.body.addWidget(add, 0, Align.AlignLeft)
        return b

    def rule_menu(self) -> DropdownMenu:
        m = DropdownMenu(self)
        for key, (icon, _text, start) in RULES.items():
            if key not in self.a.rules:
                act = m.addAction(rules()[key])
                icons.set_icon(act, icon)
                act.triggered.connect(lambda checked=False, k=key, s=start: self.add_rule(k, s))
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


class SoundWave(QWidget):
    """Pair the mascot with a fading waveform on the preset picker."""

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(_MascotLabel("bun", self), 0, Align.AlignCenter)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        bars = (6, 12, 20, 10, 7, 18, 30, 42, 24, 14, 20, 10, 5, 10, 16, 22, 12, 8, 13, 6, 4)
        for side, token in ((-1, "accent"), (1, "accent2")):
            p.setBrush(QColor(theme.T[token]))
            for i, height in enumerate(bars):
                x = self.width() / 2 + side * (42 + 7 * i)
                p.setOpacity(0.85 - i * 0.038)
                p.drawRoundedRect(QRectF(x - 2, (self.height() - height) / 2, 4, height), 2, 2)


class PresetTile(HoverCard):
    picked = Signal(str)

    def __init__(self, key, icon, title, text):
        super().__init__()
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self.setAccessibleDescription(text)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 14, 14, 14)
        h.setSpacing(12)
        h.addWidget(art(icon), 0, Align.AlignVCenter)
        v = QVBoxLayout()
        v.setSpacing(4)
        v.addStretch(1)
        heading = words(title, "tabcardtitle")
        heading.setWordWrap(True)
        v.addWidget(heading)
        v.addWidget(hint_label(text))
        v.addStretch(1)
        h.addLayout(v, 1)
        h.addWidget(icon_label("fold"))

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._hover(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._hover(self.underMouse())

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()
        else:
            super().mousePressEvent(e)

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


class _CardArea(QScrollArea):
    """Reserve the scrollbar gutter even when all the cards fit."""

    def resizeEvent(self, event):
        # Qt sends this for the viewport, including when the bar appears.
        # Apply the same available width before laying out the capped page.
        body = self.widget()
        if body is not None and (layout := body.layout()) is not None:
            taken = self.width() - event.size().width()
            space = max(0, self.verticalScrollBar().sizeHint().width() - taken)
            layout.setContentsMargins(0, 0, space, 0)
        super().resizeEvent(event)


class AutoplayTab(QWidget):
    to_triggers = Signal()

    def __init__(self, mw):
        super().__init__()
        self.run = Runner(mw)
        self.run.setParent(self)
        self.cards: list[AutoplayCard] = []
        out = QVBoxLayout(self)
        out.setContentsMargins(0, 8, 0, 0)
        out.setSpacing(12)
        # the page's bar: its name, New, how many run, Stop all of them
        self.top, h = bar()
        self.heading = named()
        h.addWidget(self.heading)
        h.addSpacing(6)
        self.new = WrapButton(_("New autoplay"))
        icons.set_icon(self.new, "plus", size=16)
        self.new.setMinimumHeight(36)
        self.new.clicked.connect(lambda: self.new_menu().popup(
            self.new.mapToGlobal(self.new.rect().bottomLeft())))
        h.addWidget(self.new)
        h.addStretch(1)
        self.count = words("", "pill")
        h.addWidget(self.count)
        self.stop_btn = WrapButton(_("Stop all"))
        self.stop_btn.setObjectName("danger")
        icons.set_icon(self.stop_btn, "stop", "danger_text", size=14)
        self.stop_btn.setMinimumHeight(36)
        self.stop_btn.clicked.connect(self.run.stop_all)
        h.addWidget(self.stop_btn)
        out.addWidget(self.top)
        self.area = _CardArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        pv = QVBoxLayout(page)
        pv.setContentsMargins(0, 0, 8, 8)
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
        self.count.setVisible(self.width() >= 540)
        self.heading.setVisible(self.width() >= 640)   # (narrow: the tab's name says it)
        for c in self.cards:
            c.fit(self.width())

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
        v.addWidget(SoundWave())
        v.addWidget(named(), 0, Align.AlignHCenter)
        s = hint_label(_("Choose a preset to customize."))
        s.setAlignment(Align.AlignCenter)
        v.addWidget(s)
        v.addSpacing(8)
        self.tiles = [PresetTile(*p) for p in presets()]
        for tile in self.tiles:
            tile.picked.connect(self.add_preset)
        box = Tiles(self.tiles)
        box.setMaximumWidth(760)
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

    @staticmethod
    def state(a: model.Autoplay) -> str:
        if a.now:
            return _("Playing") if a.heard else _("Waiting")
        if a.held == "game":
            return _("Waiting for a full-screen app")
        if a.held == "hours" and "hours" in a.rules:
            return _("Waiting until {time}", time=a.rules["hours"][0])
        if a.held or a.when == "nonstop":
            return _("Waiting")
        return _("Listening") if a.when == "event" else _("Next in {time}", time=fmt(a.left))

    # ---- the list
    def new_menu(self) -> DropdownMenu:
        m = DropdownMenu(self)
        for key, icon, title, _t in presets():
            act = m.addAction(title)
            icons.set_icon(act, icon)
            act.triggered.connect(lambda checked=False, k=key: self.add_preset(k))
        m.addSeparator()
        act = m.addAction(_("Start from scratch"))
        icons.set_icon(act, "plus")
        act.triggered.connect(lambda: self.add_preset("scratch"))
        return m

    def add_preset(self, key: str) -> model.Autoplay:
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
        self.run.changed.emit()
        self.undo.show_for(_("Deleted “{name}”", name=a.name), lambda: self.add(a, False, i),
                           lambda: self.drop_picture(a.pic))

    def tick(self):
        for c in self.cards:
            c.tick()

    def refresh(self):
        none, n = not self.cards, len(self.run.running())
        self.empty.setVisible(none)
        self.tail.setVisible(not none)
        self.top.setVisible(not none)
        self.count.setText(_("Running: {n}", n=n) if n else _("Nothing running"))
        self.stop_btn.setVisible(n > 1)
        for c in self.cards:
            c.refresh()


def chip(run: Runner, show):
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
    name.setToolTip(_("Open Autoplay"))
    name.clicked.connect(show)
    h.addWidget(name)

    def put():
        now = run.running()
        if not now:
            return
        if len(now) == 1:
            a = now[0]
            when = AutoplayTab.state(a)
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
