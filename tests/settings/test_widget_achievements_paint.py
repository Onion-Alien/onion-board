"""Achievement Tiles paint their badge and labels directly with zero child widgets."""
from PySide6.QtWidgets import QWidget

from soundboard.core.community import achievements as ach
from soundboard.features.settings.achievements import Tile, texts


def test_achievement_tile_has_no_child_widgets_and_paints(qapp):
    words = texts()
    a = ach.ALL[0]
    grid = QWidget()   # (its words' fonts and colours come from stand-ins on the grid)
    tile = Tile(a, *words[a.id], grid)
    tile.resize(280, tile.heightForWidth(280))
    assert tile.findChildren(QWidget) == []
    assert tile.title.text()
    assert tile.what.text()
    assert tile.status.text()
    assert tile.title.text() in tile.name
    # Offscreen grab exercises paintEvent end-to-end without error.
    tile.grab()
    assert len(grid.findChildren(QWidget)) == 4   # the tile + one style stand-in pair
    pm = tile.grab()
    assert not pm.isNull() and pm.width() == 280
