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
