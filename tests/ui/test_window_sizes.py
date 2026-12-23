"""App size in Bun's menu (ui/window/appearance/windowsizes.py): each size at the corner the
window has, back to that corner after a size that had to move it."""
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from soundboard.ui.kit.layout import fit
from soundboard.ui.window.appearance import windowsizes
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

ROOM = QRect(0, 0, 1920, 1040)


def _open(window, monkeypatch, at=QPoint(100, 90)):  # noqa: F811
    monkeypatch.setattr(fit, "screen_room", lambda *_of: QRect(ROOM))
    monkeypatch.setattr(windowsizes.WindowSizes, "size", lambda self, key: {
        "normal": windowsizes.QSize(1180, 720), **windowsizes.SIZES}[key])
    window.show()
    window.setGeometry(QRect(at, windowsizes.QSize(1000, 700)))
    QApplication.processEvents()
    return window.aboutctl.sizes


def _pick(window, text):  # noqa: F811
    window.aboutctl._fill_about_menu()
    menu = window.aboutctl.size_menu
    next(a for a in menu.actions() if a.text() == text).trigger()
    QApplication.processEvents()


def _ticked(window):  # noqa: F811
    window.aboutctl._fill_about_menu()
    return [a.text() for a in window.aboutctl.size_menu.actions() if a.isChecked()]


def test_every_size_keeps_the_corner_and_is_ticked(window, monkeypatch):  # noqa: F811
    _open(window, monkeypatch)
    assert _ticked(window) == []   # a size of the user's own
    for name, w, h, mini in (("Small size", 800, 600, False), ("Phone size", 390, 760, True),
                             ("Mini size", 380, 260, True), ("Normal size", 1180, 720, False)):
        _pick(window, name)
        assert (window.width(), window.height()) == (w, h), name
        assert window.geometry().topLeft() == QPoint(100, 90), name
        assert window.fitctl.is_mini() == mini, name
        assert _ticked(window) == [name]


def test_full_size_and_back_to_the_same_corner(window, monkeypatch):  # noqa: F811
    _open(window, monkeypatch)
    _pick(window, "Full size")
    assert window.isMaximized() and _ticked(window) == ["Full size"]
    _pick(window, "Small size")
    assert not window.isMaximized()
    assert window.geometry() == QRect(100, 90, 800, 600)


def test_a_size_that_had_to_move_gives_the_corner_back(window, monkeypatch):  # noqa: F811
    corner = QPoint(1400, 700)
    sizes = _open(window, monkeypatch, corner)
    _pick(window, "Mini size")
    assert window.geometry().topLeft() == corner
    _pick(window, "Normal size")
    assert ROOM.contains(window.geometry())   # no room there: moved onto the screen
    assert window.geometry().topLeft() != corner
    _pick(window, "Mini size")
    assert window.geometry().topLeft() == corner
    _pick(window, "Normal size")
    window.move(300, 200)   # moved by the user: that's the corner now
    at = window.geometry().topLeft()
    assert sizes.point() == at
    _pick(window, "Mini size")
    assert window.geometry().topLeft() == at


def test_opening_the_menu_again_keeps_one_size_menu(window):  # noqa: F811
    window.aboutctl._fill_about_menu()
    first = window.aboutctl.size_menu
    window.aboutctl._fill_about_menu()
    assert window.aboutctl.size_menu is first and len(first.actions()) == 5
