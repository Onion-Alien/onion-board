"""The Sounds tab's Live controls, folded in under the pads (ui/sounds/livedock.py)."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from soundboard.ui.sounds import presettile
from soundboard.ui.sounds.presettile import PresetTile
from soundboard.ui.voice import art
from test_mainwindow import window  # noqa: F401


def on_tab(dock) -> QPoint:
    """A spot on the header's tab (the card beside it isn't the button)."""
    return QPoint(20, dock.header.height() // 2)


def pump(n=6):
    for _ in range(n):
        QApplication.processEvents()


def shown(w, width=1280):
    w.resize(width, 900)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    pump()
    return w.live_dock


def test_starts_folded_as_one_row(window):  # noqa: F811
    dock = shown(window)
    assert not dock.is_open()
    assert not window.speed_btn.pop.isVisible()   # no room, no Tab stops
    assert dock.height() <= dock.header.height() + 12


def test_header_click_space_and_enter_toggle(window):  # noqa: F811
    dock = shown(window)
    QTest.mouseClick(dock.header, Qt.MouseButton.LeftButton, pos=on_tab(dock))
    pump()
    assert dock.is_open() and window.speed_btn.pop.isVisible()
    dock.header.setFocus()
    QTest.keyClick(dock.header, Qt.Key.Key_Space)
    pump()
    assert not dock.is_open()
    QTest.keyClick(dock.header, Qt.Key.Key_Return)
    pump()
    assert dock.is_open()


def test_player_bar_button_opens_it_from_another_tab(window):  # noqa: F811
    dock = shown(window)
    window.tabs.setCurrentWidget(window.radio_page)
    assert window.tabs.currentWidget() is window.radio_page and not dock.isVisible()
    pump()
    window.speed_btn.click()
    pump()
    assert window.tabs.currentWidget() is window.sounds_page
    assert dock.is_open() and dock.header.hasFocus()
    window.speed_btn.click()   # open on the Sounds tab: folds it
    pump()
    assert not dock.is_open()


def test_folding_keeps_what_plays(window):  # noqa: F811
    dock = shown(window)
    dock.set_open(True)
    pump()
    sp = window.speed_btn
    sp.panel.presets["Bass boosted"].click()
    pump()
    fx = dict(window.engine.sound_fx)
    assert fx.get("bass", 0) > 0
    sp.fx["reverb"].setFocus()
    dock.set_open(False)
    pump()
    assert window.engine.sound_fx == fx   # folding changes nothing you hear
    assert dock.header.hasFocus()   # the focus didn't vanish with the body
    dock.set_open(True)
    pump()
    assert sp.preset_on("Bass boosted") and sp.panel.presets["Bass boosted"].isChecked()


def test_presets_are_picture_tiles_here_only(window):  # noqa: F811
    shown(window)
    tiles = window.speed_btn.panel.presets
    assert all(isinstance(b, PresetTile) for b in tiles.values())
    assert len(tiles) == 6
    # Radio and Apps keep their pop-ups with plain preset buttons
    for other in (window.radio.fx_btn, window.apps.fx_btn):
        assert not other.inline
        assert not any(isinstance(b, PresetTile) for b in other.panel.presets.values())


def test_tile_click_sets_the_preset(window):  # noqa: F811
    dock = shown(window)
    dock.set_open(True)
    pump()
    sp = window.speed_btn
    tile = sp.panel.presets["Nightcore"]
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
    pump()
    assert tile.isChecked() and abs(sp.speed.value() - 1.3) < 1e-6
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton)   # again: off
    pump()
    assert not tile.isChecked() and abs(sp.speed.value() - 1.0) < 1e-6


def test_cards_stack_and_tiles_reflow_when_narrow(window):  # noqa: F811
    from PySide6.QtWidgets import QBoxLayout
    dock = shown(window, 1700)
    dock.set_open(True)
    pump(10)
    sp = window.speed_btn
    assert sp._cols.direction() == QBoxLayout.Direction.LeftToRight
    assert sp.panel._tiles_cols == 6
    window.resize(560, 900)
    pump(10)
    assert sp._cols.direction() == QBoxLayout.Direction.TopToBottom
    assert sp.panel._tiles_cols in (2, 3)
    # nothing wider than the room it has: no part cut off on the right
    assert sp.pop.width() <= dock.view.viewport().width()
    tiles = list(sp.panel.presets.values())
    assert [t.y() for t in tiles] == sorted(t.y() for t in tiles)   # in their order


def test_missing_picture_still_a_working_button(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(art, "_image", lambda key: None)
    t = PresetTile("Underwater", "Underwater")
    t.resize(150, t.height_for(150))
    t.grab()   # paints the stand-in, no error
    hits = []
    t.clicked.connect(lambda on: hits.append(on))
    QTest.mouseClick(t, Qt.MouseButton.LeftButton)
    assert hits == [True]


def test_every_preset_has_its_picture():
    from soundboard.audio import liveknobs
    for name in liveknobs.PRESETS:
        assert art.exists(presettile.art_key(name)), name


def test_edit_sound_keeps_plain_preset_buttons():
    from soundboard.ui.sounds.soundpanel import SoundPanel
    from soundboard.ui.sounds.speedpitch import PITCH, SPEED, VOLUME, VOLUME_QUICK
    p = SoundPanel(SPEED, PITCH, VOLUME, VOLUME_QUICK)
    assert all(type(b) is QPushButton for b in p.presets.values())


def test_player_bar_click_leaves_no_focus_ring(window):  # noqa: F811
    dock = shown(window)
    sp = window.speed_btn
    QTest.mouseClick(sp, Qt.MouseButton.LeftButton)
    pump()
    assert dock.is_open() and dock.header.hasFocus()
    assert not dock.header._ring   # a click: no red edge round the header
    QTest.mouseClick(dock.header, Qt.MouseButton.LeftButton, pos=on_tab(dock))
    pump()
    assert not dock.is_open() and not dock.header._ring
    sp.setFocus()
    QTest.keyClick(sp, Qt.Key.Key_Space)
    pump()
    assert dock.is_open() and dock.header.hasFocus() and dock.header._ring   # keys: shown


def test_open_in_a_short_window_scrolls_not_mini_player(window):  # noqa: F811
    """Open in a window the pads fit, the body squeezes and scrolls: its height asked
    for once (as a fixed one) became the window's minimum and forced the mini player."""
    dock = shown(window)
    dock.set_open(True)
    pump()
    for size in ((1247, 700), (1000, 600), (520, 480)):
        window.resize(*size)
        pump(14)
        assert not window.fitctl.is_mini(), size
        assert dock.view.isVisible() and dock.view.height() >= 100, size
    window.resize(1280, 1000)   # room again: as tall as it asks for
    pump(14)
    assert dock.view.height() > 300


