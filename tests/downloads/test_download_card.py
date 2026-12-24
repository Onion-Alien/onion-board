"""The download card in the page's bottom-right corner (features/downloads/downloadbar.py): where
it sits, its pill, how it winds down, ▶ and Show on what was added, and the toasts
standing on it."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPointF
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest

from soundboard.features.downloads import downloadbar as db
from soundboard.ui.kit import toast
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)



@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


LINKS = [f"https://www.youtube.com/watch?v={c}" for c in "abcd"]


def _added(bar, url: str, title: str = "Added one"):
    bar.set_active(url, title, "add", None, "Someone", 60)
    bar.set_done(url, "add", True)
    QTest.qWait(db.Outcome.SHOW_MS + 100)   # the flash holds what comes next


def test_card_sits_in_the_corner_and_folds_to_a_pill(window, qapp, monkeypatch):
    """Over the page's bottom-right corner above the player, never pushing the page
    down; minimised, a round pill as wide as its summary line, still in the corner;
    opened again, the card."""
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    box = window._tabs_box
    QTest.qWait(50)   # laid out
    top_before = window.sounds_toolbar.mapTo(window, window.sounds_toolbar.rect().topLeft())
    bar.set_active(LINKS[0], "One", "add", None, "Someone", 90)
    bar.set_queue([{"url": u, "title": "x", "kind": "add"} for u in LINKS[1:]])
    QTest.qWait(50)
    host = bar.parentWidget()   # holds the page, the Now playing row and the player
    assert bar.isVisibleTo(window) and host.isAncestorOf(box)
    assert host.isAncestorOf(window.transport)
    page = bar._in_host(box)
    # the page under it didn't move
    assert window.sounds_toolbar.mapTo(window, window.sounds_toolbar.rect().topLeft()) == top_before
    g = bar.geometry()
    assert g.width() == db.CARD_W
    assert g.right() == page.right() - db.CARD_MARGIN
    # standing on the player (or what's over it), which can overlap the page's foot
    floor = bar._floor(g.left(), g.right() + 1)
    for under in (window.playing_row, window.transport, window.mixer):
        if under.isVisible():
            assert floor <= bar._in_host(under).top()
    assert floor <= host.height() and g.bottom() == floor - 1 - db.CARD_GAP
    open_h = g.height()

    bar.btn_min.click()
    QTest.qWait(db.GLIDE_MS + 100)   # (it slides there)
    g = bar.geometry()
    assert bar.property("pill") and not bar.panel.isVisibleTo(bar)
    assert g.height() < open_h   # as wide as its line needs (the fonts decide)
    assert g.width() == min(db.CARD_W, bar.summary.sizeHint().width() + 20)
    assert g.right() == page.right() - db.CARD_MARGIN   # still in the corner
    assert bar.s_bar.isVisibleTo(bar)                      # how far it's got, still

    bar.btn_min.click()
    QTest.qWait(db.GLIDE_MS + 100)   # (it slides there)
    assert not bar.property("pill") and bar.geometry().height() == open_h

    # a sound playing shows Now playing over the player, its chips on the left: the
    # card stays down on the player beside them...
    window.playctl._update_chips({window.cfg.sounds[0].id: (0.0, False)})
    # (nothing really plays: the app's tick would take the row down again)
    monkeypatch.setattr(window.playctl, "_update_chips", lambda *a, **k: None)
    QTest.qWait(50)
    row = window.playing_row
    assert row.isVisible()
    row_top = bar._in_host(row).top()
    chips_right = bar._in_host(row).left() + row.childrenRect().right()
    assert chips_right < bar.x()
    lowest = min([host.height()] + [bar._in_host(u).top()
                                    for u in (window.transport, window.mixer) if u.isVisible()])
    assert bar.geometry().bottom() == lowest - 1 - db.CARD_GAP   # down beside the chips
    # ...and stands on the row where its chips reach under it (a narrow window)
    window.resize(560, 800)
    QTest.qWait(100)
    row_top = bar._in_host(row).top()
    assert bar._in_host(row).left() + row.childrenRect().right() >= bar.x()
    assert bar.geometry().bottom() < row_top
    bar._clear_and_hide()


def test_minimise_and_expand_slide_without_squashing(window, qapp, monkeypatch):
    """Minimise and expand slide the card between its sizes: never the next view in the
    old size for a frame (an empty card, a squashed one), never the rows squashed
    together while it moves; the open list keeps its full size and the card's edge
    cuts it off."""
    monkeypatch.setattr(toast, "ANIMATE", True)   # (offscreen it stands still)
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    QTest.qWait(50)
    for u in LINKS[:2]:
        _added(bar, u)
    bar._stop_wind_down()
    bar.set_up_next([("Up next one", LINKS[2])])
    QTest.qWait(300)
    open_g = bar.geometry()
    row_h = bar.cur_row.height()
    for _ in range(2):
        bar.btn_min.click()
        # straight after the click it's still the open card, list and all
        assert bar.geometry() == open_g and bar.panel.isVisibleTo(bar)
        seen = []
        for _ in range(40):
            QTest.qWait(10)
            g = bar.geometry()
            seen.append(g.height())
            if bar.panel.isVisibleTo(bar):
                assert bar.cur_row.height() == row_h   # cut off, not squashed
            else:
                assert g.height() < open_g.height() / 2   # the summary line alone
        assert bar.property("pill") and len(set(seen)) > 3   # it slid there
        pill_g = bar.geometry()
        bar.btn_min.click()
        assert bar.geometry() == pill_g and bar._radius == db.PILL_R   # still the pill
        for _ in range(40):
            QTest.qWait(10)
            if bar.panel.isVisibleTo(bar):
                assert bar.cur_row.height() == row_h
        assert bar.geometry() == open_g and not bar.property("pill")
    bar._clear_and_hide()


def test_toasts_stand_on_the_card(window, qapp):
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    QTest.qWait(50)   # laid out
    floor = window.toast_floor()
    bar.set_active(LINKS[0], "One", "add", None, "Someone", 90)
    QTest.qWait(50)
    top = bar.mapTo(window, bar.rect().topLeft()).y()
    assert window.toast_floor() == top - 4 < floor
    bar._clear_and_hide()
    QTest.qWait(10)
    assert window.toast_floor() == floor


def test_when_all_added_it_folds_then_goes(window, qapp, monkeypatch):
    """Everything added: the card folds to its pill (how it ended stays in view), then
    goes. The mouse on it holds it."""
    fold = db.Outcome.SHOW_MS + 400   # counted from the end, under the flash
    monkeypatch.setattr(db, "FOLD_MS", fold)
    monkeypatch.setattr(db, "FOLDED_MS", 300)
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    _added(bar, LINKS[0])   # (waits out the flash)
    assert bar.isVisible() and not bar._collapsed
    QTest.qWait(500)
    assert bar.isVisible() and bar._collapsed and bar.property("pill")
    assert bar.h_text.text() == "Added 1 sound"
    QTest.qWait(500)
    assert not bar.isVisible()

    _added(bar, LINKS[1])
    bar.enterEvent(QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))   # the mouse on it
    QTest.qWait(800)
    assert bar.isVisible() and not bar._collapsed
    bar.leaveEvent(QEvent(QEvent.Type.Leave))
    assert bar._auto_fold.remainingTime() >= 2000   # what was left, at least 2.5 s
    bar._clear_and_hide()


def test_a_play_goes_once_it_plays_unless_more_is_listed(window, qapp):
    """A Play (a Community card's, say) that starts playing with nothing else on the
    list goes at once: the player bar says what plays. With more waiting it stays."""
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    bar.set_active(LINKS[0], "FINISH HIM!", "play", None, "", 3)
    bar.set_done(LINKS[0], "play", True)
    assert not bar.isVisible()

    bar.set_active(LINKS[1], "Other", "play", None, "", 3)
    bar.set_queue([{"url": LINKS[2], "title": "Next", "kind": "add"}])
    bar.set_done(LINKS[1], "play", True)
    QTest.qWait(db.Outcome.SHOW_MS + 100)
    assert bar.isVisible() and bar._queue
    bar._clear_and_hide()


def test_a_failure_keeps_the_pill_red_and_up(window, qapp, monkeypatch):
    """A pick that failed waits for Retry: no folding away, and minimised the pill still
    says how many failed."""
    monkeypatch.setattr(db, "FOLD_MS", 100)
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    bar.set_active(LINKS[0], "Cut off", "add", None, "Someone", 60)
    bar.set_failed(LINKS[0], "add")
    bar.set_done(LINKS[0], "add", False)
    QTest.qWait(db.Outcome.SHOW_MS + 300)
    assert bar.isVisible() and not bar._collapsed and bar.btn_retry.isVisibleTo(bar)
    bar.btn_min.click()
    QTest.qWait(db.GLIDE_MS + 100)   # (it slides there)
    assert bar.property("pill") and bar.h_failed.isVisibleTo(bar)
    assert bar.h_failed.text() in ("1 failed", "1")   # (the number alone in a wide font)
    QTest.qWait(300)
    assert bar.isVisible()
    bar._clear_and_hide()


def test_added_rows_play_and_show_their_pad(window, qapp):
    """What was added gets ▶ (plays its pad's sound) and Show (the Sounds tab, the pad
    picked); a pick that isn't a pad (any more) gets neither."""
    window.resize(1200, 800)
    window.show()
    bar = window.download_bar
    sid = window.cfg.sounds[0].id if window.cfg.sounds else None
    assert sid, "the window fixture has sounds"
    window.linkbar.added_ids[LINKS[0]] = sid
    played, shown = [], []
    bar.play_sound.connect(played.append)
    bar.show_sound.connect(shown.append)
    _added(bar, LINKS[0])
    assert bar.btn_play.isVisibleTo(bar) and bar.btn_show.isVisibleTo(bar)
    bar.btn_play.click()
    bar.btn_show.click()
    assert played == shown == [sid]

    _added(bar, LINKS[1])   # not a pad: no buttons for it on its row
    assert not bar.btn_play.isVisibleTo(bar)
    rows = [bar.rows.itemAt(i).widget() for i in range(bar.rows.count())]
    row = next(r for r in rows if r is not None)   # LINKS[0], added already
    shows = [b for b in row.findChildren(db.QPushButton) if b.text() == "Show"]
    assert len(shows) == 1
    window.tabs.setCurrentIndex(1)
    shows[0].click()
    assert window.tabs.currentWidget() is window.sounds_page and window.current == sid
    bar._clear_and_hide()


def test_a_preview_loading_says_preview_not_playing_once(window, monkeypatch):
    """A search card's Preview loading: the card says Preview (only you hear it). It
    said Playing once, as if others would hear it. Play pressed meanwhile: it's a Play."""
    from soundboard.features.downloads.downloadparts import _

    lb, bar = window.linkbar, window.download_bar

    def start(kind):   # no real download
        lb._busy, lb._busy_url, lb._busy_title = kind, lb.url, lb.title
        lb.download_started.emit(lb.url, lb.title, kind, 0.0)
    monkeypatch.setattr(lb, "_start", start)
    lb.open(LINKS[0], "One")
    lb.preview_once()
    assert bar.pill.text.text() == bar.h_text.text() == _("Preview")
    assert bar.pill.toolTip() == _("Preview (only you hear it)")
    lb.play_once()
    assert bar.pill.text.text() == bar.h_text.text() == _("Playing once")


def test_retry_on_a_failed_preview_previews_again(window, monkeypatch):
    """Retry on a Preview that failed plays it to you again, not to everyone."""
    lb, asked = window.linkbar, []
    monkeypatch.setattr(lb, "_fetch_play", lambda: asked.append(lb.is_preview(lb.url)) or True)
    lb.open(LINKS[0], "One")
    lb.preview_once()
    window.searchctl._retry_download({"url": LINKS[0], "title": "One", "seconds": 0,
                                      "kind": "play"})
    assert asked == [True, True]


def test_maximise_and_restore_keep_the_card_and_the_rows_in_place(window, qapp):
    """Maximised and restored in one go, every frame painted shows the card in its corner
    and the Now playing row, the player bar and the mic row where they end up. The card
    was put in place by a queued call that came after the paint: maximised, it stood at
    its old spot in the middle of the page for a few frames; restored, it was outside the
    window (gone)."""
    from PySide6.QtCore import QObject, QEvent
    from PySide6.QtWidgets import QWidget

    window.resize(1107, 703)
    window.show()
    window.tabs.setCurrentIndex(0)
    bar = window.download_bar
    bar.set_active(LINKS[0], "One", "add", None, "Someone", 90)
    bar.set_queue([{"url": u, "title": "x", "kind": "add"} for u in LINKS[1:]])
    QTest.qWait(100)
    rows = (window.playing_row, window.transport, window.mixer)

    def frame():
        # each row and everything on it (a button's words cut off for a frame, "Ov" for
        # Overlap, then the whole bar moved once its own layout caught up)
        parts = [w for r in rows for w in (r, *r.findChildren(QWidget))]
        return ([(w.isVisibleTo(window), w.mapTo(window, w.rect().topLeft()).toTuple(),
                  w.size().toTuple()) for w in parts],
                bar.isVisibleTo(window), bar.geometry().getRect())

    frames = []

    class Painted(QObject):
        def eventFilter(self, obj, ev):
            if obj is window and ev.type() == QEvent.Type.Paint:
                frames.append(frame())
            return False

    painted = Painted()
    qapp.installEventFilter(painted)
    try:
        for size in ((1920, 1034), (1107, 703), (1920, 1034), (1107, 703)):
            frames.clear()
            window.resize(*size)
            QTest.qWait(150)
            end = frame()   # where everything ends up at this size
            assert frames, "nothing was painted"
            for i, seen in enumerate(frames):
                wrong = [k for k, (a, b) in enumerate(zip(seen[0], end[0])) if a != b]
                assert not wrong and seen[1:] == end[1:], (
                    f"frame {i} at {size}: card {seen[1:]} -> {end[1:]}; parts moved: "
                    + ", ".join(f"{seen[0][k]} -> {end[0][k]}" for k in wrong[:6]))
            card = bar.geometry()
            host = bar.parentWidget().rect()
            assert bar.isVisibleTo(window) and host.contains(card), (size, card, host)
            for r in rows[1:]:   # the player bar and the mic row: shown, inside the window
                bottom = r.mapTo(window, r.rect().bottomLeft()).y()
                assert r.isVisibleTo(window) and bottom < size[1]
    finally:
        qapp.removeEventFilter(painted)
    bar._clear_and_hide()
