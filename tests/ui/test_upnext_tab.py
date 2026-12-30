"""The Up next tab (features/upnext/tab.py): what plays now and next, as a page that
follows the songs. Its rows are the pop-up's (ui/player/upnext.py)."""
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QPushButton
from test_autoplay import add, board  # noqa: F401  (a board with sounds; its Autoplay tab)

from soundboard.core.reports import usage
from soundboard.sounds.config import Config
from soundboard.sounds.linkids import PLAY_ID as LINK_ID
from soundboard.ui.player.upnext import MANY
from soundboard.ui.rail.tabinfo import TAB_INDEX
from soundboard.ui.window import taboff
from uicheck import assert_breathing_room


@pytest.fixture
def tab(board, monkeypatch):  # noqa: F811
    """The tab open, with nothing playing: `tab.on` says which sounds play."""
    w = board
    w.timer.stop()
    on = {}
    monkeypatch.setattr(w.engine, "playing", lambda: dict(on))
    w.resize(1180, 720)
    w.show()
    w.tabctl.set_tab_on("upnext", True)
    w.tabs.setCurrentIndex(TAB_INDEX["upnext"])
    t = w.tabctl.load_tab("upnext")
    t.on = on
    QApplication.processEvents()
    return t


def tell(t):
    t.mw.playctl._update_chips(t.mw.engine.playing())
    QApplication.processEvents()


def queue(t, sids):
    t.mw.playctl._queue = list(sids)
    tell(t)


def names(rows):
    return [r.item.text for r in rows.rows]


def sids(t, n):
    have = [m.id for m in t.mw.cfg.sounds]
    return [have[i % len(have)] for i in range(n)]


def test_it_says_what_plays_and_what_waits(tab):
    w = tab.mw
    assert not tab.empty.isHidden() and tab.area.isHidden()
    a, b, c = sids(tab, 3)
    tab.on[a] = (0.5, False)
    w.linkbar._up_next = [("A song", None, 1.0, "u")]
    queue(tab, [b, c])
    assert tab.empty.isHidden() and tab.count.text() == "3"
    assert [r.name.full for r in (tab.now_v.itemAt(0).widget(),)] == [w.meta(a).name]
    assert names(tab.rows) == [w.meta(b).name, w.meta(c).name, "A song"]
    assert_breathing_room(tab.queue_card)
    tab.clear.click()
    assert w.playctl._queue == [] and w.linkbar.up_next() == []
    assert not tab.none.isHidden() and tab.clear.isHidden()   # (one still plays)
    tab.on.clear()
    tell(tab)
    assert not tab.empty.isHidden()


def test_your_queue_plays_before_a_links_song_as_the_list_says(tab, monkeypatch):
    """The list showed the songs from links first; the app plays the board's queue first."""
    w = tab.mw
    b, c = sids(tab, 2)
    started = []
    monkeypatch.setattr(w.playctl, "play", lambda s, now=False, after=None: (
        started.append(w.meta(s).name), tab.on.update({s: (0.0, False)})))
    monkeypatch.setattr(w.linkbar, "_start_playing", lambda d, g, title, url, solo=False,
                        after=None: (
        started.append(title), tab.on.update({LINK_ID: (0.0, False)})))
    w.linkbar._up_next = [("A song", None, 1.0, "u")]
    queue(tab, [b, c])
    said = names(tab.rows)
    for _ in said:
        tab.on.clear()   # the one playing ended
        w.tickctl.tick()
    assert started == said and len(said) == 3


def test_rows_play_leave_and_move(tab, monkeypatch):
    w = tab.mw
    a, b, c = sids(tab, 3)
    played = []
    monkeypatch.setattr(w.playctl, "play", lambda s, now=False: played.append(s))
    queue(tab, [a, b, c, a])
    row = tab.rows.rows[1]
    row.findChildren(QPushButton)[-1].click()   # its ✕
    assert w.playctl._queue == [a, c, a]
    third = tab.rows.rows[2]   # (the same sound as the first: which row is whose is no matter)
    tab.rows.drag_start(third)
    tab.rows.drag_move(tab.rows.rows[0].mapToGlobal(QPoint(4, 2)))
    tab.rows.drag_end()
    assert w.playctl._queue == [a, a, c]
    assert [r.num.text() for r in tab.rows.rows] == ["1", "2", "3"]
    tab.rows.rows[2].item.on_play()
    assert played == [c] and w.playctl._queue == [a, a]


def test_no_message_covers_the_list_to_say_whats_in_it(tab, monkeypatch):
    w, said = tab.mw, []
    monkeypatch.setattr(w, "toast", lambda text, *a, **k: said.append(text))
    queue(tab, sids(tab, 3))
    w.playctl._say_queue()
    assert not said
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    w.playctl._say_queue()
    assert len(said) == 1 and said[0].startswith("Up next")