def test_open_it_floats_over_the_pads_and_moves_nothing(window):  # noqa: F811
    """Open, the Live controls are a panel over the pads, no wider than PANEL_W, right
    above the player card that holds their header: the pads keep their place and size."""
    from PySide6.QtCore import QPoint
    from soundboard.ui.sounds.livedock import PANEL_W
    dock = shown(window, 1280)
    pads = window._pad_scroll
    before = pads.geometry()
    dock.set_open(True)
    pump()
    panel = dock.panel
    assert panel.isVisible() and panel.width() <= PANEL_W
    assert pads.geometry() == before
    assert window.transport.isAncestorOf(dock.header)   # the card's top line
    bottom = panel.mapTo(window, QPoint(0, panel.height())).y()
    assert bottom <= window.transport.mapTo(window, QPoint(0, 0)).y()
    assert panel.mapTo(window, QPoint(0, 0)).y() >= pads.mapTo(window, QPoint(0, 0)).y()
    window.tabs.setCurrentWidget(window.radio_page)   # another tab: neither shows
    pump()
    assert not panel.isVisible() and not dock.isVisible()


def test_no_scroll_bar_at_common_laptop_sizes(window):  # noqa: F811
    """At 1366x768, 1280x720 and 1000x760 everything fits without a scroll bar (one
    turned up for the last few pixels); only a window too small for it scrolls."""
    dock = shown(window)
    dock.set_open(True)
    for size in ((1366, 768), (1280, 720), (1000, 760)):
        window.resize(*size)
        pump(14)
        assert dock.view.verticalScrollBar().maximum() == 0, size


