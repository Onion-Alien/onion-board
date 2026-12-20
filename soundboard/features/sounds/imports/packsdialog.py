"""The *Free sound packs* page (Sounds tab → Backup; in the tabs' place, like Settings):
ready-made boards anyone can add in one click (soundboard.sounds.packs). A search box and
filter chips over a grid of small cards; a card (or its Preview) opens a small window with
what's in it and a few of its sounds as pads to try first (to your headphones only). Every
pack's samples are fetched in the background once the page is up, so they're ready."""
from __future__ import annotations

import html
import logging
import shutil
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import numpy as np
from PySide6.QtCore import (QCoreApplication, QEvent, QObject, QRectF, QSize, Qt, QTimer,
                            QUrl, Signal)
from PySide6.QtGui import (QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPixmap)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from soundboard.core import backup, errors, updates, usage
from soundboard.sounds import library, packs
from soundboard.online import net
from soundboard.audio.engine import SR
from soundboard.ui.bun import bunacts
from soundboard.ui.window import mouseback
from soundboard.ui.kit import busy
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import HoverCard, hint_label, section_label
from soundboard.ui.kit.panels.panellayouts import CardGrid, Flow
from soundboard.ui.kit.layout.layouts import take_out
from soundboard.ui.kit.plaintext import plain_tip
from soundboard.i18n import _, ngettext
from shiboken6 import isValid as qt_valid

log = logging.getLogger(__name__)

PIC = 32          # px: a sample's picture on its button
SAMPLE_COLS = 3   # sample buttons a row
ART = 44          # px: a pack's emoji tile on its card (the pack's own view: ART_BIG)
ART_BIG = 64
PAD_H = 56        # px: a preview's pads
CARD_MIN_W = 250  # the cards: as many a row as fit at this width
CARD_GAP = 12
SEARCH_MAX_W = 480
# The page is filled a piece at a time (a pack's card, one sample's tile) with this
# long a rest between pieces. Built in one go it was ~80 ms of back-to-back Qt work,
# and the audio threads wait on the UI thread through all of it: with a few sounds
# playing, blocks came 10 ms late, a skip.
STEP_GAP_MS = 4
# A links pack's sounds go on the board as they come, a few at a time: this long at
# least between two lots (each one syncs the board's pads)
CAME_GAP_MS = 1500
# what a pack's Add button offers (add_state)
NEW, RETRY, ADDED = "new", "retry", "added"
PRESS_REST_S = 2.0   # s after a pack landed: spam clicks on Add don't become a press of Remove
# plays a sample to your headphones only at a gain (None stops it); False when it
# couldn't (no headphones set)
Play = Callable[[np.ndarray | None, float], bool]
# puts some of a links pack's sounds on the board as they come (one zip each), then
# calls its third argument
AddSome = Callable[[packs.Pack, list[Path], Callable[[], None]], None]
ALL, MINE = "", "\0mine"   # the filter chips that aren't a pack tag


def size_text(n: int) -> str:
    return _("{n} MB", n=max(1, round(n / 1e6))) if n else ""


def meta_line(p: packs.Pack, licence: bool = True) -> str:
    """"67 sounds · 28 MB · CC0 · by Onion Board"; a links pack "100 sounds · from
    Myinstants"."""
    bits = [ngettext("{n} sound", "{n} sounds", p.sounds) if p.sounds else ""]
    if p.links:
        bits.append(_("from Myinstants"))
    else:
        bits.append(size_text(p.size))
        if licence:
            bits.append(p.license)
    if licence and p.author:
        bits.append(_("by {name}", name=p.author))
    return " · ".join(b for b in bits if b)


def matches(p: packs.Pack, words: list[str]) -> bool:
    """Every word of a search is somewhere in the pack: its name, words, categories,
    kind or (a links pack) its sounds' names."""
    hay = " ".join([p.name, p.description, p.author, *p.categories, *p.tags,
                    *(k.name for k in p.links)]).casefold()
    return all(w in hay for w in words)


def emoji_art(emoji: str, size: int, dpr: float = 1.0) -> QPixmap:
    """A pack's emoji drawn as a picture `size` px square (a picture, not text: it
    doesn't follow the text size)."""
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    f = QFont("Segoe UI Emoji")
    f.setPixelSize(round(size * 0.62))
    p.setFont(f)
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, emoji)
    p.end()
    return pm


def art_label(emoji: str, size: int) -> QLabel:
    lbl = QLabel()
    lbl.setObjectName("packart")   # a soft accent tile (themesheet.py)
    lbl.setFixedSize(size, size)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setPixmap(emoji_art(emoji, size, lbl.devicePixelRatioF()))
    lbl.setAccessibleName("")
    return lbl


