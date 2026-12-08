"""The player row asks for the same room whatever the sound is called."""

from __future__ import annotations

import math

from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import QApplication
from test_mainwindow import window  # noqa: F401

SHORT, LONG = "Bot tone", "A really rather long sound name for this row"


def _settle():
    for _ in range(4):
        QApplication.processEvents()


def _fit_for(w, name: str, width: int):
    w._set_np_name(name)
    w.resize(width, 760)
    _settle()
    w.fitctl._fit.reset()
    w.fitctl._refit()
    _settle()
    return set(w.fitctl._fit.applied()), w.chk_monitor.isVisible()


def icon_width(w, name: str = "Pick a sound", drop_gone: bool = False) -> int:
    """The widest window (in this font) where Sounds for others shows as its speaker icon
    (and with `drop_gone`, its ▾ has gone too): a little narrower and the whole volume
    steps aside."""
    title = w._transport_vol[1]
    for width in range(1500, 700, -10):
        _fit_for(w, name, width)
        if (title.isVisible() and title.text() == ""
                and not (drop_gone and w.vol_presets.isVisible())):
            return width
    raise AssertionError("Sounds for others never turned into its icon")


def test_a_long_name_never_takes_the_hear_it_myself_box(window):  # noqa: F811
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w._set_np_time("0:03 / 3:21")
    w.show()
    _settle()
    for width in range(900, 1140, 20):
        short = _fit_for(w, SHORT, width)
        long = _fit_for(w, LONG, width)
        assert long == short, width
    assert LONG in w.np_name.toolTip()   # cut on the row, whole in the tooltip


def test_the_name_is_cut_before_the_slider_gets_short(window):  # noqa: F811
    ns = window._name_seek
    window.tabs.setCurrentWidget(window.sounds_page)
    window.show()
    window._set_np_name(LONG)
    ns.resize(ns.minimumSizeHint().width(), ns.height())
    _settle()
    assert window.seek.width() >= ns.SEEK_MIN
    assert window.np_name.text() != LONG and window.np_name.text().endswith("…")


def test_a_name_with_room_is_shown_whole_in_unhinted_text(window):  # noqa: F811
    # Windows at 125 % / 150 % draws text unhinted: widths in fractions of a pixel.
    # Rounded down, they cut a name that fits ("Recording 1" read "Recording…").
    w = window
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    _fit_for(w, "Pick a sound", 1500)   # room for these names in any test font
    f = QFont(w.np_name.font())
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    w.np_name.setFont(f)
    for name in [f"Recording {i}" for i in range(1, 30)] + ["Airhorn", "Big boom", "Wow"]:
        w._set_np_name(name)
        _settle()
        assert w.np_name.text() == name


def test_the_time_showing_up_leaves_the_name_its_room(window):  # noqa: F811
    w = window
    ns = w._name_seek
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    for width in range(900, 1140, 20):
        w._set_np_time("")
        w._set_np_name("Pick a sound")
        w.resize(width, 760)
        _settle()
        w.fitctl._fit.reset()
        w.fitctl._refit()
        _settle()
        w._set_np_name(LONG)
        w._set_np_time("0:03 / 3:21")   # the first pad press, no resize behind it
        _settle()
        assert w.np_name.width() >= ns.NAME_MIN, width
        assert w.seek.width() >= ns.SEEK_MIN - ns.pad_right, width


def test_a_short_name_is_whole_where_sounds_for_others_turns_into_its_icon(window):  # noqa: F811
    """At about 1000 px the words "Sounds for others" give way to the speaker icon (the
    tooltip still says it), not the sound's name: it read "Pick a sou…" there."""
    w = window
    lbl = w._transport_vol[1]
    words = lbl.text()
    w.tabs.setCurrentWidget(w.sounds_page)
    w.show()
    ns = w._name_seek
    fm = QFontMetricsF(w.np_name.font())
    for width in range(900, 1140, 20):
        for name in ("Boom", "Pick a sound", "Airhorn test", "Long song test"):
            _fit_for(w, name, width)
            w._set_np_time("1:12 / 3:05")
            _settle()
            # whole when it fits the room the name asks for (in this font: test fonts
            # differ), else at least that room
            if math.ceil(fm.horizontalAdvance(name)) + 4 <= ns.NAME_MIN:
                assert w.np_name.text() == name, (width, w.np_name.text())
            else:
                assert w.np_name.width() >= ns.NAME_MIN, (width, name)
    _fit_for(w, "Pick a sound", icon_width(w))
    assert lbl.text() == "" and not lbl.pixmap().isNull()   # the icon
    assert lbl.toolTip() and lbl.accessibleName() == words
    _fit_for(w, "Pick a sound", 1400)
    assert lbl.text() == words and lbl.pixmap().isNull()   # wide again: the words
