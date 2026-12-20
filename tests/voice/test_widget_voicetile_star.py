"""VoiceTile paints its favourite star directly with zero child QWidgets."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from soundboard.features.voice.presets.voicetiles import VoiceTile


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


def test_voicetile_star_works_from_the_keyboard(qapp, monkeypatch):
    """The star is painted, not a widget, so F on a focused card toggles it, the card's
    right-click menu offers it, and its accessible description says which it is."""
    from PySide6.QtWidgets import QMenu
    tile = VoiceTile("Robot")
    tile.resize(140, 96)
    seen = []
    tile.star.toggled.connect(seen.append)
    assert "add it" in tile.accessibleDescription()

    QTest.keyClick(tile, Qt.Key.Key_F)
    assert tile.star.isChecked() and seen == [True]
    assert not tile.isChecked()   # it doesn't pick the voice
    assert "In your Favorites" in tile.accessibleDescription()
    QTest.keyClick(tile, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert tile.star.isChecked()   # Ctrl+F is left for others

    m = QMenu()
    tile.add_star_action(m)
    [act] = m.actions()
    assert act.text() == "Remove “Robot” from Favorites"
    act.trigger()
    assert not tile.star.isChecked() and seen == [True, False]

    tile.star.hide()   # a card with no star: no key, no menu item, nothing said
    QTest.keyClick(tile, Qt.Key.Key_F)
    assert not tile.star.isChecked() and tile.accessibleDescription() == ""
    m2 = QMenu()
    tile.add_star_action(m2)
    assert m2.actions() == []
