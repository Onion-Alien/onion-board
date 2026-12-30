"""Up next in the row over the player (ui/player/upnext.py, livedock.PillRow): always there,
in the room the playing song leaves, naming the next sounds in the order they play."""
import pytest
from PySide6.QtWidgets import QApplication
from autoplay_board import board  # noqa: F401  (a board with sounds)

from soundboard.core.reports import usage
from soundboard.sounds.linkids import PLAY_ID as LINK_ID


@pytest.fixture
def w(board, monkeypatch):  # noqa: F811
    """The Sounds tab; `w.on` says which sounds play (and whether they're paused)."""
    board.timer.stop()
    board.on = {}
    monkeypatch.setattr(board.engine, "playing",
                        lambda: {s: (0.4, p) for s, p in board.on.items()})
    board.tabs.setCurrentWidget(board.sounds_page)
    board.resize(1400, 760)
    board.show()
    tell(board)
    return board


def tell(w):
    w.playctl._update_chips(w.engine.playing())
    for _ in range(4):   # (the row, then the song's name, then the row again)
        QApplication.processEvents()


def names(w, sids):
    return [w.meta(s).name for s in sids]


def test_it_is_always_there(w):
    chip = w._up_next_chip
    assert chip.isVisible() and chip.shown() == ["Up next", "Nothing waiting"]
    assert chip.property("empty") is True
    w.on["s2"] = True   # a paused song, nothing queued
    tell(w)
    assert chip.isVisible() and chip.shown() == ["Up next", "Nothing waiting"]
    w.playctl._queue = ["s3", "s4"]
    tell(w)
    assert [t for t in chip.shown() if t != "·"] == ["Up next", *names(w, ["s3", "s4"])]
    assert chip.property("empty") is False and w._up_next_chip is chip
    w.playctl._queue = [f"s{i}" for i in range(20)]
    tell(w)
    shown = [t for t in chip.shown() if t != "·"]
    n = len(shown) - 2
    assert n >= 1 and shown[1:-1] == names(w, w.playctl._queue[:n])
    assert shown[-1] == f"+{20 - n} more"


def test_a_click_with_nothing_waiting_says_how_to_add_some(w, monkeypatch):
    used = []
    monkeypatch.setattr(usage, "used", used.append)
    w._up_next_chip.click()
    pop = w._up_next_popup
    assert pop.isVisible() and pop.none.isVisible() and "Play next" in pop.none.text()
    assert not pop.list_area.isVisible() and not pop.clear.isVisible()
    assert used == ["upnext-opened", "upnext-opened-empty"]
    assert set(used) <= set(usage.FEATURES)
    w.playctl._queue = ["s3"]   # one is queued with it open
    tell(w)
    assert pop.isVisible() and pop.none.isHidden() and pop.clear.isVisible()
    assert len(pop._rows) == 1
    pop.close()


def test_your_queue_plays_before_a_links_song_as_the_list_says(w, monkeypatch):
    """The list showed the songs from links first; the app plays the board's queue first."""
    started = []
    monkeypatch.setattr(w.playctl, "play", lambda s, now=False, after=None: (
        started.append(w.meta(s).name), w.on.update({s: False})))
    monkeypatch.setattr(w.linkbar, "_start_playing", lambda d, g, title, url, solo=False,
                        after=None: (started.append(title), w.on.update({LINK_ID: False})))
    w.linkbar._up_next = [("A song", None, 1.0, "u")]
    w.playctl._queue = ["s3", "s4"]
    tell(w)
    said = [i.text for i in w.playctl._up_next_items()]
    assert said == list(w._up_next_chip.names) == [*names(w, ["s3", "s4"]), "A song"]
    for _ in said:
        w.on.clear()   # the one playing ended
        w.tickctl.tick()
    assert started == said


