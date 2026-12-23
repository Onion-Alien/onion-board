"""Small widgets the Autoplay tab is built from: plain words, number and time boxes, chips
and the lines they sit on."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTime
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QSizePolicy, QVBoxLayout
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import Flow, hint_label, icon_label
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


class Option(QPushButton):
    """A whole clickable card with a wrapping title and optional explanation."""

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
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(icon_label(icon, color="accent_text"))
        label = words(title, "pointtitle")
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

    def sizeHint(self):
        return self.body.sizeHint()

    def minimumSizeHint(self):
        return self.body.minimumSize()

    def heightForWidth(self, width):
        return self.body.totalHeightForWidth(width)

    def paintEvent(self, event):
        t = theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QColor(t["card_hi" if self.underMouse() else "panel"]))
        p.setPen(QPen(QColor(t["border"]), 1))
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
            p.drawEllipse(x, 15, 8, 8)


class Options(QWidget):
    """Reflow a group of exclusive choices without changing their tab order."""

    def __init__(self, choices, selected, pick):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for key, icon, title, detail in choices:
            button = Option(icon, title, detail)
            self.buttons[key] = button
            self.group.addButton(button)
            button.setChecked(key == selected)
            button.clicked.connect(lambda checked, k=key: pick(k))
        self.columns = 0
        self.arrange(1)

    def arrange(self, columns):
        if columns != self.columns:
            self.columns = columns
            for i, button in enumerate(self.buttons.values()):
                self.grid.removeWidget(button)
                self.grid.addWidget(button, *divmod(i, columns))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        n = len(self.buttons)
        width = event.size().width()
        self.arrange(n if width >= n * 142 else (n + 1) // 2 if width >= 320 else 1)
