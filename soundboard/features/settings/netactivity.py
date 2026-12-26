"""Settings > Connection > Network activity: the list soundboard.online.network.netlog
keeps of every connection the app makes, to check for yourself where it goes.

Simple: one row per server (what it was for, why, how often, how much). Detailed: one
row per connection (why: what you did that made it, route, result, bytes each way)
and, for the picked one, its request lines, answer and encryption. It redraws once a
second while it's on screen, and only when something changed.

Totals opens a window adding it all up per site (or per server): with a kept history,
over the whole saved file, not just the last 1000 the list shows. Open log opens that
file."""
from __future__ import annotations

import html
import subprocess
import sys
import time

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
                               QHBoxLayout, QHeaderView, QLabel,
                               QPlainTextEdit, QPushButton,
                               QRadioButton, QSizePolicy, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from soundboard.online.network import netlog
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit import busy
from soundboard.ui.kit.dialogs.modalframe import ModalDialog
from soundboard.ui.kit.panels.panel import Flow
from soundboard.i18n import _, ngettext
from soundboard.win import systools

REFRESH_MS = 1000
_TOR = _("Tor's own connections to the Tor network aren't listed one by one: with Tor, "
         "everything here leaves through it.")
NOTE = _("Every connection the app makes while it's open, and every one a switch "
         "turned away.") + " " + _TOR
NOTE_KEPT = _("Every connection the app makes while it's open, and every one a switch "
              "turned away. Kept on this PC between starts (Keep a history, below), "
              "never sent.") + " " + _TOR


def _when(t: float) -> str:
    """The time, and the day too when it wasn't today (a kept history spans days)."""
    lt = time.localtime(t)
    if lt[:3] == time.localtime()[:3]:
        return time.strftime("%H:%M:%S", lt)
    return time.strftime("%d %b %H:%M", lt)


def _count(connections: int, blocked: int, failed: int) -> str:
    """"12 (3 blocked, 1 failed)": the connections, and how many of them didn't go."""
    extra = []
    if blocked:
        extra.append(ngettext("{n} blocked", "{n} blocked", blocked))
    if failed:
        extra.append(ngettext("{n} failed", "{n} failed", failed))
    return f"{connections} ({', '.join(extra)})" if extra else str(connections)


_TONE = Qt.ItemDataRole.UserRole + 1   # the status colour a cell is drawn in (None: the default)


def _tip(text: str) -> str:
    """A tooltip shown as plain text: a reason can quote a server, and Qt renders "<b>"
    in a tooltip."""
    return f"<p style='white-space:pre-wrap'>{html.escape(text)}</p>" if text else ""


def _put(t: QTableWidget, r: int, c: int, text: str, tip: str = "", align=None,
         tone: str | None = None) -> QTableWidgetItem:
    """Cell (r, c) says `text`. The item already there is reused and only what changed
    is set: while a radio stream counts its bytes, building new items would mean a
    thousand new rows every second."""
    it = t.item(r, c)
    if it is None:
        it = QTableWidgetItem(text)
        it.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        t.setItem(r, c, it)
    elif it.text() != text:
        it.setText(text)
    tip = _tip(tip or text)
    if it.toolTip() != tip:
        it.setToolTip(tip)
    if align is not None and it.textAlignment() != align:
        it.setTextAlignment(align)
    colour = QColor(theme.status(tone)) if tone else None
    # the colour is checked too, not just the tone: a theme switch changes it
    if it.data(_TONE) != tone or (colour is not None and it.foreground().color() != colour):
        it.setData(_TONE, tone)
        it.setForeground(colour if colour is not None else QBrush())
    return it


