"""Live resource readings and manual cleanup, shared by the toolbar and Bun's menu."""
from __future__ import annotations

import linecache
import logging
import os
import stat
import sys
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, QLocale, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QPixmapCache
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from engine.playback import mapped
from soundboard.core.diagnostics import debugrun, hangwatch
from soundboard.core.runtime import uigc
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.online.youtube import ytworker
from soundboard.sounds import paths
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.dialogs import reportdialog
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import (card, fold_button, hint_label, icon_button,
                                            section_label, steady_number)
from soundboard.ui.kit.wheelguard import DROP_GAP, no_wheel, snug_combo
from soundboard.ui.kit.visuals import art
from soundboard.ui.rail import tabinfo
from soundboard.ui.window.tabs import tabcontrol
from soundboard.ui.window.controller import Controller

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

RELEASE_INTERVALS = (0, 30, 60, 120, 300, 600, 900)
RETRY_MS = 5000
FIRST_CPU_MS = 250   # a second CPU reading this soon after opening: a number at once
MIN_CPU_S = .2          # CPU use over less time than this jumps about
LIBRARY_FRESH_S = 30.   # the sounds folder's size is measured again after this long
RELEASE_AGAIN_S = 5.    # a release this soon after the last one has nothing left to free
TRADITIONAL = QLocale.DataSizeFormat.DataSizeTraditionalFormat   # "MB", as Task Manager
CPU_COUNT = os.cpu_count() or 1


def _cpu_times() -> tuple[float, float]:
    return time.process_time(), time.monotonic()


def _library_size() -> int | None:
    """Bytes of regular files in the managed sounds folder. One directory listing per
    folder: on Windows it carries each file's size, so no file is opened or stat'ed
    (a stat per file made a 3,000-file folder cost a quarter of a second each open)."""
    total = 0
    folders: list[str | os.PathLike[str]] = [paths.SOUNDS_DIR]
    try:
        while folders:
            try:
                entries = os.scandir(folders.pop())
            except FileNotFoundError:
                continue   # removed during the scan (or no sounds folder yet)
            with entries:
                for entry in entries:
                    try:
                        if entry.is_junction():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(entry.path)
                            continue
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue   # removed during the scan
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
    except OSError:
        return None
    return total


def _audio_spans(arrays) -> list[tuple[int, int, bool]]:
    """(address, bytes, on disk) of each sound once: what _sounds_in_ram measures. Plain
    numbers, so a worker measuring them never keeps a released sound alive."""
    spans, seen = [], set()
    for a in arrays:
        if mapped.is_stream(a):   # read from its file: only its decoded seconds are in RAM
            spans.append((id(a), a.nbytes, False))
            continue
        start = a.ctypes.data
        if start not in seen:
            seen.add(start)
            spans.append((start, a.nbytes, mapped.is_mapped(a)))
    return spans


def _sounds_in_ram(spans, cache_bytes: int) -> int | None:
    """Bytes of the board's audio in RAM (`spans` from _audio_spans): sounds read in
    whole, the parts of sounds on disk (mapped) read in so far, and copies resampled
    for a device."""
    total = cache_bytes
    for start, size, on_disk in spans:
        if on_disk:
            got = hangwatch.resident_bytes(start, size)
            if got is None:
                return None
            total += got
        else:
            total += size
    return total


def _on_disk_resident(spans) -> int:
    """Bytes of the sounds on disk (mapped) read into RAM: not in the private working set
    (Task Manager's number), but RAM all the same, and a release gives it back."""
    total = 0
    for start, size, on_disk in spans:
        if on_disk:
            total += hangwatch.resident_bytes(start, size) or 0
    return total


def _release_theme_cards():
    """The textures and Buns painted for Settings' theme cards: made again when next drawn
    (sys.modules: not loaded just for this)."""
    if (cards := sys.modules.get("soundboard.ui.kit.appearance.themecards")) is not None:
        cards.release()