def test_a_row_in_the_hand_stays_there_as_songs_go_by(tab):
    """The first one starts while the fourth is dragged up: it goes where it's let go."""
    w = tab.mw
    a, b, c, d = sids(tab, 4)
    queue(tab, [a, b, c, d])
    held = tab.rows.rows[3]
    tab.rows.drag_start(held)
    tab.rows.drag_move(tab.rows.rows[1].mapToGlobal(QPoint(4, 2)))
    assert tab.rows.rows.index(held) == 1
    w.playctl._queue.pop(0)
    tell(tab)
    assert tab.rows.rows.index(held) == 0 and tab.rows._drag is held
    w.playctl._queue.append(a)   # ...and another is queued
    tell(tab)
    assert tab.rows.rows.index(held) == 0
    tab.rows.drag_end()
    assert w.playctl._queue == [d, b, c, a]
    assert names(tab.rows) == [w.meta(s).name for s in w.playctl._queue]
    tab.rows.drag_start(held)   # its own turn comes while it's held
    w.playctl._queue.pop(0)
    tell(tab)
    tab.rows.drag_end()
    assert w.playctl._queue == [b, c, a]


def test_a_long_queue_keeps_its_place_and_is_made_as_its_scrolled(tab):
    w = tab.mw
    queue(tab, sids(tab, 1000))
    assert len(tab.rows.rows) == MANY and tab.count.text() == "1000"
    bar = tab.area.verticalScrollBar()
    bar.setValue(bar.maximum())
    QApplication.processEvents()
    assert len(tab.rows.rows) > MANY
    seen, view = tab.rows.rows[50], tab.area.viewport()
    bar.setValue(seen.mapTo(tab.area.widget(), QPoint(0, 0)).y() - 40)
    QApplication.processEvents()
    at = seen.mapTo(view, QPoint(0, 0)).y()
    w.playctl._queue.pop(0)   # a song ends: the next one starts
    tell(tab)
    assert seen.num.text() == "50" and tab.rows.rows[49] is seen
    assert seen.mapTo(view, QPoint(0, 0)).y() == at


@pytest.mark.parametrize("order", ["shuffle", "random", "order"])
def test_an_autoplays_next_ones_are_the_ones_its_runner_picked(tab, order):
    w = tab.mw
    w.tabctl.load_tab("autoplay")
    run = w.autoplay.run
    a = add(w, order=order)
    run.start(a)
    QApplication.processEvents()
    card = tab.autos[a.id]
    picked = [w.meta(s).name for s in a.coming]
    assert picked and names(card.rows) == picked and tab.queue_card.isHidden()
    card.rows.rows[0].item.on_x()
    assert names(card.rows) == [w.meta(s).name for s in a.coming]
    said = names(card.rows)
    run._fire(a)   # its moment comes
    run.changed.emit()
    assert w.meta(a.now).name == said[0] and names(card.rows)[:len(said) - 1] == said[1:]
    run.stop(a)
    assert a.id not in tab.autos and not tab.empty.isHidden()


def test_out_of_sight_it_does_nothing_and_comes_back_right(tab, monkeypatch):
    w = tab.mw
    a, b = sids(tab, 2)
    w.tabs.setCurrentIndex(TAB_INDEX["sounds"])
    fills = []
    real = tab._fill
    monkeypatch.setattr(tab, "_fill", lambda: (fills.append(1), real()))
    queue(tab, [a, b])
    assert not fills
    w.tabs.setCurrentIndex(TAB_INDEX["upnext"])
    assert fills and names(tab.rows) == [w.meta(a).name, w.meta(b).name]


def test_the_list_opens_it_as_a_tab(board, monkeypatch):  # noqa: F811
    w = board
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    w.timer.stop()
    w.show()
    w.tabctl.set_tab_on("upnext", False)
    assert type(w.upnext) is taboff.TabOff   # nothing of it is made while it's off
    w.playctl._queue = [w.cfg.sounds[0].id]
    w.playctl._update_chips(w.engine.playing())
    w._up_next_chip.click()
    w._up_next_popup.to_tab.click()
    assert w.tabctl.tab_on("upnext") and w.tabs.currentIndex() == TAB_INDEX["upnext"]
    assert not w._up_next_popup.isVisible()
    assert seen[-1] == "upnext-tab-opened" and set(seen) <= set(usage.FEATURES)


def test_settings_from_before_it_start_with_it_off_once():
    old = Config.from_raw({"tabs_off": ["radio"]})
    assert "upnext" in old.tabs_off and "upnext-tab-on" not in usage.features_now(old)
    assert "upnext" in Config.first_start().tabs_off
    mine = Config.from_raw({"tabs_off": ["radio"], "upnext_tab": True})   # switched on since
    assert "upnext" not in mine.tabs_off and "upnext-tab-on" in usage.features_now(mine)
    assert "added-upnext-tab" in usage.STEPS
