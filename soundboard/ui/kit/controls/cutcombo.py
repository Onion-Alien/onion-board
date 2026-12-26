"""A dropdown whose choice ends in "…" when the box is too narrow for it, instead of a
letter cut in half (long device names, a narrow Store tab)."""
from __future__ import annotations

from PySide6.QtGui import QPalette
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox, QStylePainter

from engine.playback.devicelist import copy_of

LIST_MAX = 480   # the open list grows to whole names, up to this wide


class CutCombo(QComboBox):
    """Squeezed below its words, the choice ends in "…" (a second device of one name in
    "… #2": without it the two look the same). With ``whole_names`` its tooltip
    is the whole choice and the open list is as wide as the longest one."""

    def __init__(self, *args, whole_names: bool = False, **kw):
        super().__init__(*args, **kw)
        self._whole = whole_names

    def _cut(self, text: str, room: int) -> str:
        fm = self.fontMetrics()
        if fm.horizontalAdvance(text) <= room:
            return text
        name, n = copy_of(text)
        tail = f" #{n}" if n > 1 else ""
        return fm.elidedText(name, Qt.TextElideMode.ElideRight,
                             room - fm.horizontalAdvance(tail)) + tail

    def showPopup(self):
        if self._whole:
            want = self.view().sizeHintForColumn(0) + 32   # (the list's padding, scroll bar)
            self.view().setMinimumWidth(min(max(want, self.width()), LIST_MAX))
        super().showPopup()

    def paintEvent(self, e):
        p = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        if self._whole:
            # here, not on a signal: device lists are filled with the signals blocked
            tip = self.currentText() or self.placeholderText()
            if self.toolTip() != tip:
                self.setToolTip(tip)
        if self.currentIndex() < 0 and self.placeholderText():
            # (what QComboBox does: the hint in the placeholder colour)
            opt.palette.setBrush(QPalette.ColorRole.ButtonText,
                                 opt.palette.brush(QPalette.ColorRole.PlaceholderText))
            opt.currentText = self.placeholderText()
        room = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                           QStyle.SubControl.SC_ComboBoxEditField, self).width()
        if not opt.currentIcon.isNull():
            room -= opt.iconSize.width() + 4   # (the style's gap after the icon)
        opt.currentText = self._cut(opt.currentText, room)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)
