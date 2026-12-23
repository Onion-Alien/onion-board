"""The page kit's label helpers (panel.py): a section's title, a number label that keeps
the width of its widest value, and a hint's small muted words. `panel` re-exports them."""
from __future__ import annotations

import re
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QWidget, QWidgetAction

from soundboard.i18n import _
from soundboard.ui.kit.appearance.restyled import measured


def section_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("section")
    return lbl


def menu_line(menu: QMenu, widget: QWidget) -> None:
    """A line of a menu that's only there to read."""
    act = QWidgetAction(menu)
    act.setDefaultWidget(widget)
    act.setEnabled(False)
    menu.addAction(act)


def menu_section(menu: QMenu, text: str, left: int = 6) -> None:
    """The name of a menu's group, over its entries, in line with their icons (`left`)."""
    box = QWidget()
    box.setObjectName("tabcardtop")
    h = QHBoxLayout(box)
    h.setContentsMargins(left, 6, 12, 2)
    h.addWidget(section_label(text))
    menu_line(menu, box)


def beta_tag(tip: str = "") -> QLabel:
    """The green Beta tag after the name of something new that's still changing."""
    lbl = QLabel(_("Beta"))
    lbl.setObjectName("pill")
    lbl.setProperty("tone", "beta")
    lbl.setToolTip(tip)
    return lbl


def steady_number(lbl: QLabel, widest: str) -> QLabel:
    """A number that changes in place (9% → 100%) keeps its width: same-width digits,
    room for the widest value, right-aligned, so nothing beside it moves."""
    def fit():
        lbl.ensurePolished()
        f = lbl.font()
        f.setFeature(QFont.Tag("tnum"), 1)
        lbl.setFont(f)
        text = lbl.text()
        lbl.setMinimumWidth(0)              # (a label's size hint grows to its minimum)
        lbl.setText(widest)                 # its size hint counts the stylesheet's padding too
        lbl.setMinimumWidth(lbl.sizeHint().width() + 2)
        lbl.setText(text)

    measured(lbl, fit)   # (again in the theme's font: see restyled)
    lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return lbl


def steady_text(lbl: QLabel, *words: Callable[[], str]) -> QLabel:
    """A label that swaps between words (My mic / Mic muted) keeps the width of the widest
    of them, so nothing beside it moves. `words` are called, not stored: measured again
    in the theme's font, and in the language showing then."""
    def fit():
        lbl.ensurePolished()
        text = lbl.text()
        lbl.setMinimumWidth(0)              # (a label's size hint grows to its minimum)
        widest = 0
        for word in words:
            lbl.setText(word())             # its size hint counts the stylesheet's padding too
            widest = max(widest, lbl.sizeHint().width())
        lbl.setText(text)
        lbl.setMinimumWidth(widest)

    measured(lbl, fit)
    return lbl


def hint_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setObjectName("hint")
    return lbl


BREAK = "\u200b"   # a place a line may wrap, invisible


def wraps(text: str) -> str:
    """`text` for a word-wrapped label: a very long word may break anywhere, or it
    would be cut off (Qt wraps at spaces only)."""
    return re.sub(r"\S{15,}", lambda m: BREAK.join(m.group()), text)
