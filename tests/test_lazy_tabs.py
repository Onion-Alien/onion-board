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


def test_first_open_makes_it_a_piece_at_a_time(window, monkeypatch):  # noqa: F811
    """A first open makes the tab over many short turns of the event loop, after its
    circle is drawn, so the circle keeps turning: in one go it held the window for
    seconds on a busy PC."""
    w = window
    for key in ("apps", "radio"):
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    w.tabctl._swap_tab("apps")
    w.netctl._radio_follow_switch()
    turns = []
    step = w.tabctl._step
    monkeypatch.setattr(w.tabctl, "_step", lambda k: (turns.append(k), step(k)))
    for key in ("apps", "radio"):
        turns.clear()
        loading = getattr(w, key)
        page = w.radio_page if key == "radio" else loading
        w.tabs.setCurrentWidget(page)
        assert not turns   # nothing made before the circle is drawn
        _wait(lambda k=key: not isinstance(getattr(w, k), taboff.TabLoading))
        assert len(turns) > 1, key
        assert w.tabs.currentIndex() == TAB_INDEX[key] and not getattr(w, key).isHidden()


def test_load_tab_mid_make_finishes_it(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "apps"])
    w.tabctl._swap_tab("apps")
    w.tabs.setCurrentWidget(w.apps)
    _wait(lambda: "apps" in w.tabctl._make_start)   # begun, not done
    apps = w.tabctl.load_tab("apps")
    assert type(apps).__name__ == "AppsTab" and apps is w.apps
    assert "apps" not in w.tabctl._making and "apps" not in w.tabctl.made
    QApplication.processEvents()
    assert w.apps is apps   # the steps left over don't make a second one


def test_switched_off_while_made_drops_it(window):  # noqa: F811
    w = window
    w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != "apps"])
    w.tabctl._swap_tab("apps")
    w.tabs.setCurrentWidget(w.apps)
    _wait(lambda: "apps" in w.tabctl._make_start)
    w.tabctl.set_tab_on("apps", False)
    _wait(lambda: "apps" not in w.tabctl._making)
    assert type(w.apps) is taboff.TabOff and not w.tabctl.made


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
