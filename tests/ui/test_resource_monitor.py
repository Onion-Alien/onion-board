"""The two entry points share live readings and an in-flight cleanup."""
from __future__ import annotations

import threading

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from test_mainwindow import window  # noqa: F401
from test_modals import wait_for

from soundboard.sounds.library import Config
from soundboard.ui.kit import busy
from soundboard.ui.kit.wheelguard import DROP_GAP
from soundboard.ui.window.resources import resourcemonitor


def test_open_from_toolbar_and_bun_and_release_once(window, qapp, monkeypatch):  # noqa: F811
    readings = iter(((0., 1.), (0.12, 2.)))
    monkeypatch.setattr(resourcemonitor, "_cpu_times", lambda: next(readings, (0.12, 2.)))
    monkeypatch.setattr(resourcemonitor, "CPU_COUNT", 4)
    ram = [64 << 20]
    monkeypatch.setattr(resourcemonitor.hangwatch, "private_working_set", lambda: ram[0])
    monkeypatch.setattr(resourcemonitor, "_library_size", lambda: 75 << 30)

    helpers_called = []
    proceed = threading.Event()
    monkeypatch.setattr(resourcemonitor.ytworker, "drop_all",
                        lambda: (helpers_called.append("downloads"), proceed.wait(5)))
    monkeypatch.setattr(window.voice.controller, "release_idle_helpers",
                        lambda: helpers_called.append("speech"))

    window.resize(1920, 740)
    window.show()
    window.tabctl._open_tab("sounds")
    assert wait_for(qapp, window.btn_resources.isVisible)
    QTest.mouseClick(window.btn_resources, Qt.MouseButton.LeftButton)
    monitor = window.resourcectl._monitor
    assert monitor.isVisible()
    assert monitor.windowType() == Qt.WindowType.Popup and not monitor.isModal()
    anchor_bottom = window.btn_resources.mapToGlobal(QPoint(0, window.btn_resources.height()))
    assert monitor.y() == anchor_bottom.y() + DROP_GAP
    assert wait_for(qapp, lambda: monitor._cpu_bar.value() == 3, timeout=4.0)
    assert monitor._cpu_value.text() == "3.0%"
    assert monitor._library_size.text().startswith("75")
    assert monitor._app_ram.text().startswith("64")

    try:
        QTest.keyClick(monitor, Qt.Key.Key_Escape)
        assert not monitor.isVisible() and not monitor._timer.isActive()
        ram[0] = 240 << 20
        window.resourcectl.quick_release()   # Bun's menu
        assert wait_for(qapp, lambda: bool(helpers_called))
        assert not monitor.isVisible()
        window.resourcectl.quick_release()

        window.btn_about.click()
        resource_action = next(a for a in window.about_menu.actions()
                               if a.text() == "Resource monitor")
        QTest.mouseClick(window.about_menu, Qt.MouseButton.LeftButton,
                         pos=window.about_menu.actionGeometry(resource_action).center())
        assert wait_for(qapp, monitor.isVisible) and busy.is_busy(monitor._release)
        bun_top = window.btn_about.mapToGlobal(QPoint(0, 0)).y()
        assert bun_top - (monitor.y() + monitor.height()) == DROP_GAP
    finally:
        ram[0] = 120 << 20
        proceed.set()
    assert wait_for(qapp, lambda: monitor._release.text() == "RAM ↓ 120 MB")
    assert helpers_called == ["downloads", "speech"]
    releases = []
    window.resourcectl.started.connect(lambda: releases.append(True))
    QTest.mouseClick(monitor._release, Qt.MouseButton.LeftButton)   # "RAM ↓ …" = Close
    assert not monitor.isVisible() and not releases

    window.resize(600, 680)
    window.fitctl._refit()
    assert window.btn_resources.isVisible()   # a narrow window keeps its icon
    # Bun's menu has it too (the Library menu doesn't)
    assert not any(a.text() == "Resource monitor" for a in window.btn_more.menu().actions())
    window.aboutctl._show_about_menu()
    bun_menu = window.about_menu
    action = next(a for a in bun_menu.actions() if a.text() == "Resource monitor")
    QTest.mouseClick(bun_menu, Qt.MouseButton.LeftButton,
                     pos=bun_menu.actionGeometry(action).center())
    assert wait_for(qapp, monitor.isVisible)
    monitor.close()


