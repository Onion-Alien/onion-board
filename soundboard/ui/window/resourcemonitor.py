"""Live resource readings and manual cleanup, shared by the toolbar and Bun's menu."""
from __future__ import annotations

import os
import stat
import sys
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QLocale, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from soundboard import __version__
from soundboard.audio import mapped
from soundboard.core import feedback, hangwatch, uigc
from soundboard.i18n import _, ngettext
from soundboard.online import ytworker
from soundboard.sounds import paths, thumbs
from soundboard.ui.kit import busy, icons, worker
from soundboard.ui.kit.panel import card, steady_number
from soundboard.ui.kit.wheelguard import DROP_GAP, no_wheel, snug_combo
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

RELEASE_INTERVALS = (0, 30, 60, 120, 300, 600, 900)
RETRY_MS = 5000
FIRST_CPU_MS = 250   # a second CPU reading this soon after opening: a number at once
TRADITIONAL = QLocale.DataSizeFormat.DataSizeTraditionalFormat   # "MB", as Task Manager
CPU_COUNT = os.cpu_count() or 1


def _cpu_times() -> tuple[float, float]:
    return time.process_time(), time.monotonic()


def _library_size() -> int | None:
    """Bytes of regular files in the managed sounds folder."""
    def raise_error(error):
        if not isinstance(error, FileNotFoundError):
            raise error

    total = 0
    try:
        for folder, dirs, files in paths.SOUNDS_DIR.walk(on_error=raise_error):
            dirs[:] = [name for name in dirs if not (folder / name).is_junction()]
            for name in files:
                try:
                    info = (folder / name).stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue   # removed during the scan
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
    except OSError:
        return None
    return total


def _sounds_in_ram(arrays, cache_bytes: int) -> int | None:
    """Bytes of the board's audio in RAM: sounds read in whole, the parts of sounds on
    disk (mapped) read in so far, and copies resampled for a device."""
    total, seen = cache_bytes, set()
    for a in arrays:
        start = a.ctypes.data
        if start in seen:
            continue
        seen.add(start)
        if mapped.is_mapped(a):
            got = hangwatch.resident_bytes(start, a.nbytes)
            if got is None:
                return None
            total += got
        else:
            total += a.nbytes
    return total


class ResourceControl(Controller):
    """One cleanup worker and schedule for the window, even with the monitor closed."""

    started = Signal()
    released = Signal(object)   # observed decrease in private working set, None if it failed
    _work_done = Signal(object)

    def __init__(self, window: MainWindow):
        super().__init__(window)
        self._monitor = None
        self.releasing = False
        self._before_ram: int | None = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._auto_release)
        self._work_done.connect(self._on_work_done)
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
        # Same metric as the RAM row (private working set), so the reported drop matches it.
        self._before_ram = hangwatch.private_working_set()
        mw.cachectl.sleep_all()   # sounds not in use: read back in when pressed
        thumbs.trim()             # pad pixmaps: rebuilt from small files on paint
        QPixmapCache.clear()
        mw.setctl._drop_spare_dialogs()   # closed Settings / Edit sound: rebuilt if opened again
        if (preview := sys.modules.get("soundboard.speech.aipreview")) is not None:
            preview.clear()
        if (ytfetch := sys.modules.get("soundboard.online.ytfetch")) is not None:
            ytfetch._kept.clear()
        if (pilot := sys.modules.get("soundboard.ui.bun.pilotbun")) is not None:
            pilot.clear_cache()

        def run():
            engine.release_cached_audio()
            ytworker.drop_all()
            if speech is not None:
                speech.release_idle_helpers()
            return True

        worker.start(run, self._work_done, "release-ram", error=None, owner=self)

    def _on_work_done(self, ok):
        if ok is None:
            self.released.emit(None)
            return
        if self.mw._shut_down:
            self.releasing = False
            return
        # Deferred widget deletes and deep GC must run on the UI thread (uigc).
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        uigc.collect_all()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        before = self._before_ram
        after = hangwatch.private_working_set()
        freed = max(0, before - after) if before is not None and after is not None else 0
        self.released.emit(freed)

    def _finished(self, _freed):
        self.releasing = False
        if not self.mw._shut_down:
            self.schedule()

    def quick_release(self):
        if self.releasing or self.mw._shut_down:
            return
        key = "release-ram"
        busy.toast(self.mw, _("Releasing RAM…"), "busy", key=key)

        def done(freed):
            self.released.disconnect(done)
            if not self.mw._shut_down:
                busy.toast(self.mw, freed_text(freed), "ok" if freed is not None else "warn",
                           key=key)

        self.released.connect(done)
        self.release_ram()


def freed_text(freed: int | None) -> str:
    if freed is None:
        return _("Didn't work, try again")
    if freed < 1 << 20:
        return _("Done")
    return f"{_('RAM')} ↓ {QLocale().formattedDataSize(freed, 0, TRADITIONAL)}"


