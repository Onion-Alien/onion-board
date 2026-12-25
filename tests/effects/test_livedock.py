"""The Sounds tab's Live controls, folded in under the pads (features/sounds/livedock.py)."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from soundboard import i18n
from soundboard.features.effects import presettile
from soundboard.features.effects.presettile import PresetTile
from soundboard.ui.kit.visuals import art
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
    from engine.dsp import liveknobs
    for name in liveknobs.PRESETS:
        assert art.exists(presettile.art_key(name)), name


def test_edit_sound_keeps_plain_preset_buttons(qapp):
    from soundboard.features.effects.soundpanel import SoundPanel
    from soundboard.features.effects.speedpitch import PITCH, SPEED, VOLUME, VOLUME_QUICK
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
    for size in ((1247, 700), (1000, 600), (520, 510)):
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
    from soundboard.features.sounds.livedock import PANEL_W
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


@pytest.mark.windows
def test_no_scroll_bar_at_common_laptop_sizes(tmp_path):
    """At 1366x768, 1280x720 and 1000x760 everything fits without a scroll bar (one
    turned up for the last few pixels); only a window too small for it scrolls.
    Measured with Windows' own fonts, as people see it: CI's tests run without them
    (Qt's fallback font is taller), so the check runs in its own process with them."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    fonts = Path(os.environ.get("WINDIR", "")) / "Fonts"
    if not (fonts / "segoeui.ttf").exists():
        pytest.skip("needs Windows' own fonts")
    env = {**os.environ, "QT_QPA_FONTDIR": str(fonts), "OB_LIVEDOCK_FIT": "1"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n0", "-p", "no:cacheprovider",
                        f"--basetemp={tmp_path / 'child'}",   # see uicheck.py
                        f"{__file__}::test_fits_with_windows_fonts"],
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-4000:]


@pytest.mark.skipif(not __import__("os").environ.get("OB_LIVEDOCK_FIT"),
                    reason="run by test_no_scroll_bar_at_common_laptop_sizes")
def test_fits_with_windows_fonts(window):  # noqa: F811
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


