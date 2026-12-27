"""The labelled rail output controls drive the real mute and setup actions."""
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest

from soundboard.ui.rail.railsizes import BUTTON_W, SHUT_W
from test_mainwindow import window  # noqa: F401


def test_collapsed_output_names_live_and_muted_without_hover(window, qapp, monkeypatch):  # noqa: F811
    monkeypatch.setattr(window.routectl, "_main_name", lambda: "Selected output")
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(False)
    window.routectl.on_mic_toggle(False)   # (mic sent: off says "Only your mic")
    output = window.rail.output
    for on, name in ((True, "On"), (False, "Muted"), (True, "On")):
        window.set_sending(on)
        qapp.processEvents()
        assert output.caption.isVisible()
        assert output.caption.text() in ((name,) if on else (name, "Off"))   # (CI: wide font)
        assert output.switch.isChecked() == on
        assert output.rect().contains(output.caption.geometry())
        assert output.caption.geometry().bottom() < output.switch.geometry().top()
    window.rail.set_open(True)
    qapp.processEvents()
    assert output.caption.isHidden() and output.switch.isHidden()


def test_labelled_output_switch_controls_engine_and_tracks_other_controls(window, qapp,  # noqa: F811
                                                                         monkeypatch):
    # a send device, so muting means something even on a PC (CI) with no cable
    monkeypatch.setattr(window.routectl, "_main_name", lambda: "CABLE Input")
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(True)
    qapp.processEvents()
    output = window.rail.output
    assert window.mode_btn.isHidden() and window.mode_btn not in window.rail.status
    # open: Mute and Stop all, two buttons; the rail's own Live and Stop all are hidden
    assert output.mute.isVisible() and output.stop.isVisible() and window.stop_btn.isHidden()
    assert output.switch.isHidden() and output.title.isHidden()
    assert output.isVisible() and window.btn_air.isHidden() and window.pill.isHidden()
    output.mute.setFocus(Qt.TabFocusReason)
    QTest.keyClick(output.mute, Qt.Key_Space)
    assert not window.engine.sending and not window.btn_air.isChecked()
    # checked = live, like the switch: muted is unchecked, and named so
    assert not output.mute.isChecked() and output.mute.accessibleName() == "Only your mic"
    # off: your plain mic still goes (no voice changer), only the sounds are cut
    assert "only your mic" in output.mute.accessibleDescription()
    QTest.keyClick(output.mute, Qt.Key_Tab)
    assert output.stop.hasFocus()
    QTest.keyClick(output.stop, Qt.Key_Tab)
    assert output.setup.hasFocus()
    window.btn_air.setChecked(True)
    assert output.mute.isChecked() and window.engine.sending
    assert output.mute.accessibleName() == "On"
    for _ in range(8):
        output.mute.click()
    assert output.mute.isChecked() and window.engine.sending
    output.setup.setFocus(Qt.TabFocusReason)
    QTest.keyClick(output.setup, Qt.Key_Space)
    assert window.tabs.currentWidget() is window.setup_page
    window.rail.set_open(False)
    assert output.isVisible() and window.btn_air.isHidden()
    assert output.title.isHidden() and not output.setup.isVisible() and output.pair.isHidden()
    assert window.stop_btn.isVisible() and output.switch.isVisible()
    output.switch.click()
    window.rail.set_open(True)
    assert not output.mute.isChecked() and not window.engine.sending
    # muted still wears red (the style follows "not checked" now), live doesn't
    qapp.processEvents()
    muted = output.mute.grab().toImage().pixelColor(4, output.mute.height() // 2)
    window.btn_air.setChecked(True)
    qapp.processEvents()
    live = output.mute.grab().toImage().pixelColor(4, output.mute.height() // 2)
    assert muted.red() - muted.blue() > live.red() - live.blue() + 20, (muted.name(), live.name())


def _ink_box(img, rect, bg=None, tol=90):
    """The bounding box of everything in `rect` that isn't the card's background (or
    the colour at `bg`, by more than `tol`)."""
    bg = QColor(img.pixel(*(bg or (1, img.height() // 2))))
    xs, ys = [], []
    for y in range(rect.top(), rect.bottom() + 1):
        for x in range(rect.left(), rect.right() + 1):
            c = QColor(img.pixel(x, y))
            if sum(abs(a - b) for a, b in zip(c.getRgb()[:3], bg.getRgb()[:3])) > tol:
                xs.append(x)
                ys.append(y)
    return QRect(QPoint(min(xs), min(ys)), QPoint(max(xs), max(ys)))


@pytest.mark.parametrize("theme_name", ["Dark", "Light"])
@pytest.mark.parametrize("direction", [Qt.LeftToRight, Qt.RightToLeft])
def test_collapsed_output_has_equal_visible_vertical_gaps(window, qapp, theme_name,  # noqa: F811
                                                         direction):
    from soundboard.ui.kit.appearance import theme

    theme.apply(qapp, theme_name)
    window.setLayoutDirection(direction)
    window.resize(1180, 720)
    window.show()
    rail = window.rail
    for _ in range(2):
        rail.set_open(False)
        qapp.processEvents()
        img = rail.grab().toImage()
        widgets = (rail.output.caption, rail.output.switch, window.stop_btn)
        caption, switch, stop = [_ink_box(img, QRect(w.mapTo(rail, QPoint()), w.size()))
                                 for w in widgets]
        above = switch.top() - caption.bottom() - 1
        below = stop.top() - switch.bottom() - 1
        assert 4 <= above <= below
        assert below >= 16
        rail.set_open(True)
        qapp.processEvents()
        _assert_pair(rail.output)
        if direction == Qt.LeftToRight:
            _assert_keylines(rail.output)


def _assert_pair(output):
    """Open: Mute and Stop all, the same size on the rail's own edges: one over the other
    with their icons and words lined up, or side by side in a short window with each
    icon and its words ("On", "Stop all") in its button's middle."""
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    mute, stop = sorted((output.mute, output.stop), key=lambda b: b.mapTo(output, QPoint()).x())
    left, right = mute.mapTo(output, QPoint()), stop.mapTo(output, QPoint())
    assert mute.width() == stop.width() and mute.height() == stop.height()
    stacked = bool(mute.property("stacked"))
    near, far = left.x(), output.width() - right.x() - stop.width()
    gap = (abs(right.y() - left.y()) - mute.height() if stacked
           else right.x() - left.x() - mute.width())
    assert near == far and 4 <= gap <= 10
    # (from the window: the card is see-through)
    win = output.window()
    img = win.grab(QRect(output.mapTo(win, QPoint()), output.size())).toImage()
    for b in (mute, stop):
        at = b.mapTo(output, QPoint())
        ink = _ink_box(img, QRect(at.x() + 4, at.y() + 4, b.width() - 8, b.height() - 8),
                       (at.x() + 3, at.y() + b.height() // 2), 40)   # (the button's fill)
        box = QRect(at, b.size())
        # (to 4 px: Mute's space after its icon, the icons' own air)
        if not stacked:
            assert abs(ink.center().x() - box.center().x()) <= 4.5, b.text()
        assert abs(ink.center().y() - box.center().y()) <= 1.5


def _assert_keylines(output, setup=True):
    """Every icon is centred on its label's first-line cap height
    (docs/DESIGN.md *Icon and text alignment*)."""
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()   # (a rescale: the rail gives the card its new height)
    img = output.grab().toImage()
    pairs = []
    if setup:
        # the strip's line: its ink centred in the card (to the odd pixel), its icon and
        # chevron on its cap height
        icon = output.status_icon
        y = icon.mapTo(output, QPoint()).y()
        ink = _ink_box(img, QRect(0, y, output.width(), icon.height()), (2, y + 2))
        assert abs(ink.left() - (output.width() - 1 - ink.right())) <= 1
        pairs += [(output.status_icon, output.status_text), (output.arrow, output.status_text)]
    for icon, label in pairs:
        glyph = _ink_box(img, QRect(icon.mapTo(output, QPoint()), icon.size()))
        fm = label.fontMetrics()
        cap = (label.mapTo(output, QPoint()).y() + label.contentsMargins().top()
               + fm.ascent() - fm.capHeight() / 2)
        assert abs((glyph.top() + glyph.bottom() + 1) / 2 - cap) <= 1.5, label.text()


def test_output_card_icons_and_words_share_keylines(window, qapp, monkeypatch):  # noqa: F811
    """The card's icons share the tab icons' column, its words one keyline, and a
    long (translated) status wraps without clipping, chevron on its first line."""
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(True)
    window.cfg.route = "device"
    window.cfg.main_device = None   # nothing picked to send to
    monkeypatch.setattr(window.routectl, "_main_name", lambda: None)
    window.statusctl._update_flow()
    qapp.processEvents()
    rail, output = window.rail, window.rail.output
    _assert_keylines(output)
    _assert_pair(output)
    assert rail.rect().contains(output.geometry())
    assert output.status_text.text() == "Not configured" and output.arrow.isVisible()
    output.status_text.setText("Ausgabe nicht verbunden")
    output.adjustSize()
    for _ in range(6):   # (the strip's button sits two layouts deeper: a pass each)
        qapp.processEvents()
    label = output.status_text
    assert label.height() >= 2 * label.fontMetrics().height() - 2   # wrapped...
    assert label.geometry().bottom() <= output.setup.contentsRect().bottom()   # ...not clipped
    _assert_keylines(output)


def test_connected_output_is_only_words_then_a_link_again(window, qapp, monkeypatch):  # noqa: F811
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(True)
    window.cfg.route = "device"
    window.cfg.main_device = None   # nothing picked to send to
    monkeypatch.setattr(window.routectl, "_main_name", lambda: None)
    window.statusctl._update_flow()
    qapp.processEvents()
    output = window.rail.output
    assert output.status_text.text() == "Not configured"
    height = output.height()
    stream = window.engine.main_stream
    try:
        monkeypatch.setattr(window.routectl, "_main_name", lambda: "Selected output")
        window.engine.main_stream = object()
        window.statusctl._update_flow()
        qapp.processEvents()
        assert output.status_text.text() == "Connected"
        # the same line, no chevron, no hover, no click, out of the Tab order (no taller:
        # a big font can wrap "Not configured ›", never "Connected")
        # all good: no strip, the switch says it
        assert not output.strip.isVisible() and output.arrow.isHidden()
        assert output.height() < height and output.setup.focusPolicy() == Qt.NoFocus
        assert output.setup.property("action") is False
        window.tabs.setCurrentWidget(window.sounds_page)
        output.setup.click()
        assert window.tabs.currentWidget() is window.sounds_page
        _assert_keylines(output, setup=False)
        window.rail.set_open(False)
        assert window.pill.isHidden() and not window.rail.toggle.property("dot")
        assert output.dot.isVisible() and output.dot.ok   # green: working
        window.engine.main_stream = None
        window.statusctl._update_flow()
        qapp.processEvents()
        # shut: the dot is on the On Air icon (the arrow has none); clicking the icon
        # or its words goes nowhere
        assert output.dot.isVisible() and not output.dot.ok
        assert not window.rail.toggle.property("dot")
        mark = output.mark.geometry()
        assert output.dot.geometry().intersects(mark.adjusted(-4, -4, 4, 4))
        window.tabs.setCurrentWidget(window.sounds_page)
        for w in (output.mark, output.caption, output.title):
            QTest.mouseClick(w, Qt.LeftButton)
        assert window.tabs.currentWidget() is window.sounds_page
        assert output.mark.cursor().shape() == Qt.ArrowCursor and not output.mark.toolTip()
        window.tabs.setCurrentWidget(window.sounds_page)   # (Setup is wider: it can shut the rail)
        window.rail.set_open(True)
        qapp.processEvents()
        # the full card: its warning line says it, no dot (CI's wider fonts can keep
        # the small card even fully open: the dot stays then)
        assert output.dot.isVisible() == (not output.property("expanded"))
        assert output.status_text.text() == "Not configured" and output.arrow.isVisible()
        assert output.setup.property("action") is True
        assert output.setup.focusPolicy() == Qt.TabFocus and output.height() == height
    finally:
        window.engine.main_stream = stream


@pytest.mark.parametrize("direction", [Qt.LeftToRight, Qt.RightToLeft])
def test_bottom_controls_follow_tab_column_during_drag(window, qapp, direction):  # noqa: F811
    window.setLayoutDirection(direction)
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(False)
    edges = set()
    for width in (70, 115, 90, SHUT_W):   # short of halfway: shut
        window.rail.drag_width(width)
        qapp.processEvents()
        rail = window.rail
        tab = rail.buttons[0]
        center = tab.mapTo(rail, QPoint()).x() + tab.width() / 2
        for widget in (rail.output.mark, rail.output.switch, window.stop_btn, rail.toggle):
            actual = widget.mapTo(rail, QPoint()).x() + widget.width() / 2
            assert abs(actual - center) <= 1
        assert window.stop_btn.width() == tab.width() == BUTTON_W
        # short of the open layout: one column, where it was, no names yet
        at = tab.mapTo(rail, QPoint()).x()
        edges.add(rail.width() - at - tab.width() if direction == Qt.RightToLeft else at)
        assert len(edges) == 1
        assert not tab.text().strip()
    window.rail.finish_resize()


@pytest.mark.parametrize("direction", [Qt.LeftToRight, Qt.RightToLeft])
def test_output_block_stays_inside_rail_at_normal_and_narrow_sizes(window, qapp, direction):  # noqa: F811
    window.setLayoutDirection(direction)
    window.show()
    window.rail.set_open(True)
    for width, height in [(1180, 720), (800, 600), (440, 600), (1180, 720)]:
        window.resize(width, height)
        qapp.processEvents()
        output = window.rail.output
        if output.isVisible():
            assert window.rail.rect().contains(output.geometry())
            for widget in (output.mark, output.caption, output.switch, output.mute, output.stop,
                           output.status_text, output.setup):
                if not widget.isVisible():
                    continue
                pos = widget.mapTo(output, QPoint())
                assert pos.x() >= 0 and pos.y() >= 0
                assert pos.x() + widget.width() <= output.width()
                assert pos.y() + widget.height() <= output.height()


def test_picked_but_failing_says_not_working(window, qapp, monkeypatch):  # noqa: F811
    """A cable (or device) is picked but won't open: "Not working", never the
    "Not configured" of nothing picked."""
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(True)
    window.cfg.route = "device"
    window.cfg.main_device = "Speakers (fake)"
    stream = window.engine.main_stream
    try:
        window.engine.main_stream = None
        window.statusctl._update_flow()
        qapp.processEvents()
        output = window.rail.output
        assert output.status_text.text() == "Not working" and output.arrow.isVisible()
        assert "Speakers (fake)" in output.status_text.toolTip()
    finally:
        window.engine.main_stream = stream


def test_full_card_only_when_every_line_fits(window, qapp):  # noqa: F811
    """Dragging the rail open, the small card stays until the rail snaps fully open:
    never a squeezed in-between card."""
    from soundboard.ui.rail.sidebar import OPEN_W, SHUT_W, SNAP_W
    window.resize(1180, 720)
    window.show()
    window.cfg.route, window.cfg.main_device = "device", None
    window.statusctl._update_flow()
    window.set_sending(False)
    rail = window.rail
    rail.set_open(True)
    qapp.processEvents()
    try:
        for width in range(SHUT_W, OPEN_W, 3):
            rail.drag_width(width)
            qapp.processEvents()
            out = rail.output
            # the small card in the shut column, then (snapped fully open) the full one
            assert out.pair.isVisible() == (width >= SNAP_W), width
            if out.pair.isVisible():
                assert rail.width() == OPEN_W
                assert not out.mute.geometry().intersects(out.stop.geometry()), width
    finally:
        rail.finish_resize()


def test_muted_rail_says_only_your_mic_while_the_plain_voice_still_goes(window, qapp,  # noqa: F811
                                                                       monkeypatch):
    """Off with your mic sent and no voice changer, others still hear your plain voice
    (engine.mic_only): the rail says so instead of "Muted", and follows the mic switch."""
    monkeypatch.setattr(window.routectl, "_main_name", lambda: "CABLE Input")
    window.resize(1180, 720)
    window.show()
    output = window.rail.output
    window.routectl.on_mic_toggle(True)
    window.set_sending(False)
    qapp.processEvents()
    assert window.engine.mic_only()
    for opened in (False, True):
        window.rail.set_open(opened)
        qapp.processEvents()
        assert output.caption.text() == "Mic"   # (all that fits; the rest in the tip)
        assert output.switch.accessibleName() == "Only your mic"
        assert output.mute.accessibleName() == "Only your mic"
    # mic not sent: nothing goes out, so "Muted", without touching the switch
    window.routectl.on_mic_toggle(False)
    qapp.processEvents()
    assert not window.engine.mic_only()
    assert output.mute.accessibleName() == "Muted" and output.caption.text() in ("Muted", "Off")
    window.routectl.on_mic_toggle(True)
    qapp.processEvents()
    assert output.mute.accessibleName() == "Only your mic"
    window.set_sending(True)
    qapp.processEvents()
    assert output.mute.accessibleName() == "On" and output.caption.text() == "On"


def test_card_lines_sit_in_their_group_panels(window, qapp):  # noqa: F811
    """Voice and Connection: each its own panel with its name over its lines, the other
    lines in one more panel, untitled; a panel with no lines hidden. The small card
    (rail shut) keeps every line's icon in its group's box, no names."""
    from soundboard.ui.rail.onaircard import Line
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    card = window.rail.output
    clean = Line("mic", "Clean mic", "ok", page="voice:clean", group="voice")
    fx = Line("voice", "Voice changer", "ok", page="voice:fx", group="voice")
    tor = Line("tor", "Through Tor", "ok", page="privacy", group="connection")
    lite = Line("leaf", "Lite mode", page="general")
    card.set_lines([lite, tor, clean, fx])
    window.rail.refresh_output()
    qapp.processEvents()
    voice, conn, rest = (card.panels[k] for k in ("voice", "connection", ""))
    assert voice.lines == [card.net[2], card.net[3]] and conn.lines == [card.net[1]]
    assert rest.lines == [card.net[0]]
    assert voice.title.isVisible() and conn.title.isVisible() and not rest.title.isVisible()
    # in order, each panel below the last, the title over its lines
    ys = [p.geometry().top() for p in (voice, conn, rest)]
    assert ys == sorted(ys) and voice.geometry().bottom() < conn.geometry().top()
    assert voice.title.geometry().bottom() <= card.net[2].geometry().top()
    # a click on a line still opens its page
    pages = []
    card.lineClicked.connect(pages.append)
    QTest.mouseClick(card.net[1], Qt.MouseButton.LeftButton)
    assert pages == ["privacy"]
    card.set_lines([clean])
    window.rail.refresh_output()
    qapp.processEvents()
    assert voice.isVisible() and not conn.isVisible() and not rest.isVisible()
    window.rail.set_open(False)
    qapp.processEvents()
    assert not voice.title.isVisible() and card.net[0].isVisible()
    # shut, the group's icons still sit in its box (the card's width)
    assert voice.isVisible() and card.net[0].parentWidget() is voice
    assert voice.width() == card.width()


def test_card_line_hover_fill_has_room_in_its_panel(window, qapp):  # noqa: F811
    """A group's first line (its hover fill) sat right under the group's name and 4 px
    from the panel's edges: a gap under the name and the card's padding round it."""
    from soundboard.ui.rail.onaircard import Line
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    card = window.rail.output
    card.set_lines([Line("mic", "Clean mic", "ok", group="voice")])
    window.rail.refresh_output()
    qapp.processEvents()
    panel, line = card.panels["voice"], card.net[0]
    title = panel.title
    words = (title.geometry().top() + title.contentsMargins().top()
             + title.fontMetrics().height())
    assert line.geometry().top() - words >= card._px(6)
    assert line.geometry().left() >= card._px(8)
    assert panel.width() - line.geometry().right() - 1 >= card._px(8)
    assert panel.height() - line.geometry().bottom() - 1 >= card._px(8)


def test_card_line_words_are_centred_on_their_icon(window, qapp, monkeypatch):  # noqa: F811
    """A line's lowercase letters sit level with its icon (centred on the cap height, the
    words looked a pixel or two low)."""
    from soundboard.ui.rail.onaircard import Line
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    card = window.rail.output
    card.set_lines([Line("mic", "Clean mic", "ok", group="voice")])
    window.rail.refresh_output()
    qapp.processEvents()
    line = card.net[0]
    # from the font's numbers: CI has no fonts to draw with, its letters are blank boxes
    fm = line.label.fontMetrics()
    baseline = line.label.geometry().top() + line.label.contentsMargins().top() + fm.ascent()
    letters = baseline - fm.xHeight() / 2
    size = line.glyph.width()
    icon = line.glyph.geometry().top() + line.glyph.contentsMargins().top() + size / 2
    assert abs(letters - icon) <= 0.5
    # (no fonts: their x-height is their cap height, so that alone can't tell)
    pins = []
    pin = card._pin
    monkeypatch.setattr(card, "_pin", lambda g, *a, **k: (pins.append((g, k.get("mid"))),
                                                          pin(g, *a, **k)))
    card._pin_all()
    assert (line.glyph, "x") in pins


def test_card_lines_start_in_one_place_whatever_else_is_on(window, qapp):  # noqa: F811
    """Open, the lines are left-aligned: their icons in one column with their panels'
    names over them, and their words on one keyline, the same with a short line alone or
    beside a long one (centred, the short ones moved over whenever a long line came on)."""
    from soundboard.ui.rail.onaircard import Line
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    card = window.rail.output
    clean = Line("mic", "Clean mic", "ok", group="voice")
    places = set()
    for others in ([], [Line("phone", "Remote control on", group="connection")],
                   [Line("offline", "Offline", group="connection")]):
        card.set_lines([clean, *others])
        window.rail.refresh_output()
        qapp.processEvents()
        assert card._scale == 1.0   # (nothing made the card shrink to fit)
        for n in card.net[:1 + len(others)]:
            places.add((n.glyph.mapTo(card, QPoint(0, 0)).x(),
                        n.label.mapTo(card, QPoint(0, 0)).x()))
        for panel in card.panels.values():
            if panel.title.isVisible():
                places.add(("name", panel.title.mapTo(card, QPoint(0, 0)).x()
                            + panel.title.contentsMargins().left()))
    icon_x = {p[0] for p in places if p[0] != "name"} | {p[1] for p in places if p[0] == "name"}
    words_x = {p[1] for p in places if p[0] != "name"}
    assert len(icon_x) == 1 and len(words_x) == 1, places


def test_voice_lines_switch_off_and_back_on_from_the_card(window, qapp, monkeypatch):  # noqa: F811
    """A Voice tab's line: a click switches it off (the line stays, red) and back on as it
    was, without leaving the tab you're on; Remove switches it off and drops the line.
    Add-ons and the rest still open their page."""
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    voice, card = window.voice, window.rail.output

    def line(key):
        for n, ln in zip(card.net, card._lines):
            if ln.page == "voice:" + key:
                return n, ln
        return None, None

    voice.fx.pick("Robot")
    qapp.processEvents()
    window.netctl._net_follow()
    n, ln = line("fx")
    assert ln.tone == "ok" and "turn it off" in ln.full
    before = window.tabs.currentWidget()
    QTest.mouseClick(n, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    n, ln = line("fx")
    assert not voice.fx.btn_power.isChecked()
    assert ln is not None and ln.tone == "error" and "back on" in ln.full   # stays, red
    assert window.tabs.currentWidget() is before                          # no jump
    QTest.mouseClick(n, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert voice.fx.btn_power.isChecked() and voice.fx.preset == "Robot"
    assert line("fx")[1].tone == "ok"
    window.netctl.remove_voice("fx")                 # right-click > Remove
    qapp.processEvents()
    assert not voice.fx.btn_power.isChecked() and line("fx")[1] is None
    assert "fx" not in voice.paused_keys()
    # (Clean mic has no line here: it's a setting, Settings → Audio, not a voice)
    assert line("clean")[1] is None


def test_stop_all_takes_the_voice_lines_off_the_card(window, qapp):  # noqa: F811
    """Stop all turns the voices off and their lines go, not left in red, and so do their
    bars on the Voice tab (not left paused); Voices ON still brings them back, and pausing
    one by hand afterwards keeps its red line again. The bug: the card was redrawn before
    Stop all marked them, so they stayed red (and their bars stayed, with ▶)."""
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    voice, card = window.voice, window.rail.output

    def line(key):
        return next((ln for ln in card._lines if ln.page == "voice:" + key), None)

    voice.fx.pick("Robot")
    qapp.processEvents()
    window.netctl._net_follow()
    assert line("fx").tone == "ok"
    window.stop_btn.click()
    qapp.processEvents()
    assert not voice.fx.btn_power.isChecked() and line("fx") is None
    assert voice.fx.picked.isHidden()                  # its bar too, not paused
    assert "fx" in voice.paused_keys()                 # remembered for Voices ON
    voice.set_voices(True)
    qapp.processEvents()
    window.netctl._net_follow()
    assert voice.fx.btn_power.isChecked() and line("fx").tone == "ok"
    assert not voice.fx.picked.isHidden() and not voice.fx._paused
    window.netctl.toggle_voice("fx")                    # the line clicked: off, red
    qapp.processEvents()
    assert line("fx").tone == "error"
    assert not voice.fx.picked.isHidden() and voice.fx._paused   # its bar stays, paused


@pytest.mark.parametrize("key", ["fx", "ai", "speak"])
def test_voice_line_remove_takes_a_paused_voice_off_the_card_and_its_bar(
        window, qapp, monkeypatch, key):  # noqa: F811
    """Remove on a Voice tab's line, playing or paused (from the line or its bar's
    pause), turns it off and takes it off both the card and the Voice tab's bar, as the
    bar's ✕ does. The bug: a paused language kept its bar, looking on again, and Clean
    mic paused from its bar had no red line and kept its dimmed bar after Remove."""
    from test_voicepanel import _ready
    window.resize(1275, 980)
    window.show()
    window.rail.set_open(True)
    voice = window.voice
    bar_key = {"speak": "lang"}.get(key, key)
    panel = {"fx": voice.fx, "ai": voice.ai, "lang": voice.lang_bar}[bar_key]
    if key == "speak":   # German, read by its own voice (not a real helper in a test)
        _ready(monkeypatch, {"de"})
        monkeypatch.setattr("soundboard.speech.realtime.spoken.heard", lambda: True)
        s = voice.speech
        s.set_modules(voice.modules)
        s.voices_need = ""
        monkeypatch.setattr(s.ctl, "start_live", lambda *a, **k: None)
        monkeypatch.setattr(s.ctl.tts, "voice_for", lambda lang, prefer="": "piper:" + lang)

    def turn_on():
        if key == "fx":
            voice.fx.pick("Robot")
        elif key == "ai":   # (without the add-on's helper)
            voice.ai.b_start.blockSignals(True)
            voice.ai.b_start.setChecked(True)
            voice.ai.b_start.blockSignals(False)
            voice.ai.show_picked_row()
            voice._emit_active()
        else:
            voice.speech.set_language("de")
        window.netctl._net_follow()
        qapp.processEvents()

    def state():
        tone = next((ln.tone for ln in window.rail.output._lines
                     if ln.page == "voice:" + key), None)
        row = ("hidden" if panel.picked.isHidden() else "paused" if panel._paused
               else "on")
        return tone, row

    for pause in ("", "line", "bar"):
        for remove in ("line", "x"):
            turn_on()
            assert state() == ("ok", "on")
            if pause == "line":
                window.netctl.toggle_voice(key)
            elif pause == "bar":
                voice._bar_ctl[bar_key][0].click()
                window.netctl._net_follow()
            qapp.processEvents()
            if pause:   # red on the card, its bar dimmed with ▶
                assert state() == ("error", "paused"), (pause, remove)
            if remove == "line":   # right-click > Remove
                window.netctl.remove_voice(key)
            else:
                voice._bar_ctl[bar_key][1].click()
                window.netctl._net_follow()
            qapp.processEvents()
            assert state() == (None, "hidden"), (pause, remove)
            assert key not in voice.paused_keys() and not voice.is_active()


def test_rail_compact_step_measures_the_buttons_after_their_padding(window, qapp):  # noqa: F811
    """The rail's compact step (a short window) sized its buttons before their padding
    changed, so they kept the other step's height: undone, the window's fit judged the
    rail too short and squeezed the shut On Air card (its boxes over the On switch)."""
    window.resize(1200, 900)
    window.show()
    window.rail.set_open(False)
    qapp.processEvents()
    rail, card = window.rail, window.rail.output
    full = rail.minimumSizeHint().height()
    for tight in (True, False):
        rail.compact(tight)
        measured = (rail.minimumSizeHint().height(), rail.buttons[0].height())
        rail._apply()   # a refresh with nothing changed: the same sizes
        assert measured == (rail.minimumSizeHint().height(), rail.buttons[0].height())
    assert rail.minimumSizeHint().height() == full
    qapp.processEvents()
    assert card.height() >= card.minimumSizeHint().height()
    panels = [p for p in card.panels.values() if p.isVisible()]
    for p in panels:
        assert p.geometry().top() >= card.switch.geometry().bottom()


def test_card_warning_line_has_its_icon_on_the_first_change(window, qapp):  # noqa: F811
    """The card copies the setup pill's icon when the pill's words change, so the pill's
    icon is set before its words: else the first "needs setup" line had no icon."""
    from PySide6.QtGui import QIcon
    window.resize(1180, 720)
    window.show()
    window.rail.set_open(True)
    window.pill.setIcon(QIcon())
    window._pill_long = None
    window.engine.main_stream = None
    window.statusctl._update_flow()
    qapp.processEvents()
    output = window.rail.output
    assert not window.pill.icon().isNull()
    assert not output.status_icon.pixmap().isNull()
    assert output.status_icon.pixmap().toImage() == window.pill.icon().pixmap(16, 16).toImage()


def test_a_new_card_panel_gets_its_room_in_a_short_window(window, qapp):  # noqa: F811
    """The voice changer going on adds the Voice panel to the On Air card. In a short
    window it stayed squashed, its line cut in half, until the window was resized: the
    window only ever looked again for less room, never for more."""
    import time
    w = window
    w.resize(784, 600)
    w.show()
    w.fitctl._refit()
    qapp.processEvents()
    w.hkctl.on_hotkey("__voice__")
    end = time.time() + 1
    while time.time() < end:
        qapp.processEvents()
    panel = w.rail.output.panels["voice"]
    assert panel.isVisible()
    assert panel.height() >= panel.minimumSizeHint().height()
