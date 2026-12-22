"""What the *Free sound packs* page (packsdialog.py) shows for one pack: its card in the
grid, its Add / Remove button in words, and its Preview (a few of its sounds as pads)."""
from __future__ import annotations

import logging
from math import sin

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from soundboard.core.userdata import backup
from soundboard.sounds.boards import packs
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import HoverCard, hint_label, section_label
from soundboard.ui.kit.plaintext import plain_tip
from soundboard.i18n import _, ngettext
from soundboard.features.sounds.imports.packdownloads import downloads

log = logging.getLogger(__name__)

PIC = 32          # px: a sample's picture on its button
SAMPLE_COLS = 3   # sample buttons a row
ART = 64          # px: a pack's emoji, on its card and in its preview
PAD_H = 56        # px: a preview's pads
CARD_MIN_W = 316  # the cards: as many a row as fit at this width
PAD = 16          # px: a card's sides and bottom
TOP_GAP = 8       # px: between a card's rows
BANNER_INSET = 4  # px: the coloured top row, in from the card's edge
WAVE_W = 150      # px: the longest a banner's waveform gets
# what a pack's Add button offers (add_state)
NEW, RETRY, ADDED = "new", "retry", "added"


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
    # (the font leaves more room over its pictures than under: up by that to centre it)
    p.drawText(QRectF(0, -size * 0.045, size, size), Qt.AlignmentFlag.AlignCenter, emoji)
    p.end()
    return pm


def art_label(emoji: str, tile: bool = True) -> QLabel:
    """A pack's emoji, ART px square, on a soft accent tile unless `tile` is off."""
    lbl = QLabel()
    if tile:
        lbl.setObjectName("packart")   # (themesheet.py)
    lbl.setFixedSize(ART, ART)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setPixmap(emoji_art(emoji, ART, lbl.devicePixelRatioF()))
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
        w = self.width() if self.isVisible() else CARD_MIN_W - 2 * PAD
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


def show_add(btn: QPushButton, pack: packs.Pack, short: bool = False) -> tuple[str, int, int]:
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


class PackCard(HoverCard):
    """A pack in the grid: its picture, name, size and a line of what it's for, then
    Preview and Add. A click anywhere else opens its preview too."""
    opened = Signal(object)   # the card
    pressed = Signal(object)  # its pack: Add, or (it's on the board) Remove

    def __init__(self, pack: packs.Pack):
        super().__init__()
        self.pack = pack
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(pack.name)
        self.setToolTip(plain_tip(_("See what's in {name}", name=pack.name)))
        v = QVBoxLayout(self)
        v.setContentsMargins(PAD, BANNER_INSET, PAD, PAD)
        v.setSpacing(TOP_GAP)
        top = QHBoxLayout()
        top.setSpacing(12)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addStretch(1)
        self.name = QLabel(pack.name)
        self.name.setObjectName("tabcardtitle")
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            # (Qt puts an English name on the left there, over the waveform)
            self.name.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute
                                   | Qt.AlignmentFlag.AlignVCenter)
        names.addWidget(self.name)
        self.meta = QLabel(meta_line(pack, licence=False))
        self.meta.setObjectName("packmeta")   # (a hint, readable on the banner)
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        self.meta.setWordWrap(True)
        names.addWidget(self.meta)
        names.addStretch(1)
        top.addLayout(names, 1)
        self.art = art_label(pack.emoji, tile=False)   # (the banner is its tile)
        top.addWidget(self.art)
        self._seed = sum(map(ord, pack.id))   # its banner's look, the same every time
        v.addLayout(top)
        self.about = ClampedLabel(pack.description or "", lines=3)
        v.addWidget(self.about)
        v.addStretch(1)
        foot = QHBoxLayout()   # (its kinds are the chips over the grid: not here too)
        foot.setSpacing(8)
        self.btn_preview = QPushButton(_("Preview"))
        self.btn_preview.setProperty("quiet", True)
        icons.set_icon(self.btn_preview, "play", "accent_text")
        self.btn_preview.setToolTip(_("Hear a few of its sounds first (only you hear them)"))
        self.btn_preview.clicked.connect(lambda: self.opened.emit(self))
        self.btn = _add_button(False)   # (a grid of accent buttons shouts: the preview's is)
        self.btn.clicked.connect(lambda: self.pressed.emit(self.pack))
        for b in (self.btn, self.btn_preview):   # the row split in two, evenly
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            foot.addWidget(b, 1)
        v.addLayout(foot)
        self.show_idle()

    def paintEvent(self, event):
        super().paintEvent(event)
        # plain: High Contrast's cards, and one whose red words must stay readable
        if not theme.polished() or self.meta.property("tone"):
            return
        p = QPainter(self)
        try:
            self._paint_banner(p)
        except Exception:  # noqa: BLE001 - never raise from a Qt override
            log.debug("couldn't draw a pack's banner", exc_info=True)
        finally:
            p.end()

    def _paint_banner(self, p: QPainter):
        """The colour behind the card's top row, and a made-up waveform (each pack its
        own) between the words and the picture. Drawn left to right; a right-to-left
        language gets the mirror image, as its layout is one."""
        w = self.width()
        words, art = (self.name, self.meta), self.art.geometry()
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            p.translate(w, 0)
            p.scale(-1, 1)
            art.moveLeft(w - art.x() - art.width())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        soft, strong = QColor(theme.T["accent"]), QColor(theme.T["accent2"])
        if self._seed % 2:   # neighbours differ
            soft, strong = strong, soft
        soft.setAlpha(24)
        strong.setAlpha(88 if self.property("hovered") else 62)
        wash = QLinearGradient(0, 0, w, 0)
        wash.setColorAt(0, soft)
        wash.setColorAt(1, strong)
        p.setBrush(wash)
        bottom = self.about.y() - TOP_GAP
        p.drawRoundedRect(QRectF(BANNER_INSET, BANNER_INSET, w - 2 * BANNER_INSET,
                                 bottom - BANNER_INSET), 9, 9)
        # the bars, fading out towards the words (long words: no room, no bars)
        end = art.x()
        text_end = PAD + max(x.fontMetrics().horizontalAdvance(x.text()) for x in words)
        start = max(text_end + 12, end - WAVE_W)
        mid = art.y() + art.height() / 2
        for i, x in enumerate(range(end, start, -5)):
            tall = 4 + 40 * abs(sin(i * 0.31 + self._seed) * sin(i * 1.7))
            strong.setAlpha(round(180 * (x - start) / (end - start)))
            p.setBrush(strong)
            p.drawRoundedRect(QRectF(x, mid - tall / 2, 3, tall), 1.5, 1.5)

    def show_idle(self):
        state, came, total = show_add(self.btn, self.pack, short=True)
        failed = state == RETRY
        self.meta.setText(_failed_words(came, total) if failed
                          else meta_line(self.pack, licence=False))
        if bool(self.meta.property("tone")) != failed:
            self.meta.setProperty("tone", "error" if failed else None)
            self.meta.style().unpolish(self.meta)
            self.meta.style().polish(self.meta)
            self.update()   # the banner goes, or comes back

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
        art = art_label(p.emoji)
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
        show_add(self.btn, p)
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
