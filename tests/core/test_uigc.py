"""Garbage collection runs on the UI thread only (soundboard.core.runtime.uigc)."""
import gc
import threading
import time
import weakref

from PySide6.QtCore import QObject, QTimer

from soundboard.core.runtime import uigc

# for DEEP_S / DEEP_MAX_S: due at once. Not 0: before Python 3.13 time.monotonic() moves only
# every 15.6 ms on Windows, and with no time passed yet nothing was due
OVERDUE = -1


def dropped_cycle():
    """A QObject with a running timer, kept alive only by a reference cycle."""
    class Holder:
        pass
    h = Holder()
    h.me = h
    h.obj = QObject()
    h.timer = QTimer(h.obj)
    h.timer.start(1000)
    return weakref.ref(h)


def test_a_cycle_is_never_collected_on_another_thread(qapp):
    assert not gc.isenabled()                  # the app's UiCollector; conftest for tests
    # the older generations' counts go up only as younger ones are collected: set them
    # here, not by whatever the tests before this one happened to collect
    for gen in (1, 1, 0, 0):
        gc.collect(gen)
    held = dropped_cycle()

    kept = []

    def busy():                                # allocates far past every threshold
        junk = []
        for _ in range(200_000):
            junk.append([])
            if len(junk) > 1000:
                junk.clear()
        # ...and keeps some: the count is of objects made minus freed, and with all of
        # them freed again it could end at 0 (nothing due: the test failed, now and then)
        kept.extend([] for _ in range(5000))
    t = threading.Thread(target=busy)
    t.start()
    t.join(30)
    assert held() is not None                  # not freed there: its timer would dangle
    assert uigc.collect_due((1, 1, 1)) == 2    # due: collected here, on the UI thread
    assert held() is None


def test_nothing_is_collected_before_its_threshold(qapp):
    gc.collect()
    assert uigc.collect_due((10**9, 10, 10)) == -1


def test_the_collector_checks_on_a_timer(qapp):
    c = uigc.UiCollector(interval_ms=10, freeze=False)
    try:
        assert c._timer.isActive() and not gc.isenabled()
        held = dropped_cycle()
        c.thresholds = (0, 0, 0)
        end = threading.Event()
        QTimer.singleShot(200, end.set)
        while held() is not None and not end.is_set():
            qapp.processEvents()
        assert held() is None
    finally:
        c._timer.stop()                        # (not stop(): gc stays off for the suite)
        c.deleteLater()


def test_the_collector_checks_less_often_while_nothing_plays(qapp):
    """Nothing playing, a pause can't be heard: 2 checks a second instead of 10, and
    back to 10 on the first check that finds something playing."""
    quiet = [True]
    c = uigc.UiCollector(interval_ms=uigc.INTERVAL_MS, quiet=lambda: quiet[0], freeze=False)
    try:
        c.check()
        assert c._timer.interval() == uigc.QUIET_MS
        quiet[0] = False
        c.check()
        assert c._timer.interval() == uigc.INTERVAL_MS
    finally:
        c._timer.stop()                        # (not stop(): gc stays off for the suite)
        c.deleteLater()


def test_what_a_thread_held_is_let_go_of_on_the_ui_thread(qapp):
    """A tab switched off while its thread works: the thread's target held the last
    reference, and the tab (with the Qt objects only it held) was freed there."""
    freed_on = []

    class Tab:
        def __init__(self):
            self.timer = QTimer()   # held by Python only, as a tab's parts can be

        def work(self, _arg):
            pass

        def __del__(self):
            freed_on.append(threading.current_thread())

    uigc.let_go()
    t = threading.Thread(target=Tab().work, args=(Tab(),))
    t.start()
    t.join(10)
    assert freed_on == []                      # handed over, not freed on the thread
    assert uigc.let_go() == 1
    assert freed_on == [threading.main_thread()] * 2


def test_a_thread_run_on_the_ui_thread_lets_go_at_once(qapp):
    freed = []

    class Job:
        def work(self):
            pass

        def __del__(self):
            freed.append(1)

    threading.Thread(target=Job().work).run()
    assert freed == [1]


def test_full_collections_skip_whats_set_aside_till_its_quiet(qapp, monkeypatch):
    """A collection holds Python's lock and the audio callbacks wait it out: a full
    one over the whole app took ~30 ms, a skip in the sound playing. What's alive when
    the collector starts is set aside, so the usual collections only go through what's
    new, and all of it is gone through only while nothing plays (or after DEEP_MAX_S)."""
    old = dropped_cycle()                      # made before: set aside
    quiet = [False]
    c = uigc.UiCollector(interval_ms=10**6, quiet=lambda: quiet[0], warm=lambda: True)
    try:
        assert gc.get_freeze_count() > 0
        new = dropped_cycle()
        c.thresholds = (0, 0, 0)
        c.check()
        gc.collect(2)                          # even a full collection (not a deep one)...
        assert new() is None and old() is not None   # ...goes through what's new only
        monkeypatch.setattr(uigc, "DEEP_S", OVERDUE)
        c.check()                              # a sound playing: still no deep sweep
        assert old() is not None
        quiet[0] = True
        assert c.check() == 3 and old() is None   # quiet: everything gone through
        assert gc.get_freeze_count() > 0       # ...and set aside again
        quiet[0] = False
        monkeypatch.setattr(uigc, "DEEP_MAX_S", OVERDUE)
        old = dropped_cycle()
        gc.freeze()
        assert c.check() == 3 and old() is None   # never quiet: after DEEP_MAX_S anyway
    finally:
        c._timer.stop()                        # (not stop(): gc stays off for the suite)
        c.deleteLater()
        gc.unfreeze()


