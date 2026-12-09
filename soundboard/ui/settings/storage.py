"""Settings → Storage: how much room the sound library takes (a bar), its space limit
(sounds.space), the Sound quality new sounds are saved at (online.quality) and
whether files from the PC are copied in or linked (Config.copy_local_sounds) and
whether new sounds get a folder per source (Config.organize_by_source).

`UsageBar`, `LimitSlider` and the size words are shared with the setup guide's
library step and the "Your library is full" pop-up."""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QLocale, QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QSizePolicy, QSlider, QWidget)

from soundboard.i18n import _, ngettext
from soundboard.sounds import space
from soundboard.ui.kit import theme
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.ui.settings import Page

log = logging.getLogger(__name__)


def _nobreak(s: str) -> str:
    """A size never wraps between its number and its unit ("1.3 / GB")."""
    return s.replace(" ", " ")


def size_words(n: int) -> str:
    """Bytes as people read them: "340 MB" under a GB, "1.2 GB" from there."""
    if n < space.GIB:
        mb = round(n / 2**20)
        return _nobreak(_("{n} MB", n=QLocale().toString(max(1, mb) if n else 0)))
    return _nobreak(_("{n} GB", n=QLocale().toString(n / space.GIB, "f", 1)))


def limit_words(gb: int) -> str:
    """One of space.STEPS_GB: "5 GB", or "No limit"."""
    return _nobreak(_("{n} GB", n=QLocale().toString(gb))) if gb else _("No limit")


# what the bar's track may be drawn in: the one the accent shows best on, of those that
# show on the card at all
TRACKS = ("groove", "border", "border_hi", "card", "card_hi", "inset", "bg", "btn", "field")


def bar_colours(t: dict) -> tuple[str, str]:
    """(track, fill) token names for UsageBar in theme tokens `t`: the fill is the accent
    where it shows about 3:1 on the track, else the accent's text colour, else the text
    (Flashbang's yellow on white)."""
    from soundboard.style import palettes
    seen = [k for k in TRACKS if k in t and palettes._contrast(t[k], t["panel"]) >= 1.2]
    track = max(seen or ["border_hi"], key=lambda k: palettes._contrast(t["accent"], t[k]))
    fill = next((k for k in ("accent", "accent_text")
                 if palettes._contrast(t[k], t[track]) >= 2.95), "text_hi")
    return track, fill


class UsageBar(QWidget):
    """How full the library is: a slim rounded bar, the theme's accent, or its warning
    colour once it's over the limit. `fraction` 0..1."""

    H = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.fraction = 0.0
        self.over = False

    def set_value(self, fraction: float, over: bool = False) -> None:
        self.fraction = min(1.0, max(0.0, fraction))
        self.over = over
        self.update()

    def paintEvent(self, _e):   # noqa: N802 - Qt API
        t = theme.T
        track, fill_key = bar_colours(t)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setBrush(QColor(t[track]))
        p.drawRoundedRect(r, rad, rad)
        if self.fraction > 0:
            w = max(r.height(), r.width() * self.fraction)   # a sliver still shows as a dot
            fill = QRectF(r.right() - w + 1, r.top(), w, r.height()) if self.isRightToLeft() \
                else QRectF(r.left(), r.top(), w, r.height())
            p.setBrush(QColor(t["warn_text"] if self.over else t[fill_key]))
            p.drawRoundedRect(fill, rad, rad)
        p.end()


class LimitSlider(QWidget):
    """The space limit: a slider over space.STEPS_GB (1 GB … 50 GB, No limit at the
    right end) with its value beside it. `changed(gb)` when it's moved."""

    changed = Signal(int)

    def __init__(self, gb: int = 0, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, len(space.STEPS_GB) - 1)
        self.slider.setPageStep(1)
        self.slider.setAccessibleName(_("Space limit"))
        no_wheel(self.slider)
        self.value = QLabel()
        self.value.setObjectName("section")   # the number that matters, in the heading weight
        self.value.setProperty("keepline", True)
        widest = max((limit_words(gb) for gb in space.STEPS_GB),
                     key=lambda s: self.value.fontMetrics().horizontalAdvance(s))
        self.value.setMinimumWidth(self.value.fontMetrics().horizontalAdvance(widest) + 8)
        row.addWidget(self.slider, 1)
        row.addWidget(self.value)
        self.slider.valueChanged.connect(self._moved)
        self.set_gb(gb)

    def gb(self) -> int:
        return space.STEPS_GB[self.slider.value()]

    def set_gb(self, gb: int) -> None:
        """Show `gb` without saying it changed."""
        gb = space.clean_gb(gb)
        self.slider.blockSignals(True)
        self.slider.setValue(space.STEPS_GB.index(gb))
        self.slider.blockSignals(False)
        self._show()

    def _show(self) -> None:
        words = limit_words(self.gb())
        self.value.setText(words)
        self.slider.setAccessibleDescription(words)

    def _moved(self, _i: int) -> None:
        self._show()
        self.changed.emit(self.gb())


