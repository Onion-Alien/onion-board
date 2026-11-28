"""Live resource readings and manual cleanup, shared by the toolbar and Bun's menu."""
from __future__ import annotations

import ctypes
import shutil
import sys
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QLocale, QRect, QTimer, Qt, Signal
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard import __version__
from soundboard.core import feedback, hangwatch
from soundboard.i18n import _, ngettext
from soundboard.online import ytworker
from soundboard.sounds.paths import SOUNDS_DIR
from soundboard.ui.kit import busy, icons, worker
from soundboard.ui.kit.panel import card, steady_number
from soundboard.ui.kit.wheelguard import DROP_GAP, no_wheel, snug_combo
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

RELEASE_INTERVALS = (0, 30, 60, 120, 300, 600, 900)
RETRY_MS = 5000


@lru_cache(maxsize=1)
def _system_times():
    if sys.platform == "win32":
        return ctypes.WinDLL("kernel32").GetSystemTimes
    return None


def _cpu_times() -> tuple[int, int] | None:
    get = _system_times()
    if get is None:
        return None
    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
    if get(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return idle.value, kernel.value + user.value
    return None


class ResourceControl(Controller):
    """One cleanup worker and schedule for the window, even with the monitor closed."""

    started = Signal()
    released = Signal(bool)

    def __init__(self, window: MainWindow):
        super().__init__(window)
        self._monitor = None
        self.releasing = False
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._auto_release)
        self.released.connect(self._finished)

    def show_monitor(self, anchor: QWidget, *, above: bool = False):
        if self._monitor is None:
            self._monitor = ResourceMonitor(self)
        if self._monitor.isVisible():
            self._monitor.close()
            return
        self._monitor.sync_interval()
        self._monitor.popup(anchor, above=above)

    @property
    def interval(self) -> int:
        seconds = self.mw.cfg.ram_release_interval
        return seconds if type(seconds) is int and seconds in RELEASE_INTERVALS else 0

    def set_interval(self, seconds: int):
        self.mw.set_option("ram_release_interval", seconds)
        self.schedule()

    def schedule(self):
        self._timer.stop()
        if self.interval:
            self._timer.start(self.interval * 1000)

    def stop(self):
        self._timer.stop()

    def _auto_release(self):
        mw = self.mw
        if not self.interval or mw._shut_down:
            return
        speech = getattr(mw.voice, "controller", None)
        radio_recorder = getattr(mw.radio, "recorder", None)
        if (not mw.engine.quiet() or getattr(mw.soundctl, "_record_dlg", None) is not None
                or (radio_recorder is not None and radio_recorder.recording)
                or (speech is not None and speech.speaker.busy)):
            self._timer.start(RETRY_MS)
            return
        self.release_ram()

    def release_ram(self):
        mw = self.mw
        if mw._shut_down or self.releasing:
            return
        self._timer.stop()
        self.releasing = True
        self.started.emit()
        engine = mw.engine
        speech = getattr(mw.voice, "controller", None)

        def run():
            engine.release_cached_audio()
            ytworker.drop_all()
            if speech is not None:
                speech.release_idle_helpers()
            return True

        worker.start(run, self.released, "release-ram", error=False, owner=self)

    def _finished(self, _ok: bool):
        self.releasing = False
        if not self.mw._shut_down:
            self.schedule()

    def quick_release(self):
        if self.releasing or self.mw._shut_down:
            return
        key = "release-ram"
        busy.toast(self.mw, _("Releasing RAM…"), "busy", key=key)

        def done(ok: bool):
            self.released.disconnect(done)
            if not self.mw._shut_down:
                busy.toast(self.mw, _("Done") if ok else _("Didn't work, try again"),
                           "ok" if ok else "warn", key=key)

        self.released.connect(done)
        self.release_ram()