def test_report_brings_only_the_snapshot_to_the_form(
        window, qapp, monkeypatch):  # noqa: F811
    window.show()
    reports = []
    monkeypatch.setattr(resourcemonitor.reportdialog, "ask",
                        lambda cfg, parent, **about: reports.append(about))
    monkeypatch.setattr(resourcemonitor, "CPU_COUNT", 4)
    window.resourcectl.show_monitor(window.btn_about, above=True)
    monitor = window.resourcectl._monitor
    monitor._show_sample((0., 1.), 512 << 20)
    monitor._show_sample((0.02, 2.), 512 << 20)
    monitor._show_library_size(250 << 20)
    QTest.mouseClick(monitor._report, Qt.MouseButton.LeftButton)
    assert not monitor.isVisible()
    assert list(reports[0]) == ["extra"]   # (goes only with the log)
    assert reports[0]["extra"].splitlines() == [
        "### Onion Board resource snapshot",
        "- Main process CPU: 0.5%",
        "- Main process RAM: 512.0 MiB",
        "- Sounds folder: 250.0 MiB",
    ]


def test_library_size_counts_only_the_managed_sounds_folder(tmp_path, monkeypatch):
    sounds = tmp_path / "sounds"
    monkeypatch.setattr(resourcemonitor.paths, "SOUNDS_DIR", sounds)
    assert resourcemonitor._library_size() == 0
    (sounds / "imports").mkdir(parents=True)
    (sounds / "tone.wav").write_bytes(b"a" * 20)
    (sounds / "imports" / "clip.wav").write_bytes(b"a" * 31)
    (tmp_path / "unrelated.wav").write_bytes(b"a" * 100)
    assert resourcemonitor._library_size() == 51


def test_auto_release_waits_for_audio_to_finish_with_the_monitor_closed(
        window, qapp, monkeypatch):  # noqa: F811
    controller = window.resourcectl
    window.show()
    controller.show_monitor(window.btn_about, above=True)
    monitor = controller._monitor
    combo = monitor._interval
    assert [combo.itemData(i) for i in range(combo.count())] == [0, 30, 60, 120, 300, 600, 900]
    assert combo.currentData() == 0 and not controller._timer.isActive()
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    view = combo.view()
    assert view.isVisible() and monitor.isVisible()
    item = combo.model().index(1, 0)
    point = view.visualRect(item).center()
    QTest.mouseMove(view.viewport(), point)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert monitor.isVisible() and not view.isVisible()
    assert combo.currentData() == window.cfg.ram_release_interval == 30
    assert controller._timer.interval() == 30000
    assert wait_for(qapp, lambda: Config.load().ram_release_interval == 30)
    monitor.close()

    calls = []
    monkeypatch.setattr(window.engine, "quiet", lambda: False)
    monkeypatch.setattr(resourcemonitor.ytworker, "drop_all", lambda: calls.append("cleanup"))
    monkeypatch.setattr(resourcemonitor, "RETRY_MS", 200)
    controller._timer.start(1)
    assert wait_for(qapp, lambda: controller._timer.interval() == 200)
    assert calls == []

    monkeypatch.setattr(window.engine, "quiet", lambda: True)
    assert wait_for(qapp, lambda: calls == ["cleanup"] and not controller.releasing)
    assert not monitor.isVisible() and controller._timer.interval() == 30000
    controller.show_monitor(window.btn_about, above=True)
    QTest.keyClick(combo, Qt.Key.Key_Up)
    assert combo.currentData() == window.cfg.ram_release_interval == 0
    assert not controller._timer.isActive()
    monitor.close()


