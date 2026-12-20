"""Small widgets the Autoplay tab is built from: plain words, number and time boxes, chips
and the lines they sit on."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget

from soundboard.i18n import _
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import Flow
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
