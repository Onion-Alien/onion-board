"""The Effects tab's trim control: the sound's waveform (waveform.py) with a start and an
end handle to drag, and two boxes for exact times. Only the part between them plays;
the file itself is never cut (the trim is part of the sound's effects, see
soundfx.trim). Edit sound's Advanced view shows the same control big (`set_big`), with
zoom buttons and the splices joined to play back to back (soundfx.join)."""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence

import numpy as np
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (QBoxLayout, QDoubleSpinBox, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from engine.dsp import soundfx
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import icon_button, steady_number
from soundboard.ui.kit.appearance.restyled import measured
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.i18n import _
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.features.sounds.editor.waveform import Waveform


class TimeBox(QDoubleSpinBox):
    """Start / End in minutes and seconds (2:14.70), as the ruler and "plays" say it.
    Typed as 2:14.7 or as seconds (134.7)."""

    def textFromValue(self, v: float) -> str:
        m, sec = divmod(round(max(v, 0.0), 2), 60)
        return f"{int(m)}:{sec:05.2f}"

    def valueFromText(self, text: str) -> float:
        v = self._seconds(text)
        return self.minimum() if v is None else v

    def validate(self, text: str, pos: int):
        v = self._seconds(text)
        if v is not None and self.minimum() <= v <= self.maximum():
            return QValidator.State.Acceptable, text, pos
        typing = all(c.isdigit() or c in ":., " for c in text) and text.count(":") <= 1
        return (QValidator.State.Intermediate if typing else QValidator.State.Invalid,
                text, pos)

    @staticmethod
    def _seconds(text: str) -> float | None:
        """2:14.7 or 134,7 as seconds; None if it isn't a time (yet)."""
        parts = text.strip().replace(",", ".").split(":")
        try:
            nums = [float(x) for x in parts]
        except ValueError:
            return None
        if len(nums) > 2 or any(n < 0 for n in nums) or (len(nums) == 2 and nums[1] >= 60):
            return None
        return nums[0] * 60 + nums[1] if len(nums) == 2 else nums[0]


class TrimPanel(QWidget):
    """Waveform + Start / End boxes + Reset. `changed` on every edit; `values()` is
    (start, end) as soundfx wants them (end 0 = the end of the sound), `trim_fx()`
    those and the splices. `splices_changed` when a splice is made, moved or removed,
    or they're joined or split again."""
    changed = Signal()
    splices_changed = Signal()
    seek_to = Signal(float, bool)   # the ruler or playhead dragged: (seconds, let go)
    delete_cut_asked = Signal(float, float)   # tag menu: remove (start, end) from the file

    def __init__(self, peaks: np.ndarray | Sequence[float], length: float):
        super().__init__()
        self.length = max(length, 0.0)
        self.cut_delete_reason: Callable[[], str] | None = None
        self._cut_menu: QMenu | None = None
        v = self._box = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.wave = Waveform(peaks, self.length)
        self.wave.moved.connect(self._from_wave)
        self.wave.spliced.connect(self._from_splices)
        self.wave.scrubbed.connect(self.seek_to)
        self.wave.gap_menu_asked.connect(self._open_cut_menu)
        self._solo: dict | None = None   # one splice playing on its own: its effects
        v.addWidget(self.wave, 1)
        # Start, End, how long it plays, Keep all: one line, wrapping onto two on a
        # narrow window (both times stay on show)
        row_w = QWidget()
        # (no taller than its lines: Advanced's big editor gave it the spare height)
        row_w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row = self.times = Flow(row_w, gap=10)
        self.info = QLabel()   # before the boxes: setting their values updates it
        self.info.setObjectName("muted")
        self.box_start, self.box_end = TimeBox(), TimeBox()
        self._box_parts: list[QWidget] = []   # the boxes with their labels
        self._boxes_hidden = False
        for lbl, box in ((_("Start"), self.box_start), (_("End"), self.box_end)):
            box.setDecimals(2)
            box.setSingleStep(0.1)
            box.setRange(0.0, max(self.length, 0.01))
            box.setKeyboardTracking(False)
            box.setAccessibleName(lbl)
            box.valueChanged.connect(self._from_boxes)
            no_wheel(box)
            part = QWidget()
            h = QHBoxLayout(part)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            name = QLabel(lbl)
            name.setBuddy(box)
            h.addWidget(name)
            h.addWidget(box)
            row.addWidget(part)
            self._box_parts.append(part)
        self.box_end.setValue(self.length)
        # as wide as it ever gets: Keep all beside it wobbled as a handle was dragged
        whole = re.sub(r"\d", "0", soundfx.fmt_s(self.length))
        steady_number(self.info, _("plays {kept} of {length}", kept=whole, length=whole))
        self.info.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.info)
        reset = QPushButton(_("Keep all"))
        reset.setObjectName("small")
        reset.setToolTip(_("Undo the trim: play the whole sound"))
        reset.clicked.connect(self._keep_all)
        row.addWidget(reset)
        self.splice_tools = QWidget()
        tools = QHBoxLayout(self.splice_tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(8)
        self.range_label = QLabel()
        self.range_label.setObjectName("muted")
        tools.addWidget(self.range_label)
        # (before Make splice, so that button stays where it is as ✕ comes and goes)
        self.cancel_range = icon_button("close", _("Cancel"))
        self.cancel_range.clicked.connect(self.wave.clear_range)
        tools.addWidget(self.cancel_range)
        self.cut = QPushButton(_("Make splice"))
        self.cut.setObjectName("makeSplice")
        icons.set_icon(self.cut, "scissors")
        self.cut.clicked.connect(self.wave.make_splice)
        tools.addWidget(self.cut)
        self.cut_out = QPushButton(_("Cut out"))
        self.cut_out.setObjectName("makeSplice")
        icons.set_icon(self.cut_out, "trash")
        self.cut_out.setToolTip(_("Take the selected part out of the sound: it plays "
                                  "straight on from one side of it to the other"))
        self.cut_out.clicked.connect(self.wave.cut_out)
        tools.addWidget(self.cut_out)
        self.wave.range_changed.connect(self._show_range)
        self.wave.spliced.connect(self._show_range)
        self.splice_tools.hide()
        self.controls = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.controls.setSpacing(10)
        self.controls.addWidget(row_w, 1)
        self.controls.addWidget(self.splice_tools, 0, Qt.AlignmentFlag.AlignRight)
        v.addLayout(self.controls)
        self._show_info()
        measured(self.info, self._fit_controls)

    def set_big(self, on: bool):
        """Advanced's big waveform, or the Trim & speed tab's small one."""
        self.wave.set_big(on)
        self._show_range()
        self._box.setSpacing(8 if on else 6)

    def set_locked(self, on: bool):
        """Edit sound's Lock: the waveform still shows and plays, nothing here changes."""
        self.wave.set_locked(on)
        row = self.times.parentWidget()
        if row is not None:
            row.setEnabled(not on)
        self.splice_tools.setEnabled(not on)

    def _hint(self) -> str:
        if self.wave.cut_view():
            return _("Click a cut tag to restore or delete it. Drag to cut more.")
        return (_("Drag across the waveform to select a splice.") if self.wave.big
                else _("Drag across the waveform to select a part to cut out."))

    def _open_cut_menu(self, g: int, at: QPoint):
        """A compacted cut removal tag was clicked: restore it or delete it from the file."""
        if self.wave.locked:
            return
        span = self.wave._gap_span(g)
        if span is None:
            return
        a, b = span
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        a_restore = menu.addAction(icons.icon("undo_line"), _("Restore"))
        a_restore.setToolTip(_("Put {start} to {end} back into the sound",
                               start=soundfx.fmt_s(a), end=soundfx.fmt_s(b)))
        a_restore.triggered.connect(lambda: self.wave.rejoin(g))
        menu.addSeparator()
        a_del = menu.addAction(icons.icon("trash", "danger_text"), _("Delete from file…"))
        reason = self.cut_delete_reason() if self.cut_delete_reason is not None else ""
        if reason:
            a_del.setEnabled(False)
            a_del.setToolTip(reason)
        else:
            a_del.setToolTip(_("Remove {start} to {end} from the file itself (saves as MP3; "
                               "the old file goes to the Recycle Bin)",
                               start=soundfx.fmt_s(a), end=soundfx.fmt_s(b)))
        a_del.triggered.connect(lambda: self.delete_cut_asked.emit(a, b))
        menu.aboutToHide.connect(lambda: self.wave.set_open_tag(None))
        self.wave.set_open_tag(g)
        self._cut_menu = menu
        menu.popup(at)

    def _show_range(self):
        w = self.wave
        span = w.selection
        room = len(w.splices) < soundfx.MAX_SPLICES
        # Cut out: on the small one always; on the big one unless splices are marked but
        # not joined (those would be in the way: Combine splices first)
        can_cut = not w.big or w.joined or not w.splices
        self.splice_tools.setVisible(room or w.joined or not w.big)
        self.cut.setVisible(w.big)
        self.cut.setEnabled(span is not None and room)
        self.cut_out.setVisible(can_cut)
        self.cut_out.setEnabled(w.cut_result() is not None)
        self.range_label.setText(" – ".join(self.box_start.textFromValue(t) for t in span) if span
                                 else self._hint())
        self.cancel_range.setVisible(span is not None)
        self._fit_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_controls()

    def _fit_controls(self):
        # The hint's room is kept when a selection's times and ✕ replace it, so nothing
        # here moves while one is dragged out.
        hint = self.range_label.fontMetrics().horizontalAdvance(self._hint()) + 2
        need = sum(item.sizeHint().width() + 10 for i in range(self.times.count())
                   if (item := self.times.itemAt(i)) is not None and not item.isEmpty())
        buttons = sum(b.sizeHint().width() + 8 for b in (self.cut, self.cut_out)
                      if not b.isHidden())
        wrap = need + hint + buttons + 10 > self.width()
        # On a separate line, start beside the left edge so the action stays
        # reachable even if wide fonts make the editor itself scroll horizontally.
        self.controls.setAlignment(self.splice_tools, Qt.AlignmentFlag.AlignLeft if wrap
                                   else Qt.AlignmentFlag.AlignRight)
        # QLabel's default wrapped size hint can be only a few words wide.
        # Keep it on one line when it fits, or reserve space for two lines.
        split = wrap and hint + buttons + 10 > self.width() * 0.85
        self.range_label.setWordWrap(split)
        # beside its buttons, or at the left edge on a line of its own
        self.range_label.setAlignment(
            (Qt.AlignmentFlag.AlignLeft if wrap else Qt.AlignmentFlag.AlignRight)
            | Qt.AlignmentFlag.AlignVCenter)
        tools = self.splice_tools.layout()
        gone = (self.cancel_range.sizeHint().width() + (tools.spacing() if tools else 0)
                if self.wave.selection is not None else 0)
        self.range_label.setFixedWidth(max((round(hint * 0.65) if split else hint) - gone, 0))
        self.controls.setDirection(QBoxLayout.Direction.TopToBottom if wrap
                                   else QBoxLayout.Direction.LeftToRight)
        # (the lines it takes at this width: left to the layout, it kept the height it had
        # in a wider window at times, with Keep all cut off below it)
        row_w = self.times.parentWidget()
        if row_w is not None:
            row_w.setFixedHeight(self.times.heightForWidth(self.width()))

    def show_playing(self, frac: float | None, fx: dict | None = None):
        """The playhead at `frac` (0..1) of what plays, the sound with effects `fx`
        (its trim or joined splices and Play backwards say where that is in the file);
        None hides it."""
        if frac is None:
            self._solo = None
            self.wave.set_play(None)
            return
        self.wave.set_play(soundfx.time_at(self.as_played(fx), self.length, frac))

    def as_played(self, fx: dict | None) -> dict:
        """Effects `fx` as what plays has them: one splice's ▶ plays just that part."""
        return self._solo if self._solo is not None else soundfx.clean(fx or {})

    def frac_of(self, t: float, fx: dict | None) -> float:
        """How far through (0..1) the sound with effects `fx` is at `t` seconds into
        the file (a part that doesn't play: the next one that does)."""
        return soundfx.frac_at(self.as_played(fx), self.length, t)

    def play_solo(self, i: int, fx: dict) -> dict | None:
        """Splice `i` of a sound with effects `fx`, on its own with its own settings
        (soundfx.splice_alone): the effects to preview it with (the playhead shows it
        until it stops), None if there's no such splice."""
        if not 0 <= i < len(self.wave.splices):
            return None
        self._solo = soundfx.splice_alone({**fx, **self.trim_fx()}, i)
        return self._solo

    def clear_solo(self):
        self._solo = None

    def trim_fx(self) -> dict:
        """The trim's part of a sound's effects: start, end and the splices. Joined, start
        and end span them, so an older version (that has no splices) plays that much."""
        w = self.wave
        start, end = self.values()
        if w.joined:
            start = min(a for a, _b in w.splices)
            end = max(b for _a, b in w.splices)
            end = 0.0 if end >= self.length - 0.005 else end
        return {"start": start, "end": end, "splices": [list(sp) for sp in w.splices],
                "joined": w.joined, "parts": [dict(p) for p in w.parts],
                "names": list(w.names)}

    def load(self, fx: dict):
        """Show the trim and splices of (cleaned) effects `fx`, without `changed`."""
        self.set_values(fx.get("start", 0.0), fx.get("end", 0.0))
        self.wave.set_splices(fx.get("splices") or [], bool(fx.get("joined")),
                              fx.get("parts") or [], fx.get("names") or [])

    def set_joined(self, on: bool):
        """Combine splices (on): the sound plays them back to back; off: the handles again."""
        on = on and bool(self.wave.splices)
        if on != self.wave.joined:
            self.wave.joined = on
            self.wave.update()
            self._from_splices()

    def remove_splice(self, i: int):
        self.wave.remove_splice(i)

    def _keep_all(self):
        self.wave.put_all_back()   # (says spliced: _from_splices)
        self._sync_boxes()

    def _from_splices(self):
        self._sync_boxes()
        self._show_range()
        self.splices_changed.emit()
        self.changed.emit()

    def values(self) -> tuple[float, float]:
        s, e = round(self.wave.start, 3), round(self.wave.end, 3)
        return (0.0 if s < 0.005 else s), (0.0 if e >= self.length - 0.005 else e)

    def set_values(self, start: float, end: float, emit: bool = False):
        end = end if end and end <= self.length else self.length
        start = min(max(start, 0.0), end)
        self.wave.set_range(start, end)
        self._sync_boxes()
        if emit:
            self.changed.emit()

    def _sync_boxes(self):
        for box, v in ((self.box_start, self.wave.start), (self.box_end, self.wave.end)):
            box.blockSignals(True)
            box.setValue(v)
            box.blockSignals(False)
        self._show_info()

    def _show_info(self):
        joined = self.wave.joined
        if joined != self._boxes_hidden:   # joined, the splices say what plays, not the
            self._boxes_hidden = joined    # handles (only on a change: shown with no parent
            for w in self._box_parts:      # yet, each flashed up as a window of its own)
                w.setVisible(not joined)
            self._fit_controls()
        kept = sum(b - a for a, b in self.wave.splices) if joined else \
            self.wave.end - self.wave.start
        self.info.setText(_("plays {kept} of {length}",
                            kept=soundfx.fmt_s(kept), length=soundfx.fmt_s(self.length)))

    def _from_wave(self, _s, _e):
        self._sync_boxes()
        self.changed.emit()

    def _from_boxes(self, _v):
        s, e = self.box_start.value(), self.box_end.value()
        gap = soundfx.MIN_TRIM_S * 2
        if self.sender() is self.box_start:
            s = min(s, e - gap)
        else:
            e = max(e, s + gap)
        self.wave.set_range(max(s, 0.0), min(e, self.length))
        self._sync_boxes()
        self.changed.emit()
