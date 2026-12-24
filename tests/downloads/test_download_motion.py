"""How the download card moves (features/downloads/downloadmotion.py) and its progress
line (downloadparts.SmoothProgressBar)."""
import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from soundboard.features.downloads import downloadbits as bits
from soundboard.features.downloads import downloadparts as parts
from soundboard.features.downloads.downloadbar import DownloadBar
from soundboard.features.downloads.downloadmotion import picture
from soundboard.ui.kit import lite, toast
from soundboard.ui.kit.appearance import theme

LINKS = [f"https://www.youtube.com/watch?v={c}" for c in "abcd"]


@pytest.fixture
def card(qapp, monkeypatch):
    """The corner card over an empty page, moving (offscreen it stands still)."""
    monkeypatch.setattr(toast, "ANIMATE", True)
    monkeypatch.setattr(parts, "active", lambda: True)
    monkeypatch.setattr(DownloadBar, "_mouse_on", lambda self: False)
    host = QWidget()
    host.resize(600, 500)
    page = QWidget(host)
    page.setGeometry(0, 0, 600, 500)
    bar = DownloadBar(host)
    bar.float_in(host, page)
    host.show()
    QTest.qWait(20)
    yield bar
    bar._clear_and_hide()
    host.close()
    host.deleteLater()


def _start(bar, i=0, *waiting):
    bar.set_active(LINKS[i], f"Sound {i}", "add", None, "Someone", 60)
    bar.set_queue([{"url": LINKS[w], "title": f"Sound {w}", "kind": "add"} for w in waiting])


def test_the_line_shows_in_every_theme(qapp):
    """A dark accent (Retro 98's navy) or a pale one: the filled part 3:1 on the line, and
    the empty part to be seen on the row, so its whole length shows."""
    now = theme.current() if callable(getattr(theme, "current", None)) else None
    try:
        for name in theme.THEMES:
            theme.apply(qapp, name)
            T = theme.T
            row = theme.mix(theme.mix(T["card"], T["accent"], 0.12 * parts.glow()),
                            T["text"], 0.05)
            for tone in ("", "ok", "error"):
                track, near, far = (c.name() for c in parts.line_colours(tone))
                assert parts.contrast(track, row) >= 1.3, (name, tone)
                assert min(parts.contrast(near, track),
                           parts.contrast(far, track)) >= 2.95, (name, tone)
    finally:
        theme.apply(qapp, now or "Dark")


def test_the_line_eases_forward_and_rests(card):
    _start(card)
    line = card.bar
    card.set_progress(LINKS[0], 0.2)
    QTest.qWait(700)
    seen = [line._shown]
    card.set_progress(LINKS[0], 0.8)
    assert line._shown == seen[0]   # from where it is, no jump
    for _ in range(20):
        QTest.qWait(50)
        seen.append(line._shown)
    assert seen == sorted(seen) and seen[-1] == line._progress
    assert len({round(s, 3) for s in seen}) > 4
    assert not line._timer.isActive()   # nothing moves: no frames
    card.set_progress(LINKS[0], "processing")
    assert line._timer.isActive()       # the light runs along it
    card.hide()
    assert not line._timer.isActive()


def test_the_line_stands_still_in_lite_mode(card, monkeypatch):
    monkeypatch.setattr(lite, "on", lambda: True)
    _start(card)
    card.set_progress(LINKS[0], 0.6)
    assert card.bar._shown == card.bar._progress and not card.bar._timer.isActive()
    assert not card._ghost.isVisible()   # and the card is just there
    card.btn_min.click()
    assert card.property("pill") and not card._gliding()


def test_the_line_is_as_long_whatever_the_row_says(card):
    """It shrank and grew with the words and the buttons beside it."""
    card.sound_for = lambda u: "id"
    _start(card)
    QTest.qWait(50)
    wide = card.bar.width()
    seen = set()
    for step in (0.05, 1.0, "processing"):
        card.set_progress(LINKS[0], step)
        QTest.qWait(30)
        seen.add(card.bar.width())
    card.set_done(LINKS[0], "add", True)
    QTest.qWait(50)
    assert card.btn_show.isVisibleTo(card)
    assert seen | {card.bar.width()} == {wide}


