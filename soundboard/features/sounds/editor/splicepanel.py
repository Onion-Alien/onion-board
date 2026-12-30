"""Splices in Edit sound's Advanced view: the selection on the waveform,
the Splices section (times, play, effects, save or remove), and Combine splices, which asks
whether the splices back to back become a new pad (with its name) or this pad's
sound, and saves. The splices themselves live on the waveform (waveform.Waveform) and in
the sound's effects (soundfx)."""
from __future__ import annotations

import logging
import re
import tempfile
import threading
from pathlib import Path

import soundfile as sf
from PySide6.QtCore import QMimeData, QPoint, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QDialog, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton,
                               QVBoxLayout, QWidget)
from shiboken6 import isValid as qt_valid

from engine.dsp import bakenative, soundfx
from engine.playback.engine import SR
from soundboard.core.reports import usage
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.dialogs import modalframe
from soundboard.sounds.library import load_original
from soundboard.ui.kit import busy, copying
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import hint_label, icon_button
from soundboard.features.sounds.editor.trim import TrimPanel
from soundboard.features.sounds.editor.waveform import BADGE_H

log = logging.getLogger(__name__)


def safe_name(name: str) -> str:
    """`name` as a file name Windows takes (no \\ / : * ? " < > |)."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:60] or "splice"


class Badge(QWidget):
    """A splice's number on a round accent badge, the same as on the waveform."""

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self.setFixedSize(QSize(BADGE_H + 4, BADGE_H))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.T["accent"]))
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setPen(QColor(theme.T["on_accent"]))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, str(self.n))
        p.end()


class CombineDialog(QDialog):
    """Combine splices: save them back to back as a new pad (named here) or as this
    pad's sound. `choice` is "new" or "replace" once one is clicked."""

    def __init__(self, n: int, name: str, parent=None):
        super().__init__(parent)
        title = ngettext("Combine {n} splice", "Combine {n} splices", n, n=n)
        clean_name = name.strip()
        self.setWindowTitle(
            ngettext("Combine {n} splice: {name}", "Combine {n} splices: {name}", n,
                     n=n, name=clean_name)
            if clean_name else title
        )
        self.setMaximumWidth(620)
        self.choice = ""
        self.setMinimumWidth(460)
        self.frame = ModalFrame(title, _("They play back to back, 1 first. Your file itself "
                                         "is never cut."), mascot="bun:combine", close=False)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.frame)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel(_("New pad's name")))
        self.name = QLineEdit(_("{name} (splices)", name=name)[:40])
        self.name.setMaxLength(40)
        self.name.setMinimumWidth(240)
        self.name.setAccessibleName(_("New pad's name"))
        row.addWidget(self.name, 1)
        self.frame.body.addLayout(row)
        new = self.frame.add_button(_("Save as new pad"), primary=True)
        new.setToolTip(_("A new pad of just the splices: this pad stays as it is"))
        new.clicked.connect(lambda: self._pick("new"))
        replace = self.frame.add_button(_("Replace this pad"))
        replace.setToolTip(_("This pad plays just the splices from now on (Split again "
                             "undoes it)"))
        replace.clicked.connect(lambda: self._pick("replace"))
        cancel = self.frame.add_button(_("Cancel"))
        cancel.setProperty("quiet", True)
        cancel.clicked.connect(self.reject)
        fit.watch(self)

    def _pick(self, choice: str):
        self.choice = choice
        self.accept()