def test_a_deep_sweep_waits_till_the_app_is_in_ram(qapp, monkeypatch):
    """A deep sweep touches every object: with the app in the background on a PC short
    of memory, Windows had moved them out to disk and the sweep read them all back with
    Python's lock held (every thread stuck for 10 s or more). It waits for `warm`, even
    past DEEP_MAX_S, and the freeze report can tell how long the last one took."""
    warm = [False]
    c = uigc.UiCollector(interval_ms=10**6, warm=lambda: warm[0])
    try:
        monkeypatch.setattr(uigc, "DEEP_S", OVERDUE)
        monkeypatch.setattr(uigc, "DEEP_MAX_S", OVERDUE)
        old = dropped_cycle()
        gc.freeze()
        assert c.check() != 3 and old() is not None   # cold: no deep sweep
        warm[0] = True
        assert c.check() == 3 and old() is None
        end, took = uigc.last_deep
        assert 0 <= took < 5 and time.monotonic() - end < 5
    finally:
        c._timer.stop()
        c.deleteLater()
        gc.unfreeze()


def test_a_deep_sweep_waits_after_the_app_comes_back(qapp, monkeypatch):
    """Back in front from the tray or from behind a game, most of the app is still on
    disk: an overdue deep sweep on the first tick read it all back (2.7.1: `gc-sweep`,
    `paging`). Away AWAY_S or more, the next one is a full DEEP_S after coming back."""
    from PySide6.QtCore import Qt
    active = Qt.ApplicationState.ApplicationActive
    inactive = Qt.ApplicationState.ApplicationInactive
    c = uigc.UiCollector(interval_ms=10**6, warm=lambda: True)
    try:
        monkeypatch.setattr(uigc, "DEEP_MAX_S", 0)   # long overdue
        now = time.monotonic()
        c._deep_at = now - 10**6                   # (a just-booted PC: monotonic() is small)
        c.state_changed(inactive, now - 5)             # a quick alt-tab: still due
        c.state_changed(active, now)
        assert c.check() == 3
        c._deep_at = now - 10**6
        c.state_changed(inactive, now - uigc.AWAY_S - 600)   # an evening in the tray
        c.state_changed(inactive, now - 60)          # (Hidden after Inactive: the first counts)
        c.state_changed(active, now)
        assert c._deep_at == now
        monkeypatch.setattr(uigc, "DEEP_MAX_S", 3600)
        assert c.check() != 3                          # back: not yet
        c._deep_at = now - uigc.DEEP_S - 1
        assert c.check() == 3                          # DEEP_S later: swept
        qapp.applicationStateChanged.emit(inactive)   # hooked to Qt's own signal
        assert c._away_at is not None
    finally:
        c._timer.stop()
        c.deleteLater()
        gc.unfreeze()


def test_a_start_behind_another_window_counts_as_away(qapp, monkeypatch):
    """Started in the tray or behind a game, no change of state ever says the app is away:
    the first look at it after DEEP_S ran the deep sweep at once, reading the app back
    from disk. It's a full DEEP_S after coming to the front, as after any time away."""
    from types import SimpleNamespace

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    active = Qt.ApplicationState.ApplicationActive
    now, state = [1000.0], [Qt.ApplicationState.ApplicationInactive]
    monkeypatch.setattr(uigc, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(uigc, "last_deep", uigc.last_deep)   # (put back: this clock is made up)
    monkeypatch.setattr(QGuiApplication, "applicationState", lambda: state[0])
    c = uigc.UiCollector(interval_ms=10**6, warm=lambda: state[0] == active)
    try:
        now[0] += uigc.DEEP_S + 60
        assert c.check() != 3                          # behind: it waits
        state[0] = active
        c.state_changed(active)
        assert c.check() != 3                          # the first look: not yet
        now[0] += uigc.DEEP_S + 1
        assert c.check() == 3                          # DEEP_S later: swept
    finally:
        c._timer.stop()
        c.deleteLater()
        gc.unfreeze()


def test_warm_means_in_front_with_memory_to_spare(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    from soundboard.core.diagnostics import hangwatch
    state = [Qt.ApplicationState.ApplicationActive]
    monkeypatch.setattr(QGuiApplication, "applicationState", lambda: state[0])
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 50)
    monkeypatch.setattr(hangwatch, "resident_share", lambda: 0.9)
    assert uigc.warm()
    monkeypatch.setattr(hangwatch, "memory_load", lambda: None)   # unknown: fine
    assert uigc.warm()
    monkeypatch.setattr(hangwatch, "memory_load", lambda: uigc.COLD_MEMORY)
    assert not uigc.warm()
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 50)
    state[0] = Qt.ApplicationState.ApplicationInactive   # a game in front
    assert not uigc.warm()