def rounded(png: bytes, size: int) -> QIcon | None:
    """A sample's tile picture, `size` px square with round corners."""
    src = QPixmap()
    if not png or not src.loadFromData(png):
        return None
    src = src.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                     Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size, size), 6, 6)
    p.setClipPath(path)
    p.drawPixmap((size - src.width()) // 2, (size - src.height()) // 2, src)
    p.end()
    return QIcon(out)


class ClampedLabel(QLabel):
    """Hint text cut to `lines` lines with "…" (a card's description)."""

    def __init__(self, text: str, lines: int = 2):
        super().__init__()
        self.setObjectName("hint")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._full, self._lines = text, lines
        self.setToolTip("")
        self._clamp()

    def _clamp(self):
        fm = self.fontMetrics()
        self.setFixedHeight(fm.lineSpacing() * self._lines + 2)
        w = self.width() if self.isVisible() else CARD_MIN_W - 28
        if w <= 0:
            return
        flags = int(Qt.TextFlag.TextWordWrap)
        room = fm.lineSpacing() * self._lines + 1
        text = self._full
        if fm.boundingRect(0, 0, w, 10_000, flags, text).height() > room:
            lo, hi = 0, len(text)
            while lo < hi:   # the longest start that fits with "…" after it
                mid = (lo + hi + 1) // 2
                if fm.boundingRect(0, 0, w, 10_000, flags,
                                   text[:mid].rstrip() + "…").height() <= room:
                    lo = mid
                else:
                    hi = mid - 1
            text = text[:lo].rstrip(" ,.;:") + "…"
        self.setText(text)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            try:
                self._clamp()
            except Exception:  # noqa: BLE001 - never raise from a Qt override
                log.debug("couldn't fit a pack's words", exc_info=True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:
            self._clamp()
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.debug("couldn't fit a pack's words", exc_info=True)


class SampleButton(QPushButton):
    """One of a pack's sounds to try: its picture and name, lit while it plays."""

    def __init__(self):
        super().__init__()
        self.sample: packs.Sample | None = None
        self._name = ""
        self.setObjectName("voicetile")
        self.setProperty("art", True)
        self.setCheckable(True)
        self.setIconSize(QSize(PIC, PIC))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(60)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_sample(None)

    def set_sample(self, sample: packs.Sample | None):
        """None: an empty placeholder while the samples are fetched (no jump later)."""
        self.sample = sample
        self.setEnabled(sample is not None)
        self._name = sample.name if sample else ""
        pic = rounded(sample.picture, PIC) if sample else None
        if pic is None and sample is None:   # loading: an empty tile, as tall as a full one
            blank = QPixmap(PIC, PIC)
            blank.fill(Qt.GlobalColor.transparent)
            pic = QIcon(blank)
        self.setIcon(pic or icons.icon("play", "muted"))
        self.setAccessibleName(_("Hear {name}", name=self._name) if sample else "")
        self.setToolTip(plain_tip(_("Hear {name} (only you hear it)", name=self._name))
                        if sample else "")   # (the name comes from the pack)
        self._fit_name()

    def _fit_name(self):
        if not self.isVisible():   # not laid out yet: showing it resizes it
            self.setText(self._name.replace("&", "&&"))
            return
        room = self.width() - PIC - 30   # the picture, its gap and the padding
        shown = self.fontMetrics().elidedText(self._name, Qt.TextElideMode.ElideRight,
                                              max(0, room))
        self.setText(shown.replace("&", "&&"))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:
            self._fit_name()
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.debug("couldn't fit a sample's name", exc_info=True)


def _add_button(primary: bool) -> QPushButton:
    b = QPushButton()
    b.setProperty("wide", primary)   # the preview's: in words, the kind of button it is
    if primary:
        b.setObjectName("primary")
    return b


def add_state(p: packs.Pack) -> tuple[str, int, int]:
    """What a pack's Add button offers: (NEW, RETRY or ADDED, of its sounds how many came,
    how many it has). There's one way onto the board: Add, then once it's on there only
    Remove; a pack only part of which came offers the rest instead."""
    jobs = downloads()
    missing, gone = backup.free_links(p.id) if p.links else ([], [])
    total = len(p.links) - len(gone) if p.links else p.sounds
    if missing:
        return RETRY, max(total - len(missing), 0), total
    if p.id in jobs.failed:
        return RETRY, 0, total if p.links else 0   # (a zip all came or didn't: no count)
    on = jobs.board.pack_on_board(p) if jobs.board is not None else int(p.downloaded())
    if not on:
        return NEW, 0, total
    if jobs.board is not None and not p.downloaded():   # stopped half-way (the app closed)
        return RETRY, min(on, total), total
    return ADDED, total, total


def _set_kind(btn: QPushButton, kind: str, quiet: bool):
    """Which kind of button it is now: the style sheet goes by these, so it's told."""
    if btn.objectName() != kind or bool(btn.property("quiet")) != quiet:
        btn.setObjectName(kind)
        btn.setProperty("quiet", quiet)
        btn.style().unpolish(btn)
        btn.style().polish(btn)


def _failed_words(came: int, total: int) -> str:
    """How a pack's last Add went, when not all of it came."""
    return (_("Add failed: {done} of {total} worked.", done=came, total=total) if total
            else _("Add failed."))


def _show_add(btn: QPushButton, pack: packs.Pack, short: bool = False) -> tuple[str, int, int]:
    """A pack's Add button, idle, and its add_state. `short`: a card's, one word (half a card
    wide, and "Retry" is long in some languages: the rest in its tooltip, and for a failed
    Add the line under its name)."""
    state, came, total = found = add_state(pack)
    if state == ADDED:
        _set_kind(btn, "danger", short)
        btn.setText(_("Remove"))
        btn.setToolTip(_("It's on your board. Takes its sounds off again (you can undo it)"))
        icons.set_icon(btn, "trash", "danger_text")
        return found
    wide = bool(btn.property("wide"))
    _set_kind(btn, "primary" if wide else "", False)
    if state == RETRY:
        failed = _failed_words(came, total)
        btn.setText(_("Add") if short else failed + " " + _("Try again"))
        btn.setToolTip(failed + " " + _("Click to get the rest. Sounds you already have "
                                        "stay as they are."))
        icons.set_icon(btn, "reload", "on_accent" if wide else None)
        return found
    btn.setText(_("Add") if short else _("Add to my board"))
    btn.setToolTip(
        ngettext("Downloads its {n} sound from Myinstants and puts it on your board",
                 "Downloads its {n} sounds from Myinstants and puts them on your board, "
                 "each category as its own tab", len(pack.links)) if pack.links else
        _("Downloads the pack ({size}) and puts its sounds on your board, each "
          "category as its own tab", size=size_text(pack.size) or "?"))
    icons.set_icon(btn, "download", "on_accent" if wide else None)
    return found


def has_preview(p: packs.Pack) -> bool:
    """A few of its sounds can be tried: its preview zip, or a links pack's first links."""
    return bool(p.preview_url or p.links)


def sample_key(p: packs.Pack) -> tuple:
    """Which samples a pack's are (a changed preview, or first links, are new ones)."""
    return (p.id, p.preview_sha256, tuple(k.url for k in p.links[:packs.SAMPLES]))


class PackBoard(Protocol):
    """What the page and the downloads need from the window (ImportControl)."""

    def pack_on_board(self, p: packs.Pack) -> int: ...
    def pack_adding(self, p: packs.Pack) -> None: ...
    def pack_remove(self, p: packs.Pack) -> None: ...
    def pack_import(self, p: packs.Pack, path: Path, done: Callable[[], object]) -> None: ...


class PackCard(HoverCard):
    """A pack in the grid: its picture, name, size and a line of what it's for, then
    Preview and Add. A click anywhere else opens its preview too."""
    opened = Signal(object)   # the card

    def __init__(self, pack: packs.Pack):
        super().__init__()
        self.pack = pack
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(pack.name)
        self.setToolTip(plain_tip(_("See what's in {name}", name=pack.name)))
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 14)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(art_label(pack.emoji, ART), 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.name = QLabel(pack.name)
        self.name.setObjectName("tabcardtitle")
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self.name)
        self.meta = QLabel(meta_line(pack, licence=False))
        self.meta.setObjectName("hint")
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        self.meta.setWordWrap(True)
        names.addWidget(self.meta)
        names.addStretch(1)
        top.addLayout(names, 1)
        v.addLayout(top)
        self.about = ClampedLabel(pack.description or "")
        v.addWidget(self.about)
        v.addStretch(1)
        foot = QHBoxLayout()   # (its kinds are the chips over the grid: not here too)
        foot.setSpacing(8)
        self.btn_preview = QPushButton(_("Preview"))
        self.btn_preview.setProperty("quiet", True)
        icons.set_icon(self.btn_preview, "play")
        self.btn_preview.setToolTip(_("Hear a few of its sounds first (only you hear them)"))
        self.btn_preview.clicked.connect(lambda: self.opened.emit(self))
        self.btn = _add_button(False)   # (a grid of accent buttons shouts: the preview's is)
        self.btn.clicked.connect(self._add)
        for b in (self.btn, self.btn_preview):   # the row split in two, evenly
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            foot.addWidget(b, 1)
        v.addLayout(foot)
        self.show_idle()

    def show_idle(self):
        state, came, total = _show_add(self.btn, self.pack, short=True)
        failed = state == RETRY
        self.meta.setText(_failed_words(came, total) if failed
                          else meta_line(self.pack, licence=False))
        if bool(self.meta.property("tone")) != failed:
            self.meta.setProperty("tone", "error" if failed else None)
            self.meta.style().unpolish(self.meta)
            self.meta.style().polish(self.meta)

    def _add(self, _checked: bool = False):
        w = self.parentWidget()
        while w is not None and not isinstance(w, PacksDialog):
            w = w.parentWidget()
        if w is not None:
            w.press(self.pack)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.opened.emit(self)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.opened.emit(self)
            return
        super().keyPressEvent(e)


class PreviewDialog(QDialog):
    """A pack's preview, over the page: what's in it, a few of its sounds as pads to
    press (to your headphones only) and Add."""

    def __init__(self, p: packs.Pack, can_hear: bool, parent=None):
        super().__init__(parent)
        self.pack = p
        self.setWindowTitle(p.name)
        self.setMaximumWidth(620)
        self.setMinimumWidth(560)   # three pads a row with room for a meme's name
        # the shared frame, with the pack's emoji tile where the mascot would be
        self.frame = ModalFrame(p.name, meta_line(p), mascot="bun", close=False)
        art = art_label(p.emoji, ART_BIG)
        head, old = self.frame.layout(), self.frame.mascot   # (its picture in Bun's place)
        assert head is not None and old is not None
        head.replaceWidget(old, art)
        old.hide()
        old.deleteLater()
        self.frame.mascot = None
        self.name, self.meta = self.frame.heading, self.frame.subtitle
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.frame)
        v = self.frame.body
        v.setSpacing(10)
        if p.description:
            about = QLabel(p.description)
            about.setTextFormat(Qt.TextFormat.PlainText)
            about.setWordWrap(True)
            v.addWidget(about)
        if p.categories:
            cats = hint_label(_("Categories: {names}", names=", ".join(p.categories)))
            cats.setTextFormat(Qt.TextFormat.PlainText)
            v.addWidget(cats)
        if p.links:
            v.addWidget(hint_label(_(
                "Downloaded from {site} when you add it: Onion Board doesn't keep a copy. "
                "The sounds belong to their owners. One that's gone from there is "
                "skipped.", site="Myinstants")))
        # a few of its sounds as pads (packs.samples): placeholders until they arrive,
        # so nothing grows under the mouse
        self.listen = QWidget()
        self.listen.setObjectName("modalpoint")   # (see-through on the frame)
        lv = QVBoxLayout(self.listen)
        lv.setContentsMargins(0, 4, 0, 0)
        lv.setSpacing(8)
        lv.addWidget(section_label(_("Hear a few first")))
        self.listen_hint = hint_label(_("Only you hear these."))
        lv.addWidget(self.listen_hint)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.samples: list[SampleButton] = []
        for i in range(packs.SAMPLES):
            b = SampleButton()
            b.setMinimumHeight(PAD_H)
            grid.addWidget(b, i // SAMPLE_COLS, i % SAMPLE_COLS)
            self.samples.append(b)
        lv.addLayout(grid)
        v.addWidget(self.listen)
        self.listen.setVisible(can_hear and has_preview(p))
        self.btn = _add_button(True)
        self.btn.setDefault(True)
        self.frame.footer.addWidget(self.btn)
        self.btn_close = self.frame.add_button(_("Close"))
        self.btn_close.clicked.connect(self.reject)
        _show_add(self.btn, p)
        fit.watch(self)   # a long translation grows it
        self.fit_height()

    def fit_height(self):
        """As tall as what's in it, at its width (wrapped words included): no gap."""
        lay = self.layout()
        if lay is None:
            return
        lay.activate()
        w = max(self.width(), self.minimumWidth())
        h = lay.totalHeightForWidth(w) if lay.hasHeightForWidth() else lay.sizeHint().height()
        self.resize(w, max(h, lay.minimumSize().height()))

    def show_sample(self, found: list[packs.Sample] | None, i: int):
        """Its i-th sample's pad (none found: the pads go, and it says so)."""
        if not found:
            for b in self.samples:
                b.hide()
            self.listen_hint.setText(_("Couldn't load its sounds to try. Adding it still "
                                       "works."))
            QTimer.singleShot(0, self, self.fit_height)   # no gap where the pads were
            return
        b = self.samples[i]
        b.set_sample(found[i] if i < len(found) else None)
        b.setVisible(i < len(found))


class Downloads(QObject):
    """The packs being downloaded, for the whole app (downloads()): a download keeps
    going when the page closes (back to the board, another tab, Settings), its sounds
    go on the board when it lands, and the page opened again shows it still going.
    A links pack's sounds go on the board as they come (`add_some`), not all at the
    end: the whole pack's import then only makes them its own."""
    _progress = Signal(str, int, int, bool)    # pack id, done, total, counting links
    # pack, path or None, error, skipped, of those only for now (or: none came, for now)
    _fetched = Signal(object, object, str, int, int)
    _came = Signal(object, object)             # pack, a zip of one of its sounds
    progressed = Signal(str)                   # pack id: its words changed
    ended = Signal(object, object)             # pack, path or None (added after this)
    added = Signal(object)                     # pack: its sounds were put on the board

    def __init__(self):
        super().__init__()
        # (the page shares these two: never replaced, only changed)
        self.words: dict[str, str] = {}   # pack id -> its Add button's words while downloading
        self.short: dict[str, str] = {}   # ...and a card's, shorter
        # pack id -> (put it on the board, ask again later, the window to say it on)
        self._jobs: dict[str, tuple] = {}
        # a pack's sounds (ImportControl: what's on the board, Remove, the import), or None
        self.board: PackBoard | None = None
        self.failed: set[str] = set()   # packs whose last try got nothing (Add: "Try again")
        # a links pack's sounds as they come: (put some on the board, where they wait)
        self._some: dict[str, tuple[AddSome, Path]] = {}
        self._waiting: dict[str, list[Path]] = {}   # pack id -> come, not on the board yet
        self._adding: set[str] = set()     # ...some going on the board now
        self._resting: set[str] = set()    # ...the CAME_GAP_MS after that
        self._landed: dict[str, tuple] = {}   # ...and the whole pack, once those are on
        self.page: PacksDialog | None = None   # the open page, while it's open
        self._progress.connect(self._on_progress)
        self._fetched.connect(self._on_fetched)
        self._came.connect(self._on_came)

    def start(self, p: packs.Pack, add: Callable[[Path], None],
              try_later: Callable[[packs.Pack], None] | None, window: QWidget | None,
              add_some: AddSome | None = None, quiet: bool = False) -> bool:
        """Get pack `p` onto the board. One at a time for a pack, from the press to the end
        of its import (`words` has it all that while): False when it's going already, so
        no second copy can start. `quiet`: it wasn't pressed (a try by itself), so a
        failure isn't said."""
        if p.id in self.words:
            return False
        self.failed.discard(p.id)
        self.words[p.id] = _("Downloading…")
        self._jobs[p.id] = (add, try_later, window, quiet)
        if not quiet:
            usage.used(f"pack-started-{usage.pack_tag(p.id)}")   # the pack's id only
        stop = QCoreApplication.closingDown   # only the app quitting stops it
        arrived: Callable[[int, Path], object] | None = None
        if add_some is not None and p.links:
            tmp = Path(tempfile.mkdtemp(prefix="sb-packcame-"))
            self._some[p.id] = (add_some, tmp)

            def came(i: int, audio: Path):
                z = tmp / f"{i}.zip"
                try:
                    packs.zip_one(p, i, audio, z)
                except OSError:   # (it comes with the whole pack then)
                    log.info("pack %s: couldn't keep link %d for now", p.id, i,
                             exc_info=True)
                    return
                busy.emit(self._came, p, z)
            arrived = came

        def run():
            try:
                if p.links:
                    path, skipped, later = packs.download_links(
                        p, lambda done, total: busy.emit(self._progress, p.id, done, total,
                                                         True), stop, arrived=arrived)
                else:
                    path, skipped, later = packs.download(
                        p, lambda done, total: busy.emit(self._progress, p.id, done, total,
                                                         False), stop), 0, 0
                busy.emit(self._fetched, p, path, "", skipped, later)
            except packs.TryLater as e:
                busy.emit(self._fetched, p, None, str(e), 0, len(p.links))
            except updates.UpdateError as e:
                busy.emit(self._fetched, p, None, str(e), 0, 0)
            except Exception as e:  # noqa: BLE001 - never a crash
                log.exception("pack %s download failed", p.id)
                busy.emit(self._fetched, p, None, errors.plain(e), 0, 0)
        threading.Thread(target=run, daemon=True, name="pack-download").start()
        return True

    def _on_progress(self, pack_id: str, done: int, total: int, links: bool):
        if pack_id not in self.words:
            return
        self.words[pack_id] = (
            _("{done} of {total}", done=done, total=total) if links and total else
            _("Downloading {pct}%", pct=done * 100 // total) if total else _("Downloading…"))
        self.short[pack_id] = (_("{done} of {total}", done=done, total=total)
                               if links and total else
                               _("{pct}%", pct=done * 100 // total) if total else "…")
        self.progressed.emit(pack_id)

    def _on_came(self, p: packs.Pack, z: Path):
        if p.id not in self._some:   # the whole pack landed first: it brings this one
            z.unlink(missing_ok=True)
            return
        self._waiting.setdefault(p.id, []).append(z)
        self._add_some(p)

    def _add_some(self, p: packs.Pack):
        """The sounds come so far onto the board, unless some are going on now or just
        went (then with the next lot)."""
        if p.id in self._adding or p.id in self._resting or p.id not in self._some:
            return
        zips = self._waiting.pop(p.id, [])
        if not zips:
            return
        self._adding.add(p.id)
        self._some[p.id][0](p, zips, lambda: self._some_added(p))

    def _some_added(self, p: packs.Pack):
        self._adding.discard(p.id)
        landed = self._landed.pop(p.id, None)
        if landed is not None:   # the whole pack, held back till these were on
            self._on_fetched(*landed)
            return
        self._resting.add(p.id)

        def rested():
            self._resting.discard(p.id)
            self._add_some(p)
        QTimer.singleShot(CAME_GAP_MS, self, rested)

    def _open_page(self) -> PacksDialog | None:
        page = self.page
        return page if page is not None and qt_valid(page) and not page._closed else None

    def _on_fetched(self, p: packs.Pack, path, err: str, skipped: int, later: int = 0):
        if p.id in self._adding:   # after the ones going on the board now
            self._landed[p.id] = (p, path, err, skipped, later)
            return
        some = self._some.pop(p.id, None)
        self._waiting.pop(p.id, None)
        if some is not None:   # the ones still waiting come with the whole pack
            shutil.rmtree(some[1], ignore_errors=True)
        add, try_later, window, quiet = self._jobs.pop(p.id, (None, None, None, False))
        if later and try_later is not None:
            usage.used("pack-links-try-later")
            try_later(p)   # (even with the page closed meanwhile)
        if path is None:
            self.words.pop(p.id, None)
            self.short.pop(p.id, None)
            self.failed.add(p.id)
            self.ended.emit(p, None)
            page = self._open_page()
            # said on the page while it's open, else on the window
            where = page or (window if window is not None and qt_valid(window) else None)
            usage.used("pack-failed")   # the name only, never the error
            if where is not None and not quiet:
                busy.toast(page.preview or page if page else where, html.escape(_(
                    "Couldn't download {name}: {error}", name=p.name, error=err)), "error")
            return
        # still this pack's turn until its import has ended: pressed now, it'd go on twice
        self.words[p.id] = _("Adding…")
        self.short[p.id] = "…"
        self.progressed.emit(p.id)

        def imported():
            self._imported(p, path, window, 0 if quiet else skipped, 0 if quiet else later)
        if self.board is not None:
            self.board.pack_import(p, Path(path), imported)
            return
        if add is not None:
            add(Path(path))   # the board's own import reports it from here
        imported()

    def _imported(self, p: packs.Pack, path, window: QWidget | None, skipped: int, later: int):
        """Pack `p`'s import has ended: its buttons are free again."""
        self.words.pop(p.id, None)
        self.short.pop(p.id, None)
        self.ended.emit(p, path)
        self.added.emit(p)
        page = self._open_page()
        where = page or (window if window is not None and qt_valid(window) else None)
        if where is None:
            return
        if skipped - later:
            busy.toast(where, html.escape(ngettext(
                "{n} sound is gone from Myinstants, so it was skipped.",
                "{n} sounds are gone from Myinstants, so they were skipped.",
                skipped - later)), "warn")
        if later:
            busy.toast(where, html.escape(ngettext(
                "{n} sound couldn't be downloaded right now. It's tried again by itself "
                "in 2 hours.",
                "{n} sounds couldn't be downloaded right now. They're tried again by "
                "themselves in 2 hours.", later)), "warn")


_downloads: Downloads | None = None


def downloads() -> Downloads:
    """The app's one Downloads."""
    global _downloads
    if _downloads is None or not qt_valid(_downloads):
        _downloads = Downloads()
    return _downloads


class PacksDialog(QDialog):
    """`add(path)` puts a downloaded pack's sounds on the board (the window's own
    import, so it asks and reports the way dropping the zip does). `play` plays a
    pack's sample to your headphones (see Play); without it the samples don't show."""
    _listed = Signal(object, str)              # packs, why the online list wasn't read
    _sampled = Signal(object, object)          # sample_key, its samples (None: failed)
    _decoded = Signal(object, object, float, int)   # button, audio or None, gain, serial

    def __init__(self, add: Callable[[Path], None], parent=None, fetch_list: bool = True,
                 play: Play | None = None,
                 try_later: Callable[[packs.Pack], None] | None = None,
                 add_some: AddSome | None = None, board: PackBoard | None = None):
        super().__init__(parent)
        self.setObjectName("packspage")   # (themesheet: in the window, no box of its own)
        fit.watch(self)
        self._add = add
        # a links pack's sounds that failed for now: the window asks for them again
        # packs.LINK_TRY_LATER after (this page may be closed by then)
        self._try_later = try_later
        self._add_some = add_some   # a links pack's sounds onto the board as they come
        self._play = play
        # the downloads: the app's, so they go on with this page closed
        self._jobs = downloads()
        self._jobs.page = self
        self._jobs.board = board
        # pack id -> a press before this (just added) is the end of a spam of clicks
        self._press_after: dict[str, float] = {}
        self._busy = self._jobs.words   # pack id -> its Add button's words while downloading
        self._shown_pct = self._jobs.short   # ...and a card's, shorter
        self._samples: dict[tuple, list | None] = {}   # sample_key -> its samples (None: failed)
        self._sampling: set[tuple] = set()      # ...being fetched now
        self._preloads: deque[packs.Pack] = deque()   # previews still to fetch, in order
        self._preload_key: tuple | None = None   # the one being fetched now
        self._closed = False
        self.had_focus = False   # (on closing: the page it went back to takes it)
        self.preview: PreviewDialog | None = None   # the open preview
        self._playing: SampleButton | None = None
        self._serial = 0               # the newest sample pressed: an older one never plays
        self._ends = QTimer(self)      # un-lights a sample once it has played out
        self._ends.setSingleShot(True)
        self._ends.timeout.connect(self._stop)
        # the packs shown, in order: a card, or a pack whose card isn't made yet (_step)
        self._slots: list[PackCard | packs.Pack] = []
        self._fills: deque[tuple[PreviewDialog, list | None, int]] = deque()   # pads to fill
        self._stepper = QTimer(self)
        self._stepper.setSingleShot(True)
        self._stepper.setTimerType(Qt.TimerType.PreciseTimer)
        self._stepper.timeout.connect(self._step)
        self._filter = ALL
        self.setWindowTitle(_("Free sound packs"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        # back to the board: the way out, first thing on the page (Escape does it too)
        self.btn_done = QPushButton(_("Back to my sounds"))
        icons.set_icon(self.btn_done, "nav_back")
        mouseback.mark(self.btn_done)
        self.btn_done.clicked.connect(self.accept)
        head.addWidget(self.btn_done, 0, Qt.AlignmentFlag.AlignVCenter)
        # Bun with a parcel, beside the title (running while a download is going)
        self.bun = bunacts.ActBunny(bunacts.RUN if self._busy else bunacts.PAT)
        head.addWidget(self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel(_("Free sound packs"))
        title.setObjectName("helptitle")
        head.addWidget(title, 1, Qt.AlignmentFlag.AlignVCenter)
        self.btn_share = QPushButton(_("Share a pack"))
        self.btn_share.setProperty("quiet", True)
        icons.set_icon(self.btn_share, "browser")
        self.btn_share.setToolTip(plain_tip(_(
            "Made a pack? Share it: every sound must be CC0 (free for anyone, no credit "
            "needed). Once it's checked, it shows up here for everyone.")))
        self.btn_share.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(packs.SHARE_URL)))
        if net.offline():   # (never setVisible(True): it has no parent yet)
            self.btn_share.hide()
        head.addWidget(self.btn_share, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_("Search packs and sounds"))
        self.search.setAccessibleName(_("Search packs and sounds"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "muted"),
                              QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMaximumWidth(SEARCH_MAX_W)
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        lay.addWidget(self.search)
        self.chips_box = QWidget()
        self.chips = Flow(self.chips_box, gap=8)
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chip_btns: dict[str, QPushButton] = {}
        lay.addWidget(self.chips_box)
        self.note = hint_label("")
        self.note.hide()
        lay.addWidget(self.note)
        # the grid, or "nothing found" in its place
        self.views = QStackedWidget()
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        bv = QVBoxLayout(self.body)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(0)
        self.grid_box = QWidget()
        self.list = CardGrid(self.grid_box, min_w=CARD_MIN_W, gap=CARD_GAP)
        bv.addWidget(self.grid_box)
        bv.addStretch(1)
        self.scroll_area.setWidget(self.body)
        self.scroll_area.setMinimumSize(280, 200)
        # Keep the cards off the scroll bar
        self.scroll_area.verticalScrollBar().rangeChanged.connect(
            lambda _lo, hi: bv.setContentsMargins(0, 0, 10 if hi > 0 else 0, 0))
        self.views.addWidget(self.scroll_area)
        self.empty = QWidget()
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(12, 24, 12, 24)
        ev.setSpacing(8)
        self.empty_title = section_label("")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setTextFormat(Qt.TextFormat.PlainText)
        ev.addWidget(self.empty_title)
        empty_hint = hint_label(_("Try another word, or show every pack."))
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(empty_hint)
        er = QHBoxLayout()
        er.addStretch(1)
        self.btn_clear = QPushButton(_("Show every pack"))
        self.btn_clear.clicked.connect(self.clear_filter)
        er.addWidget(self.btn_clear)
        er.addStretch(1)
        ev.addLayout(er)
        ev.addStretch(1)
        self.views.addWidget(self.empty)
        lay.addWidget(self.views, 1)
        self._listed.connect(self._show)
        self._jobs.progressed.connect(self._on_progress)
        self._jobs.ended.connect(self._on_ended)
        self._jobs.added.connect(self._on_added)
        self._sampled.connect(self._on_sampled)
        self._decoded.connect(self._on_decoded)
        self._show(packs.built_in(), "")
        self.resize(780, self._tall())
        if fetch_list and net.allowed(packs.FEATURE):
            threading.Thread(target=self._read_list, daemon=True, name="pack-list").start()
        elif fetch_list:
            self._say(net.off_message(packs.FEATURE))

    def _tall(self) -> int:
        screen = fit.screen_of(self.parentWidget() or self)
        room = screen.availableGeometry().height() if screen is not None else 900
        return max(480, min(760, int(room * 0.85)))

    def _say(self, text: str):
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def _read_list(self):
        try:
            busy.emit(self._listed, packs.catalog(), "")
        except Exception as e:  # noqa: BLE001 - offline, switched off, a bad list…
            log.info("couldn't read the pack list: %s", e)
            busy.emit(self._listed, None, errors.plain(e))

    # ------------------------------------------------------------------ the list
    def _show(self, found, err: str):
        if self._closed:
            return
        if err:
            busy.toast(self, html.escape(_(
                "Couldn't get the newest list of packs ({error}), so these are the ones "
                "this version knows.", error=err)), "warn")
        # don't pull a card out from under a download (a page opened while one is going
        # still gets its cards)
        if found is None or (self._busy and self._slots):
            return
        if net.offline():   # no dead Add: only packs already here (the rest are downloads)
            found = [p for p in found if p.downloaded() or add_state(p)[1] > 0
                     or add_state(p)[0] == ADDED]
        if found == [s.pack if isinstance(s, PackCard) else s for s in self._slots]:
            return   # the online list is the one shown (it usually is): nothing to redo
        # Keep the cards of packs that didn't change and make only the new ones: making
        # all of them again in the open window took about 250 ms of Qt work at once,
        # and the sound playing skipped (the audio threads wait on the UI thread).
        old = {c.pack.id: c for c in self.cards}
        slots: list[PackCard | packs.Pack] = []
        for p in found:
            c = old.get(p.id)
            if c is not None and c.pack == p:
                del old[p.id]
                slots.append(c)
            else:
                slots.append(p)   # its card is made by _step
        while self.list.count():
            take_out(self.list)
        for c in old.values():   # packs no longer on offer (or changed)
            c.hide()
            c.deleteLater()
        self._slots = slots
        for c in self.cards:
            self.list.addWidget(c)
        self._fill_chips(found)
        self._make_next()   # the first new card at once: the page never opens empty
        self._apply_filter()
        self._stepper.start(STEP_GAP_MS)
        self._preload(found)

    @property
    def cards(self) -> list[PackCard]:
        """The packs' cards made so far, in order."""
        return [s for s in self._slots if isinstance(s, PackCard)]

    def card_for(self, pack_id: str) -> PackCard | None:
        return next((c for c in self.cards if c.pack.id == pack_id), None)

    def _step(self):
        """One piece of filling the page: the next pack's card, else one preview pad;
        then a rest (STEP_GAP_MS) for the audio threads before the next one."""
        if self._closed:
            return
        if not self._make_next():
            while self._fills:
                dlg, found, i = self._fills.popleft()
                if dlg is self.preview:   # not closed meanwhile
                    dlg.show_sample(found, i)
                    break
        if self._fills or any(not isinstance(s, PackCard) for s in self._slots):
            self._stepper.start(STEP_GAP_MS)

    def _make_next(self) -> bool:
        """Make the first pack's card still to be made, in its place; False: none left."""
        i = next((i for i, s in enumerate(self._slots) if not isinstance(s, PackCard)), -1)
        if i < 0:
            return False
        p = self._slots[i]
        assert isinstance(p, packs.Pack)
        c = PackCard(p)
        c.opened.connect(lambda card: self.open_pack(card.pack))
        self._insert(sum(isinstance(s, PackCard) for s in self._slots[:i]), c)
        self._slots[i] = c
        if p.id in self._busy:
            busy.set_busy(c.btn, True)
            c.btn.setText(self._shown_pct.get(p.id, "…"))
        c.setVisible(self._shows(p))
        return True

    def _insert(self, at: int, w: QWidget):
        """`w` into the grid at `at` (CardGrid only appends: the rest go after it)."""
        rest = []
        while self.list.count() > at:
            rest.append(self.list.takeAt(at))
        self.list.addWidget(w)
        for item in rest:
            self.list.addItem(item)

    # ------------------------------------------------------------------ filtering
    def _fill_chips(self, found: list[packs.Pack]):
        """All, each kind of pack (most packs first), On my board."""
        tags: dict[str, int] = {}
        for p in found:
            for t in p.tags:
                tags[t] = tags.get(t, 0) + 1
        keys = [ALL, *sorted(tags, key=lambda t: (-tags[t], t.casefold())), MINE]
        if keys == list(self.chip_btns):
            return
        for b in self.chip_btns.values():
            self.chip_group.removeButton(b)
            self.chips.removeWidget(b)
            b.hide()
            b.deleteLater()
        self.chip_btns = {}
        for k in keys:
            # "TV & movies": a lone & is a shortcut marker in a button's text
            b = QPushButton(_("All") if k == ALL else _("On my board") if k == MINE
                            else k.replace("&", "&&"))
            b.setObjectName("filterchip")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=k: self.set_filter(k))
            self.chip_group.addButton(b)
            self.chips.addWidget(b)
            self.chip_btns[k] = b
        if self._filter not in self.chip_btns:
            self._filter = ALL
        self.chip_btns[self._filter].setChecked(True)
        self.chips.invalidate()

    def set_filter(self, key: str):
        self._filter = key if key in self.chip_btns else ALL
        self.chip_btns[self._filter].setChecked(True)
        self._apply_filter()

    def clear_filter(self):
        self.search.clear()
        self.set_filter(ALL)

    def _words(self) -> list[str]:
        return self.search.text().casefold().split()

    def _shows(self, p: packs.Pack) -> bool:
        if self._filter == MINE and add_state(p)[0] == NEW:
            return False
        if self._filter not in (ALL, MINE) and self._filter not in p.tags:
            return False
        return matches(p, self._words())

    def shown(self) -> list[packs.Pack]:
        """The packs the search and chip leave, made or not."""
        return [s.pack if isinstance(s, PackCard) else s for s in self._slots
                if self._shows(s.pack if isinstance(s, PackCard) else s)]

    def _apply_filter(self):
        for c in self.cards:
            c.setVisible(self._shows(c.pack))
        any_shown = bool(self.shown())
        if not any_shown:
            q = self.search.text().strip()
            self.empty_title.setText(_("No packs match “{text}”", text=q) if q
                                     else _("No packs here yet"))
        self.views.setCurrentIndex(0 if any_shown else 1)

    # ------------------------------------------------------------------ the preview
    def open_pack(self, p: packs.Pack):
        """A pack's preview, over the page (a card's Preview, or the card itself)."""
        self.close_pack()
        dlg = PreviewDialog(p, self._play is not None, self)
        self.preview = dlg
        if p.id in self._busy:
            busy.set_busy(dlg.btn, True)
            dlg.btn.setText(self._busy[p.id])
        dlg.btn.clicked.connect(lambda: self.press(p))
        for b in dlg.samples:
            b.clicked.connect(lambda on, b=b: self.hear(b, on))
        dlg.finished.connect(lambda _r, d=dlg: self._preview_closed(d))
        dlg.open()
        if self._play is not None and has_preview(p):
            key = sample_key(p)
            if key in self._samples:
                self._fill(dlg, self._samples[key])
            elif key not in self._sampling:
                self._fetch_samples(p)

    def close_pack(self):
        if self.preview is not None:
            self.preview.reject()

    def _preview_closed(self, dlg: PreviewDialog):
        if self.preview is dlg:
            self.preview = None
            self._stop()
        self._fills = deque(f for f in self._fills if f[0] is not dlg)
        dlg.deleteLater()

    def _fill(self, dlg: PreviewDialog, found: list | None):
        """Its samples onto the preview's pads, a pad a step (_step)."""
        for i in range(len(dlg.samples) if found else 1):
            self._fills.append((dlg, found, i))
        if not self._stepper.isActive():
            self._stepper.start(STEP_GAP_MS)

    # ------------------------------------------------------------------ samples
    def _preload(self, found: list[packs.Pack]):
        """Every pack's samples fetched in the background, one pack at a time, as soon
        as the page is up: a preview then opens with its pads ready, not loading. Each
        is fetched once ever (kept on disk), and a failure just waits for the preview."""
        if self._play is None:
            return
        self._preloads = deque(p for p in found if has_preview(p)
                               and sample_key(p) not in self._samples)
        if self._preload_key is None:
            self._preload_next()

    def _preload_next(self):
        self._preload_key = None
        while self._preloads and not self._closed:
            p = self._preloads.popleft()
            key = sample_key(p)
            if key not in self._samples and key not in self._sampling:
                self._preload_key = key
                self._fetch_samples(p)
                return

    def _fetch_samples(self, p: packs.Pack):
        """A pack's samples, fetched once (kept on disk: asking again is free)."""
        key = sample_key(p)
        self._sampling.add(key)

        def run():
            try:
                found = packs.samples(p, lambda: self._closed)
            except Exception as e:  # noqa: BLE001 - offline, switched off, a bad file
                log.info("no samples for pack %s: %s", p.id, e)
                found = None
            busy.emit(self._sampled, key, found)
        threading.Thread(target=run, daemon=True, name="pack-samples").start()

    def _on_sampled(self, key, found):
        """A pack's samples arrived: onto its preview now, if it's open."""
        self._sampling.discard(key)
        self._samples[key] = found or None
        if self._closed:
            return
        dlg = self.preview
        if dlg is not None and sample_key(dlg.pack) == key:
            self._fill(dlg, found)
        if key == self._preload_key:   # the next pack's, now this one's are in
            self._preload_next()

    def hear(self, b: SampleButton, on: bool):
        """A sample pressed: play it (decoded off the UI thread), or stop it."""
        if self._playing is not None and self._playing is not b:
            self._stop()
        self._serial += 1
        self._ends.stop()
        if not on or b.sample is None or self._play is None:
            self._stop()
            return
        self._playing = b
        smp, serial = b.sample, self._serial

        def run():
            try:
                data = library.decode(str(smp.audio))
                busy.emit(self._decoded, b, data, library.level_gain(data), serial)
            except Exception:  # noqa: BLE001 - a file gone or unreadable: no sound, no crash
                log.warning("couldn't decode pack sample %s", smp.audio, exc_info=True)
                busy.emit(self._decoded, b, None, 1.0, serial)
        threading.Thread(target=run, daemon=True, name="pack-sample").start()

    def _on_decoded(self, b: SampleButton, data, gain: float, serial: int):
        if self._closed or serial != self._serial or self._play is None:
            return   # closed, or another sample (or stop) pressed meanwhile
        if data is None or not self._play(data, gain):
            self._stop()
            if data is not None:
                msg = _("Pick your headphones in Settings → Audio to hear the samples.")
                self._say(msg)
                if self.preview is not None:
                    busy.toast(self.preview, html.escape(msg), "warn")
            return
        self._ends.start(int(len(data) / SR * 1000) + 150)

    def _stop(self):
        """Stop the sample playing, and un-light its button."""
        b, self._playing = self._playing, None
        self._ends.stop()
        if b is None:
            return
        try:
            b.setChecked(False)
        except RuntimeError:   # its preview was closed meanwhile
            pass
        if self._play is not None:
            self._play(None, 1.0)

    # ------------------------------------------------------------------ adding
    def _buttons(self, pack_id: str) -> list[QPushButton]:
        """The Add buttons of a pack: its card's, and its preview's while it's open."""
        out = [c.btn for c in self.cards if c.pack.id == pack_id]
        if self.preview is not None and self.preview.pack.id == pack_id:
            out.append(self.preview.btn)
        return out

    def press(self, p: packs.Pack):
        """A pack's button pressed: Add, or (it's on the board) Remove."""
        if p.id in self._busy or time.monotonic() < self._press_after.get(p.id, 0.0):
            return
        if add_state(p)[0] != ADDED:
            self.add(p)
        elif self._jobs.board is not None:
            self._jobs.board.pack_remove(p)

    def refresh(self):
        """What's on the board changed (a pack removed, or that undone): the buttons follow."""
        if self._closed:
            return
        for c in self.cards:
            if c.pack.id not in self._busy:
                c.show_idle()
        if self.preview is not None and self.preview.pack.id not in self._busy:
            _show_add(self.preview.btn, self.preview.pack)
        if self._filter == MINE:
            self._apply_filter()

    def add(self, p: packs.Pack | PackCard):
        if isinstance(p, PackCard):
            p = p.pack
        if p.id in self._busy:
            return
        state = add_state(p)[0]
        if state == ADDED:   # on the board: never a second copy, Remove comes first
            return
        if not net.allowed(packs.FEATURE) and (state == RETRY or not p.downloaded()):
            why = net.off_message(packs.FEATURE)
            self._say(why)
            # the note above may already say it: the press itself gets an answer too
            busy.toast(self.preview or self, html.escape(why), "error")
            return
        win = self.window()   # (the main window; a page on its own has none)
        if self._jobs.board is not None:
            self._jobs.board.pack_adding(p)
        self._jobs.start(p, self._add, self._try_later, None if win is self else win,
                         self._add_some)
        self.bun.set_act(bunacts.RUN)   # running with it till it lands
        for b in self._buttons(p.id):
            busy.set_busy(b, True)
        self._show_progress(p.id)

    def _on_progress(self, pack_id: str):
        if not self._closed and pack_id in self._busy:
            self._show_progress(pack_id)

    def _show_progress(self, pack_id: str):
        """A download's progress on its Add buttons: the preview's in words, a card's
        (half a card wide) just the number."""
        for b in self._buttons(pack_id):
            try:
                b.setText(self._busy[pack_id] if b.property("wide")
                          else self._shown_pct.get(pack_id, "…"))
            except RuntimeError:   # its card was remade meanwhile
                pass

    def _on_ended(self, p: packs.Pack, path):
        """A download landed (Downloads says how it went, then adds it)."""
        if self._closed:
            return
        if not self._busy:
            self.bun.set_act(bunacts.PAT)
        for b in self._buttons(p.id):
            busy.set_busy(b, False)
        self.refresh()
        if path is not None:
            self._say("")
            self.close_pack()   # added: the board's own import reports it from here

    def _on_added(self, p: packs.Pack):
        if self._closed:
            return
        self._press_after[p.id] = time.monotonic() + PRESS_REST_S
        self.bun.play(bunacts.OPEN)
        if add_state(p)[0] != ADDED:   # only some of it came: its button says so
            return
        for b in self._buttons(p.id):
            busy.flash(b, _("✓ Added"))
        if self._filter == MINE:
            self._apply_filter()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.preview is not None:
            self.close_pack()
            return
        super().keyPressEvent(e)

    def done(self, r: int):
        self.close_pack()
        self._stop()
        self._stepper.stop()
        self._closed = True   # (a download still going goes on: Downloads)
        if self._jobs.page is self:
            self._jobs.page = None
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            # let go of it first: hiding the page passes it on as a Tab press does, to
            # the first rail tab, which then shows the keyboard's ring
            self.had_focus = True
            fw.clearFocus()
        super().done(r)
