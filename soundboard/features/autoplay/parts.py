"""Small widgets the Autoplay tab is built from: plain words, number and time boxes, chips
and the lines they sit on."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTime
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.controls.choicetile import edge
from soundboard.ui.kit.panels.panel import Flow, hint_label, icon_label
from soundboard.ui.kit.panels.panellayouts import CardGrid
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.panels.panellabels import beta_tag
from soundboard.ui.kit.appearance.restyled import measured
from soundboard.ui.kit.wheelguard import no_wheel

Align = Qt.AlignmentFlag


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


def named(big: bool = False) -> QWidget:
    """The tab's name with its Beta tag. `big`: the kit's display size, for the banner."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(8)
    title = words(_("Autoplay"), "helptitle")
    if big:
        title.setStyleSheet("font-size: 17pt; font-weight: 800; background: transparent;")
    h.addWidget(title)
    h.addWidget(beta_tag(_("Autoplay is new and still changing.")), 0, Align.AlignVCenter)
    if big:
        h.addStretch(1)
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


def chip_button(text: str, icon: str = "") -> QPushButton:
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
    b = chip_button(text, icon)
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


OPTION_H = 68   # a title over two lines of words: every choice is this tall, or more


class Option(QPushButton):
    """A whole clickable card with a wrapping title and optional explanation, its words in
    the middle."""

    def __init__(self, icon, title, detail):
        super().__init__(title)
        self.setAccessibleName(title)
        self.setAccessibleDescription(detail)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.body = body = QVBoxLayout(self)
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(4)
        body.addStretch(1)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(icon_label(icon, color="accent_text"))
        self.label = label = words(title, "pointtitle")
        label.setWordWrap(True)
        row.addWidget(label, 1)
        row.addSpacing(14)
        body.addLayout(row)
        if detail:
            self.detail = hint_label(detail)
            body.addWidget(self.detail)
        body.addStretch(1)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_detail(self, text):
        self.detail.setText(text)
        self.setAccessibleDescription(text)

    def sizeHint(self):
        return self.body.sizeHint()

    def minimumSizeHint(self):
        # (Options gives it its width, and with that its height: heightForWidth)
        return QSize(0, OPTION_H)

    def heightForWidth(self, width):
        return max(OPTION_H, self.body.totalHeightForWidth(width))

    def paintEvent(self, event):
        t = theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QColor(t["card_hi" if self.underMouse() else "panel"]))
        p.setPen(QPen(edge(t), 1))
        p.drawRoundedRect(rect, 8, 8)
        if on or self.hasFocus():
            tint = QColor(t["accent"])
            tint.setAlpha(36 if on else 0)
            p.setBrush(tint)
            p.setPen(QPen(QColor(t["accent_text" if self.hasFocus() else "accent"]), 2))
            p.drawRoundedRect(rect, 8, 8)
        if on:
            p.setBrush(QColor(t["accent_text"]))
            p.setPen(Qt.PenStyle.NoPen)
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            x = 12 if rtl else self.width() - 20
            p.drawEllipse(x, self.label.geometry().center().y() - 3, 8, 8)   # (by the title)


class _Grid(CardGrid):
    """As many columns as the widest choice lets fit, without one left on its own when
    there's a more even way (5 choices: 5, 3 + 2, 2 + 2 + 1)."""

    def columns(self, width):
        n = self.count()
        words = (w.body.minimumSize().width() for it in self._items
                 if (w := it.widget()) is not None)   # (one may be on its way out)
        fits = (width + self._gap) // (max(self.min_w, *words) + self._gap)
        return next((c for c in (n, (n + 1) // 2, 2) if c <= fits), 1)


class Options(QWidget):
    """A few exclusive choices as cards. `pick` hears of a new choice only, never of the
    one that's already on."""

    def __init__(self, choices, selected, pick):
        super().__init__()
        grid = _Grid(self, min_w=142, gap=8, same=True)
        group = QButtonGroup(self)
        self.buttons = {}
        for key, icon, title, detail in choices:
            button = Option(icon, title, detail)
            self.buttons[key] = button
            group.addButton(button)
            grid.addWidget(button)
            button.setChecked(key == selected)
            button.toggled.connect(lambda on, k=key: pick(k) if on else None)