def test_in_the_mini_player_the_line_is_beside_the_words(qapp):
    bar = DownloadBar()
    bar.set_mini(True)
    bar.resize(420, 90)
    bar.show()
    _start(bar)
    bar.set_progress(LINKS[0], 0.4)
    QTest.qWait(50)
    line, words = bar.bar.geometry(), bar.lbl_status.geometry()
    assert line.top() > bar.lbl_title.geometry().bottom() - 1
    assert words.top() <= line.center().y() <= words.bottom() and line.right() < words.left()
    bar.set_done(LINKS[0], "add", True)
    QTest.qWait(50)
    assert bar.lbl_status.x() == bar.lbl_title.geometry().x()   # how it ended: at the start
    bar.close()


def test_it_comes_in_at_its_own_size_and_fades_away(card):
    """Its real size and place from the first frame (a click lands), its picture rising;
    going, the picture sinks each time, not only the first."""
    for _ in range(2):
        _start(card)
        ghost = card._ghost
        assert ghost.isVisible() and ghost.k < 0.5
        QTest.qWait(10)
        g = card.geometry()
        QTest.qWait(bits.RISE_MS + 80)
        assert card.geometry() == g
        assert not ghost.isVisible() and card.mask().isEmpty()   # the real one shows
        card._clear_and_hide()
        assert card.isHidden() and ghost.isVisible() and ghost.k > 0.9
        QTest.qWait(bits.SINK_MS // 2)
        assert ghost.isVisible() and 0 < ghost.k < 1
        QTest.qWait(bits.SINK_MS + 80)
        assert not ghost.isVisible()


def test_folding_turned_round_goes_on_from_where_it_is(card):
    _start(card, 0, 1, 2)
    QTest.qWait(bits.RISE_MS + 100)
    whole = card.geometry()
    card.btn_min.click()
    QTest.qWait(bits.GLIDE_MS // 2)
    for _ in range(6):   # spam-clicked: no jump at the click, the corner stays put
        was = card.geometry()
        card.btn_min.click()
        now = card.geometry()
        assert abs(now.height() - was.height()) <= 2 and abs(now.width() - was.width()) <= 2
        assert now.bottomRight() == whole.bottomRight()
        QTest.qWait(40)
    QTest.qWait(bits.GLIDE_MS + 150)
    assert card.property("pill") and not card._gliding() and not card._veil.isVisible()
    card.btn_min.click()
    QTest.qWait(bits.GLIDE_MS + 150)
    assert card.geometry() == whole and card.panel.mask().isEmpty()


def test_rows_glide_to_their_places_and_leave_nothing_over_them(card):
    _start(card, 0, 1, 2)
    QTest.qWait(bits.RISE_MS + 100)
    card.set_queue([{"url": LINKS[2], "title": "Sound 2", "kind": "add"}])
    assert card._film.isVisible()   # the rows as they were, till they start
    QTest.qWait(bits.ROWS_MS // 2)
    row = next(s for s in card._film._now() if s.url == LINKS[2])
    assert card._film._new[LINKS[2]].at.y() < row.at.y() < card._film._old[LINKS[2]].at.y()
    QTest.qWait(bits.ROWS_MS + 100)
    assert not card._film.isVisible() and not card._gliding()


def test_a_rows_picture_has_round_corners(card):
    """grab() filled them in: the row went square as it glided."""
    _start(card)
    QTest.qWait(50)
    im = picture(card.cur_row).toImage()
    assert im.pixelColor(0, 0).alpha() < 128 < im.pixelColor(im.width() // 2, 4).alpha()


def test_how_many_failed_makes_room_for_what_its_up_to(card):
    """The red tag cut off "Adding 5 sounds": the number alone when there's no room."""
    _start(card, 0, 1)
    card.set_failed(LINKS[0], "add")
    card.set_done(LINKS[0], "add", False)
    QTest.qWait(parts.Outcome.SHOW_MS + 100)
    _start(card, 1, 2)
    card.card_width = lambda: 900   # (room for it in any font)
    card._fit_head()
    assert card.h_failed.text() == "1 failed"
    card.card_width = lambda: 250
    card._fit_head()
    assert card.h_failed.text() == "1" and card.h_failed.toolTip() == "1 failed"