def test_release_says_how_much_ram_came_back(qapp):
    assert resourcemonitor.freed_text(None) == "Didn't work, try again"
    assert resourcemonitor.freed_text(300 << 10) == "Done"   # under 1 MB: nothing to show
    assert resourcemonitor.freed_text(120 << 20) == "RAM ↓ 120 MB"


def test_ram_is_task_managers_number_not_the_shared_dlls(qapp):
    import sys
    from soundboard.core.diagnostics import hangwatch
    if sys.platform != "win32":
        assert hangwatch.private_working_set() is None
        return
    private, whole = hangwatch.private_working_set(), hangwatch.working_set()
    assert 0 < private < whole


def test_sounds_in_ram_counts_read_in_audio_and_only_the_read_parts_on_disk(tmp_path):
    import sys
    import numpy as np
    from engine.playback import mapped
    whole = np.ones(1 << 20, np.int16)   # 2 MB read in
    spans = resourcemonitor._audio_spans([whole, whole])
    assert resourcemonitor._sounds_in_ram(spans, 3000) == whole.nbytes + 3000
    if sys.platform != "win32":
        return
    path = tmp_path / "song.npy"
    np.save(path, np.zeros((4 << 20, 2), np.int16))   # 16 MB on disk
    on_disk = mapped._map(path)
    assert mapped.is_mapped(on_disk)
    untouched = resourcemonitor._sounds_in_ram(resourcemonitor._audio_spans([on_disk]), 0)
    assert untouched is not None and untouched < 4 << 20
    assert int(on_disk[: len(on_disk) // 2].sum()) == 0   # read the first half in
    half = resourcemonitor._sounds_in_ram(resourcemonitor._audio_spans([on_disk]), 0)
    assert 7 << 20 <= half <= 9 << 20
    del on_disk


def test_release_ram_matches_private_working_set_and_clears_caches_on_ui_thread(
        window, qapp, monkeypatch):  # noqa: F811
    import numpy as np
    from PySide6.QtGui import QPixmap
    from soundboard.sounds.boards import thumbs
    from soundboard.speech.ai import aipreview

    readings = iter((200 << 20, 160 << 20))
    monkeypatch.setattr(resourcemonitor.hangwatch, "private_working_set",
                        lambda: next(readings, 160 << 20))
    monkeypatch.setattr(resourcemonitor.hangwatch, "working_set",
                        lambda: (_ for _ in ()).throw(AssertionError("should not use working_set")))
    monkeypatch.setattr(resourcemonitor.ytworker, "drop_all", lambda: None)
    # the test board's sounds are on disk (mapped): their pages read in aren't counted here
    monkeypatch.setattr(resourcemonitor, "_on_disk_resident", lambda spans: 0)

    gc_threads = []
    real_collect = resourcemonitor.uigc.collect_all
    monkeypatch.setattr(resourcemonitor.uigc, "collect_all",
                        lambda: (gc_threads.append(threading.current_thread()), real_collect()))

    # Populate caches that Release RAM should clear
    pm = QPixmap(64, 64)
    thumbs._put("fake-thumb.jpg", pm)
    assert thumbs._pixmaps
    aipreview._cache["k"] = np.zeros(16, np.float32)
    window.setctl.open_settings("audio")
    qapp.processEvents()
    window.setctl._settings_dlg.accept()
    qapp.processEvents()
    assert window.setctl._settings_kept is not None

    got = []
    window.resourcectl.released.connect(got.append)
    window.resourcectl.release_ram()
    assert wait_for(qapp, lambda: bool(got))
    assert got == [40 << 20]
    assert not thumbs._pixmaps and not thumbs._fitted
    assert not aipreview._cache
    assert window.setctl._settings_kept is None
    assert gc_threads == [threading.main_thread()]


def test_spamming_the_monitor_measures_the_sounds_folder_once(window, qapp, monkeypatch):  # noqa: F811
    """Each opening walked the whole sounds folder again: clicking the button fast kept
    a core busy. The size is kept for a while, and so are the last numbers."""
    calls = []
    monkeypatch.setattr(resourcemonitor, "_library_size",
                        lambda: calls.append(1) or 80 << 20)
    window.show()
    ctl = window.resourcectl
    for _ in range(20):
        ctl.show_monitor(window.btn_resources)
        qapp.processEvents()
        ctl.show_monitor(window.btn_resources)   # (open: this closes it)
    monitor = ctl._monitor
    assert not monitor.isVisible()
    assert wait_for(qapp, lambda: ctl.library is not None)
    ctl.show_monitor(window.btn_resources)
    assert monitor._library_size.text().startswith("80")   # at once, from the last measure
    assert not monitor._timer.isActive() or monitor.isVisible()
    assert calls == [1]
    ctl.library = (ctl.library[0], ctl.library[1] - resourcemonitor.LIBRARY_FRESH_S - 1)
    monitor.close()
    ctl.show_monitor(window.btn_resources)   # stale: measured again
    assert wait_for(qapp, lambda: len(calls) == 2)
    monitor.close()
    assert not monitor._timer.isActive() and not monitor._first_cpu.isActive()


def test_a_reading_asked_for_while_one_runs_comes_after_it(window, qapp, monkeypatch):  # noqa: F811
    """A release's fresh reading wasn't dropped for the one already going (from before
    the release), which left the old numbers up."""
    window.show()
    ctl = window.resourcectl
    ctl.show_monitor(window.btn_resources)
    monitor = ctl._monitor
    started = []
    monkeypatch.setattr(resourcemonitor.worker, "start",
                        lambda *a, **k: started.append(a[2]))
    monitor._sampling = False
    monitor._sample()
    monitor._sample()   # asked again while the first is out
    assert started == ["resource-sample"]
    monitor._show_sample((0., 1.), 1 << 20, 0)
    assert started == ["resource-sample"] * 2
    monitor.close()


def test_release_pressed_again_at_once_does_no_more_work(window, qapp, monkeypatch):  # noqa: F811
    cleanups = []
    monkeypatch.setattr(resourcemonitor.ytworker, "drop_all", lambda: cleanups.append(1))
    got = []
    ctl = window.resourcectl
    ctl.released.connect(got.append)
    ctl.release_ram()
    assert wait_for(qapp, lambda: len(got) == 1)
    ctl.release_ram()
    assert got[1:] == [0] and not ctl.releasing and cleanups == [1]
    ctl._released_at -= resourcemonitor.RELEASE_AGAIN_S
    ctl.release_ram()
    assert wait_for(qapp, lambda: len(got) == 3) and cleanups == [1, 1]


def test_released_sounds_still_play_from_triggers_and_previews(window, qapp, monkeypatch):  # noqa: F811
    """Release RAM puts every sound to sleep until it's pressed: Onion Watch's rings and
    card checks, and a headphone preview, skipped asleep sounds instead of reading
    them in."""
    from soundboard.features.triggers.triggershost import BoardHost
    played = []
    real_play = window.engine.play
    monkeypatch.setattr(window.engine, "play",
                        lambda sid, *a, **k: played.append(sid) or real_play(sid, *a, **k))
    assert wait_for(qapp, lambda: len(window.audio) == 2, 5)
    window.resourcectl.release_ram()
    assert wait_for(qapp, lambda: not window.resourcectl.releasing)
    assert {"s0", "s1"} <= window.cachectl.sleeping and not window.audio
    host = BoardHost(window)
    assert host.play("s0", loop=True, tag="t1")
    assert host.play("s1", tag="hear:t2")
    assert wait_for(qapp, lambda: {"s0:ring:t1", "s1:hear:hear:t2"} <= set(played), 5)
    window.engine.stop_all()
    window.cachectl.sleep_all()
    assert host.play("s0", tag="t3")   # a one-shot: like pressing the pad
    assert wait_for(qapp, lambda: "s0" in played, 5)
    window.engine.stop_all()
    window.cachectl.sleep_all()
    assert host.play("s1", loop=True, tag="t4")
    host.stop_tag("t4")   # stopped before it was read in: never starts
    assert wait_for(qapp, lambda: "s1" in window.audio, 5)
    qapp.processEvents()
    assert "s1:ring:t4" not in played
    window.cachectl.sleep_all()
    assert window.playctl.preview("s1") == "missing"
    assert wait_for(qapp, lambda: "s1" in window.audio, 5)
    assert window.playctl.preview("s1") == "playing"


def test_it_opens_while_windows_has_no_screen(window, qapp, monkeypatch):  # noqa: F811
    """Every monitor off for a moment: no screen anywhere, and it still opens."""
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QWidget
    monkeypatch.setattr(resourcemonitor, "_library_size", lambda: 1 << 30)
    window.resize(1400, 740)
    window.show()
    qapp.processEvents()
    monkeypatch.setattr(QWidget, "screen", lambda self: None)
    for cls in (QGuiApplication, QApplication):
        monkeypatch.setattr(cls, "primaryScreen", staticmethod(lambda: None))
        monkeypatch.setattr(cls, "screenAt", staticmethod(lambda pos: None))
        monkeypatch.setattr(cls, "screens", staticmethod(list))
    QTest.mouseClick(window.btn_resources, Qt.MouseButton.LeftButton)
    monitor = window.resourcectl._monitor
    try:
        assert monitor.isVisible()
    finally:
        monitor.close()


def test_debug_run_shows_what_uses_cpu_and_ram(window, qapp, monkeypatch):  # noqa: F811
    from soundboard.core.diagnostics import debugrun
    monkeypatch.setattr(debugrun, "ON", True)
    window.resourcectl._monitor = None   # (built again: the details are made on build)
    window.show()
    window.resourcectl.show_monitor(window.btn_about, above=True)
    monitor = window.resourcectl._monitor
    details = monitor._details
    small = monitor.size()
    assert details is not None and not details.isVisible()
    QTest.mouseClick(monitor._more, Qt.MouseButton.LeftButton)
    assert details.isVisible()
    assert monitor.width() > small.width() and monitor.height() > small.height()
    assert wait_for(qapp, lambda: details.ram.lines and details.threads.lines, timeout=4.0)
    assert details.threads.lines[0][0].endswith("threads")
    assert len(details.threads.lines) > 1
    assert details.ram.lines[0][0] == "Total (Task Manager)"
    QTest.mouseClick(monitor._more, Qt.MouseButton.LeftButton)   # small again
    assert not details.isVisible() and monitor.size() == small
    QTest.mouseClick(monitor._more, Qt.MouseButton.LeftButton)
    monitor.close()
    window.resourcectl.show_monitor(window.btn_about, above=True)   # always opens small
    assert not details.isVisible() and monitor.size() == small
    QTest.mouseClick(monitor._more, Qt.MouseButton.LeftButton)
    reports = []
    monkeypatch.setattr(resourcemonitor.reportdialog, "ask",
                        lambda cfg, parent, extra: reports.append(extra))
    QTest.mouseClick(monitor._report, Qt.MouseButton.LeftButton)
    text = reports[0]
    assert "#### CPU by thread" in text and "#### RAM by part" in text


def test_normal_run_has_no_details(window):  # noqa: F811
    window.resourcectl._monitor = None
    window.show()
    window.resourcectl.show_monitor(window.btn_about, above=True)
    monitor = window.resourcectl._monitor
    assert monitor._details is None
    QTest.mouseClick(monitor._close, Qt.MouseButton.LeftButton)   # its ✕
    assert not monitor.isVisible() and not monitor._timer.isActive()
