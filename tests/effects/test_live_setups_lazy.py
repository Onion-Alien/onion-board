"""My voice combos in Radio's and Apps' Live controls when those tabs are made after the
window (TabControl.LAZY): their button is wired once the real tab is made, so the combos
show there as on Sounds."""
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.voices import voicesetups
from soundboard.ui.window import taboff

LAZY_TABS = True   # (test_mainwindow.window: leave them unmade)
ROBOT = {"robot": {"on": True, "freq": 100, "noise": 0.2, "mix": 1}}


def test_combos_show_in_radio_and_apps_made_later(window, app_dir):  # noqa: F811
    w = window
    voicesetups.Store().put("Robot squad", {"fx": "Robot", "effects": ROBOT})
    for key in ("apps", "radio"):
        w.set_option("tabs_off", [k for k in w.cfg.tabs_off if k != key])
    w.tabctl._swap_tab("apps")
    w.netctl._radio_follow_switch()
    for key in ("apps", "radio"):
        assert isinstance(getattr(w, key), taboff.TabLoading), key
        w.tabctl.load_tab(key)
        btn = w.livesetups.button(key)
        assert btn is not None, key
        btn._open()
        try:
            assert set(btn._setup_chips) == {"", "Robot squad"}, key
            assert btn._setup_chips[""].isChecked()
            btn._setup_chips["Robot squad"].click()
            assert w.livesetups.names[key] == "Robot squad", key
            assert "Robot squad" in btn.text()
        finally:
            w.live_dock.set_open(False)
            w.livesetups.pick(key, "")
