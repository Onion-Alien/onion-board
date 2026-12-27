"""A resize stays cheap: the window tries what fits by switching parts back and forth, many
times each step, so a try must not restyle, measure or rebuild what it can't change. These
count the work, never time."""
import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from test_mainwindow import window  # noqa: F401

from soundboard.ui.kit import wheelguard
from soundboard.ui.kit.appearance import restyled
from soundboard.ui.kit.layout.responsive import Fitter
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.ui.rail.railsizes import ROW_H, TIGHT_H
from soundboard.ui.rail.sidebar import SideRail

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)
WIDTHS = (640, 1180, 900, 1700)


@pytest.fixture
def work(window, monkeypatch):  # noqa: F811
    """work(page) -> {width: what one resize to it did}, each coming from the one before."""
    now = {}

    def count(cls, name, key):
        real = getattr(cls, name)

        def counted(self, *a, **k):
            now[key] = now.get(key, 0) + 1
            return real(self, *a, **k)
        monkeypatch.setattr(cls, name, counted)
    count(Fitter, "_over", "checks")
    count(Flow, "_place", "rows")
    count(SideRail, "_apply", "whole rail")
    monkeypatch.setattr(wheelguard.AppStyle, "hooks", [
        *wheelguard.AppStyle.hooks, lambda _w: now.update(restyled=now.get("restyled", 0) + 1)])

    def run(page) -> dict[int, dict[str, int]]:
        w, did = window, {}
        w.tabs.setCurrentWidget(page)
        w.show()
        QApplication.processEvents()
        for _ in range(2):   # (the first round makes and measures things once)
            for width in WIDTHS:
                now.clear()
                w.resize(width, 720)
                did[width] = dict(now)
                QApplication.processEvents()
        return did
    return run


@pytest.mark.parametrize("page", ["sounds_page", "setup_page"])
def test_a_resize_does_little_work(window, work, page):  # noqa: F811
    did = work(getattr(window, page))
    for width, n in did.items():
        assert n["checks"], "the window wasn't fitted: this test no longer tests it"
        assert n["checks"] <= 100, (width, n)
        # the rail's packed buttons and shut look: restyled once at most, however often
        # they're tried (it was 84 to 146 widgets)
        assert n.get("restyled", 0) <= 30, (width, n)
        # shut or opened out once, never back and forth to see that it doesn't fit
        assert n.get("whole rail", 0) <= 1, (width, n)
        # Setup's rows of buttons, not measured again at every try (it was 300 to 370)
        assert n.get("rows", 0) <= 240, (width, n)


def test_held_looks_take_hold_once_and_only_when_changed(window, monkeypatch):  # noqa: F811
    rail = window.rail
    window.show()
    QApplication.processEvents()
    was, polished = rail._compact, []
    monkeypatch.setattr(wheelguard.AppStyle, "hooks", [polished.append])
    with restyled.held():
        for tight in (not was, was, not was, was):
            rail.compact(tight)
        assert not polished
    assert not polished and bool(rail.property("compact")) == was   # (back where it was)
    with restyled.held():
        rail.compact(not was)
        assert not polished
    assert rail.property("compact") == (not was)
    assert sum(w is rail.toggle for w in polished) == 1


@pytest.mark.parametrize("theme", ["Dark", "High Contrast"])
def test_the_rail_is_as_tall_held_as_restyled_at_once(window, theme):  # noqa: F811
    """Held, a row's height is worked out from the tabs' other padding (PAD_LESS): it has
    to match the style sheet's."""
    window.themectl.apply_theme(theme)
    window.resize(1200, 1200)
    window.show()
    QApplication.processEvents()
    rail = window.rail
    rail.buttons[0].setIconSize(QSize(20, 40))   # (a tab taller than the least heights)
    for tight in (True, False, True):
        with restyled.held():
            rail.compact(tight)
            held = rail._button_h
        rail._apply_heights()   # (its style in place now: measured for real)
        assert rail._button_h == held
        assert held > (TIGHT_H if tight else ROW_H)