@pytest.mark.parametrize("rtl", [False, True])
def test_every_width_keeps_the_song_first_and_the_row_one_line_as_before(w, rtl, qapp):
    from PySide6.QtCore import Qt
    long = "a really long name for a song that goes on and on"
    w.meta("s2").name = long
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl
                            else Qt.LayoutDirection.LeftToRight)
    try:
        chip, row, top = w._up_next_chip, w.playing_row, w._up_next_chip.parentWidget()
        for name, queue in ((long, []), (long, ["s3", "s4", "s5"]), ("Hi", ["s3"])):
            w.meta("s2").name = name
            w.on.clear()
            tell(w)
            w.on["s2"], w.playctl._queue = True, list(queue)
            for width in (1700, 1180, 900, 700, 560, 440):
                w.resize(width, 760)
                tell(w)
                at = (rtl, name, len(queue), width)
                if not chip.isVisible():
                    continue   # (the mini player)
                if not queue and not chip.width():
                    continue   # (full, and nothing to say)
                assert top.rect().contains(chip.geometry()), at
                dock = w.live_dock.width()   # (as wide as the PC's font makes it)
                if chip.least() + 10 < top.width() - dock:
                    assert chip.width() >= chip.least(), at
                assert not chip.geometry().intersects(row.geometry()), at
                assert not chip.geometry().intersects(w.live_dock.geometry()), at
                assert row.childrenRect().height() <= 32, at   # its chips on one line
                if w._pill_row.beside:   # after the song, the way the app reads
                    assert (chip.x() < row.x()) == rtl, at
                song = w._chips["s2"].property("shown_name")
                if song != name and queue:   # the song is cut: Up next says one name at most
                    assert "·" not in chip.shown(), at
    finally:
        qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def test_tab_skips_it_while_the_row_has_no_room_for_it(w):
    """A full row with nothing waiting leaves it 0 px wide: Tab still stopped on it, with
    nothing on screen to show where the keyboard was."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    chip, header = w._up_next_chip, w.live_dock.header

    def tab_from_header():
        header.setFocus(Qt.FocusReason.TabFocusReason)
        assert QApplication.focusWidget() is header
        QTest.keyClick(header, Qt.Key.Key_Tab)
        return QApplication.focusWidget()
    assert chip.width() > 0 and tab_from_header() is chip
    w.meta("s2").name = "Hi"   # (a long name is cut first, and leaves it room)
    w.on["s2"] = True
    tell(w)
    for width in range(1400, 440, -10):
        w.resize(width, 760)
        tell(w)
        if chip.isVisible() and not chip.width():
            break
    else:
        pytest.fail("no width leaves it without room")
    at = tab_from_header()
    assert at is not chip and at.width() > 0
    w.playctl._queue = ["s3"]   # something waits: it's back, and Tab reaches it again
    tell(w)
    assert chip.width() > 0 and tab_from_header() is chip


def test_the_row_stands_still_once_it_is_laid_out(w):
    """Measuring the song's chip asked for a layout each time, which measured it again:
    the window went on for ever, a whole core busy while a song played."""
    from PySide6.QtCore import QEvent, QObject

    class Asked(QObject):
        n = 0

        def eventFilter(self, _o, e):
            if e.type() != QEvent.Type.LayoutRequest:
                return False
            self.n += 1
            return self.n > 200   # (going on for ever: stopped here, so the test ends)
    w.on["s2"], w.playctl._queue = False, ["s3", "s4"]
    asked = Asked()
    w.playing_row.installEventFilter(asked)
    for width in (1400, 700):
        w.resize(width, 760)
        tell(w)
        for _ in range(10):
            QApplication.processEvents()
        assert asked.n < 200, width
        was = asked.n
        for _ in range(20):
            QApplication.processEvents()
        assert asked.n == was, width


def test_it_draws_what_it_was_sized_for(w):
    """A cut name came out a little narrower than its room, and at that width no name
    fitted any more: a wide chip that only said "Up next"."""
    chip = w._up_next_chip
    for total, waiting in ((None, 0), (9, 9), (1, 1)):
        chip.set_items(["Emotional damage of the year", "Oh no"][:total], waiting, total)
        for room in range(chip.least(), 700):
            width, parts = chip.fit(room)
            assert width <= room and chip.fit(width) == (width, parts), (total, room)


@pytest.mark.parametrize("rtl", [False, True])
def test_the_list_opens_right_above_it(w, rtl, qapp, monkeypatch):
    from PySide6.QtCore import QPoint, QRect, Qt
    from soundboard.ui.kit.layout import fit
    # (offscreen the screen is narrower than the window: a real one holds it)
    monkeypatch.setattr(fit, "screen_room", lambda *_a: QRect(0, 0, 4000, 2000))
    qapp.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl
                            else Qt.LayoutDirection.LeftToRight)
    try:
        w.on["s2"], w.playctl._queue = False, ["s3", "s4", "s5"]
        chip = w._up_next_chip
        for width in (1700, 1180, 900, 560):
            w.resize(width, 760)
            tell(w)
            if not chip.on_screen():
                continue   # (a wide font: the mini player)
            chip.click()
            pop = w._up_next_popup
            at = QRect(w.mapFromGlobal(pop.pos()), pop.size())
            c = QRect(chip.mapTo(w, QPoint(0, 0)), chip.size())
            assert at.bottom() < c.top() and c.top() - at.bottom() < 10, width
            assert 0 <= at.left() and at.right() < w.width(), width
            # its edge is the chip's, or the window's where it would stick out
            if rtl:
                assert at.right() == c.right() or at.left() == 0, width
            else:
                assert at.left() == c.left() or at.right() >= w.width() - 2, width
            pop.close()
    finally:
        qapp.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


def test_a_message_says_whats_up_next_only_where_the_row_does_not(w, monkeypatch):
    said = []
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: said.append(text))
    w.on["s2"] = False
    tell(w)
    w.playctl.queue_sound("s3")
    w.playctl.queue_sound("s4")
    tell(w)
    w._up_next_chip.click()
    w._up_next_popup._rows[1][2].on_move(0)   # dragged to the top
    assert w.playctl._queue == ["s4", "s3"] and said == []
    w._up_next_popup.close()
    w.transport.hide()   # the row isn't there (the mini player)
    w.playctl._say_queue()
    assert len(said) == 1 and said[0].startswith("Up next: ")


def test_an_autoplay_starting_never_wraps_the_row_for_a_moment(w):
    """Its chip dropped to a second line for a frame or two, until the song's name
    was cut to make room for it."""
    from PySide6.QtCore import QEvent, QObject

    from soundboard.features.autoplay.model import Autoplay

    class Seen(QObject):
        lines: set = set()

        def eventFilter(self, row, e):
            if e.type() == QEvent.Type.Paint:
                self.lines.add(row.childrenRect().height() > 40)
            return False
    w.resize(1700, 760)
    # a name as long as the row has room for: the new chip needs some of it
    w.meta("s2").name = "a long name for a song " * 8
    w.on["s2"] = True
    tell(w)
    seen = Seen()
    w.playing_row.installEventFilter(seen)
    a = Autoplay("Mix", everything=True, when="same", gap=4, order="shuffle")
    w.autoplay.add(a, opened=False)
    w.autoplay.run.start(a)
    w.playctl._update_chips(w.engine.playing())
    w.grab()   # (a frame drawn at once)
    for _ in range(6):
        QApplication.processEvents()
        w.grab()
    w.autoplay.run.stop(a)
    assert seen.lines == {False}


def test_nothing_is_done_while_nothing_changes(w, monkeypatch):
    w.playctl._queue = ["s3", "s4"]
    w.on["s2"] = False
    tell(w)
    touched = []
    monkeypatch.setattr(w._up_next_chip, "set_items", lambda *a: touched.append(a))
    for _ in range(5):
        w.playctl._update_chips(w.engine.playing())
    assert not touched
    w.on.clear()   # a song fades into the next: that one leaves Up next, once
    w.on["s3"] = False
    w.playctl._queue.pop(0)
    w.playctl._update_chips(w.engine.playing())
    assert [t[0] for t in touched] == [names(w, ["s4"])]


def test_another_tab_shows_the_card_only_when_something_waits_or_plays(w):
    w.tabs.setCurrentWidget(w.autoplay)
    tell(w)
    assert not w.transport.isVisible()
    w.playctl._queue = ["s3"]
    tell(w)
    assert w.transport.isVisible() and w._up_next_chip.isVisible()
    w.playctl._queue = []
    tell(w)
    assert not w.transport.isVisible()