class SpliceBar(QWidget):
    """Fade buttons and context menu for a marked splice."""
    count_changed = Signal(int)
    copied = Signal(int, str, str)   # (which copy, its file or "", why not) from the worker

    def __init__(self, d):
        super().__init__()
        self.d = d
        self._copy_gen = 0
        self.locked = False   # (Edit sound's Lock)
        self._menu: QMenu | None = None
        self.copied.connect(self._copied)
        trim: TrimPanel = d.effects.trim
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        # the picked splice's fades: one click on, one click off (its dots drag the length)
        self.fades = {}
        for key, text in (("fade_in", _("Fade in")), ("fade_out", _("Fade out"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.toggled.connect(lambda on, k=key: self._fade(k, on))
            b.hide()
            h.addWidget(b)
            self.fades[key] = b
        self.dlg: CombineDialog | None = None
        self.trim = trim
        self.attach(trim)

    def attach(self, trim: TrimPanel):
        """Work on `trim` (Edit sound made a new one for another sound)."""
        if self.trim is not trim:
            for sig, slot in ((self.trim.splices_changed, self._sync),
                              (self.trim.wave.spliced, self._sync),
                              (self.trim.wave.picked, self._sync),
                              (self.trim.wave.menu_asked, self.menu)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self.trim = trim
        trim.splices_changed.connect(self._sync)
        trim.wave.spliced.connect(self._sync)   # (also when loaded: the panel's are held)
        trim.wave.picked.connect(self._sync)
        trim.wave.menu_asked.connect(self.menu)
        self._sync()

    def _fade(self, key: str, on: bool):
        """Fade in / Fade out clicked: the picked splice's fade on (1 s, or a third of
        a short splice) or off."""
        wave = self.trim.wave
        i = wave.selected
        if i is None or not 0 <= i < len(wave.splices):
            return
        a, b = wave.splices[i]
        wave.set_part_fade(i, key, min(1.0, (b - a) / 3) if on else 0.0)
        usage.used("edit-wave-fade")

    def _sync(self, *_a):
        wave = self.trim.wave
        n = len(wave.splices)
        self.count_changed.emit(n)
        i = wave.selected
        picked = i is not None and 0 <= i < n
        fades = wave.part_fades(i) if i is not None and picked else (0.0, 0.0)
        for b, s in zip(self.fades.values(), fades):
            b.blockSignals(True)   # (shows the splice's own: not a click)
            b.setChecked(s > 0)
            b.blockSignals(False)
            b.setEnabled(not self.locked)
            b.setVisible(picked)

    def set_locked(self, on: bool):
        """Edit sound's Lock: its splices play, copy and save as a new pad, nothing else."""
        self.locked = on
        self._sync()

    def rename(self, i: int):
        """Ask what splice `i` is called."""
        wave = self.trim.wave
        if self.locked or not 0 <= i < len(wave.splices):
            return
        name = modalframe.ask_text(self.d, _("Name this splice"), _("Name"), wave.title(i),
                                   max_len=soundfx.MAX_SPLICE_NAME)
        if name:
            wave.rename_splice(i, name)
            usage.used("edit-splice-named")

    def play(self, i: int):
        fx = self.trim.play_solo(i, self.d.effects.fx())
        if fx is not None:   # the draft's effects, and its own, on just that part
            usage.used("edit-splice-play")
            self.d.play_preview(fx=fx)

    # ------------------------------------------------------------------ its menu
    def menu(self, i: int, at: QPoint):
        """A splice's right-click menu: play it, edit it on its own, save it as a pad of
        its own, copy it (a sound file to paste in a chat or a folder), remove it."""
        if not 0 <= i < len(self.trim.wave.splices):
            return
        n = i + 1
        m = QMenu(self)
        icons.set_icon(m.addAction(_("Play now")), "play")
        m.actions()[-1].triggered.connect(lambda: self.play(i))
        icons.set_icon(m.addAction(_("Edit its effects")), "sliders")
        m.actions()[-1].triggered.connect(lambda: self.trim.wave.pick(i))
        icons.set_icon(m.addAction(_("Rename")), "rename")
        m.actions()[-1].triggered.connect(lambda: self.rename(i))
        m.actions()[-1].setEnabled(not self.locked)
        m.addSeparator()
        icons.set_icon(m.addAction(_("Save as new pad…")), "plus")
        m.actions()[-1].triggered.connect(lambda: self.save_as_pad(i))
        icons.set_icon(m.addAction(_("Copy to clipboard")), "copy")
        m.actions()[-1].triggered.connect(lambda: self.copy(i))
        m.addSeparator()
        icons.set_icon(m.addAction(_("Remove splice {n}", n=n)), "trash")
        m.actions()[-1].triggered.connect(lambda: self.trim.remove_splice(i))
        m.actions()[-1].setEnabled(not self.locked)
        self._menu = m   # (kept: tests and screenshots look at it)
        m.popup(at)

    def _own_name(self, i: int) -> str:
        """What splice `i` was named, "" if it only has its number."""
        names = self.trim.wave.names
        return names[i] if 0 <= i < len(names) else ""

    def save_as_pad(self, i: int):
        """Splice `i` as a new pad of its own (named here), with its own effects and the
        sound's: this pad stays as it is."""
        d = self.d
        default = (self._own_name(i) or
                   _("{name} (splice {n})", name=d.name.text().strip() or d.meta.name,
                     n=i + 1))[:40]
        name = (modalframe.ask_text(d, _("Save as new pad"), _("New pad's name"), default,
                                    max_len=40) or "")[:40]
        if name and 0 <= i < len(self.trim.wave.splices):
            usage.used("edit-splice-pad")
            d.splice_saved.emit(soundfx.splice_alone(d.effects.fx(), i), name)

    def copy(self, i: int):
        """Splice `i`, with its effects, as a WAV file on the clipboard: paste it into a
        chat, a folder or another app. Made on a worker (effects take a moment)."""
        d = self.d
        if not 0 <= i < len(self.trim.wave.splices):
            return
        usage.used("edit-splice-copy")
        fx, meta = soundfx.splice_alone(d.effects.fx(), i), d.meta
        fi, fo = d.fades()
        gain = d.vol.value() / 100
        name = f"{d.name.text().strip() or meta.name} {self._own_name(i) or i + 1}"
        d._say(_("Copying splice {n}…", n=i + 1), 0)
        self._copy_gen += 1
        gen = self._copy_gen

        def work():
            try:
                x = soundfx.render(load_original(meta), fx)
                # the sound's volume and fades, as it plays (in C++, in place)
                x = bakenative.fades(x, gain, min(int(fi * SR), len(x)),
                                     min(int(fo * SR), len(x)))
                folder = Path(tempfile.gettempdir()) / "OnionBoard clips"
                folder.mkdir(exist_ok=True)
                path = folder / f"{safe_name(name)}.wav"
                sf.write(str(path), x, SR, subtype="PCM_16")
                busy.emit(self.copied, gen, str(path), "")
            except Exception as e:  # noqa: BLE001 - said in the window, not a crash
                log.warning("couldn't copy splice %d: %s", i + 1, e)
                busy.emit(self.copied, gen, "", str(e))
        threading.Thread(target=work, daemon=True, name="splice-copy").start()

    def _copied(self, gen: int, path: str, err: str):
        if gen != self._copy_gen or not qt_valid(self.d):
            return
        if not path:
            self.d._say(_("Couldn't copy it: {why}", why=err), 4000)
            return

        def make() -> QMimeData:
            data = QMimeData()
            data.setUrls([QUrl.fromLocalFile(path)])
            return data
        copying.copy_data(
            make, self.d,
            lambda: self.d._say(_("✓ Copied: paste it into a chat or a folder"), 3000),
            failed=lambda: self.d._say(copying.why_not(), 4000))

    def ask_combine(self):
        """Combine splices: ask new pad or this one, then join them and save that way."""
        n = len(self.trim.wave.splices)
        if not n or self.locked:
            return
        dlg = CombineDialog(n, self.d.name.text().strip(), self.d)
        dlg.finished.connect(lambda _code, dlg=dlg: self._combined(dlg))
        self.dlg = dlg
        dlg.open()

    def _combined(self, dlg: CombineDialog):
        d, choice, name = self.d, dlg.choice, dlg.name.text().strip()
        self.dlg = None
        dlg.deleteLater()
        if not choice or not d.isVisible():   # cancelled, or the window closed meanwhile
            return
        self.trim.set_joined(True)
        usage.used("edit-splices-new" if choice == "new" else "edit-splices-replace")
        if choice == "new":
            if name:
                d.name.setText(name)   # (Save a copy names the copy; this pad keeps its own)
            d._save(True)
        else:
            d.btn_save.click()


class SpliceList(QWidget):
    """Advanced's Splices section: one row per splice (its number, name, times and length,
    the picked one marked), each with Rename, Play, Edit its effects, Save as new pad and
    Remove; then Combine splices (or Split again). Follows SpliceBar `bar`'s waveform."""

    def __init__(self, bar: SpliceBar):
        super().__init__()
        self.bar = bar
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.how = hint_label(_("Drag across the waveform to select a splice."))
        v.addWidget(self.how)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        v.addLayout(self.rows)
        self.say = hint_label("")
        v.addWidget(self.say)
        brow = QHBoxLayout()
        brow.setSpacing(8)
        self.combine = QPushButton(_("Combine splices"))
        self.combine.setObjectName("primary")
        self.combine.clicked.connect(bar.ask_combine)
        self.split = QPushButton(_("Split again"))
        self.split.setToolTip(_("Play the sound as before: the splices stay marked"))
        self.split.clicked.connect(lambda: bar.trim.set_joined(False))
        brow.addWidget(self.combine)
        brow.addWidget(self.split)
        brow.addStretch(1)
        v.addLayout(brow)
        v.addStretch(1)
        self._row_widgets: list[QWidget] = []
        self._hooked = None
        self.hook()

    def hook(self):
        """Follow the bar's waveform (Edit sound made a new one for another sound)."""
        trim = self.bar.trim
        if self._hooked is trim:
            return
        old, self._hooked = self._hooked, trim
        if old is not None and qt_valid(old):
            for sig in (old.splices_changed, old.wave.spliced, old.wave.picked):
                try:
                    sig.disconnect(self.fill)
                except (RuntimeError, TypeError):
                    pass
        trim.splices_changed.connect(self.fill)
        trim.wave.spliced.connect(self.fill)
        trim.wave.picked.connect(self.fill)
        self.fill()

    def fill(self, *_a):
        for w in self._row_widgets:
            w.setParent(None)
            w.deleteLater()
        self._row_widgets = []
        wave = self.bar.trim.wave
        picked, locked = wave.selected, self.bar.locked
        for i, (a, b) in enumerate(wave.splices):
            w = QWidget()
            w.setObjectName("splicerow")
            h = QHBoxLayout(w)
            h.setContentsMargins(6, 2, 2, 2)
            h.setSpacing(8)
            h.addWidget(Badge(i + 1))
            if wave.names[i]:
                named = QLabel(wave.names[i])
                named.setTextFormat(Qt.TextFormat.PlainText)
                h.addWidget(named)
            btn = icon_button("rename", _("Name this splice"), size=16)
            btn.setFixedSize(24, 24)
            btn.setEnabled(not locked)
            btn.clicked.connect(lambda _c=False, i=i: self.bar.rename(i))
            h.addWidget(btn)
            times = QLabel(f"{soundfx.fmt_s(a)} – {soundfx.fmt_s(b)}")
            h.addWidget(times)
            size = QLabel(_("{n} s", n=f"{b - a:.1f}"))
            size.setObjectName("muted")
            h.addWidget(size)
            h.addStretch(1)
            own = QPushButton(_("Edit its effects"))
            own.setObjectName("small")
            own.setCheckable(True)
            own.setChecked(picked == i)   # (the one the sections show now)
            own.setToolTip(_("The settings in the other sections change only this part"))
            own.clicked.connect(lambda on, i=i: wave.pick(i if on else None))
            h.addWidget(own)
            for icon, tip, slot in (
                    ("play", _("Play splice {n}", n=i + 1), lambda _c=False, i=i: self.bar.play(i)),
                    ("plus", _("Save as new pad…"), lambda _c=False, i=i: self.bar.save_as_pad(i)),
                    ("close", _("Remove splice {n}", n=i + 1),
                     lambda _c=False, i=i: self.bar.trim.remove_splice(i))):
                btn = icon_button(icon, tip, size=16)
                btn.setFixedSize(24, 24)
                btn.clicked.connect(slot)
                btn.setEnabled(not (locked and icon == "close"))
                h.addWidget(btn)
            self.rows.addWidget(w)
            self._row_widgets.append(w)
        n = len(wave.splices)
        self.how.setVisible(not n)
        self.say.setVisible(bool(n) and (wave.joined or not locked))
        self.say.setText(_("Combined: the sound plays them back to back, 1 first.")
                         if wave.joined else
                         _("Combine splices makes the sound play them back to back, "
                           "1 first."))
        # (locked: hidden, a greyed main button still looks lit)
        self.combine.setVisible(bool(n) and not wave.joined and not locked)
        self.split.setVisible(wave.joined and not locked)
