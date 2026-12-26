"""The web search's result card: whatever a card is doing, nothing on it moves, changes size
or is cut off, at any width and in any language ("Parsing…" was cut off in Add's button)."""
import pytest

from soundboard import i18n
from soundboard.features.sounds.youtube.ytcard import ResultRow
from soundboard.online.youtube import ytdl
from soundboard.ui.kit import busy
from soundboard.ui.kit.appearance import theme

STATES = {
    "looking it up": lambda c: c.set_busy("add"),
    "queued": lambda c: c.set_queued("add"),
    "downloading": lambda c: (c.set_busy("play"), c.set_busy("add"), c.set_progress(0.5)),
    "converting": lambda c: c.set_progress(-1),
    "added": lambda c: c.set_done("add", True),
    "played": lambda c: c.set_done("play", True),
    "playing": lambda c: c.set_now("playing"),
    "paused": lambda c: c.set_now("paused"),
    "stopped": lambda c: c.set_now(""),
    "loading a preview": lambda c: c.set_busy("preview"),
    "didn't preview": lambda c: c.set_done("preview", False),
    "previewing": lambda c: c.set_previewing(True),
}


def _hit(**kw):
    return ytdl.Result("vid0xxxxxxx", "A title long enough to go onto a second line", "Channel",
                       213.0, views=12_345_678, **kw)


def _places(card):
    return {n: getattr(card, n).geometry().getRect()
            for n in ("thumb", "title", "sub", "stats", "btn_play", "btn_preview", "btn_add")}


def _check_inside(card, why):
    edge = card.contentsRect()
    for n in ("sub", "stats", "btn_play", "btn_preview", "btn_add"):
        w = getattr(card, n)
        if w.isHidden():
            continue
        assert edge.left() < w.x() and w.geometry().right() < edge.right(), (why, n)
        if n.startswith("btn") and w.text():   # its words and icon, all of them
            need = w.fontMetrics().horizontalAdvance(w.text()) + w.iconSize().width()
            assert need <= w.width() - 8, (why, n, w.text())


@pytest.mark.parametrize("width", [210, 238, 260, 430])
def test_no_state_moves_or_cuts_anything(qapp, width):
    card = ResultRow(_hit())
    card.setFixedWidth(width)
    card.show()
    qapp.processEvents()
    at_rest = _places(card)
    _check_inside(card, "at rest")
    for name, go in STATES.items():
        go(card)
        qapp.processEvents()
        assert _places(card) == at_rest, name
        _check_inside(card, name)


def test_every_languages_words_fit(qapp):
    try:
        for code in i18n.codes():
            i18n.set_language(code)
            for kw in ({}, {"source": ytdl.PLAYLIST, "link": "https://example.com/p"}):
                card = ResultRow(_hit(**kw))
                card.show()
                for width in (210, 260, 330, 430):
                    card.setFixedWidth(width)
                    qapp.processEvents()
                    for now in ("playing", "paused", "") if not kw else ("",):
                        card.set_now(now)
                        _check_inside(card, (code, width, now))
                    for b in (card.btn_play, card.btn_add):   # said, even with only an icon
                        assert b.accessibleName() and b.toolTip()
                card.hide()
                card.deleteLater()
    finally:
        i18n.set_language("en")


def test_a_failure_is_said_on_the_picture_and_the_button_works_again(qapp, monkeypatch):
    monkeypatch.setattr(busy, "FLASH_MS", 0)
    card = ResultRow(_hit())
    card.set_busy("add")
    card.set_done("add", False)
    assert card.thumb.note == "Didn't add" and not busy.is_busy(card.btn_add)
    qapp.processEvents()
    assert card.thumb.note == "" and card.btn_add.accessibleName() == "Add"


@pytest.mark.parametrize("light, dark", [
    (lambda c: c._hover(True), lambda c: c._hover(False)),
    (lambda c: c.set_now("playing"), lambda c: c.set_now(""))], ids=["hovered", "playing"])
def test_buttons_have_an_edge_on_a_lit_up_card(qapp, light, dark):
    """In every theme: a lit card's colour is nearly its buttons' (Dark: 1.01 to 1), so the
    icons sat on nothing."""
    was = theme.current_name
    try:
        for name in theme.THEMES:
            theme.set_current(name)
            card = ResultRow(_hit())
            edge = f"border:1px solid {theme.T['border_hi']}"
            quiet = (card.btn_preview, card.btn_add)
            assert theme._contrast(theme.T["border_hi"], theme.T["card_hi"]) >= 1.7, name
            light(card)
            assert all(edge in b.styleSheet() for b in quiet), name
            card.set_busy("add")   # a busy one too
            assert edge in card.btn_add.styleSheet(), name
            dark(card)
            if theme.polished():
                assert not any(edge in b.styleSheet() for b in quiet), name
    finally:
        theme.set_current(was)