def test_warm_waits_till_the_app_is_back_in_ram(qapp, monkeypatch):
    """In front, with memory to spare, but most of the app still on disk from a while
    away: a deep sweep then read it all back with Python's lock held (12 s freezes)."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    from soundboard.core.diagnostics import hangwatch
    monkeypatch.setattr(QGuiApplication, "applicationState",
                        lambda: Qt.ApplicationState.ApplicationActive)
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 50)
    monkeypatch.setattr(hangwatch, "resident_share", lambda: 0.2)
    assert not uigc.warm()
    monkeypatch.setattr(hangwatch, "resident_share", lambda: uigc.RESIDENT)
    assert uigc.warm()
    monkeypatch.setattr(hangwatch, "resident_share", lambda: None)   # unknown: fine
    assert uigc.warm()


def test_resident_share_is_a_share_or_unknown():
    from soundboard.core.diagnostics import hangwatch
    share = hangwatch.resident_share()
    assert share is None or 0.0 < share <= 1.0

def test_the_young_generation_is_collected_small():
    c = uigc.UiCollector(interval_ms=10**6, freeze=False)
    try:
        assert c.thresholds[0] == uigc.YOUNG <= 5_000   # 50,000 new objects: ~8 ms
        assert uigc.INTERVAL_MS <= 100
    finally:
        c._timer.stop()
        c.deleteLater()


def test_the_engine_is_quiet_only_with_nothing_playing():
    import time
    from types import SimpleNamespace

    from engine.playback.engine import Engine
    e = Engine.__new__(Engine)                 # just the state quiet() reads
    e.voices, e.aux, e._radio_heard = (), (), 0.0
    assert e.quiet()
    e.voices = (SimpleNamespace(silent=False),)
    assert not e.quiet()
    e.voices = (SimpleNamespace(silent=True),)
    assert e.quiet()
    e._radio_heard = time.monotonic()
    assert not e.quiet()
    e._radio_heard, e.aux = 0.0, (object(),)
    assert not e.quiet()


def test_collection_is_on_the_ui_thread_from_the_start(qapp):
    """From the moment the app object exists (before the window and its UiCollector):
    automatic collection off, a UI-thread timer collecting what's due, and the
    UiCollector taking that over."""
    gc.enable()
    old = gc.get_threshold()
    try:
        uigc.from_start(qapp)
        assert not gc.isenabled()
        timer = uigc._startup
        assert timer is not None and timer.isActive()
        uigc.from_start(qapp)                  # asked twice (main.py, then app.main)
        assert uigc._startup is timer
        held = dropped_cycle()
        gc.set_threshold(1, 1, 1)
        timer.timeout.emit()                   # a tick: due, collected on this thread
        assert held() is None
        c = uigc.UiCollector(interval_ms=10**6, freeze=False)
        try:
            assert uigc._startup is None and not timer.isActive()
        finally:
            c._timer.stop()                    # (not stop(): gc stays off for the suite)
            c.deleteLater()
    finally:
        gc.set_threshold(*old)
        uigc._end_startup()
        gc.disable()


def test_a_sweep_asked_for_waits_till_nothing_plays_and_its_safe(qapp, monkeypatch):
    """What a tab let go of is swept out soon, not at once: ten minutes after it was last
    used the app can be on disk, and the sweep read it all back (16 s, every thread stuck)."""
    quiet, safe, looks = [False], [False], []
    c = uigc.UiCollector(interval_ms=10**6, quiet=lambda: quiet[0], warm=lambda: False,
                         safe=lambda: looks.append(1) or safe[0])
    try:
        old = dropped_cycle()
        gc.freeze()
        uigc.sweep_soon()
        assert old() is not None                      # asked for only
        assert c.check() != 3 and not looks           # a sound playing
        quiet[0] = True
        assert c.check() != 3 and old() is not None   # on disk
        assert c.check() != 3 and len(looks) == 1     # (not looked at again right away)
        safe[0] = True
        c._look_at = 0.0
        assert c.check() == 3 and old() is None
        assert c.check() != 3                         # once per ask
    finally:
        monkeypatch.setattr(uigc, "_asked", False)
        c._timer.stop()
        c.deleteLater()
        gc.unfreeze()


def test_behind_another_program_a_sweep_is_safe_only_while_the_app_is_in_ram(monkeypatch):
    from soundboard.core.diagnostics import hangwatch
    share = [0.95]
    monkeypatch.setattr(uigc, "warm", lambda: False)   # not the one in front
    monkeypatch.setattr(hangwatch, "resident_share", lambda: share[0])
    assert uigc.safe() and uigc.on_disk() is False
    share[0] = 0.4
    assert not uigc.safe() and uigc.on_disk()
    share[0] = None                                    # unknown: not safe
    assert not uigc.safe() and uigc.on_disk() is None
