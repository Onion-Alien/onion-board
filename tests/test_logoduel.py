from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit import lite
from soundboard.features.triggers import logoduel
from soundboard.ui.bun.brand.logowidget import LogoWidget


@pytest.fixture
def arena(qapp):
    host = QWidget()
    row = QHBoxLayout(host)
    host.logo = LogoWidget()
    row.addWidget(host.logo)
    tab = QWidget()
    row.addWidget(tab)
    layout = QVBoxLayout(tab)
    other = LogoWidget()
    layout.addWidget(other)
    tab.panel = SimpleNamespace(pages=SimpleNamespace(logo=other))
    duel = logoduel.LogoDuel(tab)
    host.resize(320, 140)
    host.show()
    duel.bind()
    yield host, tab, other, duel
    host.close()
    host.deleteLater()


@pytest.mark.parametrize("source", [0, 1])
def test_either_logo_starts_bounded_exchange_and_other_tabs_wobble(arena, source):
    host, tab, other, duel = arena
    clicked = (host.logo, other)[source]
    QTest.mouseClick(clicked, Qt.MouseButton.RightButton)
    assert duel.overlay is None
    QTest.mouseClick(clicked, Qt.MouseButton.LeftButton)
    overlay = duel.overlay
    assert overlay is not None and overlay.isVisible()
    assert overlay.first == source
    assert clicked.squish == 0
    for _ in range(50):
        QTest.mouseClick(clicked, Qt.MouseButton.LeftButton)
    assert duel.overlay is overlay
    overlay.advance(logoduel.SHOT_S * logoduel.ROUNDS)
    assert not overlay.isVisible() and not overlay.timer.isActive()
    tab.hide()
    QTest.mouseClick(host.logo, Qt.MouseButton.LeftButton)
    assert host.logo.squish == 1
    assert not overlay.timer.isActive()


def test_tab_hide_and_addon_removal_stop_the_duel(arena):
    host, tab, other, duel = arena
    QTest.mouseClick(other, Qt.MouseButton.LeftButton)
    tab.hide()
    assert not duel.overlay.timer.isActive()
    tab.show()
    QTest.mouseClick(host.logo, Qt.MouseButton.LeftButton)
    tab.panel = None
    duel.bind()
    assert not duel.logos
    assert not duel.overlay.isVisible()
    other.setParent(None)
    other.deleteLater()
    duel.bind()


def test_lite_mode_keeps_normal_click(arena, monkeypatch):
    host, tab, other, duel = arena
    monkeypatch.setattr(lite, "on", lambda: True)
    QTest.mouseClick(host.logo, Qt.MouseButton.LeftButton)
    assert duel.overlay is None


def test_lasers_render_in_every_theme_and_follow_resizing(arena):
    host, tab, other, duel = arena
    original = theme.T
    try:
        QTest.mouseClick(host.logo, Qt.MouseButton.LeftButton)
        for palette in theme.THEMES.values():
            theme.T = palette
            for phase in (0.1, 0.3, 0.6, 0.85):
                duel.overlay.elapsed = phase * logoduel.SHOT_S
                assert not host.grab().isNull()
        host.resize(440, 200)
        duel.overlay.advance(0.01)
        assert duel.overlay.geometry() == host.rect()
    finally:
        theme.T = original


def test_hits_wobble_the_target_and_the_clash_hits_both(arena):
    host, tab, other, duel = arena
    QTest.mouseClick(host.logo, Qt.MouseButton.LeftButton)
    overlay = duel.overlay
    overlay.timer.stop()
    host.logo.squish = other.squish = 0
    overlay.advance(logoduel.SHOT_S * logoduel.HIT + 0.01)   # the first shot lands
    assert other.squish == 1 and host.logo.squish == 0
    assert overlay.sparks
    for shot in range(1, logoduel.ROUNDS - 1):   # they take turns
        host.logo.squish = other.squish = 0
        overlay.advance(logoduel.SHOT_S)
        hit = (other, host.logo)[shot % 2]
        assert hit.squish == 1 and (host.logo, other)[shot % 2].squish == 0
    host.logo.squish = other.squish = 0
    overlay.advance(logoduel.SHOT_S)   # the clash in the middle
    assert host.logo.squish == 1 and other.squish == 1
    assert not host.grab().isNull()
    overlay.advance(logoduel.SHOT_S)
    assert not overlay.isVisible() and not overlay.sparks
