"""Radio, Apps, Store and Pocket are made the first time they're opened (TabControl.LAZY):
a circle going round stands in until then, and a board that never opens them never
builds them."""
import time

from PySide6.QtWidgets import QApplication

from soundboard.ui.window import taboff
from soundboard.ui.window.tabcontrol import TAB_INDEX
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)


def _wait(cond):
    end = time.monotonic() + 3
    while not cond() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert cond()


def test_lazy_tabs_wait_for_first_open(window):  # noqa: F811
    w = window
    for key in ("apps", "store", "pocket", "radio"):
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    for key in ("apps", "store", "pocket"):
        w.tabctl._swap_tab(key)
    w.netctl._radio_follow_switch()
    for key in w.tabctl.LAZY:
        assert isinstance(getattr(w, key), taboff.TabLoading), key
    # Voice and Triggers are always made: the voice changer and Onion Watch run from them
    assert not isinstance(w.voice, taboff.TabLoading)
    assert not isinstance(w.triggers, taboff.TabLoading)
    for key in ("apps", "store", "pocket", "radio"):
        page = w.radio_page if key == "radio" else getattr(w, key)
        w.tabs.setCurrentWidget(page)
        _wait(lambda k=key: not isinstance(getattr(w, k), taboff.TabLoading))
        assert w.tabs.currentIndex() == TAB_INDEX[key], key   # still on it once made
        made = getattr(w, key)
        QApplication.processEvents()
        assert getattr(w, key) is made   # made once, kept


def test_load_tab_makes_it_at_once(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "store"])
    w.tabctl._swap_tab("store")
    assert isinstance(w.store, taboff.TabLoading)
    store = w.tabctl.load_tab("store")
    assert store is w.store and type(store).__name__ == "StoreTab"
    assert w.tabctl.load_tab("store") is store


def test_switched_off_lazy_tab_is_the_off_stand_in(window):  # noqa: F811
    w = window
    w.tabctl.set_tab_on("apps", False)
    assert type(w.apps) is taboff.TabOff
    assert w.tabctl.load_tab("apps") is w.apps
