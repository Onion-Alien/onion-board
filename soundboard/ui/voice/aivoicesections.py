"""The AI voices card's sections: one per place the voices come from.

Each source of voices (Onion voices, Computer voices, more later) is a `SourceSection`:
its heading (an icon and the source's name, an action at the far end), one muted line
saying what its voices do, then its own voices and controls under it. They follow each
other down the card, all open: nothing folds away (DESIGN section 9).
"""
from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from soundboard.ui.kit.panel import heading_row, hint_label


class SourceSection(QWidget):
    """One source of voices on the AI voices card: `body` takes its voices and controls."""

    def __init__(self, title: str, icon: str, words: str, end=()):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        row, self.title, _marks = heading_row(title, icon, end=tuple(end))
        v.addLayout(row)
        self.words = hint_label(words)
        v.addWidget(self.words)
        v.addSpacing(8)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        v.addLayout(self.body)