class ResourceMonitor(QWidget):
    sampled = Signal(object, object, object)
    library_sampled = Signal(object)

    def __init__(self, control: ResourceControl):
        super().__init__(control.mw, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.setAccessibleName(_("Resource monitor"))
        self._control = control
        self._anchor: QWidget | None = None
        self._previous = None
        self._sampling = False
        self._scanning = False
        self._cpu_usage: float | None = None
        self._app_bytes: int | None = None
        self._sound_bytes: int | None = None
        self._library_bytes: int | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel, body = card(_("Resource monitor"), icon="wave")
        panel.setProperty("popup", True)
        outer.addWidget(panel)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(1, 1)
        grid.addWidget(QLabel(_("CPU")), 0, 0)
        self._cpu_bar = bar = QProgressBar()
        bar.setObjectName("downloadprogress")
        bar.setAccessibleName(_("CPU"))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bar.setMinimumWidth(36)
        grid.addWidget(bar, 0, 1)
        self._cpu_value = QLabel("—")
        locale = QLocale()
        steady_number(self._cpu_value, locale.toString(100., 'f', 1) + locale.percent())
        grid.addWidget(self._cpu_value, 0, 2, Qt.AlignmentFlag.AlignTrailing)
        grid.addWidget(QLabel(_("RAM")), 1, 0)
        self._app_ram = QLabel("—")
        grid.addWidget(self._app_ram, 1, 1, 1, 2, Qt.AlignmentFlag.AlignTrailing)
        grid.addWidget(QLabel(_("Sounds in RAM")), 2, 0)
        self._sounds_ram = QLabel("—")
        grid.addWidget(self._sounds_ram, 2, 1, 1, 2, Qt.AlignmentFlag.AlignTrailing)
        grid.addWidget(QLabel(_("Sounds folder")), 3, 0)
        self._library_size = QLabel("—")
        grid.addWidget(self._library_size, 3, 1, 1, 2, Qt.AlignmentFlag.AlignTrailing)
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
        self.library_sampled.connect(self._show_library_size)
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
        QTimer.singleShot(FIRST_CPU_MS, self, self._sample)
        if not self._scanning:
            self._scanning = True
            worker.start(_library_size, self.library_sampled, "resource-library",
                         error=None, owner=self)

    def hideEvent(self, event):  # noqa: N802 - Qt API
        self._timer.stop()
        self._previous = None
        self._cpu_usage = self._app_bytes = self._sound_bytes = self._library_bytes = None
        self._cpu_bar.setValue(0)
        for label in (self._cpu_value, self._app_ram, self._sounds_ram, self._library_size):
            label.setText("—")
        super().hideEvent(event)

    def _sample(self):
        if self._sampling:
            return
        self._sampling = True
        mw = self._control.mw
        arrays = list(mw.audio.values())   # (read here: the dict changes on this thread)
        cache_bytes = mw.engine._cache_bytes

        def run():
            return (_cpu_times(), hangwatch.private_working_set(),
                    _sounds_in_ram(arrays, cache_bytes))

        worker.start(run, self.sampled, "resource-sample", error=(None, None, None), owner=self)

    def _show_sample(self, times, app_ram, sound_ram=None):
        self._sampling = False
        if not self.isVisible():
            return
        cpu = None
        previous, self._previous = self._previous, times
        if previous is not None and times is not None:
            process, elapsed = (new - old for new, old in zip(times, previous))
            if elapsed > 0:
                cpu = max(0., min(100., 100 * process / elapsed / CPU_COUNT))
        locale = QLocale()
        self._cpu_usage, self._app_bytes, self._sound_bytes = cpu, app_ram, sound_ram
        self._cpu_bar.setValue(round(cpu) if cpu is not None else 0)
        self._cpu_value.setText(locale.toString(cpu, 'f', 1) + locale.percent()
                                if cpu is not None else "—")
        self._app_ram.setText(locale.formattedDataSize(app_ram, 1, TRADITIONAL)
                              if app_ram is not None else "—")
        self._sounds_ram.setText(locale.formattedDataSize(sound_ram, 1, TRADITIONAL)
                                 if sound_ram is not None else "—")

    def _show_library_size(self, size: int | None):
        self._scanning = False
        if self.isVisible():
            self._library_bytes = size
            self._library_size.setText(QLocale().formattedDataSize(size, 1, TRADITIONAL)
                                       if size is not None else "—")

    def _report_problem(self):
        lines = ["### Onion Board resource snapshot"]
        if self._cpu_usage is not None:
            lines.append(f"- Main process CPU: {self._cpu_usage:.1f}%")
        if self._app_bytes is not None:
            lines.append(f"- Main process RAM: {self._app_bytes / 2**20:.1f} MiB")
        if self._sound_bytes is not None:
            lines.append(f"- Sounds in RAM: {self._sound_bytes / 2**20:.1f} MiB")
        if self._library_bytes is not None:
            lines.append(f"- Sounds folder: {self._library_bytes / 2**20:.1f} MiB")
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

    def _release_done(self, freed):
        self._finish_release(freed_text(freed))
        if self.isVisible():
            self._sample()
