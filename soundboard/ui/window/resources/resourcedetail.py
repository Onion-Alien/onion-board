"""A debug run's extra part of the resource monitor (debugrun.ON only, behind its
Details button): what uses the CPU (every thread, by name), what the RAM holds (sounds,
device copies, pictures, DLLs, the rest), the helper programs the app started, disk use
and handle counts.

Developer detail, like the debug log: English only, never in a normal run."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QWidget

from engine.playback import mapped
from soundboard.core.diagnostics import hangwatch, procdetail
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit.panels.panel import section_label

TRADITIONAL = QLocale.DataSizeFormat.DataSizeTraditionalFormat
THREAD_ROWS = 10
HELPER_ROWS = 5
RAM_ROWS = 9
SYSTEM_ROWS = 5
DLL_ROWS = 5
NAME_PX = 190   # a long thread or DLL name is cut here (the whole name in its tooltip)


@dataclass
class Parts:
    """What the board holds, listed on the UI thread (its dicts change there); turned
    into bytes on a worker by `measure`."""
    spans: list            # resourcemonitor._audio_spans
    decoded: int           # long songs: the decoded seconds in RAM
    streams: int           # long songs played from their file
    device_copies: int     # sounds resampled for an output device
    pictures: int          # pad pictures in thumbs' caches
    sounds: int


def parts(window) -> Parts:
    from soundboard.ui.window.resources.resourcemonitor import _audio_spans
    audio = list(window.audio.values())
    streams = [a for a in audio if mapped.is_stream(a)]
    return Parts(_audio_spans(audio), sum(a.nbytes for a in streams), len(streams),
                 int(window.engine._cache_bytes),
                 int(thumbs._bytes) + int(thumbs._fitted_bytes), len(audio))


def measure(p: Parts):
    """On a worker: (the process snapshot, Task Manager's RAM, the RAM rows' bytes)."""
    snap = procdetail.snapshot()
    private = hangwatch.private_working_set()
    whole = mapped_in = 0
    for start, size, on_disk in p.spans:
        if on_disk:
            mapped_in += hangwatch.resident_bytes(start, size) or 0
        else:
            whole += size
    whole -= p.decoded   # (a stream's span is its decoded part)
    return snap, private, {"whole": whole, "mapped": mapped_in}


class _Table:
    """A heading and a fixed number of name / value rows (fixed, so the pop-up never
    changes size or jumps while it updates)."""

    def __init__(self, grid: QGridLayout, row: int, column: int, title: str, rows: int):
        heading = section_label(title)
        if row:
            heading.setContentsMargins(0, 8, 0, 0)
        grid.addWidget(heading, row, column, 1, 2)
        self.names: list[QLabel] = []
        self.values: list[QLabel] = []
        for i in range(rows):
            name, value = QLabel(), QLabel()
            for lbl in (name, value):
                lbl.setObjectName("hint")
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            name.setMinimumWidth(1)
            value.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(name, row + 1 + i, column)
            grid.addWidget(value, row + 1 + i, column + 1)
            self.names.append(name)
            self.values.append(value)
        self.end = row + 1 + rows
        self.lines: list[tuple[str, str]] = []

    def put(self, lines: list[tuple[str, str]]):
        self.lines = lines
        for i, (name, value) in enumerate(zip(self.names, self.values)):
            text, number = lines[i] if i < len(lines) else ("", "")
            name.setText(QFontMetrics(name.font()).elidedText(
                text, Qt.TextElideMode.ElideMiddle, NAME_PX))
            name.setToolTip(text if name.text() != text else "")
            value.setText(number)


def _size(n: int | None) -> str:
    return QLocale().formattedDataSize(max(0, n), 1, TRADITIONAL) if n is not None else "—"


def _pct(v: float | None) -> str:
    return f"{v:.1f}%" if v is not None else "—"


class Details(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Details")
        columns = QHBoxLayout(self)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(16)
        left, right = QGridLayout(), QGridLayout()
        for grid in (left, right):   # (each its own rows: a heading never shifts the other)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(2)
            grid.setColumnStretch(0, 1)
            columns.addLayout(grid, 1)
        self.threads = _Table(left, 0, 0, "CPU by thread", THREAD_ROWS)
        self.helpers = _Table(left, self.threads.end, 0, "Helper programs", HELPER_ROWS + 1)
        self.ram = _Table(right, 0, 0, "RAM by part", RAM_ROWS)
        self.system = _Table(right, self.ram.end, 0, "Disk and system", SYSTEM_ROWS)
        self.dlls = _Table(right, self.system.end, 0, "Biggest DLLs", DLL_ROWS)
        for grid in (left, right):
            grid.setRowStretch(grid.rowCount(), 1)
        self._before: procdetail.Snapshot | None = None
        self._tables = (self.threads, self.ram, self.helpers, self.system, self.dlls)

    def clear(self):
        """Closed: the next opening needs two new readings for CPU and disk rates."""
        self._before = None

    def show_measure(self, snap, private, sizes, p: Parts):
        before, self._before = self._before, snap
        elapsed = snap.when - before.when if before is not None else 0.
        self._put_threads(snap, before, elapsed)
        self._put_helpers(snap, before, elapsed)
        self._put_ram(snap, private, sizes, p)
        self._put_system(snap, before, elapsed)
        self.dlls.put([(name, _size(n)) for name, n in snap.modules[:DLL_ROWS]])

    def _put_threads(self, snap, before, elapsed):
        old = {t.tid: t.cpu_s for t in before.threads} if before is not None else {}
        rows = []
        for t in snap.threads:
            share = None
            if elapsed > 0 and t.cpu_s is not None and t.tid in old and old[t.tid] is not None:
                share = procdetail.cpu_share(t.cpu_s - old[t.tid], elapsed)
            rows.append((share, t.name))
        rows.sort(key=lambda r: (-(r[0] or 0.), r[1].lower()))
        top = THREAD_ROWS - 2   # (a row for the count, one for the rest)
        lines = [(name, _pct(share)) for share, name in rows[:top]]
        rest = rows[top:]
        if len(rest) == 1:
            lines.append((rest[0][1], _pct(rest[0][0])))
        elif rest:
            total = sum(s or 0. for s, _n in rest)
            lines.append((f"{len(rest)} other threads", _pct(total if elapsed else None)))
        self.threads.put([(f"{len(snap.threads)} threads", ""), *lines])

    def _put_helpers(self, snap, before, elapsed):
        old = {h.pid: h.cpu_s for h in before.helpers} if before is not None else {}
        if not snap.helpers:
            self.helpers.put([("none running", "")])
            return
        lines = []
        for h in sorted(snap.helpers, key=lambda h: -(h.ram or 0)):
            share = None
            if elapsed > 0 and h.cpu_s is not None and old.get(h.pid) is not None:
                share = procdetail.cpu_share(h.cpu_s - old[h.pid], elapsed)
            lines.append((f"{h.name} ({h.pid})", f"{_size(h.ram)} · {_pct(share)}"))
        if len(lines) > HELPER_ROWS + 1:
            more = len(lines) - HELPER_ROWS
            lines = [*lines[:HELPER_ROWS], (f"{more} more", "")]
        self.helpers.put(lines)

    def _put_ram(self, snap, private, sizes, p: Parts):
        known = sizes["whole"] + p.decoded + p.device_copies + p.pictures
        shared = (snap.working_set - private
                  if snap.working_set is not None and private is not None else None)
        self.ram.put([
            ("Total (Task Manager)", _size(private)),
            (f"Sounds read in whole ({p.sounds - p.streams})", _size(sizes["whole"])),
            (f"Long songs, decoded part ({p.streams})", _size(p.decoded)),
            ("Sounds on disk, read in", _size(sizes["mapped"])),
            ("Copies for the output device", _size(p.device_copies)),
            ("Pad pictures", _size(p.pictures)),
            ("Everything else (Qt, Python, libraries)",
             _size(private - known) if private is not None else "—"),
            ("Shared (DLLs, mapped files)", _size(shared)),
            ("Committed (page file)", _size(snap.committed)),
        ])

    def _put_system(self, snap, before, elapsed):
        read = write = "—"
        if snap.io is not None and before is not None and before.io is not None and elapsed > 0:
            read = _size(round((snap.io[0] - before.io[0]) / elapsed)) + "/s"
            write = _size(round((snap.io[1] - before.io[1]) / elapsed)) + "/s"
        n = QLocale().toString
        self.system.put([
            ("Disk read", read), ("Disk write", write),
            ("Handles", n(snap.handles) if snap.handles is not None else "—"),
            ("GDI / USER objects", f"{n(snap.gdi)} / {n(snap.user)}"
             if snap.gdi is not None and snap.user is not None else "—"),
            ("Python memory blocks", n(snap.python_blocks)),
        ])

    def report_lines(self) -> list[str]:
        """The tables as Markdown lines, for Report a problem."""
        out = []
        for table, title in zip(self._tables, ("CPU by thread", "RAM by part",
                                                "Helper programs", "Disk and system",
                                                "Biggest DLLs")):
            if table.lines:
                out.append(f"#### {title}")
                out += [f"- {name}: {value}" if value else f"- {name}"
                        for name, value in table.lines]
        return out
