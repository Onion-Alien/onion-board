"""The sounds grid staying quick with hundreds of pads: the grid laid out once per
regrid, pictures scaled once per size, the footer worked out once, and typing in the
search box / dragging Pad size not regridding on every step. Work is counted, not
timed, so a slow test runner can't make these flaky."""
import threading
import time

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from soundboard.control.hotkeys import midi
from soundboard.sounds.boards import thumbs
from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit import widgets
from soundboard.ui.kit.padgrid import HINT_H, PAD_GAP
from soundboard.ui.kit.widgets import Pad, PadGrid

from conftest import process_events
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


def make_image(path, w=480, h=300, color="#2040ff"):
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(color))
    assert img.save(str(path))
    return str(path)


def grid_of(n, width=100):
    grid = PadGrid()
    grid.pad_w = width
    grid.resize(8 + 4 * width + 3 * PAD_GAP, 600)   # four a row
    grid.set_pads([Pad(SoundMeta(id=f"s{i}", name=f"Sound {i}", file=""), width)
                   for i in range(n)])
    return grid


def _in_picture(pad, img):
    """The colour of the pad's picture, clear of the words on it."""
    return img.pixelColor(img.width() // 2, img.height() // 2)


# ---------------------------------------------------------------------- the grid

@pytest.mark.parametrize("width", [400, 800, 1180])
def test_an_empty_board_has_a_drop_box_and_a_full_one_a_line(qapp, width):
    """An empty board says where to drop files in a big box; under pads it's one line."""
    grid = grid_of(0)
    grid.resize(width, 600)
    grid.show()
    qapp.processEvents()
    try:
        empty = grid.drop_area()
        bunny = grid.bun.geometry().translated(grid.empty.pos())
        # (the box: its words and, on a board with no sounds, the buttons to a first one)
        instructions = grid.empty_box.geometry().translated(grid.empty.pos())
        assert empty.top() > bunny.bottom()
        assert empty.top() == instructions.top()
        assert empty.height() == instructions.height()
        grid.set_pads([Pad(SoundMeta(id="first", name="First sound", file=""), 100)])
        qapp.processEvents()
        line = grid.drop_area()
        assert line.width() == empty.width() and line.height() == HINT_H < empty.height()
        grid.pads[0].setProperty("filtered", True)
        grid.relayout(force=True)
        assert grid.drop_area() is None
        assert grid.empty_text.text() == grid.NO_MATCH
        grid.set_pads([])
        qapp.processEvents()
        assert grid.drop_area() == empty
    finally:
        grid.close()


@pytest.mark.parametrize("change", ["grow", "shrink", "filter", "add", "reorder"])
def test_resizing_cards_repaints_the_entire_drop_hint(qapp, change):
    """The old dashed box must disappear in the same frame as the cards move."""
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import QRegion

    grid = grid_of(6)
    grid.show()
    qapp.processEvents()
    old = grid.drop_area().toAlignedRect()
    painted = QRegion()

    class Watch(QObject):
        def eventFilter(self, obj, event):
            nonlocal painted
            if event.type() == QEvent.Paint:
                painted |= event.region()
            return False

    watch = Watch()
    grid.installEventFilter(watch)
    try:
        if change == "grow":
            grid.set_pad_width(105)  # four columns become three; both rows get taller
        elif change == "shrink":
            grid.set_pad_width(80)   # all six cards now fit in two shorter rows
        elif change == "filter":
            for pad in grid.pads[3:]:
                pad.setProperty("filtered", True)
            grid.relayout(force=True)
        elif change == "add":
            grid.set_pads(grid.pads + [
                Pad(SoundMeta(id=f"new{i}", name="New sound", file=""), 100)
                for i in range(3)])
        else:
            grid.set_pads(grid.pads[1:] + grid.pads[:1])
        new = grid.drop_area().toAlignedRect()
        qapp.processEvents()
        background = QRegion(old.united(new))
        for pad in grid.pads:
            if not pad.isHidden():
                background -= QRegion(pad.geometry())
        assert (background - painted).isEmpty()
        shown = [p for p in grid.pads if not p.isHidden()]
        assert all(not new.intersects(p.geometry()) for p in shown)
        assert all(not a.geometry().intersects(b.geometry())
                   for i, a in enumerate(shown) for b in shown[i + 1:])
    finally:
        grid.close()


def test_regrid_adds_pads_with_the_layout_switched_off(qapp):
    """Each pad shown into a live grid laid the whole grid out again: clearing a
    search over 600 pads took 85-145 ms. The layout is off until they're all in."""
    grid = grid_of(12)
    for p in grid.pads[3:]:
        p.setProperty("filtered", True)
    grid.relayout(force=True)
    seen = []
    real = grid.grid.addWidget
    grid.grid.addWidget = lambda *a: (seen.append(grid.grid.isEnabled()), real(*a))
    for p in grid.pads:
        p.setProperty("filtered", False)
    grid.relayout(force=True)
    assert len(seen) == 9 and not any(seen)   # the three already in place stay put
    assert grid.grid.isEnabled()
    # ...and laid out once at the end, four a row as before
    for i, p in enumerate(grid.pads):
        assert grid.grid.getItemPosition(grid.grid.indexOf(p))[:2] == (i // 4, i % 4)
        assert not p.isHidden()
    assert grid.pads[5].geometry().topLeft() == grid.pads[1].geometry().topLeft() + \
        grid.pads[4].geometry().topLeft() - grid.pads[0].geometry().topLeft()


def test_a_new_pad_size_with_the_same_columns_only_resizes(qapp):
    """Pad size / a window resize that keeps the columns: the pads stay where they
    are in the grid, only bigger or smaller (no taking out and putting back 600)."""
    grid = grid_of(8)
    added = []
    real = grid.grid.addWidget
    grid.grid.addWidget = lambda *a: (added.append(a), real(*a))
    grid.resize(grid.width() - 8, 600)   # a little narrower: still four a row,
    grid.relayout()                      # stretched to the edge
    assert added == [] and grid.grid.isEnabled()
    a, b, c = grid.pads[0], grid.pads[1], grid.pads[4]
    assert b.geometry().left() == a.geometry().right() + 1 + PAD_GAP
    assert c.geometry().top() == a.geometry().bottom() + 1 + PAD_GAP
    grid.pads[2].setProperty("filtered", True)   # another set shown: the ones after
    grid.relayout(force=True)                    # it move up, the first two stay put
    assert [a[0] for a in added] == grid.pads[3:] and grid.pads[2].isHidden()
    for i, p in enumerate(grid.pads[:2] + grid.pads[3:]):
        assert grid.grid.getItemPosition(grid.grid.indexOf(p))[:2] == (i // 4, i % 4)


def test_a_category_click_shows_and_hides_only_the_pads_it_changes(qapp):
    """Switching category took every pad out of the grid and showed every one shown,
    even the hundreds out of sight. Now only the pads whose filter changed are shown
    or hidden, and only the ones that move are put back."""
    grid = grid_of(12)
    calls = []
    for p in grid.pads:
        p.show = lambda p=p: (calls.append(("show", p)), Pad.show(p))
        p.hide = lambda p=p: (calls.append(("hide", p)), Pad.hide(p))
    for p in grid.pads[8:]:
        p.setProperty("filtered", True)
    grid.relayout(force=True)
    assert calls == [("hide", p) for p in grid.pads[8:]]
    calls.clear()
    grid.pads[8].setProperty("filtered", False)
    grid.relayout(force=True)
    assert calls == [("show", grid.pads[8])]
    # nothing shown: Bun's how-to, then back to the pads where they were
    for p in grid.pads:
        p.setProperty("filtered", True)
    grid.relayout(force=True)
    assert all(p.isHidden() for p in grid.pads) and not grid.empty.isHidden()
    assert grid.grid.indexOf(grid.empty) >= 0 and grid.grid.count() == 1
    for p in grid.pads:
        p.setProperty("filtered", False)
    grid.relayout(force=True)
    assert grid.empty.isHidden() and grid.grid.indexOf(grid.empty) < 0
    assert grid.grid.count() == 12
    for i, p in enumerate(grid.pads):
        assert grid.grid.getItemPosition(grid.grid.indexOf(p))[:2] == (i // 4, i % 4)
        assert not p.isHidden()


def test_filtered_pads_resize_when_they_are_shown_again(qapp):
    grid = grid_of(12)
    hidden = grid.pads[-1]
    hidden.setProperty("filtered", True)
    grid.relayout(force=True)
    old_size = hidden.size()
    grid.set_pad_width(140)
    assert grid.pads[0].size() != old_size
    assert hidden.isHidden() and hidden.size() == old_size

    hidden.setProperty("filtered", False)
    grid.relayout(force=True)
    assert not hidden.isHidden() and hidden.size() == grid.pads[0].size()
    assert grid.grid.indexOf(hidden) >= 0


def test_changing_columns_preserves_pad_focus_order_without_rebuilding_it(qapp, monkeypatch):
    from PySide6.QtWidgets import QPushButton, QWidget
    grid = grid_of(12)
    host = QWidget()
    grid.setParent(host)
    grid.tab_after = QPushButton(host)
    grid.set_pads(grid.pads)
    edits = []
    original = QWidget.setTabOrder

    def tab_order():
        pads = []
        widget = grid.tab_after.nextInFocusChain()
        while widget is not grid.tab_after:
            if isinstance(widget, Pad):
                pads.append(widget)
            widget = widget.nextInFocusChain()
        return pads

    def record(before, after):
        edits.append(after)
        original(before, after)

    monkeypatch.setattr(QWidget, "setTabOrder", record)
    grid.set_pad_width(155)
    assert grid._cols != 4 and not edits
    assert tab_order() == grid.pads
    grid.set_pads(list(reversed(grid.pads)))
    assert edits == grid.pads
    assert tab_order() == grid.pads


def test_a_new_order_moves_only_the_pads_that_moved(qapp):
    """Dropping a pad elsewhere: the pads between its old and new place move, the
    rest stay in the grid as they were; a pad gone from the list leaves the grid."""
    grid = grid_of(8)
    added = []
    real = grid.grid.addWidget
    grid.grid.addWidget = lambda *a: (added.append(a[0]), real(*a))
    pads = list(grid.pads)
    grid.set_pads([pads[0], pads[2], pads[1]] + pads[3:7])   # the last one removed
    assert added == [pads[2], pads[1]]
    assert grid.grid.indexOf(pads[7]) < 0 and grid.grid.count() == 7
    assert grid.grid.getItemPosition(grid.grid.indexOf(pads[1]))[:2] == (0, 2)


def test_the_grid_is_opaque_in_the_page_colour(qapp):
    """See-through, scrolling the pads painted every one in view again on each wheel
    step. It paints the page colour itself, so a scroll copies what's on screen; Qt
    clears the flag when a scroll area adopts it and on a theme change."""
    from PySide6.QtWidgets import QScrollArea
    from soundboard.ui.kit.appearance import theme
    grid = grid_of(2)
    area = QScrollArea()
    area.setWidget(grid)
    assert grid.testAttribute(Qt.WA_OpaquePaintEvent)
    old = theme.current_name
    try:
        for name in ("Light", "Dark"):
            theme.apply(qapp, name)
            assert grid.testAttribute(Qt.WA_OpaquePaintEvent)
            img = grid.grab().toImage()
            # a gap between the pads, and below them
            assert img.pixelColor(grid.width() - 2, 590) == QColor(theme.T["bg"])
            x = grid.pads[0].geometry().right() + 1 + PAD_GAP // 2
            assert img.pixelColor(x, 30) == QColor(theme.T["bg"])
    finally:
        theme.apply(qapp, old)


def test_window_background_is_solid_and_near_the_page_colour(qapp):
    """Every theme keeps an opaque background for smooth scrolling: Plain a subtle one
    near the page colour, Textured (a new install's default) its accent glow over it."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPainter
    from soundboard.ui.kit.appearance import theme
    old = theme.current_name
    try:
        for name in theme.THEMES:
            theme.set_current(name)
            bg = QColor(theme.T["bg"])
            for textured in (False, True):
                img = QImage(200, 300, QImage.Format_ARGB32)
                img.fill(Qt.transparent)
                p = QPainter(img)
                theme.paint_window_bg(p, QRect(0, 0, 200, 300), QPointF(-50, -100), 1400, 900,
                                      textured=textured)
                p.end()
                for x, y in ((0, 0), (199, 150), (100, 299)):
                    c = img.pixelColor(x, y)
                    assert c.alpha() == 255
                    if not textured:
                        assert max(abs(c.red() - bg.red()), abs(c.green() - bg.green()),
                                   abs(c.blue() - bg.blue())) < 12
    finally:
        theme.set_current(old)


def test_window_background_never_touches_the_disk(qapp, monkeypatch):
    """The grid paints the window's background on every paint: it used to build all of
    polish_tokens, whose texture file was checked on disk, and a slow disk froze the
    window mid-paint for seconds."""
    from types import SimpleNamespace

    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPainter
    from soundboard.ui.kit.visuals import indicators
    from soundboard.ui.kit.appearance import theme

    def no_disk(*_a, **_k):
        raise AssertionError("painting asked the disk")
    monkeypatch.setattr(indicators, "tempfile", SimpleNamespace(gettempdir=no_disk))
    old = theme.current_name
    try:
        for name in ("Light", "Dark"):
            theme.set_current(name)
            img = QImage(50, 50, QImage.Format_ARGB32)
            p = QPainter(img)
            try:
                theme.paint_window_bg(p, QRect(0, 0, 50, 50), QPointF(0, 0), 400, 300)
            finally:
                p.end()
    finally:
        theme.set_current(old)


# ---------------------------------------------------------------------- pictures

def test_fitted_picture_is_made_once_per_size_screen_and_shade(qapp, tmp_path, monkeypatch):
    path = make_image(tmp_path / "a.png")
    loads = []
    real = thumbs.pixmap
    monkeypatch.setattr(thumbs, "pixmap", lambda p, *a: (loads.append(p), real(p, *a))[1])
    shade = ((0.0, 100), (1.0, 205))
    a = thumbs.fitted(path, 146, 89, 1.0, shade)
    assert a is not None and (a.width(), a.height()) == (146, 89)
    assert thumbs.fitted(path, 146, 89, 1.0, shade) is a and len(loads) == 1
    b = thumbs.fitted(path, 292, 178, 2.0, shade)          # another screen
    assert b is not a and b.devicePixelRatio() == 2.0
    assert thumbs.fitted(path, 146, 89, 1.0, ((0.0, 70), (1.0, 205))) is not a
    assert thumbs.fitted(path, 150, 89, 1.0, shade) is not a         # resized
    round_ = thumbs.fitted(path, 146, 89, 1.0, shade, 12).toImage()
    assert round_.pixelColor(0, 0).alpha() == 0          # the card shows at the corners
    assert round_.pixelColor(73, 44).alpha() == 255
    thumbs.forget(path)     # replaced or removed: every size of it goes
    assert not [k for k in thumbs._fitted if k[0] == path]
    assert thumbs.fitted(str(tmp_path / "missing.png"), 10, 10, 1.0) is None


def test_fitted_pictures_are_capped_by_size(qapp, tmp_path, monkeypatch):
    paths = [make_image(tmp_path / f"{i}.png") for i in range(6)]
    cap = 3 * 106 * 60 * 4    # three of the biggest below
    monkeypatch.setattr(thumbs, "MAX_FITTED_BYTES", cap)
    for w, path in zip(range(100, 106), paths):
        thumbs.fitted(path, w, 60, 1.0)
    assert thumbs._fitted_bytes <= cap
    assert len([k for k in thumbs._fitted if k[0] in paths]) == 3   # the newest kept
    assert (paths[-1], 105, 60, 1.0, (), 0) in thumbs._fitted
    for path in paths:
        thumbs.forget(path)


def test_a_new_size_of_a_picture_replaces_the_old_one(qapp, tmp_path):
    """Pads are all one size: dragging Pad size left a copy at every size it passed."""
    path = make_image(tmp_path / "a.png")
    for w in range(100, 106):
        thumbs.fitted(path, w, 60, 1.0)
    thumbs.fitted(path, 105, 60, 1.0, ((0, 9),))     # another shade (hover) is its own
    assert sorted(k[1] for k in thumbs._fitted if k[0] == path) == [105, 105]
    thumbs.forget(path)


def test_pad_paints_its_picture_without_scaling_it_again(qapp, tmp_path, monkeypatch):
    """Scrolling a board of pictures smooth-scaled each one on every paint (77 ms a
    step). A pad draws a copy made for its size, rebuilt only when that changes."""
    m = SoundMeta(id="p", name="Boom", file="f", duration=1.0,
                  image=make_image(tmp_path / "a.png"))
    pad = Pad(m, 150)
    pad.state = "ready"
    made = []
    real = thumbs.fitted

    def counting(*a, **k):
        before = set(thumbs._fitted)
        pm = real(*a, **k)
        made.append(set(thumbs._fitted) != before)
        return pm
    monkeypatch.setattr(thumbs, "fitted", counting)
    for _ in range(3):
        img = pad.grab().toImage()
    assert made == [True, False, False]
    mid = _in_picture(pad, img)
    assert mid.blue() > mid.red()                  # the picture shows
    pad.hover = True                               # lighter shade under the mouse
    lit = _in_picture(pad, pad.grab().toImage())
    assert made[-1] and lit.blue() > mid.blue()
    pad.hover = False
    pad.setFixedSize(180, widgets.pad_height(180))   # resized: made again for the size
    pad.grab()
    assert made[-1]
    m.image = make_image(tmp_path / "b.png", color="#ff2020")   # a new picture
    img = pad.grab().toImage()
    assert made[-1]
    mid = _in_picture(pad, img)
    assert mid.red() > mid.blue()
    thumbs.forget(m.image)


def test_a_card_whose_picture_is_gone_looks_like_one_without(qapp, tmp_path):
    """It kept an empty square where the picture had been."""
    def card(image):
        pad = Pad(SoundMeta(id="p", name="Boom", file="f", duration=1.0, image=image), 150)
        pad.state = "ready"
        pad.grab()
        assert process_events(qapp, lambda: not image or not thumbs.loading(image), 3)
        return pad.grab().toImage()
    assert card(str(tmp_path / "gone.png")) == card("")


def test_pad_picture_is_read_off_the_ui_thread(qapp, tmp_path, monkeypatch):
    """Every restore from the tray (thumbs.trim) re-read a screenful of picture files
    on the UI thread: on a slow or sleeping disk the window froze. The pad paints its
    plain card at once and its picture when the worker has read it."""
    monkeypatch.setattr(thumbs, "LOAD_ASYNC", True, raising=False)
    m = SoundMeta(id="p", name="Boom", file="f", duration=1.0,
                  image=make_image(tmp_path / "a.png"))
    pad = Pad(m, 150)
    pad.state = "ready"
    gate, real = threading.Event(), thumbs.QImage
    monkeypatch.setattr(thumbs, "QImage", lambda *a: (gate.wait(3), real(*a))[1])
    t0 = time.monotonic()
    img = pad.grab().toImage()
    assert time.monotonic() - t0 < 0.5
    mid = _in_picture(pad, img)
    assert not mid.blue() > mid.red() + 40          # the plain card for now
    assert thumbs.loading(m.image)
    repaints = []
    monkeypatch.setattr(pad, "update", lambda *a: repaints.append(a))
    gate.set()
    assert process_events(qapp, lambda: repaints, 3)    # repainted once it's in
    assert not thumbs.loading(m.image)
    img = pad.grab().toImage()
    mid = _in_picture(pad, img)
    assert mid.blue() > mid.red()                   # the picture shows
    thumbs.forget(m.image)


def test_a_resized_pad_keeps_its_picture_while_its_file_is_read(qapp, tmp_path,
                                                                monkeypatch):
    """A resize needs every pad's file again for the new size, more than the cache
    holds: the pads read again painted their plain card until it was in, so the
    cards flickered across the board on each step of a resize. The last size of the
    picture shows, stretched, until then."""
    monkeypatch.setattr(thumbs, "LOAD_ASYNC", True, raising=False)
    m = SoundMeta(id="p", name="Boom", file="f", duration=1.0,
                  image=make_image(tmp_path / "a.png"))
    pad = Pad(m, 150)
    pad.state = "ready"
    pad.grab()
    assert process_events(qapp, lambda: not thumbs.loading(m.image), 3)
    pad.grab()   # its picture at this size
    thumbs._bytes -= thumbs._size(thumbs._pixmaps.pop(m.image))   # the file let go
    gate, real = threading.Event(), thumbs.QImage
    monkeypatch.setattr(thumbs, "QImage", lambda *a: (gate.wait(3), real(*a))[1])
    pad.setFixedSize(180, widgets.pad_height(180))
    img = pad.grab().toImage()
    assert thumbs.loading(m.image)
    mid = _in_picture(pad, img)
    assert mid.blue() > mid.red() + 40                  # the picture, not the plain card
    gate.set()
    assert process_events(qapp, lambda: not thumbs.loading(m.image), 3)
    thumbs.forget(m.image)


def test_a_picture_forgotten_while_read_is_not_cached(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(thumbs, "LOAD_ASYNC", True, raising=False)
    path = make_image(tmp_path / "a.png")
    gate, real = threading.Event(), thumbs.QImage
    monkeypatch.setattr(thumbs, "QImage", lambda *a: (gate.wait(3), real(*a))[1])
    assert thumbs.pixmap(path) is None and thumbs.loading(path)
    thumbs.forget(path)                             # replaced while it was being read
    gate.set()
    process_events(qapp, lambda: False, 0.3)
    assert path not in thumbs._pixmaps


def test_pad_footer_is_worked_out_only_when_it_changes(qapp, monkeypatch):
    m = SoundMeta(id="p", name="Boom", file="f", duration=1.0,
                  hotkey=midi.make("note", 36, "Pads"))
    pad = Pad(m, 200)
    pad.state = "ready"
    calls = []
    real = midi.short
    monkeypatch.setattr(midi, "short", lambda c: (calls.append(c), real(c))[1])
    for _ in range(3):
        pad.grab()
    assert len(calls) == 1
    assert pad._foot[1][1] == "1.0s" and pad._foot[1][2][0] == "♪36"
    m.loop = True
    pad.grab()
    assert len(calls) == 2 and pad._foot[1][1] == "⟳ 1.0s"


@pytest.mark.parametrize("secs, shown", [(4.24, "4.2s"), (9.9, "9.9s"), (9.96, "0:10"),
                                          (45.0, "0:45"), (185.3, "3:05"), (3725.0, "62:05")])
def test_a_pads_length_reads_as_minutes_from_ten_seconds_on(qapp, secs, shown):
    """A downloaded song's pad said "185.3s", and "59.0s" sat beside "1:06": from ten
    seconds on every pad reads m:ss, as the player's time does."""
    m = SoundMeta(id="p", name="Song", file="f", duration=secs)
    pad = Pad(m, 200)
    pad.state = "ready"
    pad.grab()
    assert pad._foot[1][1] == shown
    m.loop = True
    pad.grab()
    assert pad._foot[1][1] == "⟳ " + shown
    assert widgets.fmt_len(secs) == shown
    assert widgets.fmt_pos(0, secs).endswith(" / " + shown)   # the player says the same


def test_pad_colours_follow_the_theme(qapp, monkeypatch):
    from soundboard.ui.kit.appearance import theme
    first = widgets.pad_colours()
    assert widgets.pad_colours() is first          # made once, not on every paint
    monkeypatch.setitem(theme.T, "card", "#123456")
    assert widgets.pad_colours()["card"] == QColor("#123456")


# ---------------------------------------------------------------------- the window

def test_typing_in_search_filters_once_it_pauses(qapp, window):  # noqa: F811
    calls = []
    real = window.searchctl.apply_filter
    window.searchctl.apply_filter = lambda t, lazy=False: (calls.append(t), real(t, lazy))
    QTest.keyClicks(window.search, "boom")
    assert calls == [] and not window.pads["s1"].property("filtered")
    assert process_events(qapp, lambda: calls, 3)
    assert calls == ["boom"] and window.pads["s1"].property("filtered")
    QTest.keyClick(window.search, Qt.Key_Backspace)
    window.searchctl.flush_search()          # Enter / Search don't wait for it
    assert calls == ["boom", "boo"] and not window._search_wait.isActive()
    window.searchctl.flush_search()          # nothing waiting: nothing to do
    window.search.setText("")      # set by the app (not typed): filters at once
    assert calls[-1] == "" and not window.pads["s1"].property("filtered")


def test_dragging_pad_size_relays_the_pads_once_per_pause(qapp, window, monkeypatch):  # noqa: F811
    widths = []
    real = window.grid.set_pad_width
    monkeypatch.setattr(window.grid, "set_pad_width", lambda w: (widths.append(w), real(w)))
    slider = window._card_slider
    for v in range(150, 200, 5):
        slider.setValue(v)
    assert widths == []
    assert process_events(qapp, lambda: widths, 3)
    assert widths == [195] and window.cfg.pad_width == 195


def test_dragging_a_pad_to_a_new_place_lays_the_grid_out_once(window, monkeypatch):  # noqa: F811
    calls = []
    real = window.grid.relayout
    monkeypatch.setattr(window.grid, "relayout", lambda **k: (calls.append(k), real(**k)))
    window.soundctl.on_reorder("s1", 0)
    assert len(calls) == 1
    assert [p.meta.id for p in window.grid.pads] == ["s1", "s0"]
    at = window.grid.grid.getItemPosition
    assert at(window.grid.grid.indexOf(window.pads["s1"]))[:2] == (0, 0)


def test_saving_stores_library_files_by_name(app_dir):
    """The library folder's files are kept by name (the folder can move), others in
    full; worked out once per path, not on every save."""
    from soundboard.sounds import library
    inside = str(library.SOUNDS_DIR / "a.wav")
    pic = str(library.THUMBS_DIR / "a.png")
    sounds = [SoundMeta(id="a", name="A", file=inside, image=pic),
              SoundMeta(id="b", name="B", file=str(app_dir / "elsewhere" / "b.wav")),
              SoundMeta(id="c", name="C", file="c.wav")]
    for _ in range(2):
        raw = library.Config(sounds=sounds).to_raw()
        assert [(s["file"], s["image"]) for s in raw["sounds"]] == [
            ("a.wav", "a.png"), (sounds[1].file, ""), ("c.wav", "")]
    assert sounds[0].file == inside   # the settings themselves keep the full path


def test_pad_paint_paths_always_end_painter(qapp, monkeypatch):
    """Card, slim and strip paint paths explicitly end their QPainter (even if painting
    raises) and return cleanly when QPainter fails to begin."""
    from PySide6.QtGui import QPainter, QPaintEvent
    from soundboard.ui.kit import pad as pad_mod

    ended = []
    real_painter = QPainter

    class TrackedPainter(real_painter):
        def end(self):
            ended.append(self.isActive())
            return super().end()

    monkeypatch.setattr(pad_mod, "QPainter", TrackedPainter)
    card = Pad(SoundMeta(id="p1", name="Card", file=""), 120)
    card.resize(120, 88)
    card.grab()
    assert ended and all(ended)

    ended.clear()
    slim = Pad(SoundMeta(id="p2", name="Slim", file=""), 120)
    slim.resize(240, pad_mod.ROW_MAX_H)
    slim.grab()
    assert ended and all(ended)

    card.set_playing(0.2)
    card._save_cards()
    card.set_playing(0.5)
    ended.clear()
    card.grab(card.rect().adjusted(0, 0, -10, 0))
    assert ended == [True]   # _paint_strip ended its painter

    # outside a paint event, QPainter(self) is inactive: returns cleanly without crashing
    ended.clear()
    card._paint_strip(card._cards)
    assert ended == []

    # an exception mid-paint still ends the active painter via finally
    ended.clear()
    monkeypatch.setattr(card, "_paint_card", lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
    card._cards = None

    class ActiveFakePainter:
        def __init__(self, _dev):
            pass

        def isActive(self):
            return True

        def end(self):
            ended.append(True)
            return True

    monkeypatch.setattr(pad_mod, "QPainter", ActiveFakePainter)
    with pytest.raises(RuntimeError, match="boom"):
        card.paintEvent(QPaintEvent(card.rect()))
    assert ended == [True]


@pytest.fixture(autouse=True)
def _fresh_picture_caches(monkeypatch):
    monkeypatch.setattr(thumbs, "_fitted", type(thumbs._fitted)())
    monkeypatch.setattr(thumbs, "_fitted_bytes", 0)