def test_click_outside_folds_it_inside_keeps_it(window):  # noqa: F811
    dock = shown(window)
    dock.set_open(True)
    pump()
    sp = window.speed_btn
    QTest.mouseClick(sp.fx["reverb"], Qt.MouseButton.LeftButton)   # in the panel
    pump()
    assert dock.is_open()
    QTest.mouseClick(window.sounds_toolbar, Qt.MouseButton.RightButton)   # not a left
    pump()
    assert dock.is_open()
    QTest.mouseClick(window.sounds_toolbar, Qt.MouseButton.LeftButton)   # outside it
    pump()
    assert not dock.is_open() and not sp.pop.isVisible()
    QTest.mouseClick(dock.header, Qt.MouseButton.LeftButton, pos=on_tab(dock))   # still opens
    pump()
    assert dock.is_open()
    window.speed_btn.click()   # and the player bar's button still folds it
    pump()
    assert not dock.is_open()


def test_header_is_a_tab_on_the_card(window):  # noqa: F811
    """The header is a folder tab as wide as its words: a click on the card beside it
    opens nothing, and the card's top right shows the window behind it."""
    w = window
    w.resize(1400, 760)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    pump()
    dock = w.live_dock
    head = dock.header
    tab = head.tab_width()
    assert 0 < tab < head.width() // 2
    QTest.mouseClick(head, Qt.MouseButton.LeftButton, pos=QPoint(tab + 40, head.height() // 2))
    pump()
    assert not dock.is_open()
    assert w._tab_cut.cut_path() is not None
    head.sub.setText("A much longer pad name")
    pump()
    assert head.tab_width() > tab   # it grows with what it says
    w.tabs.setCurrentIndex(w.tabs.indexOf(w.sounds_page) + 1)
    pump()
    if not head.isVisible():   # no header on the other tabs: the card as it was
        assert w._tab_cut.cut_path() is None


def test_tab_cut_skips_repaints_inside_the_card(window):  # noqa: F811
    """The tab's cut lies over the whole player card: a repaint inside the card (the
    seek bar and the time moving while a sound plays) leaves it out; one on the card's
    edge, a corner or the cut paints it. Its paths follow the header."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QRegion
    w = window
    shown(w, 1400)
    cut = w._tab_cut
    path = cut.cut_path()
    assert path is not None
    r = cut.rect()
    assert r.height() > 40 and r.width() > 200
    inside = QRegion(QRect(30, r.height() - 20, 60, 6))   # (low on the left: the seek row)
    assert not inside.intersects(path.boundingRect().toAlignedRect())
    assert not cut._draws_in(inside, path)
    assert cut._draws_in(QRegion(QRect(0, r.height() // 2, 3, 3)), path)   # the left edge
    assert cut._draws_in(QRegion(QRect(r.width() - 6, r.height() - 6, 6, 6)), path)
    at = path.boundingRect().center().toPoint()
    assert cut._draws_in(QRegion(QRect(at.x(), at.y(), 2, 2)), path)
    left = path.boundingRect().left()
    w.live_dock.header.sub.setText("A much longer pad name than before")
    pump()
    assert cut.cut_path() is not None and cut.cut_path().boundingRect().left() > left


def test_now_playing_pill_follows_the_picked_sound(window):  # noqa: F811
    """The tab says what's picked in a pill; nothing picked, no pill. Narrow, the
    name is cut short and "All sounds" stays whole."""
    w = window
    dock = shown(w, 1400)
    head = dock.header
    w._set_np_name("Pick a sound")
    pump()
    assert head.pill.isHidden()
    tab = head.tab_width()
    w._set_np_name("Don Toliver - FWU")
    pump()
    assert not head.pill.isHidden()
    assert "Don Toliver - FWU" in head.pill.toolTip()   # (the pill may cut it short)
    assert head.tab_width() > tab
    w._set_np_name("A really long sound name that never seems to end at all")
    w.resize(520, 900)
    pump()
    assert head.sub.width() >= head.sub.sizeHint().width()
    assert head.tab_width() <= head.width()