class ResourceMonitor(QWidget):
    sampled = Signal(object, object, object, object)

    def __init__(self, control: ResourceControl):
        super().__init__(control.mw, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.setAccessibleName(_("Resource monitor"))
        self._control = control
        self._anchor: QWidget | None = None
        self._previous = None
        self._sampling = False
        self._snapshot = (None,) * 4
        self._rows = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel, body = card(_("Resource monitor"), icon="wave")
        panel.setProperty("popup", True)
        outer.addWidget(panel)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        for row, name in enumerate((_("System CPU"), _("System RAM"), _("Library drive"))):
            line = 2 * row
            grid.addWidget(QLabel(name), line, 0)
            bar = QProgressBar()
            bar.setObjectName("downloadprogress")
            bar.setAccessibleName(name)
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            bar.setMinimumWidth(36)
            grid.addWidget(bar, line, 1)
            value = QLabel("—")
            steady_number(value, QLocale().toString(100) + QLocale().percent())
            grid.addWidget(value, line, 2, Qt.AlignmentFlag.AlignTrailing)
            self._rows.append((bar, value))
        self._sizes = []
        for line in (3, 5):
            size = QLabel("—")
            size.setObjectName("muted")
            grid.addWidget(size, line, 0, 1, 3, Qt.AlignmentFlag.AlignTrailing)
            self._sizes.append(size)
        grid.addWidget(QLabel(_("Onion Board RAM")), 6, 0)
        self._app_ram = QLabel("—")
        grid.addWidget(self._app_ram, 6, 1, 1, 2, Qt.AlignmentFlag.AlignTrailing)
        body.addLayout(grid)

        interval_label = QLabel(_("Auto-release RAM"))
        interval_label.setWordWrap(True)
        interval_label.setMinimumWidth(1)
        self._interval = QComboBox()
        self._interval.setAccessibleName(interval_label.text())
        interval_label.setBuddy(self._interval)
        self._interval.addItem(_("Off"), 0)
        self._interval.addItem(_("{n} s", n=30), 30)
        for seconds in RELEASE_INTERVALS[2:]:
            self._interval.addItem(ngettext("{n} min", "{n} min", seconds // 60), seconds)
        snug_combo(self._interval)
        no_wheel(self._interval)
        interval_row = QHBoxLayout()
        interval_row.setSpacing(12)
        interval_row.addWidget(interval_label, 1)
        interval_row.addWidget(self._interval, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addSpacing(4)
        body.addLayout(interval_row)
        self._interval.activated.connect(lambda i: control.set_interval(self._interval.itemData(i)))

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._report = QPushButton(_("Report a problem"))
        self._report.setProperty("quiet", True)
        icons.set_icon(self._report, "warn", size=14)
        self._report.clicked.connect(self._report_problem)
        self._release = QPushButton(_("Release RAM"))
        self._release.setObjectName("primary")
        self._release.clicked.connect(control.release_ram)
        actions.addWidget(self._report)
        actions.addStretch()
        actions.addWidget(self._release)
        body.addLayout(actions)
        self.sampled.connect(self._show_sample)
        control.started.connect(self._release_started)
        control.released.connect(self._release_done)
        if control.releasing:
            self._release_started()
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._sample)

    def sync_interval(self):
        self._interval.setCurrentIndex(self._interval.findData(self._control.interval))

    def popup(self, anchor: QWidget, *, above: bool):
        self._anchor = anchor
        screen = anchor.screen().availableGeometry()
        room = self._control.mw.geometry().intersected(screen)
        self.ensurePolished()
        if room.width() < self.minimumSizeHint().width():
            room = screen
        self.setFixedWidth(max(self.minimumSizeHint().width(), min(340, room.width())))
        self.adjustSize()
        self._place(anchor, room, above)
        self.show()
        self._place(anchor, room, above)
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def _place(self, anchor: QWidget, room: QRect, above: bool):
        edge = anchor.mapToGlobal(QPoint(0, 0))
        x = edge.x() + anchor.width() - self.width() if anchor.isRightToLeft() else edge.x()
        upper = edge.y() - self.height() - DROP_GAP
        lower = edge.y() + anchor.height() + DROP_GAP
        if above:
            y = upper if upper >= room.top() else lower
        else:
            y = lower if lower + self.height() <= room.bottom() + 1 else upper
        self.move(max(room.left(), min(x, room.right() + 1 - self.width())),
                  max(room.top(), min(y, room.bottom() + 1 - self.height())))

    def keyPressEvent(self, event):   # noqa: N802 - Qt API
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            if self._anchor is not None:
                self._anchor.setFocus(Qt.FocusReason.PopupFocusReason)
            return
        super().keyPressEvent(event)

    def showEvent(self, event):  # noqa: N802 - Qt API
        super().showEvent(event)
        self._timer.start()
        self._sample()

    def hideEvent(self, event):  # noqa: N802 - Qt API
        self._timer.stop()
        self._previous = None
        self._snapshot = (None,) * 4
        for bar, label in self._rows:
            bar.setValue(0)
            label.setText("—")
        for label in (*self._sizes, self._app_ram):
            label.setText("—")
        super().hideEvent(event)

    def _sample(self):
        if self._sampling:
            return
        self._sampling = True

        def run():
            try:
                times = _cpu_times()
            except (OSError, AttributeError):
                times = None
            ram = hangwatch.physical_memory()
            app_ram = hangwatch.working_set()
            try:
                disk = shutil.disk_usage(SOUNDS_DIR)
                used = (disk.used, disk.total) if disk.total else None
            except OSError:
                used = None
            return times, ram, used, app_ram

        worker.start(run, self.sampled, "resource-sample", error=(None,) * 4, owner=self)

    def _show_sample(self, times, ram, disk, app_ram):
        self._sampling = False
        if not self.isVisible():
            return
        cpu = None
        previous, self._previous = self._previous, times
        if previous is not None and times is not None:
            idle, total = (new - old for new, old in zip(times, previous))
            if total > 0:
                cpu = round(100 * (1 - idle / total))
        locale = QLocale()
        self._snapshot = cpu, ram, disk, app_ram
        percentages = (cpu, *(round(100 * pair[0] / pair[1]) if pair else None
                              for pair in (ram, disk)))
        for (bar, label), percent in zip(self._rows, percentages):
            if percent is None:
                bar.setValue(0)
                label.setText("—")
            else:
                percent = min(100, max(0, percent))
                bar.setValue(percent)
                label.setText(locale.toString(percent) + locale.percent())
        for label, pair in zip(self._sizes, (ram, disk)):
            label.setText(_("{done} of {total}", done=locale.formattedDataSize(pair[0], 1),
                            total=locale.formattedDataSize(pair[1], 1)) if pair else "—")
        self._app_ram.setText(locale.formattedDataSize(app_ram, 1) if app_ram is not None
                              else "—")

    def _report_problem(self):
        cpu, ram, disk, app_ram = self._snapshot
        lines = ["### Resource snapshot"]
        if cpu is not None:
            lines.append(f"- System CPU: {cpu}%")
        for title, pair in (("System RAM", ram), ("Library drive", disk)):
            if pair is not None:
                used, total = pair
                lines.append(f"- {title}: {used / 2**30:.1f} of {total / 2**30:.1f} GiB used")
        if app_ram is not None:
            lines.append(f"- Onion Board main process RAM: {app_ram / 2**20:.1f} MiB")
        self.close()
        mw = self._control.mw
        if len(lines) > 1:
            QApplication.clipboard().setText("\n".join(lines))
        if busy.open_url(feedback.problem_url(__version__), window=mw,
                         failed=_("Couldn't open your browser. The page is")) and len(lines) > 1:
            busy.toast(mw, _("Report copied. Paste it into the issue that just opened in your "
                             "browser (Ctrl+V)."), "ok", 8000)

    def _release_started(self):
        self._finish_release = busy.hold(self._release, _("Releasing RAM…"))

    def _release_done(self, ok):
        self._finish_release(_("Done") if ok else _("Didn't work, try again"))
        if self.isVisible():
            self._sample()
