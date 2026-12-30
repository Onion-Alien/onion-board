"""A dropdown whose choice ends in "…" when the box is too narrow for it, instead of a
letter cut in half (long device names, a narrow Store tab)."""
from __future__ import annotations

from PySide6.QtGui import QPalette
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox, QStylePainter

from engine.playback.devicelist import copy_of
from soundboard.ui.kit.plaintext import isolated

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
        if self._whole:
            # here, not on a signal: device lists are filled with the signals blocked
            tip = self.currentText() or self.placeholderText()
            if self.toolTip() != tip:
                self.setToolTip(tip)
        paint_box(self, self._cut)


def paint_box(box: QComboBox, cut=None) -> None:
    """What QComboBox paints, its choice cut by `cut(text, room)`. In a right-to-left app the
    choice, often a name somebody typed, is still read its own way ("Boo!", not "!Boo")."""
    p = QStylePainter(box)
    opt = QStyleOptionComboBox()
    box.initStyleOption(opt)
    p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
    if box.currentIndex() < 0 and box.placeholderText():
        # (what QComboBox does: the hint in the placeholder colour)
        opt.palette.setBrush(QPalette.ColorRole.ButtonText,
                             opt.palette.brush(QPalette.ColorRole.PlaceholderText))
        opt.currentText = box.placeholderText()
    if cut is not None:
        room = box.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                          QStyle.SubControl.SC_ComboBoxEditField, box).width()
        if not opt.currentIcon.isNull():
            room -= opt.iconSize.width() + 4   # (the style's gap after the icon)
        opt.currentText = cut(opt.currentText, room)
    if box.isRightToLeft():
        opt.currentText = isolated(opt.currentText)
    p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)