class ResourceControl(Controller):
    """One cleanup worker and schedule for the window, even with the monitor closed."""

    started = Signal()
    released = Signal(object)   # observed decrease in private working set, None if it failed
    _work_done = Signal(object)

    def __init__(self, window: MainWindow):
        super().__init__(window)
        self._monitor = None
        self.releasing = False
        self._auto = False   # the release running now was started by its timer
        self._before_ram: int | None = None
        self._before_spans: list[tuple[int, int, bool]] = []
        self._released_at: float | None = None
        self.library: tuple[int | None, float] | None = None   # (bytes, when measured)
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._auto_release)
        # The UI part of a release, on by default (Auto-release is off by default): a
        # tab left, or the window hidden, this long frees the tabs and pictures nobody
        # is looking at. Sounds stay awake: one put to sleep is slow to play first.
        self._idle = QTimer(self, singleShot=True)
        self._idle.setTimerType(Qt.TimerType.PreciseTimer)   # never check before the cutoff
        self._idle.setInterval(int(tabcontrol.IDLE_AFTER_S * 1000))
        self._idle.timeout.connect(self.idle_release)
        self._retry_tabs = QTimer(self, singleShot=True, interval=30_000)
        self._retry_tabs.timeout.connect(self._release_tabs)
        self._work_done.connect(self._on_work_done)
        self.released.connect(self._finished)

    def show_monitor(self, anchor: QWidget, *, above: bool = False):
        if self._monitor is None:
            self._monitor = ResourceMonitor(self)
        if self._monitor.isVisible():
            self._monitor.close()
            return
        usage.used("resource-monitor-opened")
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
        self.release_ram(auto=True)

    def idle_soon(self):
        """A tab was left, Settings or Edit sound closed, or the window hidden: idle_release
        tabcontrol.IDLE_AFTER_S from now. One already on its way stays: started again each
        time, it never came while someone kept using the app."""
        if not self.mw._shut_down and not self._idle.isActive():
            self._idle.start()

    def _release_tabs(self) -> list[str]:
        """Retry a busy tab without repeatedly flushing the picture caches."""
        if self.mw._shut_down:
            return []
        if uigc.on_disk():
            self._idle.start()
            return []
        tabs = self.mw.tabctl
        dropped = [] if self.releasing else tabs.drop_idle_tabs(tabcontrol.DROP_AFTER_S)
        if dropped:
            uigc.sweep_soon()   # (not here and now: long unused, the app can be on disk)
        if tabs.background_tabs():
            self._retry_tabs.start()
        return dropped

    def idle_release(self):
        """Free what's out of sight without touching sounds: tabs left a while ago
        (drop_idle_tabs skips one playing, recording or voting), closed dialogs kept for
        reuse, and cached pictures. Each is made again when next needed. With the app
        moved out to disk by then there's no RAM to win, and touching it all to let it go
        would hold the window while it's read back: looked at again later."""
        mw = self.mw
        if mw._shut_down:
            return
        if uigc.on_disk():
            self._idle.start()
            return
        dropped = self._release_tabs()
        if self.releasing:
            return
        if mw.setctl._drop_spare_dialogs():
            uigc.sweep_soon()
        thumbs.trim()
        art.release()
        _release_theme_cards()
        QPixmapCache.clear()
        linecache.clearcache()   # (see release_ram)
        pilot = sys.modules.get("soundboard.ui.bun.pictures.pilotbun")
        if pilot is not None and not mw.tabctl.loaded("voice"):
            pilot.clear_cache()   # painted for the Voice tab, so kept while it's there
        log.info("Idle release: pictures and closed dialogs let go%s",
                 f", {', '.join(dropped)} tab(s) back to their circle" if dropped else "")

    def release_ram(self, auto: bool = False):
        mw = self.mw
        if mw._shut_down or self.releasing:
            return
        if not auto:
            usage.used("resource-ram-released")
        self._timer.stop()
        self.releasing, self._auto = True, auto
        self.started.emit()
        if (self._released_at is not None
                and time.monotonic() - self._released_at < RELEASE_AGAIN_S):
            # pressed again at once (or spammed): the last one freed it all already, and
            # each one is a full garbage collection on the UI thread
            self.released.emit(0)
            return
        engine = mw.engine
        speech = getattr(mw.voice, "controller", None)
        # The RAM row's number (private working set), plus the parts of sounds on disk
        # read in: those are RAM too (the Sounds in RAM row) but not in Task Manager's
        # private number, so a release of mapped songs looked like it freed nothing.
        self._before_spans = _audio_spans(list(mw.audio.values()))
        self._before_ram = hangwatch.private_working_set()
        if self._before_ram is not None:
            self._before_ram += _on_disk_resident(self._before_spans)
        mw.cachectl.sleep_all()   # sounds not in use: read back in when pressed
        thumbs.trim()             # pad pixmaps: rebuilt from small files on paint
        QPixmapCache.clear()
        mw.setctl._drop_spare_dialogs()   # closed Settings / Edit sound: rebuilt if opened again
        art.release()             # voice pictures: read again when next drawn
        _release_theme_cards()
        # Store, Radio and Pocket out of sight: made again when opened (an automatic
        # release, only ones left a while ago)
        mw.tabctl.drop_idle_tabs(tabcontrol.DROP_AFTER_S if auto else 0.0)
        # PySide reads the source of each module imported after it (to look for a
        # `__feature__` import), and linecache keeps it all: megabytes, from source
        linecache.clearcache()
        if (preview := sys.modules.get("soundboard.speech.ai.aipreview")) is not None:
            preview.clear()
        if (ytfetch := sys.modules.get("soundboard.online.youtube.ytfetch")) is not None:
            ytfetch._kept.clear()
        if (pilot := sys.modules.get("soundboard.ui.bun.pictures.pilotbun")) is not None:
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
        if self._auto and not uigc.safe():
            uigc.sweep_soon()   # nobody pressed anything: no freeze for it (see uigc)
        else:
            uigc.collect_all()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        # the animal and drum recordings no voice plays now (once its effects are gone):
        # read again from the cache on disk when one is picked
        if (calls := sys.modules.get("engine.dsp.voicefx.critters")) is not None:
            calls.release_unused()
        before = self._before_ram
        after = hangwatch.private_working_set()
        if after is not None:   # (only the ones still loaded: the others' pages are gone)
            kept = {(start, size) for start, size, _disk in self._before_spans}
            after += _on_disk_resident([s for s in _audio_spans(list(self.mw.audio.values()))
                                        if s[:2] in kept])
        self._before_spans = []
        self._released_at = time.monotonic()
        freed = max(0, before - after) if before is not None and after is not None else 0
        log.info("Release RAM: %s -> %s (sounds on disk read in counted)",
                 f"{before / 2**20:.1f} MB" if before is not None else "?",
                 f"{after / 2**20:.1f} MB" if after is not None else "?")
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
    detailed = Signal(object, object, object)

    def __init__(self, control: ResourceControl):
        super().__init__(control.mw, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.setAccessibleName(_("Resource monitor"))
        self._control = control
        self._anchor: QWidget | None = None
        self._above = False
        self._previous = None
        self._sampling = False
        self._sample_again = False
        self._scanning = False
        self._cpu_usage: float | None = None
        self._app_bytes: int | None = None
        self._sound_bytes: int | None = None
        self._library_bytes: int | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._close = icon_button("close", _("Close"), size=16, hover=False)
        self._close.clicked.connect(self.close)
        panel, body = card(_("Resource monitor"), icon="wave", end=(self._close,))
        panel.setProperty("popup", True)
        outer.addWidget(panel)
        self._layouts = body, outer   # inner first (_fit)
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
        self._details = None
        self._detailing = False
        self._parts = None
        if debugrun.ON:   # a debug run: what uses it all, part by part (resourcedetail)
            from soundboard.ui.window.resources.resourcedetail import Details
            self._details = Details()
            self._more = fold_button(_("Details"), self._details)   # closed at every opening
            self._more.toggled.connect(self._details_toggled)
            body.addWidget(self._more, 0, Qt.AlignmentFlag.AlignLeading)
            body.addWidget(self._details)
            self.detailed.connect(self._show_details)

        body.addWidget(section_label(_("Loaded tabs")))
        self._resident = hint_label("")
        body.addWidget(self._resident)
        self._tab_rows: dict[str, tuple[QLabel, QPushButton]] = {}
        self._last_unload = float("-inf")
        rows = QGridLayout()
        rows.setColumnStretch(0, 1)
        for key in tabcontrol.LAZY:
            if key not in tabcontrol.DROPPABLE:
                continue
            name = tabinfo.TABS[tabinfo.TAB_INDEX[key]][0]
            label = QLabel(name)
            button = QPushButton(_("Unload"))
            button.setObjectName("small")
            button.clicked.connect(lambda checked=False, k=key: self._unload(k))
            row = len(self._tab_rows)
            rows.addWidget(label, row, 0)
            rows.addWidget(button, row, 1, Qt.AlignmentFlag.AlignTrailing)
            self._tab_rows[key] = label, button
        body.addLayout(rows)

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
        self._release.clicked.connect(self._release_clicked)
        self._showing_result = False   # the button says "Done" / "RAM ↓ …": a click closes
        self._result_timer = QTimer(self, singleShot=True, interval=busy.FLASH_MS)
        self._result_timer.timeout.connect(self._result_gone)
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
        self._first_cpu = QTimer(self, singleShot=True, interval=FIRST_CPU_MS)
        self._first_cpu.timeout.connect(self._sample)

    def _unload(self, key: str):
        # A second click at the same position can now land on the next row.
        if time.monotonic() - self._last_unload < QApplication.doubleClickInterval() / 1000:
            return
        if self._control.mw.tabctl.drop_idle_tabs(only=key):
            usage.used("resource-tab-unloaded")
            self._last_unload = time.monotonic()
            art.release()   # the pictures it read, kept for a tab that's gone
            QPixmapCache.clear()
            linecache.clearcache()   # (see release_ram)
            uigc.sweep_soon()
        self._sample()

    def _sync_tabs(self):
        mw = self._control.mw
        names = [tabinfo.TABS[i][0] for i, key in enumerate(tabinfo.TAB_KEYS)
                 if key not in tabcontrol.DROPPABLE and mw.tabctl.loaded(key)]
        self._resident.setText(QLocale().createSeparatedList(names))
        changed = False
        for key, (label, button) in self._tab_rows.items():
            loaded = mw.tabctl.loaded(key)
            changed |= label.isHidden() == loaded
            label.setVisible(loaded)
            button.setVisible(loaded)
            if loaded:
                ready = mw.tabctl.can_unload(key)
                button.setEnabled(ready)
                button.setText(_("Unload") if ready else _("In use"))
                button.setAccessibleName(f"{button.text()} {label.text()}")
        if changed and self.isVisible():
            QTimer.singleShot(0, self, self._fit_rows)

    def _fit_rows(self):
        if self.isVisible():
            self.resize(self.width(), self.heightForWidth(self.width()))

    def sync_interval(self):
        self._interval.setCurrentIndex(self._interval.findData(self._control.interval))

    def popup(self, anchor: QWidget, *, above: bool):
        self._sync_tabs()
        self._anchor, self._above = anchor, above
        if self._details is not None:
            self._more.setChecked(False)
        self._fit()
        self.show()
        self._fit()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def _fit(self):
        """The size for what's shown now, next to the button that opened it."""
        anchor = self._anchor
        if anchor is None:
            return
        screen = fit.screen_room(anchor)   # (none for a moment: every monitor off)
        room = self._control.mw.geometry().intersected(screen)
        self.ensurePolished()
        for layout in self._layouts:   # the details just shown or hidden count at once
            layout.activate()
        if room.width() < self.minimumSizeHint().width():
            room = screen
        widest = 620 if self._open_details() is not None else 340
        self.setFixedWidth(max(self.minimumSizeHint().width(), min(widest, room.width())))
        self.resize(self.width(), self.heightForWidth(self.width()))
        self._place(anchor, room, self._above)

    def _open_details(self):
        """The details while they're open, else None."""
        return self._details if self._details is not None and self._more.isChecked() else None

    def _details_toggled(self, on: bool):
        if not self.isVisible():
            return
        self._fit()
        if on:
            self._sample()
        elif self._details is not None:
            self._details.clear()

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
        self._first_cpu.start()   # (restarted, never stacked, by opening it again and again)
        library = self._control.library
        if library is not None:   # the last measure, until a new one is in
            self._put_library_size(library[0])
        if (not self._scanning and (library is None
                                    or time.monotonic() - library[1] > LIBRARY_FRESH_S)):
            self._scanning = True
            worker.start(_library_size, self.library_sampled, "resource-library",
                         error=None, owner=self)

    def hideEvent(self, event):  # noqa: N802 - Qt API
        # Readings stop; the last numbers stay up for the next opening (a new one comes
        # in at once), except CPU, which needs two new readings.
        self._timer.stop()
        self._first_cpu.stop()
        self._previous = None
        self._cpu_usage = None
        self._cpu_bar.setValue(0)
        self._cpu_value.setText("—")
        if self._details is not None:
            self._details.clear()
        super().hideEvent(event)

    def _sample(self):
        self._sync_tabs()
        if self._sampling:
            self._sample_again = True   # (after a release: the one going may be from before)
            return
        self._sampling = True
        self._sample_again = False
        mw = self._control.mw
        spans = _audio_spans(list(mw.audio.values()))   # (here: the dict changes on this thread)
        cache_bytes = mw.engine._cache_bytes

        def run():
            return (_cpu_times(), hangwatch.private_working_set(),
                    _sounds_in_ram(spans, cache_bytes))

        worker.start(run, self.sampled, "resource-sample", error=(None, None, None), owner=self)
        if self._open_details() is not None and not self._detailing:
            from soundboard.ui.window.resources import resourcedetail
            self._detailing = True
            self._parts = parts = resourcedetail.parts(mw)
            worker.start(lambda: resourcedetail.measure(parts), self.detailed,
                         "resource-detail", error=(None, None, None), owner=self)

    def _show_details(self, snap, private, sizes):
        self._detailing = False
        details = self._open_details()
        if (snap is not None and self.isVisible() and details is not None
                and self._parts is not None):
            details.show_measure(snap, private, sizes, self._parts)

    def _show_sample(self, times, app_ram, sound_ram=None):
        self._sampling = False
        if not self.isVisible():
            return
        if self._sample_again:
            self._sample()
        cpu = None
        previous, self._previous = self._previous, times
        if previous is not None and times is not None:
            process, elapsed = (new - old for new, old in zip(times, previous))
            if elapsed < MIN_CPU_S:   # an extra reading right after one: too short to tell
                self._previous, cpu = previous, self._cpu_usage
            else:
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
        self._control.library = (size, time.monotonic())
        self._put_library_size(size)

    def _put_library_size(self, size: int | None):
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
        details = self._open_details()
        if details is not None:
            lines += details.report_lines()
        self.close()
        mw = self._control.mw
        self.report_box = reportdialog.ask(
            mw.cfg, mw, extra="\n".join(lines) if len(lines) > 1 else "")

    def _release_clicked(self):
        if self._showing_result:   # "Done" on the main button reads as Close, so it is
            self.close()
            return
        self._control.release_ram()

    def _result_gone(self):
        self._showing_result = False

    def _release_started(self):
        self._result_timer.stop()
        self._showing_result = False
        self._finish_release = busy.hold(self._release, _("Releasing RAM…"))

    def _release_done(self, freed):
        self._finish_release(freed_text(freed))
        # a failure ("Didn't work, try again") keeps the click as another try
        self._showing_result = freed is not None
        if self._showing_result:
            self._result_timer.start()
        if self.isVisible():
            self._sample()
