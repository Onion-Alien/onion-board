"""What happened to the files someone added: the toast at the end, and *See why*.

An import ends in one toast that says how it went ("Added 10 sounds · 2 skipped")
instead of a warning box to click away. Files that weren't added are sorted into a
few plain groups (already in your library, couldn't be opened, not a sound), listed
in a small window that *See why* opens, with each file's own reason and a copy button.
"""
from __future__ import annotations

import errno
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMenu,
                               QVBoxLayout, QWidget)

from soundboard.core.diagnostics import errors
from soundboard.core.reports import usagelog
from soundboard.i18n import _, ngettext
from soundboard.ui.kit import copying
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import BADGE, GAP, GLYPH, ModalFrame
from soundboard.ui.kit.panels.panel import BREAK, icon_button, wraps
from soundboard.ui.kit.layout.steadyscroll import sided
from soundboard.sounds.decode import decoding
from soundboard.win import winpath

LONG = 140   # a reason longer than this is a tool's log: say it plainly instead

# group -> (icon, its colour token); also the order they're listed in
GROUPS = {
    "dupe": ("info", "accent"),
    "unreadable": ("warn", "warn_text"),
    "not_sound": ("alert", "error_text"),
}


def group_title(group: str) -> str:
    return {"dupe": _("Already in your library"),
            "unreadable": _("Couldn't be opened"),
            "not_sound": _("Not a sound we can play")}[group]


class AlreadyAdded(RuntimeError):
    """The same sound (by its fingerprint) is already on the board."""

    def __init__(self, name: str):
        super().__init__(_("already in your library as “{name}”", name=name))
        self.name = name


@dataclass
class Skipped:
    file: str      # the name shown (a file, or "pack.zip → inner.wav")
    reason: str    # plain words
    group: str     # a GROUPS key
    had: str = ""  # a dupe: the name it already has on the board
    why: str = ""  # why_word(), for the count
    again: bool = False   # it only needs FFmpeg: tried again once that's here

    def line(self) -> str:
        return f"{self.file}: {self.reason}" if self.reason else self.file


class EmptyFile(ValueError):
    """Nothing in it (0 bytes)."""

    def __init__(self):
        super().__init__(_("That file is empty."))


# why a file couldn't be decoded (DecodeError.dl_why) -> usagelog.EXTRA["why"]
_DECODE_WHYS = {"no-ffmpeg": "no-ffmpeg", "no-formats": "no-audio", "timeout": "timeout"}


def why_word(file: str, e: BaseException | str | None) -> str:
    """Why `file` wasn't imported, as one of usagelog.EXTRA["why"]: all the count is told."""
    if isinstance(e, OSError) and isinstance(e.__cause__, OSError):
        e = e.__cause__   # import_file's own words around Windows' error
    if isinstance(e, OSError):
        code = getattr(e, "winerror", None) or 0
        if code in (32, 33):
            return "locked"
        if code in winpath.CLOUD_ERRORS:
            return "cloud"
        if code == 5 or isinstance(e, PermissionError):
            return "no-access"
        if isinstance(e, FileNotFoundError):
            return "gone"
        return "disk-full" if code == 112 or e.errno == errno.ENOSPC else "system"
    if isinstance(e, decoding.Gone):
        return "no-drive" if e.no_drive else "gone"
    if isinstance(e, EmptyFile):
        return "empty"
    if isinstance(e, MemoryError):
        return "memory"
    if type(e).__name__ in ("Missing", "NativeMissing"):   # an audio DLL isn't loaded
        return "no-dsp"
    if (getattr(e, "kind", "").startswith("ffmpeg-exit")   # it's there and won't run
            or isinstance(e, decoding.NeedsFFmpeg) and isinstance(e.__cause__, OSError)):
        return "ffmpeg-broken"
    if (known := _DECODE_WHYS.get(getattr(e, "dl_why", ""))) is not None:
        return known
    if isinstance(e, decoding.DecodeError):
        return "not-sound" if decoding.not_a_sound(file) else "damaged"
    return "other"


def words(file: str, e: BaseException | str | None) -> dict[str, str]:
    """A log line's `extra` for `file` that couldn't be read: why, and its kind."""
    return {"why": why_word(file, e), "kind": kind_word(file)}


def kind_word(file: str) -> str:
    """The kind of file, as one of usagelog.EXTRA["kind"]: a known ending, else "other"."""
    ext = Path(file).suffix.lower().removeprefix(".") or "none"
    return ext if ext in usagelog.EXTRA["kind"] else "other"


def classify(file: str, e: BaseException | str) -> Skipped:
    s = _classify(file, e)
    if s.group != "dupe" and not isinstance(e, str):
        s.why = why_word(file, e)
    return s


def _classify(file: str, e: BaseException | str) -> Skipped:
    name = Path(file).name
    if isinstance(e, AlreadyAdded):
        return Skipped(name, str(e), "dupe", e.name)
    try:
        # moved or deleted since (the decoder says so in its words)
        gone = not Path(winpath.long(file)).exists()
    except OSError:   # there, but Windows can't look at it
        gone = False
    if gone:
        return Skipped(name, _("The file isn't there any more."), "unreadable")
    # locked, no permission, no room; or nothing wrong with it but FFmpeg isn't here
    if isinstance(e, (OSError, EmptyFile, decoding.NeedsFFmpeg)):
        return Skipped(name, errors.plain(e), "unreadable")
    reason = errors.plain(e)
    if len(reason) > LONG or "\n" in reason:   # a decoder's log, not words for people
        reason = _("It isn't a sound file that can be read, or it's damaged.")
    return Skipped(name, reason, "not_sound")


