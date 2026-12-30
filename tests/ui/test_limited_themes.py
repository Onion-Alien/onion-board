"""Limited-edition themes (Halloween, Fireworks, Christmas, Northern Lights): on offer
from their first day (if they have one) until their last, kept for good by whoever used
one in time, gone for everyone else after; their tag and lantern logo."""
import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.style import palettes
from soundboard.ui.kit.appearance import theme

DAY = datetime.timedelta(days=1)


def _last():
    return theme.LIMITED["Halloween"]


def test_the_limited_ones_are_the_first_cards():
    assert theme.GROUPS[0][1][:4] == ["Northern Lights", "Christmas", "Fireworks", "Halloween"]
    assert {"Northern Lights", "Christmas", "Fireworks", "Halloween"} <= set(theme.LIMITED)


def test_fireworks_is_on_all_november_then_gone(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    nov1, nov30 = datetime.date(2026, 11, 1), datetime.date(2026, 11, 30)
    assert theme.LIMITED["Fireworks"] == nov30
    assert theme.offered("Fireworks", nov1) and theme.offered("Fireworks", nov30)
    assert not theme.offered("Fireworks", nov30 + DAY)
    assert not theme.offered("Halloween", nov1)   # one season gives way to the next
    assert theme.keep("Fireworks", nov30) and theme.offered("Fireworks", nov30 + 365 * DAY)


def test_christmas_is_on_all_december_then_gone(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    dec1, dec31 = datetime.date(2026, 12, 1), datetime.date(2026, 12, 31)
    assert theme.LIMITED["Christmas"] == dec31
    assert theme.offered("Christmas", dec1) and theme.offered("Christmas", dec31)
    assert not theme.offered("Christmas", dec31 + DAY)
    assert not theme.offered("Fireworks", dec1)   # one season gives way to the next
    assert theme.keep("Christmas", dec31) and theme.offered("Christmas", dec31 + 365 * DAY)


def test_northern_lights_takes_over_from_christmas_on_new_years_day(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    monkeypatch.setattr(theme, "LIMITED_FROM", palettes.LIMITED_FROM)   # (off in other tests)
    jan1, jan31 = datetime.date(2027, 1, 1), datetime.date(2027, 1, 31)

    def limited(day):
        return [n for __, ns in theme.groups(day) for n in ns if n in theme.LIMITED]
    assert limited(jan1 - DAY) == ["Christmas"]   # shipped in December, but not shown yet
    assert not theme.keep("Northern Lights", jan1 - DAY)
    assert limited(jan1) == limited(jan31) == ["Northern Lights"]
    assert limited(jan31 + DAY) == []
    monkeypatch.setattr(theme, "_today", lambda: jan1 - DAY)
    assert theme.set_current("Northern Lights") == theme.DEFAULT
    monkeypatch.setattr(theme, "_today", lambda: jan1)
    assert theme.set_current("Northern Lights") == "Northern Lights"
    assert theme.keep("Christmas", jan1 - DAY)   # whoever used Christmas in time keeps it
    assert limited(jan1) == ["Northern Lights", "Christmas"]


def test_on_offer_until_its_last_day_then_gone(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    assert theme.on_offer("Halloween", _last())
    assert theme.offered("Halloween", _last())
    assert not theme.on_offer("Halloween", _last() + DAY)
    assert not theme.offered("Halloween", _last() + DAY)
    names = [n for __, ns in theme.groups(_last() + DAY) for n in ns]
    assert "Halloween" not in names and "Dark" in names
    assert not theme.on_offer("Dark") and theme.offered("Dark", _last() + DAY)


def test_used_in_time_its_kept_for_good(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    assert not theme.keep("Halloween", _last() + DAY)   # too late: nothing to keep
    assert theme.keep("Halloween", _last())
    assert not theme.keep("Halloween", _last())          # (once)
    later = _last() + 365 * DAY
    assert theme.offered("Halloween", later)
    assert "Halloween" in [n for __, ns in theme.groups(later) for n in ns]
    assert not theme.keep("Dark")


def test_a_missed_limited_theme_falls_back_to_the_default(monkeypatch):
    monkeypatch.setattr(theme, "kept", set())
    monkeypatch.setattr(theme, "_today", lambda: _last() + DAY)
    assert theme.set_current("Halloween") == theme.DEFAULT
    theme.kept.add("Halloween")
    assert theme.set_current("Halloween") == "Halloween"


def test_using_it_in_the_app_keeps_and_saves_it(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(theme, "kept", set())
    window.themectl.apply_theme("Halloween")
    assert window.cfg.kept_themes == ["Halloween"]
    window.themectl.apply_theme("Dark")
    assert window.cfg.kept_themes == ["Halloween"]   # switching away keeps it


def test_the_card_has_the_tag_and_says_until_when(qapp, monkeypatch):
    from soundboard.ui.kit.appearance.themecards import ThemeCard, limited_tip
    monkeypatch.setattr(theme, "kept", set())
    card, plain = ThemeCard("Halloween"), ThemeCard("Dark")
    assert card.toolTip() == limited_tip("Halloween") and "31" in card.toolTip()
    assert card.accessibleDescription() == card.toolTip()   # a screen reader hears the date too
    assert plain.toolTip() == ""
    theme.kept.add("Halloween")
    active_kept = limited_tip("Halloween")
    assert active_kept != card.toolTip()   # now: yours to keep
    active_img = card.grab().toImage()
    # Once the limited period has ended, the card explains others can't get it anymore
    # and switches its tag from the active purple-orange ribbon to the gold Unlocked one.
    monkeypatch.setattr(theme, "_today", lambda: _last() + DAY)
    past_card = ThemeCard("Halloween")
    assert past_card.toolTip() == limited_tip("Halloween")
    assert past_card.toolTip() != active_kept
    assert "others" in past_card.toolTip().lower() and "unlocked" in past_card.toolTip().lower()
    assert past_card.accessibleDescription() == past_card.toolTip()
    assert past_card.grab().toImage() != active_img


@pytest.mark.parametrize("past", [False, True], ids=["limited", "unlocked"])
@pytest.mark.parametrize("words", ["Limited edition", "إصدار محدود"], ids=["english", "arabic"])
def test_the_tags_words_stay_in_its_pill_right_to_left(qapp, monkeypatch, words, past):
    """In a right-to-left app (Arabic) the words hung out of the pill's right-hand end:
    the whole tag is drawn the same whichever way the app reads."""
    from soundboard.ui.kit.appearance import themecards
    monkeypatch.setattr(themecards, "_", lambda text, **kw: words)
    drawn = []
    for way in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        img = QImage(260, 40, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setLayoutDirection(way)
        themecards.paint_limited_tag(p, 10, 10, qapp.font(), 200, past=past)
        p.end()
        drawn.append(img)
    assert drawn[0] == drawn[1]


def test_halloween_carves_the_logo_into_a_lantern(qapp):
    t = theme.THEMES["Halloween"]
    lantern = theme.logo_pixmap(64, t["accent"], t["accent2"]).toImage()
    onion = theme.logo_pixmap(64, "#ff7517", t["accent2"]).toImage()   # any other pair
    assert lantern != onion
    centre = lantern.pixelColor(32, 40)   # pumpkin orange / candlelight, not white
    assert centre.red() > 200 and centre.blue() < 120


def test_christmas_turns_the_logo_into_a_bauble(qapp):
    t = theme.THEMES["Christmas"]
    bauble = theme.logo_pixmap(64, t["accent"], t["accent2"]).toImage()
    onion = theme.logo_pixmap(64, "#e8414e", t["accent2"]).toImage()   # any other pair
    assert bauble != onion
    corner = bauble.pixelColor(10, 10)   # pine-green night tile, not coral
    assert corner.green() > corner.red()
    centre = bauble.pixelColor(32, 38)   # crimson bauble, not white
    assert centre.red() > 170 and centre.green() < 110
