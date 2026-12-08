"""Active voice toolbars (voice changer, AI voices, Languages) stay pinned at
the bottom of the Voice tab on every sub-tab, even at minimum window height."""
from PySide6.QtWidgets import QApplication

from soundboard.ui.window.tabcontrol import TAB_KEYS
from test_mainwindow import window  # noqa: F401  (the real MainWindow)


def _settle():
    for _ in range(10):
        QApplication.processEvents()


def test_active_voice_bars_stay_pinned_at_minimum_height(window, monkeypatch):  # noqa: F811
    w = window
    w.resize(1700, 1000)
    w.show()
    w.tabs.setCurrentIndex(TAB_KEYS.index("voice"))
    v = w.voice
    v.show_tab("ai")
    monkeypatch.setattr(v, "_show_problem", lambda why: None)   # no mic on a test PC
    v.fx._tile["Robot"].click()
    b = v.ai.b_start   # on without the add-on's helper
    b.blockSignals(True)
    b.setChecked(True)
    b.blockSignals(False)
    v.ai.show_picked_row()
    monkeypatch.setattr(v.lang_bar, "_is_on", lambda: True)
    v.lang_bar.show_picked_row(True)
    v._emit_active()
    v._update_bar()
    _settle()
    bars = [p.picked for _k, p in v._barred()]
    assert len(bars) == 3
    assert all(p.isVisible() and p.property("pinned") for p in bars)
    for size in ((1100, 800), (986, 623), (560, 700)):
        w.resize(*size)
        _settle()
        assert not w.fitctl.is_mini(), size
        assert all(p.isVisible() and p.property("pinned") for p in bars), size
    # With the Voice changer on alone (the common setup), it stays pinned down to the
    # window's minimum non-mini height as well.
    monkeypatch.setattr(v.lang_bar, "_is_on", lambda: False)
    for key in ("ai", "lang"):
        v._bar_ctl[key][1].click()
    _settle()
    two = [p.picked for k, p in v._barred() if k == "fx"]
    for size in ((1006, 580), (986, 623)):
        w.resize(*size)
        _settle()
        assert not w.fitctl.is_mini(), size
        assert all(p.isVisible() and p.property("pinned") for p in two), size
    w.resize(1700, 1000)
    _settle()
    assert all(p.isVisible() and p.property("pinned") for p in two)
    # all off with their ✕: bars hide when turned off
    v._bar_ctl["fx"][1].click()
    _settle()
    assert not any(p.isVisible() for p in bars)
    assert v._scroll.minimumHeight() == 0
