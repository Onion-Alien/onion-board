"""The pages that keep their scroll bar's room free, left to right and right to left (where
the bar is on the left): what's on them stays put as the bar comes and goes."""
import pytest
from autoplay_board import board  # noqa: F401
from conftest import process_events
from PySide6.QtCore import QPoint, Qt
from test_mainwindow import window  # noqa: F401
from test_setupwizard import devices, resume, shown_window, wizard  # noqa: F401
from test_store import _sound, fake  # noqa: F401

from soundboard.features.autoplay.model import Autoplay
from soundboard.features.store import storetab
from soundboard.sounds.library import Config

BAR = 10
WIDTHS = pytest.mark.parametrize("width", [440, 920, 1700])
pytestmark = pytest.mark.usefixtures("rtl")


@pytest.fixture(params=[False, True], ids=["ltr", "rtl"])
def rtl(qapp, request):
    was = qapp.layoutDirection()
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if request.param
                            else Qt.LayoutDirection.LeftToRight)
    yield request.param
    qapp.setLayoutDirection(was)


def _sides(w, page):
    """What's free beside `w` in `page`: before it and after it, the way it reads."""
    left = w.mapTo(page, QPoint(0, 0)).x()
    free = left, page.width() - left - w.width()
    return free[::-1] if page.isRightToLeft() else free


def _with_and_without(qapp, bar, resize, measure):
    """`measure` with a page too short for its content, tall enough, and short again."""
    seen = []
    for tall in (False, True, False):
        resize(tall)
        assert process_events(qapp, lambda want=not tall: bar.isVisible() == want)
        process_events(qapp, lambda: False, timeout=0.15)
        seen.append(measure())
    assert seen[0] == seen[1] == seen[2]
    return seen[0]


@WIDTHS
def test_setup(qapp, window, width):  # noqa: F811
    page = window.setup_page
    window.resize(width + 360, 700)
    window.show()
    window.tabs.setCurrentWidget(page)
    body = page.widget().layout().itemAt(1).widget()
    _with_and_without(
        qapp, page.verticalScrollBar(),
        lambda tall: page.setFixedSize(width, 3000 if tall else 300),
        lambda: _sides(body, page))
    # in the page itself (wide words make that wider than what shows): the bar showing
    before, after = _sides(body, page.widget())
    assert abs(after - before - 12) <= 1


@WIDTHS
def test_the_guide(qapp, wizard, width):  # noqa: F811
    """Its pages line up with the steps over them and Next, the bar in the guide's own margin."""
    win, guide = wizard
    guide.show()
    process_events(qapp, lambda: False, timeout=0.15)
    guide.setMinimumSize(0, 0)
    steps = guide.steps_scroll

    def resize(tall):
        win.resize(width, 1600 if tall else 420)
        steps.setFixedHeight(1200 if tall else 200)

    ends = _with_and_without(qapp, steps.verticalScrollBar(), resize,
                             lambda: _sides(steps.widget().currentWidget(), guide))
    assert ends == (_sides(guide.step_bar, guide)[0], _sides(guide.btn_next, guide)[1])


@WIDTHS
def test_autoplay(qapp, board, width):  # noqa: F811
    tab = board.autoplay
    board.resize(width + 360, 700)
    board.show()
    board.tabs.setCurrentWidget(tab)
    card = tab.add(Autoplay("One", simple=False, picks=["Games"], ids=["s2"]), opened=True)
    for name in ("Two", "Three", "Four"):
        tab.add(Autoplay(name), opened=False)
    ends = _with_and_without(
        qapp, tab.area.verticalScrollBar(),
        lambda tall: tab.setFixedSize(width, 3000 if tall else 300), lambda: _sides(card, tab))
    assert ends[1] - ends[0] == BAR + 8
    assert ends == _sides(tab.top, tab)   # the banner over them


@WIDTHS
def test_the_store(qapp, fake, width):  # noqa: F811
    fake.sounds = {f"{i:012x}": _sound(i) for i in range(1, 13)}
    t = storetab.StoreTab(Config(), [].append, lambda d, g: True, lambda: None)
    t.resize(width, 400)
    t.show()
    assert process_events(qapp, lambda: len(t._rows) == 12, timeout=5)
    bar = t.list_area.verticalScrollBar()
    try:
        rows = _with_and_without(
            qapp, bar, lambda tall: t.resize(width, 6000 if tall else 400),
            lambda: [_sides(r, t.list_area) for r in t._rows])
        assert min(before for before, _after in rows) == 0
        assert min(after for _before, after in rows) >= BAR + 8
    finally:
        t.shutdown()
