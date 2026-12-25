"""A drag goes on for as long as the mouse button is held, and the app with it: what's
dragged can be taken away meanwhile, and its window asked to close."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QPointF, Qt, QTimer
from PySide6.QtGui import QDrag, QMouseEvent, QPixmap
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from shiboken6 import isValid

from engine.capture.appaudio import App
from soundboard.features.apps import approw
from soundboard.features.sounds.overlays import presetedit
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import dragging
from soundboard.ui.kit import pad as padmod
from soundboard.ui.kit.pad import Pad
from tests.apps.test_appspanel import tab as app_tab_fixture


@pytest.fixture
def tab(qapp, monkeypatch):
    yield from app_tab_fixture.__wrapped__(qapp, monkeypatch)


def _pad(monkeypatch):
    monkeypatch.setattr(Pad, "drag_to_reorder", True)
    return Pad(SoundMeta(id="s1", name="Beep", file="beep.wav"), 140)


def _tile(monkeypatch):
    tile = presetedit.SlotButton(SimpleNamespace(slots={}, ov=None), 1)
    tile.sid = "s1"
    monkeypatch.setattr(tile, "grab", lambda: QPixmap(40, 40))
    return tile


def _heading(_monkeypatch):
    return approw.AppCategoryHeading("Games", None)


def pull(widget):
    """Press the widget and move the mouse far enough to drag it."""
    for kind, x in ((QEvent.Type.MouseButtonPress, 10), (QEvent.Type.MouseMove, 60)):
        at = QPointF(x, 10)
        QApplication.sendEvent(widget, QMouseEvent(
            kind, at, at, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))


class HeldDrag(QDrag):
    """A drag held until it's cancelled (offscreen, Qt's own ends at once)."""
    made: list = []
    cancels = 0
    loop = None

    def __init__(self, source):
        super().__init__(source)
        self.made.append(self)

    def exec(self, _action):
        HeldDrag.loop = loop = QEventLoop()
        QTimer.singleShot(3000, loop, loop.quit)
        loop.exec()
        HeldDrag.loop = None
        return Qt.DropAction.IgnoreAction

    @staticmethod
    def cancel():
        HeldDrag.cancels += 1
        if HeldDrag.loop is not None:
            HeldDrag.loop.quit()


@pytest.fixture
def drags(monkeypatch):
    """The drags made."""
    for module in (dragging, padmod, approw, presetedit):
        monkeypatch.setattr(module, "QDrag", HeldDrag)
    monkeypatch.setattr(HeldDrag, "made", [])
    monkeypatch.setattr(HeldDrag, "cancels", 0)
    yield HeldDrag.made
    for drag in HeldDrag.made:
        if isValid(drag):
            drag.deleteLater()


@pytest.mark.parametrize("make", [_pad, _tile, _heading])
def test_what_is_dragged_can_be_deleted_meanwhile(qapp, monkeypatch, drags, make):
    """The QDrag was its widget's child and went with it: Windows' drag then used it, an
    access violation."""
    widget = make(monkeypatch)
    alive = []

    def delete():
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        alive.append((isValid(widget), isValid(drags[0])))
    QTimer.singleShot(50, delete)
    pull(widget)
    assert alive == [(False, True)]
    assert HeldDrag.cancels == 1   # (it ended with its widget)


def test_a_program_that_closes_takes_its_dragged_card_away(tab, drags):
    tab._on_apps([App(1, "firefox.exe"), App(2, "vlc.exe")])
    row = tab.rows["firefox.exe"]
    alive = []

    def closed():
        tab._drop_row(row)
        QCoreApplication.sendPostedEvents(row, QEvent.Type.DeferredDelete)
        alive.append((isValid(row), isValid(drags[0])))
    QTimer.singleShot(50, closed)
    pull(row)
    assert alive == [(False, True)]
    assert HeldDrag.cancels == 1
    assert list(tab.rows) == ["vlc.exe"]


def test_a_window_closes_once_the_drag_is_over(qapp, monkeypatch, drags):
    """Closed during it, Qt told the window that was gone that the button was let go: an
    access violation as the app quit."""
    window = QWidget()
    pad = _pad(monkeypatch)
    QVBoxLayout(window).addWidget(pad)
    window.show()
    during = []
    QTimer.singleShot(50, lambda: during.append((window.close(), window.isVisible())))
    pull(pad)
    assert during == [(False, True)]
    assert HeldDrag.cancels == 1   # (the close ended the drag)
    qapp.processEvents()
    assert not window.isVisible()
    window.show()
    assert window.close()   # nothing holds a later one back
    window.deleteLater()


def test_a_drag_leaves_nothing_behind_on_its_widget(qapp, monkeypatch, drags):
    pad = _pad(monkeypatch)
    for _ in range(2):
        QTimer.singleShot(20, lambda: HeldDrag.loop.quit())
        pull(pad)
        assert drags[-1].source() is pad   # (what a card is dropped on asks for it)
    pad.deleteLater()
    QCoreApplication.sendPostedEvents(pad, QEvent.Type.DeferredDelete)
    assert not isValid(pad) and HeldDrag.cancels == 0
