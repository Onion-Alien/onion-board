"""The first opens got ready right after the loading screen (SettingsControl.warm_first_opens):
Edit voice, Voice, Edit sound, the Sounds tab's Live controls and the small ones laid out
and drawn while hidden. Nothing shows, nothing is counted, and each still opens as before.
Radio, Apps and the Store aren't made yet (TabControl.LAZY): warming leaves them unmade, so
nothing a first show starts runs (Radio's stations, the Store's list)."""
import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QWidget

from soundboard import __version__
from engine.playback import engine
from soundboard.control.hotkeys import winkeys
from soundboard.core.reports import usage
from soundboard.sounds.library import SR, Config, SoundMeta
from soundboard.features.radio.radiopanel import RadioTab
from soundboard.features.store.storetab import StoreTab
from soundboard.features.settings import settingscontrol
from soundboard.ui.window.appearance import fitcontrol
from soundboard.ui.window import taboff
from soundboard.ui.window import mainwindow as main


@pytest.fixture
def win(qapp, app_dir, monkeypatch):
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n, _k=name: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    monkeypatch.setattr(fitcontrol, "SETTLE_MS", 10 ** 7)
    sounds = []
    for i, name in enumerate(("Boom", "Airhorn")):
        p = app_dir / f"{name}.wav"
        t = np.arange(SR // 10) / SR
        sf.write(p, np.stack([np.sin(2 * np.pi * 440 * t)] * 2, 1) * 0.3, SR)
        sounds.append(SoundMeta(id=f"s{i}", name=name, file=str(p)))
    # every tab on (the Store is off for a new user), the guide done
    Config(sounds=sounds, mic_first=True, stats_version=__version__, tabs_off=[],
           setup_done=True).save()
    w = main.MainWindow()
    w.soundctl._load_thread.join(15)
    w.load_triggers()
    w.tabctl.load_tab("voice")   # exercise explicit warming with Voice already open
    yield w
    from PySide6.QtCore import QTimer
    from soundboard.ui.kit.dialogs import modalframe
    guard = modalframe._opened
    modalframe._opened = lambda dlg: QTimer.singleShot(0, dlg, dlg.reject)
    try:
        w.close()
    finally:
        modalframe._opened = guard


class _Shows(QObject):
    """Every widget that got a Show event."""

    def __init__(self):
        super().__init__()
        self.shown: list[QWidget] = []

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Type.Show and isinstance(obj, QWidget):
            self.shown.append(obj)
        return False


def _spy(monkeypatch):
    """The widgets laid out ahead, from here on."""
    done, polish = [], settingscontrol._polish
    monkeypatch.setattr(settingscontrol, "_polish",
                        lambda wid, size=None: (done.append(wid), polish(wid, size)))
    return done


def _targets(w):
    fx = w.voice.fx
    return {"Edit voice": fx.dlg, "Voice": w.voice, "Edit sound": w.setctl._spare_editor,
            "About": w.about_menu}


def test_first_opens_got_ready_hidden(win, qapp, monkeypatch):
    """As app.main does it: a step at a time while the sounds load, the rest once the
    window is up, all behind the loading screen."""
    starts, loads, counted = [], [], []
    monkeypatch.setattr(RadioTab, "start", lambda self, *a, **k: starts.append(self))
    monkeypatch.setattr(StoreTab, "reload", lambda self, *a, **k: loads.append(self))
    shows = _Shows()
    qapp.installEventFilter(shows)
    try:
        done = _spy(monkeypatch)
        early = 0
        while win.setctl.warm_first_opens(early=True):   # (the window isn't up yet)
            early += 1
        assert early >= 5 and not win.isVisible()   # (Radio and Apps: not made yet)
        assert win.voice.fx.dlg in done
        assert win.radio_page not in done   # (the tabs' size isn't known yet)
        win.setctl.preload_dialogs()
        win.resize(1280, 760)
        win.show()
        qapp.processEvents()
        monkeypatch.setattr(usage, "used", lambda key: counted.append(key))
        monkeypatch.setattr(usage, "note", lambda one: counted.append(one))
        tab, size = win.tabs.currentWidget(), win.size()
        shows.shown.clear()
        assert win.setctl.warm_first_opens()
        qapp.processEvents()
    finally:
        qapp.removeEventFilter(shows)
    assert not win.setctl._warms and not win.setctl.warm_first_opens()   # all done, once
    for key in ("radio", "apps", "store", "pocket"):   # still not made
        assert isinstance(getattr(win, key), taboff.TabLoading), key
    targets = _targets(win)
    for name, t in targets.items():   # done: styled, laid out, still hidden
        assert t is not None and t in done and not t.isVisible(), name
    seen = set(shows.shown)
    # (a scroll bar inside one may get a Show of its own while it stays hidden)
    assert not seen & {*targets.values(), win.radio, *win.voice.findChildren(QWidget)}
    assert not [s for s in seen if s.isWindow() and s is not win]   # no window came up
    assert win.voice.fx.dlg.parentWidget() is win   # where it opens (open_tweak)
    assert not starts and not loads and not counted
    assert not win.engine.playing()
    assert win.tabs.currentWidget() is tab and win.size() == size
    assert not win.setctl.settings_open()
    # and each still opens as before
    fx = win.voice.fx
    fx.open_tweak()
    qapp.processEvents()
    assert fx.dlg.isVisible()
    fx.dlg.reject()
    win.tabs.setCurrentWidget(win.radio_page)
    win.tabctl.load_tab("radio")   # (made on its first open)
    qapp.processEvents()
    assert starts   # the first show loads the stations, as before
    d = win.editctl.edit(win.cfg.sounds[0].id)
    assert d is targets["Edit sound"] and d.isVisible()
    d.reject()
    qapp.processEvents()


def test_the_rest_waits_for_the_window(win, qapp, monkeypatch):
    """Started with Windows into the tray, nothing calls it; and without the window
    up, the steps that need it are left for later."""
    done = _spy(monkeypatch)
    assert not win.setctl.warm_first_opens()
    assert not done


def test_a_warm_that_fails_leaves_the_others(win, qapp, monkeypatch):
    def broken():
        raise RuntimeError("boom")
    monkeypatch.setattr(win.setctl, "_edit_voice_steps", lambda: [(True, broken)])
    win.show()
    qapp.processEvents()
    done = _spy(monkeypatch)
    assert win.setctl.warm_first_opens()
    assert win.voice in done and win.voice.fx.dlg not in done
    assert QApplication.activePopupWidget() is None


@pytest.mark.parametrize("during_startup", [True, False])
def test_other_settings_pages_wait_until_startup_finishes(win, qapp, monkeypatch,
                                                        during_startup):
    """Event pumps behind a slow loading screen must not start the optional page
    builds. Tray and runtime preloads keep their existing timer."""
    sc = win.setctl
    queued = []
    single_shot = settingscontrol.QTimer.singleShot

    def schedule(ms, *args):
        if args[-1] == sc._preload_next_page:
            queued.append((ms, args[-1]))
        else:
            single_shot(ms, *args)

    monkeypatch.setattr(settingscontrol.QTimer, "singleShot", schedule)
    sc.preload_dialogs(warm_pages=not during_startup)
    assert sc._settings_kept is not None and sc._spare_editor is not None
    pages = list(sc._preload_pages)
    assert pages
    if during_startup:
        # The same event pumps as startup, after the window is shown but while the
        # loading screen still covers the explicit first-use warm-ups.
        win.show()
        qapp.processEvents()
        sc.warm_settings()
        qapp.processEvents()
        assert not queued and sc._preload_pages == pages
        sc.start_page_preload()
    assert len(queued) == 1 and queued[0][0] == 1500
    queued.pop(0)[1]()
    assert sc._preload_pages == pages[1:]
    assert queued and queued[0][0] == 150


def test_preload_next_page_polishes_only_the_new_page(win, qapp, monkeypatch):
    sc = win.setctl
    polished = []
    real_polish = settingscontrol._polish

    def spy_polish(w, size=None):
        polished.append((w, size))
        return real_polish(w, size)

    monkeypatch.setattr(settingscontrol, "_polish", spy_polish)
    monkeypatch.setattr(settingscontrol.QTimer, "singleShot", lambda *a, **kw: None)
    sc.preload_dialogs(warm_pages=False)
    dlg = sc._settings_kept
    assert dlg is not None and sc._preload_pages
    first_idx = sc._preload_pages[0]
    polished.clear()

    win.fitctl.live(True)
    sc._preload_next_page()
    assert not polished and sc._preload_pages[0] == first_idx
    win.fitctl.live(False)
    sc._preload_next_page()
    assert polished == [(dlg._tab_area(first_idx), None)]

    # Quitting stops any queued preload step immediately.
    remaining = list(sc._preload_pages)
    win._quitting = True
    polished.clear()
    sc._preload_next_page()
    assert not polished and sc._preload_pages == remaining


def test_lite_mode_builds_nothing_ahead(win, qapp, monkeypatch):
    """Lite mode: no Settings or Edit sound waiting closed in RAM, and the warm-ups
    leave the Live controls pop-ups, the About menu and a toast to their first open.
    Each still opens."""
    from soundboard.ui.kit import lite
    monkeypatch.setattr(lite, "_on", True)
    sc = win.setctl
    done = _spy(monkeypatch)
    while sc.warm_first_opens(early=True):
        pass
    sc.preload_dialogs(warm_pages=False)
    assert sc._settings_kept is None and sc._spare_editor is None
    win.show()
    qapp.processEvents()
    sc.warm_settings()
    sc.warm_first_opens()
    assert win.voice.fx.dlg in done   # (it exists anyway)
    assert win.about_menu not in done
    assert win.speed_btn.pop not in done
    dlg = sc.open_settings()
    assert dlg is not None and sc.settings_open()
    sc.close_settings()
    qapp.processEvents()
    d = win.editctl.edit(win.cfg.sounds[0].id)
    assert d is not None and d.isVisible()
    d.reject()
    qapp.processEvents()


def test_settings_built_again_after_a_search_builds_one_page(win, qapp, monkeypatch):
    """A Settings closed with text in its search box can't be kept: the one made ahead
    in its place builds its first page only, as at start (not every page)."""
    monkeypatch.setattr(settingscontrol, "REBUILD_MS", 0)
    sc = win.setctl
    calls = []
    monkeypatch.setattr(sc, "_prebuild_settings", lambda **k: calls.append(k))
    win.show()
    dlg = sc.open_settings()
    dlg.search_box.setText("mic")
    sc.close_settings()
    for _ in range(5):
        qapp.processEvents()
    assert calls == [{"warm_pages": False}]