def test_header_is_a_pill_on_the_card(window):  # noqa: F811
    """The header is a pill as wide as its words, on the card's left edge: a click on
    the card's top band beside it opens nothing, and the band shows the window."""
    w = window
    w.resize(1400, 760)
    w.show()
    w.tabs.setCurrentWidget(w.sounds_page)
    pump()
    dock = w.live_dock
    head = dock.header
    card = w.transport
    tab = head.tab_width()
    assert tab == head.width() == head.sizeHint().width() < card.width() // 2
    assert head.mapTo(card, QPoint(0, 0)).x() == 0   # in line with the card's edge
    beside = head.mapTo(card, QPoint(tab + 40, head.height() // 2))
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=beside)
    pump()
    assert not dock.is_open()
    assert w._tab_cut.cut_path() is not None and card.property("tabbed")
    head.sub.setText("A much longer pad name")
    pump()
    assert head.tab_width() > tab   # it grows with what it says
    w.tabs.setCurrentIndex(w.tabs.indexOf(w.sounds_page) + 1)
    pump()
    if not head.isVisible():   # no header on the other tabs: no pill for it
        assert len(w._tab_cut.pills()) == (0 if w.playing_row.isHidden() else 1)


def test_tab_cut_skips_repaints_inside_the_card(window):  # noqa: F811
    """The cut lies over the whole player card: a repaint inside the card (the seek
    bar and the time moving while a sound plays) leaves it out; one on the card's
    edge, a corner or the band with the pills paints it. Its paths are made again
    only when the pills change."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QRegion
    w = window
    shown(w, 1400)
    cut = w._tab_cut
    pills = cut.pills()
    assert pills and cut.cut_path() is not None
    r = cut.rect()
    top = int(cut.body_top(pills))
    assert r.height() - top > 40 and r.width() > 200
    inside = QRegion(QRect(30, r.height() - 20, 60, 6))   # (low on the left: the seek row)
    assert not cut._draws_in(inside, pills)
    assert cut._draws_in(QRegion(QRect(0, (top + r.height()) // 2, 3, 3)), pills)   # edge
    assert cut._draws_in(QRegion(QRect(r.width() - 6, r.height() - 6, 6, 6)), pills)
    assert cut._draws_in(QRegion(QRect(r.width() // 2, top // 2, 2, 2)), pills)   # band
    kept = cut.cut_path()
    assert cut.cut_path() is kept   # nothing changed: the same path, not made again
    wide = pills[0].width()
    w.live_dock.header.sub.setText("A much longer pad name than before")
    pump()
    assert cut.pills()[0].width() != wide and cut.cut_path() is not kept


def test_tab_cut_rounds_the_body_corners_and_covers_the_edges(window):  # noqa: F811
    """Under the band the card's body has round top corners: the cut covers the card's
    square background there, and reaches past each side so a scaled screen shows no
    sliver of it down the edge. Inside the body it covers nothing."""
    from PySide6.QtCore import QPointF
    w = window
    shown(w, 1400)
    cut = w._tab_cut
    path = cut.cut_path()
    r = cut.rect()
    top = cut.body_top(cut.pills())
    for x in (0.6, r.width() - 0.6):   # the body's top corners, just inside the card
        assert path.contains(QPointF(x, top + 1))
    for x in (-0.5, r.width() + 0.5):   # past the sides, down the band
        assert path.contains(QPointF(x, top / 2))
    assert not path.contains(QPointF(r.width() / 2, (top + r.height()) / 2))
    assert not path.contains(QPointF(r.width() - 20, top + 20))


def test_now_playing_pill_beside_then_under(window, monkeypatch):  # noqa: F811
    """Now playing is a pill of its own beside Live controls, hugging its chips
    (PILL_PAD round them, words TEXT_PAD in); in a window too narrow for its chips
    on one line beside it, it goes under it. Both pills PILL_GAP apart and above
    the rest of the card."""
    from soundboard.features.sounds.livedock import HEAD_H, PILL_GAP, PILL_PAD, TEXT_PAD
    w = window
    playing = {"s0": (0.5, False), "s1": (0.2, False)}
    monkeypatch.setattr(w.engine, "playing", lambda *a, **k: dict(playing))
    dock = shown(w, 1400)
    head, row, card = dock.header, w.playing_row, w.transport
    w.playctl._queue[:] = ["s1"]
    w.playctl._update_chips(playing, force=True)
    pump()

    def geo(x):
        return x.geometry().translated(x.parentWidget().mapTo(card, QPoint(0, 0)))

    def check(beside: bool):
        hp, rp = geo(head), geo(row)
        pills = w._tab_cut.pills()
        assert len(pills) == 2
        if beside:
            assert rp.top() == hp.top() and rp.left() == hp.right() + 1 + PILL_GAP
        else:
            assert rp.left() == hp.left() == 0 and rp.top() == hp.bottom() + 1 + PILL_GAP
        kids = [c for c in row.children() if c.isWidgetType() and not c.isHidden()]
        assert kids[0].geometry().left() == TEXT_PAD   # "Now playing": a text's room
        chips = kids[1:]
        assert all(c.height() == HEAD_H - 2 * PILL_PAD for c in chips)
        assert min(c.geometry().top() for c in chips) == PILL_PAD
        right = max(c.geometry().right() + 1 for c in chips)
        assert round(pills[1].right() + 0.5) - rp.left() == right + PILL_PAD
        bottom = max(p.bottom() for p in pills)
        assert w._tab_cut.body_top(pills) == bottom + 0.5 + PILL_GAP

    check(beside=True)
    w.resize(640, 900)
    pump()
    check(beside=False)
    w.resize(1400, 900)   # back: beside again (the decision never sticks)
    pump()
    check(beside=True)


def test_long_name_stays_on_now_playings_line(window, monkeypatch):  # noqa: F811
    """One playing sound with a long name: its chip is cut to the room left beside
    "Now playing", at every width. It was cut without counting the pill's padding, so it
    came out a little too long and dropped to a second line, in a pill taller than the
    Live controls one beside it."""
    from soundboard.features.sounds.livedock import HEAD_H
    w = window
    w._meta["s0"].name = "A song with a really long name (official audio) " * 4
    playing = {"s0": (0.5, False)}
    monkeypatch.setattr(w.engine, "playing", lambda *a, **k: dict(playing))
    shown(w, 1400)
    w.playctl._update_chips(playing, force=True)
    for width in (*range(1400, 500, -60), 1400):
        w.resize(width, 900)
        pump()
        assert w.playing_row.height() == HEAD_H, width


def test_escape_folds_it(window):  # noqa: F811
    dock = shown(window)
    dock.set_open(True)
    pump()
    sp = window.speed_btn
    sp.redline.setFocus()
    pump()
    QTest.keyClick(sp.redline, Qt.Key.Key_Escape)
    pump()
    assert not dock.is_open()
    assert dock.header.hasFocus()   # the keyboard's spot back on the header
    QTest.keyClick(dock.header, Qt.Key.Key_Escape)   # folded: Esc does nothing more
    pump()
    assert not dock.is_open()


@pytest.fixture
def german(qapp):
    i18n.set_language("de")   # before the window: all its words German
    yield
    i18n.set_language("en")


def test_save_preset_keeps_its_words_in_german(german, window):  # noqa: F811
    dock = shown(window, 1700)
    dock.set_open(True)
    pump(10)
    sp = window.speed_btn
    assert sp.save_btn.text() == "Als neues Pad speichern"
    # too long beside My presets: the buttons go above it rather than Save preset
    # giving way to a bare + there (measured against the row, not in pixels: CI's
    # fallback font is much wider, so its words may still not fit above)
    assert sp.save_preset_btn.text() == "Vorlage speichern" or not sp._head_wide
    window.resize(1280, 900)
    pump(10)
    assert sp.save_preset_btn.text() == "Vorlage speichern" or not sp._head_wide


def test_tab_cut_has_no_dark_edge_on_a_scaled_screen(window, monkeypatch):  # noqa: F811
    """At 125 % the card can start between two screen pixels (the side rail shut):
    its last pixel then lies just past a picture of the window's background only the
    card's size, and the brush wrapped round to the picture's far side there, a dark
    line down the card's right edge. The picture reaches past every side now."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainter
    from soundboard.ui.kit.appearance import theme

    def window_bg(p, rect, *_a, **_k):   # the picture's first column marked red
        p.fillRect(rect, QColor("#0000ff"))
        p.fillRect(QRectF(rect.x(), rect.y(), 1, rect.height()), QColor("#ff0000"))
    w = window
    shown(w, 1400)
    cut = w._tab_cut
    monkeypatch.setattr(theme, "paint_window_bg", window_bg)
    monkeypatch.setattr(cut, "devicePixelRatioF", lambda: 1.25)
    brush = cut._cut_brush()
    canvas = QImage(int((cut.width() + 2) * 1.25), 20, QImage.Format.Format_ARGB32)
    canvas.setDevicePixelRatio(1.25)
    canvas.fill(QColor("#ffffff"))
    p = QPainter(canvas)
    p.fillRect(QRectF(0, 0, cut.width() + 1, 16), brush)
    p.end()
    for x in (2, cut.width() - 1, cut.width() + 0.4):   # inside, and the half pixel past
        assert canvas.pixelColor(int(x * 1.25), 8) == QColor("#0000ff"), x


def test_on_free_sounds_too_and_opens_over_it(window, monkeypatch):  # noqa: F811
    """Live controls on the Free sounds tab while a sound plays: the header shows,
    and open, the panel floats over that tab, lined up with the player card; back on
    Sounds it's over the pads again."""
    w = window
    monkeypatch.setattr(w.engine, "playing", lambda *a, **k: {"s0": (0.2, False)})
    dock = shown(w)
    w.tabs.setCurrentWidget(w.store)
    w.playctl.select("s0")
    w.tickctl.tick()
    pump()
    assert w.transport.isVisible() and dock.isVisible()
    dock.set_open(True)
    pump()
    assert dock.panel.isVisible() and dock.panel.parentWidget() is w.tabs
    card_x = w.transport.mapTo(w, QPoint(0, 0)).x()
    assert dock.panel.mapTo(w, QPoint(0, 0)).x() == card_x
    w.tabs.setCurrentWidget(w.radio_page)
    pump()
    assert not dock.isVisible() and not dock.panel.isVisible()
    w.tabs.setCurrentWidget(w.sounds_page)
    pump()
    assert dock.panel.parentWidget() is w.sounds_page and dock.panel.isVisible()


def test_play_pause_never_moves_the_bar(window, monkeypatch):  # noqa: F811
    """Each play and pause makes Now playing's chips again: the card kept its pill
    look while they were made, so nothing in it moved, not even for one frame."""
    w = window
    state = {"s0": (0.2, False)}
    monkeypatch.setattr(w.engine, "playing", lambda *a, **k: dict(state))
    monkeypatch.setattr(w.engine, "state", lambda sid: state.get(sid))
    shown(w)
    w.tabs.setCurrentWidget(w.radio_page)   # no Live controls header: Now playing alone
    w.playctl.select("s0")
    w.tickctl.tick()
    pump()
    at = w.btn_pp.mapTo(w, QPoint(0, 0))
    for paused in (True, False, True):
        state["s0"] = (0.2, paused)
        w.playctl._update_chips(dict(state))
        assert w.btn_pp.mapTo(w, QPoint(0, 0)) == at   # (before any event round)
        pump()
        assert w.btn_pp.mapTo(w, QPoint(0, 0)) == at


def test_a_preset_never_changes_the_panels_height(window):  # noqa: F811
    """The first Nightcore made the panel a few px shorter for good: the line under
    Pitch, never written in yet, kept more room than its words take."""
    dock = shown(window)
    dock.set_open(True)
    pump(20)
    tall = dock.panel.geometry()
    note = window.speed_btn.pitch_note
    assert note.isHidden()
    kept = note.sizeHint().height()
    for name, b in window.speed_btn.panel.presets.items():
        for _on in (True, False):
            b.click()
            pump(20)
            assert dock.panel.geometry() == tall, name
            assert note.sizeHint().height() == kept, name
