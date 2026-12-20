"""The map's cutout must reveal the window, including its gradient."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from soundboard.ui.kit.appearance import theme
from soundboard.sounds.library import Config
from soundboard.features.radio.radio import RadioDirectory
from soundboard.features.radio.radiopanel import RadioTab
from test_radio import FakeEngine, FakeMeter


@pytest.mark.parametrize("name", ["Hacker", "Synthwave", "Carbon", "Slate", "Lilac"])
def test_station_panel_texture_follows_appearance(qapp, app_dir, monkeypatch, name):
    previous = theme.current_name
    monkeypatch.setattr(RadioDirectory, "load_outlines", lambda self: None)
    tab = RadioTab(FakeEngine(), Config(), lambda: None, FakeMeter,
                   directory=RadioDirectory(app_dir / "radio"))
    tab.resize(1180, 720)
    tab.show()
    for child in tab.station_panel.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
        child.hide()
    try:
        for textured in (True, False, True):
            monkeypatch.setattr(theme, "textures_on", textured)
            theme.apply(qapp, name)
            tab.listctl._style_panel()
            qapp.processEvents()
            panel = tab.station_panel
            img = panel.grab().toImage()
            # Sample the surface without child controls covering its pattern.
            dpr = img.devicePixelRatio()
            colours = {img.pixelColor(int(x * dpr), int(y * dpr)).name()
                       for x in range(30, 90) for y in range(30, 90)}
            if textured:
                assert "background-image" in panel.styleSheet()
                assert len(colours) > 1
            else:
                assert "background-image" not in panel.styleSheet()
                assert colours == {theme.T["panel"]}
    finally:
        tab.shutdown()
        tab.close()
        monkeypatch.setattr(theme, "textures_on", False)
        theme.apply(qapp, previous)


@pytest.mark.parametrize("name", ["Dark", "Light", "Mocha"])
@pytest.mark.parametrize("size", [(800, 600), (1180, 720)])
@pytest.mark.parametrize("populated", [False, True])
def test_map_corners_reveal_the_parent_background(
        qapp, app_dir, monkeypatch, name, size, populated):
    previous = theme.current_name
    theme.apply(qapp, name)

    # The theme also styles QWidget#root. Paint the reference colour explicitly
    # so the sea and its parent can never start with the same colour.
    class Background(QWidget):
        def paintEvent(self, event):
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor("#ff00ff"))
            painter.end()

    root = Background()
    root.setObjectName("root")
    root.resize(*size)
    root.show()
    before = root.grab().toImage()
    monkeypatch.setattr(RadioDirectory, "load_outlines", lambda self: None)
    tab = RadioTab(FakeEngine(), Config(),
                   lambda: None, FakeMeter, directory=RadioDirectory(app_dir / "radio"))
    tab.setParent(root)
    tab.setGeometry(root.rect())
    tab._make_flat()
    if populated:
        tab.flat.set_land([[(-180, 84), (180, 84), (180, -58), (-180, -58)]], [])
        tab.flat.set_points([{"id": "a", "la": 50.0, "lo": 10.0, "k": 1}])
    tab.show()
    qapp.processEvents()
    after = root.grab().toImage()
    dpr = after.devicePixelRatio()
    try:
        m = tab.flat
        at = m.mapTo(root, QPoint(0, 0))
        for x, y in [(0, 0), (m.width() - 1, 0),
                     (0, m.height() - 1), (m.width() - 1, m.height() - 1)]:
            x, y = int((at.x() + x) * dpr), int((at.y() + y) * dpr)
            assert before.pixelColor(x, y) == QColor("#ff00ff")
            assert after.pixelColor(x, y) == before.pixelColor(x, y)
        # Keep the interior opaque: only the rounded cutouts reveal the parent.
        x, y = int((at.x() + m.width() // 2) * dpr), int((at.y() + 1) * dpr)
        assert after.pixelColor(x, y) != before.pixelColor(x, y)
        assert after.pixelColor(x, y).alpha() == 255
        assert m._buf.pixelColor(0, 0).alpha() == 0
        assert any(0 < m._buf.pixelColor(x, y).alpha() < 255
                   for x in range(int(12 * dpr)) for y in range(int(12 * dpr)))
    finally:
        tab.shutdown()
        root.close()
        theme.apply(qapp, previous)
