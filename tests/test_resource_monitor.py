"""The two entry points share live readings and an in-flight cleanup."""
from __future__ import annotations

import threading
from types import SimpleNamespace

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from test_mainwindow import window  # noqa: F401
from test_modals import wait_for

from soundboard.sounds.library import Config
from soundboard.ui.kit import busy
from soundboard.ui.kit.wheelguard import DROP_GAP
from soundboard.ui.window import resourcemonitor


def test_open_from_toolbar_and_bun_and_release_once(window, qapp, monkeypatch):  # noqa: F811
    readings = iter(((40, 100), (65, 200)))
    monkeypatch.setattr(resourcemonitor, "_cpu_times", lambda: next(readings, (65, 200)))
    monkeypatch.setattr(resourcemonitor.hangwatch, "physical_memory",
                        lambda: (21 << 30, 50 << 30))
    monkeypatch.setattr(resourcemonitor.hangwatch, "working_set", lambda: 64 << 20)
    monkeypatch.setattr(resourcemonitor.shutil, "disk_usage",
                        lambda _path: SimpleNamespace(used=75 << 30, total=100 << 30))

    helpers_called = []
    proceed = threading.Event()
    monkeypatch.setattr(resourcemonitor.ytworker, "drop_all",
                        lambda: (helpers_called.append("downloads"), proceed.wait(5)))
    monkeypatch.setattr(window.voice.controller, "release_idle_helpers",
                        lambda: helpers_called.append("speech"))

    window.resize(1920, 740)
    window.show()
    window.tabctl._open_tab("sounds")
    assert wait_for(qapp, window.btn_release_ram.isVisible)
    assert window.btn_more.x() - window.btn_resources.geometry().right() >= 10
    assert window.btn_resources.x() - window.btn_release_ram.geometry().right() >= 4
    QTest.mouseClick(window.btn_resources, Qt.MouseButton.LeftButton)
    monitor = window.resourcectl._monitor
    assert monitor.isVisible()
    assert monitor.windowType() == Qt.WindowType.Popup and not monitor.isModal()
    anchor_bottom = window.btn_resources.mapToGlobal(QPoint(0, window.btn_resources.height()))
    assert monitor.y() == anchor_bottom.y() + DROP_GAP
    assert wait_for(qapp, lambda: monitor._rows[0][0].value() == 75, timeout=4.0)
    assert [bar.value() for bar, _ in monitor._rows] == [75, 42, 75]
    assert "21" in monitor._sizes[0].text() and "50" in monitor._sizes[0].text()
    assert "75" in monitor._sizes[1].text() and "100" in monitor._sizes[1].text()
    assert monitor._app_ram.text().startswith("64")

    try:
        QTest.keyClick(monitor, Qt.Key.Key_Escape)
        assert not monitor.isVisible() and not monitor._timer.isActive()
        QTest.mouseClick(window.btn_release_ram, Qt.MouseButton.LeftButton)
        assert wait_for(qapp, lambda: bool(helpers_called))
        assert not monitor.isVisible()
        QTest.mouseClick(window.btn_release_ram, Qt.MouseButton.LeftButton)

        window.btn_about.click()
        resource_action = next(a for a in window.about_menu.actions()
                               if a.text() == "Resource monitor")
        QTest.mouseClick(window.about_menu, Qt.MouseButton.LeftButton,
                         pos=window.about_menu.actionGeometry(resource_action).center())
        assert wait_for(qapp, monitor.isVisible) and busy.is_busy(monitor._release)
        bun_top = window.btn_about.mapToGlobal(QPoint(0, 0)).y()
        assert bun_top - (monitor.y() + monitor.height()) == DROP_GAP
    finally:
        proceed.set()
    assert wait_for(qapp, lambda: monitor._release.text() == "Done")
    assert helpers_called == ["downloads", "speech"]
    monitor.close()
    assert not monitor.isVisible()

    window.resize(600, 680)
    window.fitctl._refit()
    assert wait_for(qapp, lambda: not window.btn_resources.isVisible())
    library_menu = window.btn_more.menu()
    QTest.mouseClick(window.btn_more, Qt.MouseButton.LeftButton)
    action = next(a for a in library_menu.actions() if a.text() == "Resource monitor")
    QTest.mouseClick(library_menu, Qt.MouseButton.LeftButton,
                     pos=library_menu.actionGeometry(action).center())
    assert wait_for(qapp, monitor.isVisible)
    monitor.close()


def test_report_copies_only_the_snapshot_and_opens_a_bug_draft(
        window, qapp, monkeypatch):  # noqa: F811
    window.show()
    reports = []
    monkeypatch.setattr(busy, "open_url", lambda url, **_kwargs: reports.append(url) or True)
    window.resourcectl.show_monitor(window.btn_about, above=True)
    monitor = window.resourcectl._monitor
    monitor._show_sample(None, (20 << 30, 32 << 30), (480 << 30, 600 << 30), 512 << 20)
    QTest.mouseClick(monitor._report, Qt.MouseButton.LeftButton)
    assert not monitor.isVisible()
    assert reports[0].startswith("https://github.com/Onion-Alien/onion-board/issues/new?labels=bug")
    assert "Resource%20snapshot" not in reports[0]
    assert qapp.clipboard().text().splitlines() == [
        "### Resource snapshot",
        "- System RAM: 20.0 of 32.0 GiB used",
        "- Library drive: 480.0 of 600.0 GiB used",
        "- Onion Board main process RAM: 512.0 MiB",
    ]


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
