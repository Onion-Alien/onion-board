"""VoiceTile paints its favourite star directly with zero child QWidgets."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from soundboard.ui.voice.voicetiles import VoiceTile


def test_voicetile_paints_star_with_no_child_widgets(qapp):
    tile = VoiceTile("Robot")
    tile.resize(140, 96)
    assert tile.findChildren(QWidget) == []
    assert not tile.star.isChecked()

    seen = []
    tile.star.toggled.connect(seen.append)

    # Clicking inside the painted star toggles favourite without selecting the tile.
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile._star_rect().center())
    assert tile.star.isChecked()
    assert seen == [True]
    assert not tile.isChecked()

    # Hiding the star suppresses clicks on that corner and lets the tile click through.
    tile.star.hide()
    assert tile.star.isHidden()
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile._star_rect().center())
    assert tile.star.isChecked()
    assert tile.isChecked()

    # Offscreen grab exercises paintEvent with star shown and hidden.
    tile.star.show()
    pm = tile.grab()
    assert not pm.isNull()
