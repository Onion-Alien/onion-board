"""App size in Bun's menu (ui/window/appearance/windowsizes.py): each size at the corner the
window has, back to that corner after a size that had to move it."""
import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

import pytest

from soundboard.ui.kit.layout import fit
from soundboard.ui.window.appearance import sizeswap, windowsizes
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


def _once_fitted(window, monkeypatch, w, h, look):  # noqa: F811
    """What `look` says as soon as the window is fitted to its new size: what comes later
    (a queued call) misses the first frame on a real screen."""
    for _ in range(3):
        QApplication.processEvents()
    seen, note = [], type(window.fitctl)._note_side
    with monkeypatch.context() as m:
        m.setattr(window.fitctl, "_note_side",
                  lambda: (seen.append(look()), note(window.fitctl)))
        window.setGeometry(0, 0, w, h)
        QApplication.processEvents()
    return seen[0]


def test_community_share_is_there_with_the_new_size(window, monkeypatch):  # noqa: F811
    """Share a sound moves up to the banner in a wide window: it came a frame late, and
    My submissions jumped aside for it."""
    _open(window, monkeypatch)
    tab = window.store
    monkeypatch.setattr(tab, "reload", lambda *_a, **_k: None)   # (nothing goes online)
    window.tabs.setCurrentWidget(tab)
    for w, h in ((1900, 1000), (800, 600)):
        assert _once_fitted(window, monkeypatch, w, h, lambda: (
            tab.btn_share.isVisible(), tab.cat_pick.isVisible())) == (True, True)


@pytest.fixture
def swap(window, monkeypatch):  # noqa: F811
    """The swap as on a real desktop, noting who's hidden (cloaked) when."""
    said = []
    window.show()
    monkeypatch.setattr(sizeswap.shellicon, "_native", lambda: True)
    monkeypatch.setattr(sizeswap.shellicon, "cloak",
                        lambda _w, on: said.append("window away" if on else "window back"))

    class Still:
        def __init__(self, _hwnd):
            said.append("picture up")

        def close(self):
            said.append("picture gone")
    monkeypatch.setattr(sizeswap.stillwindow, "StillWindow", Still)
    monkeypatch.setattr(sizeswap.stillwindow, "next_frame", lambda: None)
    monkeypatch.setattr(sizeswap.stillwindow, "set_attribute", lambda *_a: None)
    window.aboutctl.sizes.swap.said = said
    return window.aboutctl.sizes.swap


def test_the_size_changes_behind_a_picture_then_both_swap(window, swap, qapp):  # noqa: F811
    swap.run(lambda: swap.said.append("new size"))
    assert swap.said == ["picture up", "window away", "new size"]
    for _ in range(4):
        qapp.processEvents()
    assert swap.said[3:] == ["window back", "picture gone"]
    assert swap._still is None and not swap._late.isActive()


def test_the_window_always_comes_back(window, swap, monkeypatch):  # noqa: F811
    def broken(*_a):
        raise OSError("no")
    with pytest.raises(OSError):
        swap.run(broken)
    assert swap.said[-2:] == ["window back", "picture gone"] and swap._still is None
    swap.said.clear()
    swap.run(lambda: None)
    swap.run(lambda: None)   # picked again before the first was done
    assert swap.said == ["picture up", "window away", "window back", "picture gone",
                         "picture up", "window away"]
    swap._late.timeout.emit()   # (the turns never came)
    assert swap.said[-2:] == ["window back", "picture gone"] and swap._still is None
    monkeypatch.setattr(sizeswap.stillwindow, "StillWindow", broken)
    swap.said.clear()
    swap.run(lambda: swap.said.append("new size"))   # no picture: the size all the same
    assert swap.said == ["new size"]


def _windows_says(monkeypatch, cx, cy, flags=0, x=0, message=0x0046, shown=True, iconic=False):
    """The message Windows sends a 1000 x 700 window before it gives it another size."""
    pos = sizeswap._WindowPos(None, None, x, 0, cx, cy, flags)
    msg = wintypes.MSG(None, message, 0, ctypes.addressof(pos))

    class User:
        IsWindowVisible = staticmethod(lambda _h: shown)
        IsIconic = staticmethod(lambda _h: iconic)

        @staticmethod
        def GetWindowRect(_h, out):
            out._obj.right, out._obj.bottom = 1000, 700
            return True
    monkeypatch.setattr(sizeswap, "_user32", lambda: User)
    msg.keep = pos
    return msg


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own messages")
def test_the_title_bar_and_snapping_go_unseen_too(window, swap, qapp, monkeypatch):  # noqa: F811
    """A double-click on the title bar, Maximise and Win+arrows never went through App
    size: the old picture stood over black for 2 to 4 frames."""
    swap._swap()   # (nothing left from the window's own first show)
    swap.said.clear()
    msg = _windows_says(monkeypatch, 1936, 1056)
    window.liveresize.drag(True)   # (held by its title bar)
    swap.coming(ctypes.addressof(msg))
    assert swap.said == ["picture up", "window away"] and not window.liveresize.dragging
    swap.coming(ctypes.addressof(msg))   # (Windows says it more than once)
    assert swap.said == ["picture up", "window away"]
    for _ in range(4):
        qapp.processEvents()
    assert swap.said[2:] == ["window back", "picture gone"] and swap._still is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own messages")
def test_display_change_does_not_wait_for_the_compositor(window, swap, monkeypatch):  # noqa: F811
    from soundboard.win import screenkeep
    swap._swap()
    swap.said.clear()
    monkeypatch.setattr(screenkeep, "changes_within", lambda seconds: 1)
    msg = _windows_says(monkeypatch, 1936, 1056)
    window.liveresize.drag(True)
    swap.coming(ctypes.addressof(msg))
    assert not window.liveresize.dragging
    assert not swap.said and not swap._late.isActive()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own messages")
def test_other_changes_need_no_picture(window, swap, monkeypatch):  # noqa: F811
    swap._swap()
    swap.said.clear()
    for case in (dict(cx=1010, cy=705), dict(cx=1936, cy=1056, flags=1),   # small, a move
                 dict(cx=1936, cy=1056, flags=0x80), dict(cx=160, cy=28, x=-32000),   # away
                 dict(cx=1936, cy=1056, iconic=True), dict(cx=1936, cy=1056, shown=False),
                 dict(cx=1936, cy=1056, message=0x0047)):
        msg = _windows_says(monkeypatch, **case)
        swap.coming(ctypes.addressof(msg))
        assert swap.said == [], case
    window.liveresize.sized = True   # an edge dragged fast: livesize.py's own picture
    msg = _windows_says(monkeypatch, 1936, 1056)
    swap.coming(ctypes.addressof(msg))
    assert swap.said == []