def summary(added: int, skipped: list[Skipped]) -> tuple[str, str]:
    """The toast's text and kind for an import that's over."""
    k = len(skipped)
    dupes = sum(s.group == "dupe" for s in skipped)
    dupes_only = k and dupes == k
    if added and not k:
        return ngettext("✓ Added {n} sound", "✓ Added {n} sounds", added), "ok"
    if added:
        return (_("{added} · {skipped}",
                  added=ngettext("Added {n} sound", "Added {n} sounds", added),
                  skipped=ngettext("{n} skipped", "{n} skipped", k)),
                "" if dupes_only else "warn")
    if dupes:
        already = (_("That sound is already in your library") if dupes == 1 else
                   ngettext("{n} sound is already in your library",
                            "{n} sounds are already in your library", dupes))
        if dupes_only:
            if dupes == 1 and skipped[0].had:   # one sound: which one it matched
                return _("Already in your library as “{name}”", name=skipped[0].had), ""
            return already, ""
        return (_("{added} · {skipped}", added=already,
                  skipped=ngettext("{n} skipped", "{n} skipped", k - dupes)), "warn")
    return ngettext("Couldn't add {n} file", "Couldn't add {n} files", k), "error"


class _Detail(QLabel):
    """A file's name or reason: wraps anywhere, and copying a selection gives the
    original text, without the invisible break points `wraps` puts in."""

    def __init__(self, text: str):
        super().__init__(wraps(text))
        self.setTextFormat(Qt.TextFormat.PlainText)   # file names are the user's text
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def copy(self):
        if self.hasSelectedText():
            copying.copy_text(self.selectedText().replace(BREAK, ""), self)

    def keyPressEvent(self, ev):  # noqa: N802 - Qt API
        if ev.matches(QKeySequence.StandardKey.Copy):
            self.copy()
        else:
            super().keyPressEvent(ev)

    def contextMenuEvent(self, ev):  # noqa: N802 - Qt API
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction(_("Copy"), self.copy).setEnabled(self.hasSelectedText())
        menu.popup(ev.globalPos())


class SkippedDialog(QDialog):
    """The files that weren't added, grouped, each with why. Not modal: sounds and
    hotkeys keep working while it's open."""
    MAX_ROWS = 200

    def __init__(self, skipped: list[Skipped], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(_("Files not added"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMaximumWidth(620)
        self.skipped = skipped
        self.setMinimumWidth(460)
        self.frame = ModalFrame(ngettext("{n} file wasn't added", "{n} files weren't added",
                                         len(skipped)), mascot="bun", close=False)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.frame)

        lay = self.frame.body
        lay.setContentsMargins(sided(self.frame, 0, 0, 12, 4))
        lay.setSpacing(20)
        shown = 0
        for group in GROUPS:
            items = [s for s in skipped if s.group == group]
            if not items:
                continue
            lay.addWidget(self._group(group, items[:max(0, self.MAX_ROWS - shown)]))
            shown += len(items)
        self.report = self.frame.scroll_body()
        self.report.setFixedHeight(1)   # (resizeEvent gives it its real height)

        self.btn_copy = icon_button("copy", _("Copy"))
        self.frame.footer.insertWidget(0, self.btn_copy)   # (left: the stretch is after it)
        close = self.frame.add_button(_("Close"), primary=True)
        close.clicked.connect(self.close)
        self.btn_copy.clicked.connect(self.copy)
        fit.watch(self)

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        # Measure after the frame has assigned the report its actual width.
        page = self.report.widget()
        if page is not None:
            # as tall as the list, up to 380 (then it scrolls)
            self.report.setFixedHeight(min(380, fit.needed_height(page, self.report.width())))

    def _group(self, group: str, items: list[Skipped]) -> QWidget:
        """A group as one of the frame's points: its icon in the mascot's column, then
        its name and each file with why under it."""
        box = QWidget()
        box.setObjectName("modalpoint")
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(GAP)
        ic = QLabel()
        ic.setObjectName("modalpointicon")
        ic.setFixedSize(BADGE, BADGE)
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icons.set_label_icon(ic, GROUPS[group][0], "accent_text", GLYPH)
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(ic, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(1)
        holder = QWidget()
        holder.setObjectName("modalpoint")
        holder.setFixedWidth(max(self.frame.lead, BADGE))
        holder.setLayout(column)
        row.addWidget(holder)
        v = QVBoxLayout()
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        h = QLabel(group_title(group))
        h.setObjectName("modalpointtitle")
        h.setWordWrap(True)
        v.addWidget(h)
        for s in items:
            one = QVBoxLayout()
            one.setSpacing(2)
            one.addWidget(_Detail(s.file))
            why = _Detail(s.reason)
            why.setObjectName("hint")
            one.addWidget(why)
            v.addLayout(one)
        row.addLayout(v, 1)
        return box

    def text(self) -> str:
        out = []
        for group in GROUPS:
            items = [s for s in self.skipped if s.group == group]
            if items:
                out.append(group_title(group))
                out += [f"  {s.line()}" for s in items]
        return "\n".join(out)

    def copy(self):
        copying.copy_text(self.text(), self, self._copied)

    def _copied(self):
        icons.set_icon(self.btn_copy, "check", "ok_text")
        self.btn_copy.setAccessibleName(_("✓ Copied"))
        QTimer.singleShot(1500, self.btn_copy, lambda: (
            icons.set_icon(self.btn_copy, "copy"), self.btn_copy.setAccessibleName(_("Copy"))))
