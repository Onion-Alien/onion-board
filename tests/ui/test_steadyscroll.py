"""Pages that keep their scroll bar's room free (ui/kit/layout/steadyscroll.py)."""
import pytest
from conftest import process_events
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

from soundboard.features.setup.setupbuild import WidthScroll
from soundboard.features.setup.wizard.wizardparts import _StepScroll
from soundboard.ui.kit.layout import fit


def _setup(page):
    area = WidthScroll(lambda: 0)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(page)
    return area


@pytest.mark.parametrize("width", [440, 920, 1700])
@pytest.mark.parametrize("make", [_setup, _StepScroll], ids=["setup", "guide"])
def test_the_scroll_bar_goes_without_moving_the_page(qapp, make, width):
    """Qt widens the page first, then hides the bar: the room it leaves counted one event
    later, and a paint in between drew the page 10 px too wide. Each layout step by itself,
    in Qt's order: the page's width stays after every one."""
    top, page = QWidget(), QWidget()
    top.setProperty(fit.SCROLLS, True)   # (as the guide: it scrolls rather than widens)
    body = QVBoxLayout(page)
    body.setContentsMargins(0, 0, 0, 0)
    area = make(page)
    around = QVBoxLayout(top)
    around.setContentsMargins(0, 0, 0, 0)
    around.addWidget(area)
    card, tall = QFrame(), QFrame()
    card.setFixedHeight(100)
    tall.setFixedHeight(3000)
    tall.hide()
    body.addWidget(card)
    body.addWidget(tall)
    body.addStretch(1)
    top.resize(width, 440)
    top.show()
    bar = area.verticalScrollBar()
    process_events(qapp, lambda: False, timeout=0.1)
    before = card.width()
    assert not bar.isVisible() and width - 40 < before < width
    for opened in (True, False, True, False):
        tall.setVisible(opened)
        for _ in range(4):
            for w in (page, area.viewport(), area, top):
                qapp.sendPostedEvents(w, QEvent.Type.LayoutRequest)
                assert card.width() == before
        assert bar.isVisible() == opened
    top.close()