class ActivityTable(QTableWidget):
    """Bounded columns: long server names cannot displace every later column."""

    def __init__(self, headers, stretch):
        super().__init__(0, len(headers))
        self._widths = ([150, 180, 125, 100, 130, 80] if stretch == 1 else
                        [80, 150, 180, 120, 85, 100, 80, 90])
        # how far each column may shrink when the table is narrower than all of them
        # (Settings' default width): cut text ends in "…" and is whole in the cell's
        # tooltip, while a column pushed out behind a scroll bar was just missing
        self._mins = ([60, 56, 64, 64, 110, 72] if stretch == 1 else
                      [64] * len(self._widths))
        # Tab leaves the table (the arrow keys move between its cells): otherwise a
        # keyboard user with any rows in it is stuck stepping through every cell
        self.setTabKeyNavigation(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for i, width in enumerate(self.fitted_widths(self.viewport().width())):
            self.setColumnWidth(i, width)

    def fitted_widths(self, room: int) -> list[int]:
        """The columns' widths in `room` px: they share any spare room; short of it,
        each gives up the same share of what it has above its minimum, and only below
        all the minimums does the table scroll. A heading is never cut off
        ("Connections" read "Connectio")."""
        h = self.horizontalHeader()
        mins = [max(m, h.sectionSizeHint(i)) for i, m in enumerate(self._mins)]
        widths = [max(w, m) for w, m in zip(self._widths, mins)]
        total = sum(widths)
        if room >= total:
            return [int(w * room / total) for w in widths]
        least = sum(mins)
        f = max(0.0, (room - least) / max(1, total - least))
        return [int(m + (w - m) * f) for w, m in zip(widths, mins)]


def _table(headers: list[str], stretch: int) -> QTableWidget:
    t = ActivityTable(headers, stretch)
    t.setObjectName("activitytable")
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setWordWrap(False)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    t.setTextElideMode(Qt.TextElideMode.ElideRight)
    t.setMinimumHeight(220)
    t.setMaximumHeight(320)
    t.verticalHeader().setDefaultSectionSize(34)
    h = t.horizontalHeader()
    h.setMinimumSectionSize(56)
    h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    h.setStretchLastSection(True)
    h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for i, width in enumerate(t._widths):
        t.setColumnWidth(i, width)
    return t


class _Stack(QStackedWidget):
    """Only as tall as the page on show: a plain QStackedWidget sizes to its tallest
    page, which left the Simple table with the Detailed info box's height of blank
    space under it."""

    def __init__(self):
        super().__init__()
        self.currentChanged.connect(lambda _i: self.updateGeometry())

    def sizeHint(self):
        w = self.currentWidget()
        if w is None:
            return super().sizeHint()
        return w.sizeHint().expandedTo(w.minimumSize()).boundedTo(w.maximumSize())

    def minimumSizeHint(self):
        w = self.currentWidget()
        if w is None:
            return super().minimumSizeHint()
        return w.minimumSizeHint().expandedTo(w.minimumSize()).boundedTo(w.maximumSize())


class NetActivity(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._shown = -1        # netlog.version() last drawn
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        self.note = note = QLabel(NOTE)
        note.setObjectName("hint")
        note.setWordWrap(True)
        v.addWidget(note)

        row = QHBoxLayout()
        self.simple = QRadioButton(_("Simple"))
        self.simple.setToolTip(_("One row per server: what it was for, why, and how often"))
        self.detailed = QRadioButton(_("Detailed"))
        self.detailed.setToolTip(_("One row per connection: what you did that made it, route, "
                                   "result, bytes, and the requests the app could read"))
        group = QButtonGroup(self)
        for b in (self.simple, self.detailed):
            group.addButton(b)
            row.addWidget(b)
        self.simple.setChecked(True)
        row.addStretch(1)
        v.addLayout(row)

        self.summary = QLabel()
        self.summary.setObjectName("hint")
        self.summary.setWordWrap(True)
        v.addWidget(self.summary)
        self.copy = QPushButton(_("Copy"))
        self.copy.setToolTip(_("Copy the detailed list as text. It shows the sites you used: "
                               "read it before sharing it"))
        self.clear = QPushButton(_("Clear"))
        self.clear.setToolTip(_("Forget the list so far (and the saved history, if it's kept)"))

        self.servers = _table([_("Server"), _("Why"), _("Used for"), _("Connections"),
                               _("Data"), _("Last")], 1)
        self.conns = _table([_("Time"), _("Server"), _("Why"), _("For"), _("Route"),
                             _("Result"), _("Sent"), _("Received")], 2)
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        self.info.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.info.setPlaceholderText(_("Pick a connection to see everything about it."))
        self.info.setMinimumHeight(120)
        self.info.setMaximumHeight(180)
        detail = QWidget()
        dv = QVBoxLayout(detail)
        dv.setContentsMargins(0, 0, 0, 0)
        dv.addWidget(self.conns)
        dv.addWidget(self.info)
        self.stack = _Stack()
        # no taller than the page on show: a tall Settings window gave the stack its
        # spare height, a blank band between the table and the buttons under it
        self.stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.stack.addWidget(self.servers)
        self.stack.addWidget(detail)
        v.addWidget(self.stack)

        # all four under the table, on the left like every other card's buttons, wrapping
        # in a small Settings window (Copy and Clear far right beside the summary looked
        # out of line with Totals and Open log)
        row = Flow(gap=8)
        self.totals = QPushButton(_("Totals"))
        self.totals.setToolTip(_("How much data went to each site, added up over the whole "
                                 "history"))
        self.open_log = QPushButton(_("Open log"))
        for b in (self.copy, self.clear, self.totals, self.open_log):
            row.addWidget(b)
        v.addLayout(row)

        self.simple.toggled.connect(self._mode)
        self.conns.itemSelectionChanged.connect(self._pick)
        self.copy.clicked.connect(self._copy)
        self.clear.clicked.connect(self._clear)
        self.totals.clicked.connect(self._show_totals)
        self.open_log.clicked.connect(self._open_log)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._entries: list[netlog.Entry] = []
        self._conn_ns: list[int] = []     # the Detailed rows' entries (Entry.n), top down
        self._conn_done: set[int] = set()   # ones drawn finished: not looked at again
        self._conn_theme: tuple = ()
        self.refresh()

    # only while it's on screen
    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()
        self._timer.start()

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _mode(self, _on=None):
        self.stack.setCurrentIndex(0 if self.simple.isChecked() else 1)
        self.refresh(force=True)   # only the table on show is kept up to date

    def refresh(self, force: bool = False):
        ver = netlog.version()
        if ver == self._shown and not force:
            return
        self._shown = ver
        self._entries = list(reversed(netlog.entries()))   # newest first
        servers = netlog.servers(self._entries)
        blocked = sum(e.state == netlog.BLOCKED for e in self._entries)
        kept = netlog.keeping()
        note = NOTE_KEPT if kept else NOTE
        if self.note.text() != note:
            self.note.setText(note)
        if not self._entries:
            self.summary.setText(_("Nothing has gone online yet.") if kept else
                                 _("Nothing has gone online since the app started."))
        else:
            where = ngettext("{n} server", "{n} servers", len(servers))
            if blocked:
                text = ngettext("{n} connection to {servers}, {blocked} blocked by a switch.",
                                "{n} connections to {servers}, {blocked} blocked by a switch.",
                                len(self._entries), servers=where, blocked=blocked)
            else:
                text = ngettext("{n} connection to {servers}.", "{n} connections to {servers}.",
                                len(self._entries), servers=where)
            self.summary.setText(text)
        self.copy.setEnabled(bool(self._entries))
        self.clear.setEnabled(bool(self._entries))
        self.totals.setEnabled(bool(self._entries))
        has_file = netlog.kept_file() is not None
        # without a saved file it shows this run's list in a window instead (nothing
        # written): a greyed-out Open log beside a full list looked broken
        self.open_log.setEnabled(has_file or bool(self._entries))
        tip = (_("Open {file_name}, the saved history (one connection per line)",
                 file_name=netlog.FILE_NAME)
               if has_file else _("Show this run's list as text. Nothing is saved: tick Keep a "
                                  "history between starts (below) to keep a log on this PC"))
        if self.open_log.toolTip() != tip:
            self.open_log.setToolTip(tip)
        if self.simple.isChecked():
            self._fill_servers(servers)
        else:
            self._fill_conns(force)

    def _fill_servers(self, servers: list[netlog.Server]):
        t = self.servers
        t.setRowCount(len(servers))
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for r, s in enumerate(servers):
            count = _count(s.connections, s.blocked, s.failed)
            tone = "warn" if s.blocked == s.connections else None
            why = s.causes[0] if s.causes else ""
            if len(s.causes) > 1:
                why = _("{reason} (+{n} more)", reason=why, n=len(s.causes) - 1)
            _put(t, r, 0, s.host, tone=tone)
            _put(t, r, 1, why, "\n".join(s.causes), tone=tone)
            _put(t, r, 2, ", ".join(s.features), "\n".join(s.features), tone=tone)
            _put(t, r, 3, count, align=right, tone=tone)
            _put(t, r, 4, f"↑ {netlog.size(s.sent)}  ↓ {netlog.size(s.received)}",
                 _("Sent / received"), right, tone)
            _put(t, r, 5, _when(s.last), tone=tone)

    def _fill_conns(self, force: bool = False):
        """New connections go in as rows at the top; only rows still open (and ones
        not drawn finished yet) are looked at again. Redrawing by position shifted
        every row down one, so each new connection rewrote every cell."""
        t = self.conns
        picked = self._picked_n()
        t.blockSignals(True)
        keep = {e.n for e in self._entries}
        for r in reversed(range(len(self._conn_ns))):   # the oldest fell off, or Clear
            if self._conn_ns[r] not in keep:
                t.removeRow(r)
                del self._conn_ns[r]
        top = self._conn_ns[0] if self._conn_ns else 0
        new = [e.n for e in self._entries if e.n > top]   # newest first, like the list
        for __ in new:
            t.insertRow(0)
        self._conn_ns[:0] = new
        if t.rowCount() != len(self._entries) or self._conn_ns != [e.n for e in self._entries]:
            t.setRowCount(len(self._entries))   # out of step somehow: redraw it all
            self._conn_ns = [e.n for e in self._entries]
            force = True
        theme_key = (theme.status("warn"), theme.status("error"))
        if force or theme_key != self._conn_theme:   # a theme switch recolours them all
            self._conn_theme = theme_key
            self._conn_done.clear()
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        tone = {netlog.BLOCKED: "warn", netlog.FAILED: "error"}
        t.clearSelection()   # new rows push the others down: pick it again by number
        for r, e in enumerate(self._entries):
            if e.n in self._conn_done:
                if e.n == picked:
                    t.selectRow(r)
                continue
            if e.state not in (netlog.CONNECTING, netlog.CONNECTED):
                self._conn_done.add(e.n)   # finished: it won't change again
            label = netlog.feature_label(e.feature)
            color = tone.get(e.state)
            _put(t, r, 0, _when(e.started), tone=color).setData(Qt.ItemDataRole.UserRole, e.n)
            _put(t, r, 1, netlog.where(e), tone=color)
            _put(t, r, 2, e.cause or "", e.cause, tone=color)
            _put(t, r, 3, label, label, tone=color)
            _put(t, r, 4, e.route or "", tone=color)
            _put(t, r, 5, netlog.outcome(e), e.reason, tone=color)
            _put(t, r, 6, netlog.size(e.sent), align=right, tone=color)
            _put(t, r, 7, netlog.size(e.received), align=right, tone=color)
            if e.n == picked:
                t.selectRow(r)
        t.blockSignals(False)
        self._pick()

    def _picked_n(self) -> int | None:
        rows = self.conns.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.conns.item(rows[0].row(), 0)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _pick(self):
        n = self._picked_n()
        e = next((e for e in self._entries if e.n == n), None)
        text = netlog.details(e) if e is not None else ""
        if self.info.toPlainText() != text:
            self.info.setPlainText(text)

    def _copy(self):
        QApplication.clipboard().setText(netlog.as_text(list(reversed(self._entries))))
        self.copy.setText(_("✓ Copied"))
        QTimer.singleShot(1500, self.copy, lambda: self.copy.setText(_("Copy")))

    def _show_totals(self):
        dlg = TotalsDialog(self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()

    def _open_log(self):
        path = netlog.kept_file()
        if path is None:
            if self._entries:
                dlg = LogDialog(netlog.as_text(list(reversed(self._entries))), self)
                dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                dlg.show()
            return
        # Notepad: a .jsonl file usually has nothing set to open it
        if sys.platform == "win32":
            try:
                subprocess.Popen([systools.tool("notepad"), str(path)])
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _clear(self):
        netlog.clear()
        self.info.clear()
        self.refresh(force=True)


class _Num(QTableWidgetItem):
    """A cell that sorts by the number behind it, not its text ("2 KB" < "10 KB")."""

    def __lt__(self, other):
        role = Qt.ItemDataRole.UserRole
        return (self.data(role) or 0) < (other.data(role) or 0)


def _subtitle(dlg: ModalDialog, text: str) -> QLabel:
    """`text` as the card's quieter line under its title."""
    dlg.frame.subtitle.setText(text)
    dlg.frame.subtitle.setVisible(True)
    return dlg.frame.subtitle


class LogDialog(ModalDialog):
    """This run's network activity as text, for Open log when no history is kept:
    shown, never written to a file. A wide card on the shared frame (kit/modalframe.py),
    beside Settings (not modal)."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent, _("Network activity log"), icon="list", width=820)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(_("Network activity log (this run, not saved)"))
        _subtitle(self, _("This run only. It isn't saved."))
        self.text = QPlainTextEdit(text)
        self.text.setObjectName("activitylog")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text.setMinimumHeight(340)
        self.frame.body.addWidget(self.text, 1)   # (the card's whole width)
        close = self.frame.add_button(_("Close"), primary=True)
        close.clicked.connect(self.accept)
        self.focus_first(close)


class TotalsDialog(ModalDialog):
    """Network activity added up: per site (or per server), the connections and the data
    each way, over the whole kept history (or this run's list when none is kept)."""

    loaded = Signal(object)   # [netlog.Entry]: history() read on the file thread

    COLUMNS = [_("Site"), _("Connections"), _("Sent"), _("Received"), _("Total"), _("First"),
               _("Last")]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, _("Network activity totals"), icon="browser", width=820)
        self.setWindowModality(Qt.WindowModality.NonModal)   # (beside Settings)
        self.summary = _subtitle(self, " ")   # what was added up (_show)
        self.by_site = QCheckBox(_("Group servers by site (googlevideo.com, not each "
                                   "r3---sn-abc.googlevideo.com)"))
        self.by_site.setChecked(True)
        self.frame.body.addWidget(self.by_site)
        t = self.table = QTableWidget(0, len(self.COLUMNS))
        t.setObjectName("activitytable")
        t.setHorizontalHeaderLabels(self.COLUMNS)
        t.verticalHeader().setVisible(False)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setShowGrid(False)
        t.setAlternatingRowColors(True)
        t.setWordWrap(False)
        t.verticalHeader().setDefaultSectionSize(30)
        h = t.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        h.setSortIndicator(4, Qt.SortOrder.DescendingOrder)   # the most data first
        for i, width in enumerate([0, 130, 90, 90, 90, 110, 110]):
            if width:
                t.setColumnWidth(i, width)
        t.setMinimumHeight(320)
        # an empty table says so in it, not as a bare box
        self.empty = QLabel()
        self.empty.setObjectName("muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.hide()
        QVBoxLayout(t.viewport()).addWidget(self.empty)
        self.frame.body.addWidget(t, 1)   # (the card's whole width)
        close = self.frame.add_button(_("Close"), primary=True)
        close.clicked.connect(self.close)
        self.focus_first(close)
        self.copy = self.frame.add_button(_("Copy"))
        self.copy.setToolTip(_("Copy the table (pastes into a spreadsheet). It shows the sites "
                               "you used: read it before sharing it"))
        self.by_site.toggled.connect(self._show)
        self.copy.clicked.connect(self._copy)
        self._rows: list[netlog.Total] = []
        self._head = ""
        self._items: list[netlog.Entry] | None = None   # None until the history is read
        self.loaded.connect(self._loaded)
        self.refresh()

    def refresh(self):
        """Read the history again, on netlog's file thread (it can be ~10 MB): the
        totals show when it's in (_loaded). busy.emit drops it if this has closed."""
        if self._items is None:
            self.summary.setText(_("Loading…"))
            self.copy.setEnabled(False)
        netlog.history_later(lambda items: busy.emit(self.loaded, items))

    def _loaded(self, items: list[netlog.Entry]):
        self._items = items
        self._show()

    def _show(self, _on=None):
        """The totals of what was read, per site or per server (no reading here)."""
        items = self._items
        if items is None:
            return
        by_site = self.by_site.isChecked()
        self._rows = rows = netlog.totals(items, by_site)
        sent = sum(r.sent for r in rows)
        received = sum(r.received for r in rows)
        if not items:
            self._head = _("Nothing has gone online yet.")
        else:
            since = time.strftime("%d %b %Y %H:%M", time.localtime(items[0].started))
            where = (ngettext("{n} site", "{n} sites", len(rows)) if by_site else
                     ngettext("{n} server", "{n} servers", len(rows)))
            conns = ngettext("{n} connection to {places}", "{n} connections to {places}",
                             len(items), places=where)
            kw = dict(connections=conns, since=since, sent=netlog.size(sent),
                      received=netlog.size(received), total=netlog.size(sent + received))
            if netlog.keeping():
                self._head = _("{connections} in the saved history, from {since}: ↑ {sent} "
                               "sent, ↓ {received} received, {total} in all.", **kw)
            else:
                self._head = _("{connections} since the app started (tick Keep a history to "
                               "add up across starts), from {since}: ↑ {sent} sent, "
                               "↓ {received} received, {total} in all.", **kw)
        self.summary.setText(self._head)
        t = self.table
        self.empty.setText(self._head if not rows else "")
        self.empty.setVisible(not rows)
        self.summary.setVisible(bool(rows))   # (else it's said in the table)
        head = t.horizontalHeaderItem(0)
        if head is not None:
            head.setText(_("Site") if by_site else _("Server"))
        t.setSortingEnabled(False)
        t.setRowCount(len(rows))
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        for r, row in enumerate(rows):
            count = _count(row.connections, row.blocked, row.failed)
            tone = "warn" if row.blocked == row.connections else None
            cells = [(row.name, None, "\n".join(row.hosts)),
                     (count, row.connections, ""),
                     (netlog.size(row.sent), row.sent,
                      ngettext("{bytes} byte sent", "{bytes} bytes sent", row.sent,
                               bytes=f"{row.sent:,}")),
                     (netlog.size(row.received), row.received,
                      ngettext("{bytes} byte received", "{bytes} bytes received",
                               row.received, bytes=f"{row.received:,}")),
                     (netlog.size(row.data), row.data,
                      ngettext("{bytes} byte in all", "{bytes} bytes in all", row.data,
                               bytes=f"{row.data:,}")),
                     (_when(row.first), row.first, ""), (_when(row.last), row.last, "")]
            for c, (text, num, tip) in enumerate(cells):
                it = QTableWidgetItem(text) if num is None else _Num(text)
                if num is not None:
                    it.setData(Qt.ItemDataRole.UserRole, num)
                    if c <= 4:
                        it.setTextAlignment(right)
                it.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                it.setToolTip(_tip(tip or text))
                if tone:
                    it.setForeground(QColor(theme.status(tone)))
                t.setItem(r, c, it)
        t.setSortingEnabled(True)
        self.copy.setEnabled(bool(rows))

    def _copy(self):
        QApplication.clipboard().setText(netlog.totals_text(self._rows, self._head))
        self.copy.setText(_("✓ Copied"))
        QTimer.singleShot(1500, self.copy, lambda: self.copy.setText(_("Copy")))