def limit_hint(gb: int) -> str:
    return (_("When a new sound takes your library past this, Onion Board keeps it and "
              "asks what to do.") if gb else
            _("Your sounds can take as much room as they need."))


class _Found(QObject):
    """shrink.find's answer from its thread: (the run's token, candidates)."""
    found = Signal(int, object)


class StoragePage(Page):
    """Settings → Storage."""

    _scan = 0          # the newest shrink.find run (an older answer is dropped)
    _shrink_run = None   # a ShrinkRun while "Shrink sounds I already have" runs
    _cands: list = []

    def _storage(self):
        from soundboard.online import quality
        from soundboard.ui.kit.panel import icon_button
        w, v = self._page()
        d = self.dlg

        # ---- how much room it takes now
        folder = icon_button("folder", _("Open folder"), hover=False)
        folder.clicked.connect(self._open_folder)
        card, cv = self._card(_("Your sound library"), icon="archive", end=(folder,))
        top = QHBoxLayout()
        top.setSpacing(8)
        d.storage_used = QLabel()
        d.storage_used.setObjectName("tabcardtitle")   # the Large role: the number
        d.storage_of = QLabel()
        d.storage_of.setObjectName("hint")
        top.addWidget(d.storage_used, 0, Qt.AlignmentFlag.AlignBaseline)
        top.addWidget(d.storage_of, 1, Qt.AlignmentFlag.AlignBaseline)
        cv.addLayout(top)
        d.storage_bar = UsageBar()
        cv.addWidget(d.storage_bar)
        d.storage_note = QLabel()
        d.storage_note.setObjectName("hint")
        d.storage_note.setWordWrap(True)
        cv.addWidget(d.storage_note)
        v.addWidget(card)

        # ---- the limit
        card, cv = self._card(_("Space limit"), icon="sliders")
        d.storage_limit = LimitSlider(self.mw.cfg.library_cap_gb)
        d.storage_limit.changed.connect(self._set_limit)
        cv.addWidget(d.storage_limit)
        d.storage_limit_hint = QLabel()
        d.storage_limit_hint.setObjectName("hint")
        d.storage_limit_hint.setWordWrap(True)
        cv.addWidget(d.storage_limit_hint)
        v.addWidget(card)

        # ---- how new sounds are saved
        save_hint = _("Downloads and recordings are saved at this quality. Original keeps "
                      "every sound exactly as it came; the others are MP3s, each one smaller. "
                      "At Good, Small and Tiny, files you add from your PC are made smaller "
                      "too when that saves room.")
        card, cv = self._card(_("Sound quality"), icon="wave")
        grid = QGridLayout()   # (the card's heading names it: no label of its own)
        grid.setHorizontalSpacing(12)
        sq = d.storage_quality = QComboBox()
        sq.setAccessibleName(_("Sound quality"))
        for key, label in quality.SOUND_QUALITIES.items():   # the setup guide's levels
            sq.addItem(label, key)
            sq.setItemData(sq.count() - 1, quality.song_words(key), Qt.ItemDataRole.ToolTipRole)
        sq.setToolTip(save_hint)
        sq.currentIndexChanged.connect(self._set_quality)
        sq.setMinimumWidth(min(sq.sizeHint().width(), 170))
        no_wheel(sq)
        grid.addWidget(sq, 0, 0)
        d.storage_song = QLabel()
        d.storage_song.setObjectName("hint")
        d.storage_song.setWordWrap(True)
        grid.addWidget(d.storage_song, 0, 1)
        grid.setColumnStretch(1, 1)
        cv.addLayout(grid)
        hint = QLabel(save_hint)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        cv.addWidget(hint)
        d.storage_quality_card = cv
        self._shrink_part(cv)
        v.addWidget(card)

        # ---- files from the PC
        card, cv = self._card(_("Local sounds"), icon="folder")
        d.copy_local_sounds = self._option(
            cv, _("Copy into library"),
            _("Off: link to the original file. Turn on to keep sounds if the original is "
              "moved, deleted or on a disconnected drive. Uses extra disk space. "
              "Applies to new local imports only."),
            self.mw.cfg.copy_local_sounds,
            lambda b: self.mw.set_option("copy_local_sounds", b))
        v.addWidget(card)

        # ---- where the library keeps its files
        card, cv = self._card(_("Sounds folder"), icon="sounds")
        d.organize_by_source = self._option(
            cv, _("Organize sounds by source"),
            _("On: new sounds go in a folder for where they came from (YouTube, "
              "Recordings, My sounds…). Off: every new sound goes straight into the "
              "sounds folder. Sounds you already have stay where they are."),
            self.mw.cfg.organize_by_source,
            lambda b: self.mw.set_option("organize_by_source", b))
        v.addWidget(card)
        v.addStretch(1)
        self._syncing = False
        self.refresh()
        return w

    def _shrink_part(self, cv) -> None:
        """"Shrink sounds I already have": what it would free (found on a thread), a
        question first, then a bar and Cancel while it runs."""
        d = self.dlg
        self._finder = _Found(self)
        self._finder.found.connect(self._found)
        row = QHBoxLayout()
        row.setSpacing(8)
        d.storage_shrink = QPushButton(_("Shrink sounds I already have"))
        d.storage_shrink.clicked.connect(self._ask_shrink)
        d.storage_shrink.setEnabled(False)
        row.addWidget(d.storage_shrink)
        d.storage_shrink_bar = QProgressBar()
        d.storage_shrink_bar.setObjectName("updatebar")
        d.storage_shrink_bar.setRange(0, 1000)
        d.storage_shrink_bar.setTextVisible(False)
        d.storage_shrink_bar.setFixedHeight(6)
        d.storage_shrink_bar.hide()
        row.addWidget(d.storage_shrink_bar, 1)
        d.storage_shrink_stop = QPushButton(_("Cancel"))
        d.storage_shrink_stop.clicked.connect(self._stop_shrink)
        d.storage_shrink_stop.hide()
        row.addWidget(d.storage_shrink_stop)
        row.addStretch(1)
        self._shrink_row = row
        cv.addSpacing(4)
        cv.addLayout(row)
        d.storage_shrink_words = QLabel()
        d.storage_shrink_words.setObjectName("hint")
        d.storage_shrink_words.setWordWrap(True)
        cv.addWidget(d.storage_shrink_words)

    def _look_for_shrinks(self) -> None:
        """What the picked quality would shrink, found on a thread (it reads each
        file's header: a big library takes a moment)."""
        from soundboard.sounds import shrink
        if self._shrink_run is not None:
            return
        self._scan += 1
        token, sounds = self._scan, list(self.mw.cfg.sounds)
        d = self.dlg
        d.storage_shrink.setEnabled(False)
        d.storage_shrink_words.setText(_("Looking at your sounds…"))
        finder = self._finder

        def run():
            try:
                cands = shrink.find(sounds)
            except Exception:  # noqa: BLE001 - only the hint is lost
                log.warning("Storage: looking for sounds to shrink failed", exc_info=True)
                cands = []
            try:
                finder.found.emit(token, cands)
            except RuntimeError:   # the page went while it looked
                pass
        threading.Thread(target=run, daemon=True, name="shrink-find").start()

    def _found(self, token: int, cands) -> None:
        from shiboken6 import isValid
        from soundboard.online import quality
        from soundboard.sounds import shrink
        d = self.dlg
        if token != self._scan or not isValid(d.storage_shrink):
            return
        self._cands = list(cands)
        saves = shrink.room_saved(self._cands)
        d.storage_shrink.setEnabled(bool(self._cands))
        if self._cands:
            d.storage_shrink_words.setText(ngettext(
                "Frees about {size} by saving {n} sound again at this quality. The old "
                "file goes to the Recycle Bin.",
                "Frees about {size} by saving {n} sounds again at this quality. The old "
                "files go to the Recycle Bin.", len(self._cands), size=size_words(saves)))
        elif quality.current.sound_quality in ("original", "high"):
            d.storage_shrink_words.setText(_("Pick Good, Small or Tiny above to make the "
                                             "sounds you have smaller."))
        else:
            d.storage_shrink_words.setText(_("Your sounds are already this small."))

    def _ask_shrink(self) -> None:
        from soundboard.online import quality
        from soundboard.sounds import shrink
        from soundboard.ui.kit import modalframe
        if not self._cands:
            return
        n = len(self._cands)
        if not modalframe.confirm(
                self.dlg, ngettext("Shrink {n} sound?", "Shrink {n} sounds?", n),
                ngettext("It's saved again at {quality} quality, which frees about {size}. "
                         "The old file goes to the Recycle Bin, so you can get it back "
                         "from there.",
                         "They're saved again at {quality} quality, which frees about "
                         "{size}. The old files go to the Recycle Bin, so you can get them "
                         "back from there.", n,
                         quality=quality.SOUND_QUALITIES[quality.current.sound_quality],
                         size=size_words(shrink.room_saved(self._cands))),
                _("Shrink")):
            log.info("Storage: shrink of %d sound(s) turned down", n)
            return
        self._start_shrink()

    def _start_shrink(self) -> None:
        from soundboard.ui.sounds.shrinkrun import ShrinkRun
        d = self.dlg
        run = self._shrink_run = ShrinkRun(self.mw, cands=self._cands, parent=self)
        run.progress.connect(lambda f: d.storage_shrink_bar.setValue(round(f * 1000)))
        run.done.connect(self._shrink_done)
        d.storage_shrink.hide()
        d.storage_shrink_bar.setValue(0)
        d.storage_shrink_bar.show()
        d.storage_shrink_stop.setEnabled(True)
        d.storage_shrink_stop.show()
        self._shrink_row.setStretch(self._shrink_row.count() - 1, 0)   # the bar takes it
        d.storage_shrink_words.setText(_("Shrinking your sounds… You can keep using the "
                                         "app."))
        run.start()

    def _stop_shrink(self) -> None:
        if self._shrink_run is not None:
            self._shrink_run.cancel()
            self.dlg.storage_shrink_stop.setEnabled(False)

    def _shrink_done(self, outcome) -> None:
        from shiboken6 import isValid
        self._shrink_run = None
        d = self.dlg
        if outcome.cancelled:
            words = ngettext("Stopped. {n} sound was made smaller, {size} freed.",
                             "Stopped. {n} sounds were made smaller, {size} freed.",
                             outcome.shrunk, size=size_words(outcome.saved))
        else:
            words = ngettext("Done: {n} sound is smaller now, {size} freed.",
                             "Done: {n} sounds are smaller now, {size} freed.",
                             outcome.shrunk, size=size_words(outcome.saved))
        self.mw.toast(words, "ok")
        if not isValid(d.storage_shrink):
            return
        d.storage_shrink_bar.hide()
        d.storage_shrink_stop.hide()
        d.storage_shrink.show()
        self._shrink_row.setStretch(self._shrink_row.count() - 1, 1)
        self.refresh()

    # ------------------------------------------------------------------ state
    def refresh(self) -> None:
        """Every part shows things as they are now (the page is shown again, a sound
        was added, the setup guide or the full pop-up changed a setting)."""
        from shiboken6 import isValid
        from soundboard.online import quality
        d = self.dlg
        if not hasattr(d, "storage_used") or not isValid(d.storage_used):
            return
        cfg = self.mw.cfg
        now = space.used()
        cap = space.cap_bytes(cfg)
        over = space.over(cfg, now)
        d.storage_used.setText(size_words(now))
        d.storage_of.setText(_("of {limit}", limit=limit_words(cfg.library_cap_gb))
                             if cap else _("used, no limit"))
        d.storage_bar.setVisible(bool(cap))
        d.storage_bar.set_value(now / cap if cap else 0.0, over)
        kept = sum(1 for m in cfg.sounds if _is_ours(m.file))
        linked = len(cfg.sounds) - kept
        if not cfg.sounds:
            note = _("No sounds yet. The ones you add are kept here.")
        else:   # (the same " · " between parts as the sound packs' lines)
            note = " · ".join(
                ([ngettext("{n} sound kept in Onion Board", "{n} sounds kept in Onion Board",
                           kept)] if kept else [])
                + ([ngettext("{n} linked from your PC", "{n} linked from your PC", linked)]
                   if linked else []))
        if over:
            note = _("Over your limit: each new sound you add asks what to do with it.")
        d.storage_note.setText(note)
        theme.set_tone(d.storage_note, "warn" if over else "")
        self._syncing = True
        try:
            d.storage_limit.set_gb(cfg.library_cap_gb)
            d.storage_limit_hint.setText(limit_hint(cfg.library_cap_gb))
            q = quality.current.sound_quality
            d.storage_quality.setCurrentIndex(max(0, d.storage_quality.findData(q)))
            d.storage_song.setText(quality.song_words(q))
            d.copy_local_sounds.setChecked(cfg.copy_local_sounds)
            d.organize_by_source.setChecked(cfg.organize_by_source)
        finally:
            self._syncing = False
        self._look_for_shrinks()

    def _set_limit(self, gb: int) -> None:
        if self._syncing:
            return
        log.info("Storage: space limit set to %s", f"{gb} GB" if gb else "none")
        self.mw.set_option("library_cap_gb", gb)
        self.refresh()

    def _set_quality(self, _i: int) -> None:
        from soundboard.online import quality
        if self._syncing:
            return
        key = self.dlg.storage_quality.currentData()
        log.info("Storage: sound quality set to %s", key)
        self.mw.set_option("data", quality.change(**quality.quality_fields(key)))
        self.refresh()

    def _open_folder(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from soundboard.sounds import paths
        paths.SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        log.info("Storage: opening the sounds folder")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.SOUNDS_DIR)))


def _is_ours(file: str) -> bool:
    from soundboard.sounds import files
    return bool(file) and files.owns(file)
