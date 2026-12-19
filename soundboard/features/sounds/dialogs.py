"""Per-sound Edit dialog. Simple is one page: the pad (picture, name, colour), its trim,
how it plays, its speed and its effects. Advanced (editadvanced.py) pins the waveform
over one section at a time: Speed & loudness, Fades, Effects, Equalizer and Splices.
Both show the same widgets, so they're one draft; the footer (Preview, Cancel, Save ▾)
is shared."""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from shiboken6 import isValid as qt_valid
from PySide6.QtGui import QFont, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox,
                               QBoxLayout, QDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QVBoxLayout, QWidget)

from soundboard.core import achievements, usage
from soundboard.audio import liveknobs, mypresets, soundfx, volumeline
from soundboard import voicefx
from soundboard.sounds import thumbs
from soundboard.audio.eq import PRESETS as EQ_PRESETS
from soundboard.sounds.library import (MAX_COOLDOWN_S, MAX_DELAY_S, PAD_COLORS,
                                       SoundMeta, original_length, original_peaks)
from soundboard.ui.bun import bunacts
from soundboard.ui.kit import busy, fit, icons
from soundboard.ui.kit.panel import (EqPanel, hint_label, icon_button, section_label)
from soundboard.ui.kit.layouts import take_out
from soundboard.ui.kit.panellayouts import Flow
from soundboard.ui.kit.restyled import measured
from soundboard.features.sounds.editadvanced import AdvancedView, ModeSwitch
from soundboard.features.sounds.editsummary import Summary
from soundboard.features.effects.soundpanel import SoundPanel, name_of, popup_slider, preset_name
from soundboard.features.sounds.trim import TrimPanel, line_tip
from soundboard.features.effects.effectrow import ADDON_GROUP, GROUPS, EffectRow
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.control.winkeys import Hotkeys
from soundboard.i18n import _, ngettext
from soundboard.ui.kit import modalframe
from soundboard.online import net
from soundboard.features.sounds.tabhelp import TabHelpPopup  # noqa: F401
from soundboard.features.sounds.editdialogparts import PIC_H, PIC_W, THUMB  # noqa: F401
from soundboard.features.sounds.editdialogparts import EditDialogParts

log = logging.getLogger(__name__)
HISTORY_MS = 400      # changes this close together are one Undo step (a drag)
HISTORY_STEPS = 200   # Undo goes this far back
ADV_W, ADV_H = 1320, 880       # the Advanced window, when the screen has room
ADV_MIN_W, ADV_MIN_H = 720, 600
COL_GAP = 32   # px between Advanced's two columns of sliders
SIMPLE_W, SIMPLE_H = 690, 850     # Simple, when the screen has room
SIMPLE_MIN_W = 440                # its rows wrap down to this

CUSTOM = "Custom"   # the preset box's item data when no preset matches
MINE = "mine:"      # before your own presets' names in the preset box's item data
# what the pad colour swatches are called (tooltip and screen reader)
COLOUR_NAMES = {"#7c5cff": _("Purple"), "#ff5c8a": _("Pink"), "#1fb6ff": _("Blue"),
                "#13ce66": _("Green"), "#ffb020": _("Yellow"), "#ff7849": _("Orange"),
                "#00c2b2": _("Teal"), "#e056fd": _("Magenta"), "#5c7cfa": _("Indigo"),
                "#94a3b8": _("Grey")}
SPEED = voicefx.Param("speed", _("Speed"), *soundfx.SPEED_RANGE, 1.0, "x", 0.05)
PITCH = voicefx.Param("pitch", _("Pitch"), *soundfx.PITCH_RANGE, 0.0, " st", 1)
BOOST = voicefx.Param("gain_db", _("Boost"), *soundfx.GAIN_RANGE, 0.0, " dB", 1)
VOLUME = voicefx.Param("volume", _("Volume"), 0, 200, 100, "%", 1)   # the pad's (meta.volume)
VOLUME_QUICK = (50, 100, 150, 200)


def _page() -> tuple[QWidget, QVBoxLayout]:
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 4, 8, 0)   # (Advanced's sections: the panel has the room)
    v.setSpacing(8)
    return w, v


NO_LAYER: tuple = (1.0, 0.0, None, {})   # Live controls at rest: (speed, pitch, keep, knobs)


def _rebased(part: dict, old: tuple, new: tuple) -> dict:
    """A splice's own settings, made under Live controls `old`, sounding the same under
    `new`: the main track moved Live controls, and the splice keeps the levels it had
    (a plain one too: it was hearing `old`, so it keeps hearing that)."""
    out = dict(part)
    speed = float(part.get("speed", 1.0)) * old[0] / new[0]
    if abs(speed - 1) >= 1e-3:
        out["speed"] = speed
        if old[2] is not None and abs(old[0] - 1) >= 1e-3:   # heard with theirs' Keep pitch
            out["tape"] = not old[2]
    else:   # (it was only making up for theirs)
        out.pop("speed", None)
        out.pop("tape", None)
    pitch = float(part.get("pitch", 0.0)) + old[1] - new[1]
    if abs(pitch) >= 1e-3:
        out["pitch"] = pitch
    else:
        out.pop("pitch", None)
    stages = part.get("live") or []
    vol = 1.0
    for st in stages:
        vol *= st.get(liveknobs.VOLUME.key, liveknobs.VOLUME.default) / 100
    own = soundfx.live_merged(stages)
    keys = set(own) | set(old[3]) | set(new[3])
    stage = {k: own.get(k, 0.0) + old[3].get(k, 0.0) - new[3].get(k, 0.0) for k in keys}
    stage = liveknobs.clean({**stage, liveknobs.VOLUME.key: vol * 100})
    if stage:
        out["live"] = [stage]
    else:
        out.pop("live", None)
    return out


class EffectsPanel(QObject):
    """Every per-sound effect setting. Advanced shows three pages: `trim_page` (speed &
    pitch, loudness), `fx_page` (preset, voice, the knobs, the effect cards) and `eq_page`;
    the trim (`trim_box`) goes big above them. Simple shows the trim small, and moves the
    `speed_slot`, `volume_slot` and `knob_slot` into its own cards (EditDialog._place).
    The speed, pitch, volume and knobs are Live controls' own widgets (soundpanel), so
    the same settings read and sound the same in both. `changed` fires on any edit;
    `fx()` is the settings dict for SoundMeta.fx ({} when nothing is changed).

    `pick_voice(voice)` opens the voice picker (ui.voicepicker) on the sound's voice
    and gives back the new one, or None if it was cancelled. The sound keeps a copy.

    A splice clicked on the big waveform (`part`, its number from 0; None: the whole
    sound) turns the speed, pitch, volume, knobs, effects and equalizer into that
    splice's own (soundfx "parts"); the whole sound's wait in `_whole` meanwhile."""
    changed = Signal()
    peaks_read = Signal(int, object)   # (trim generation, peaks) from the waveform worker
    trim_replaced = Signal()           # set_sound made a new `trim` (Advanced re-hooks it)
    volume_edited = Signal()           # the Volume slider (the pad's, EditDialog keeps it)
    part_picked = Signal(object)       # the panels show splice `part` now (None: the sound)
    # the main track edited what Live controls have on: they take it, so both read the same
    layer_moved = Signal(float, float, object, dict)   # (speed, pitch, keep or None, knobs)
    layer_preset = Signal(str, bool)   # ...a Live controls preset clicked: (name, lit now)

    def __init__(self, fx: dict | None, meta: SoundMeta | None = None, pick_voice=None):
        super().__init__()
        self._pick_voice = pick_voice
        self._trim_gen = 0
        self.peaks_read.connect(self._on_peaks)
        self._voice: dict = {}
        self._live: list = []
        self._layer = NO_LAYER   # Live controls' (set_live_layer)
        self._moving_layer = False   # this panel is changing it (_move_layer)
        self._shown: tuple | None = None   # (own speed, pitch, tape; shown speed, pitch, keep)
        self.part: int | None = None
        self._whole: dict = {}          # the sound's own settings while a splice's show
        self._pad_volume = 100.0        # ...and the pad's volume
        self._loading = False
        self.compact = False   # Advanced: only the effects that are on (set_compact)
        self._folded_here: set = set()   # the cards set_compact folded
        self.trim_page, tv = _page()
        self.fx_page, v = _page()
        self.eq_page, ev = _page()

        # Preset and voice share a compact toolbar, wrapping as groups when narrow.
        tools = QWidget()
        top = Flow(tools, gap=12)
        v.addWidget(tools)
        presets = QWidget()
        prow = QHBoxLayout(presets)
        prow.setContentsMargins(0, 0, 0, 0)
        prow.addWidget(QLabel(_("Preset")))
        top.addWidget(presets)
        self.preset = QComboBox()
        self.mine: dict[str, dict] = {}   # your own presets (audio/mypresets.py)
        self._fill_presets()
        no_wheel(self.preset)
        prow.addWidget(self.preset)
        self.save_preset = QPushButton(_("Save as preset"))
        self.save_preset.setObjectName("reset")
        self.save_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        icons.set_icon(self.save_preset, "plus", "muted", size=12)
        self.save_preset.setToolTip(_("Keep these effects as a preset of your own, in "
                                      "this list for every sound"))
        self.save_preset.clicked.connect(self._save_preset)
        prow.addWidget(self.save_preset)
        self.delete_preset = icon_button("trash", _("Delete this preset"))
        self.delete_preset.clicked.connect(self._delete_preset)
        self.delete_preset.hide()
        prow.addWidget(self.delete_preset)
        prow.addStretch(1)
        # a deleted preset can come back until the dialog closes
        self.undo_row = QWidget()
        urow = QHBoxLayout(self.undo_row)
        urow.setContentsMargins(0, 0, 0, 0)
        self.undo_text = QLabel()
        self.undo_text.setObjectName("hint")
        undo = QPushButton(_("Undo"))
        undo.setObjectName("small")
        undo.setCursor(Qt.CursorShape.PointingHandCursor)
        undo.clicked.connect(self._undo_delete)
        urow.addWidget(self.undo_text)
        urow.addWidget(undo)
        urow.addStretch(1)
        self.undo_row.hide()
        self._deleted: tuple[str, str, int, dict] | None = None   # (kind, name, at, it)
        v.addWidget(self.undo_row)

        voices = QWidget()
        vrow = QHBoxLayout(voices)
        vrow.setContentsMargins(0, 0, 0, 0)
        vrow.addWidget(QLabel(_("Voice")))
        top.addWidget(voices)
        self.voice = QPushButton()
        self.voice.setToolTip(_("Says this sound in a voice from the Voice tab, the way your "
                                "mic sounds with it: a voice changer voice, an AI voice or "
                                "your own voice combo"))
        self.voice.setAccessibleName(_("Voice"))
        icons.set_icon(self.voice, "voice", "muted")
        self.voice.clicked.connect(self._open_voices)
        self.voice.setEnabled(pick_voice is not None)
        vrow.addWidget(self.voice)
        self.voice_off = icon_button("close", _("Take the voice off"))
        self.voice_off.clicked.connect(lambda: self.set_voice({}))
        vrow.addWidget(self.voice_off)
        vrow.addStretch(1)

        # the trim: small in Simple's Trim card, big in Advanced's editor (it moves it)
        self.trim_box = QWidget()
        tb = QVBoxLayout(self.trim_box)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(8)
        self.trim_layout = tb   # where the trim is: here, or Advanced's editor
        self.trim_hint = hint_label(_("Trimming works once the sound has loaded."))
        self.trim_kept = hint_label("")
        self.show_saves_over(False)
        tb.addWidget(self.trim_hint)
        tb.addWidget(self.trim_kept)
        self.trim = self._new_trim(meta, tb.indexOf(self.trim_hint))   # above them

        # Live controls' own sliders, knobs and presets (soundpanel)
        p = self.panel = SoundPanel(SPEED, PITCH, VOLUME, VOLUME_QUICK, narrow=True)
        self.speed, self.pitch, self.keep, self.volume = p.speed, p.pitch, p.keep, p.volume
        self.pitch_note, self.knobs, self.fx_presets = p.pitch_note, p.knobs, p.presets
        self.boost = popup_slider(BOOST, 0.0)
        name_w = max(p.name_w, name_of(self.boost).sizeHint().width())
        p.set_name_width(name_w)
        name_of(self.boost).setFixedWidth(name_w)
        self.speed_slot = self._slot(self.speed, p.speed_quick)
        self.volume_slot = self._slot(self.volume, p.volume_quick)
        # the knobs in a grid: one column in Simple's card, two in Advanced's wide panel
        self.knob_slot = QWidget()
        self._knob_grid = QGridLayout(self.knob_slot)
        self._knob_grid.setContentsMargins(0, 0, 0, 0)
        self._knob_grid.setHorizontalSpacing(COL_GAP)
        self._knob_grid.setVerticalSpacing(8)
        self._two_cols = None
        # the preset clicked last, and what it goes back to (liveknobs.before_preset)
        self._before_preset: tuple[str, tuple[dict, tuple[float, float, bool]]] | None = None

        # (Advanced's Speed & loudness: the speed and pitch in one column, the loudness
        # in the other, side by side when there's room (set_two_cols): full-width
        # sliders were too long to aim)
        self.trim_cols = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.trim_cols.setSpacing(COL_GAP)
        tv.addLayout(self.trim_cols)
        tv.addStretch(1)
        speed_col, loud_col = QWidget(), QWidget()
        self.speed_col, self.loud_col = QVBoxLayout(speed_col), QVBoxLayout(loud_col)
        for col_w, col in ((speed_col, self.speed_col), (loud_col, self.loud_col)):
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(8)
            self.trim_cols.addWidget(col_w, 1, Qt.AlignmentFlag.AlignTop)
        self.speed_col.addWidget(self.speed_slot)
        self.speed_col.addWidget(self.pitch)
        # "+4.5 st from the speed" beside Keep pitch, not on a line of its own under
        # Pitch (kept empty while hidden, it left a hole in the column)
        keep_row = QHBoxLayout()
        keep_row.setSpacing(12)
        keep_row.addWidget(self.keep)
        keep_row.addWidget(self.pitch_note, 1)
        self.pitch_note.setContentsMargins(0, 0, 0, 0)
        self.pitch_note.setWordWrap(True)
        self.speed_col.addLayout(keep_row)
        self.loud_col.addWidget(self.volume_slot)
        self.loud_col.addWidget(self.boost)
        self.boost_hint = hint_label("")
        self.loud_col.addWidget(self.boost_hint)
        self.reverse = QCheckBox(_("Play backwards"))
        self.loud_col.addWidget(self.reverse)
        self.set_two_cols(False)

        v.addWidget(self.knob_slot)
        v.addWidget(p.preset_box)
        v.addWidget(p.fx_note)

        self._cards_layout = QVBoxLayout()
        v.addLayout(self._cards_layout)
        self._eq_layout = ev
        self._eq: EqPanel | None = None
        self._rows: dict[str, EffectRow] = {}
        self.groups: list[tuple[QLabel, list[EffectRow]]] = []
        self.addon_hint = hint_label(_("Effects from add-on modules show up here too."))
        v.addWidget(self.addon_hint)
        # Advanced puts this next to Reset effects above the scroll area.
        self.add_effect = QPushButton(_("Add effect"), self.fx_page)
        icons.set_icon(self.add_effect, "plus", size=14)
        self.add_effect.setToolTip(_("Pick an effect to turn on"))
        self.add_effect.hide()
        v.addStretch(1)

        self.load(fx or {})
        p.tuning_edited.connect(self._tuning_moved)
        p.knobs_edited.connect(self._knobs_edited)
        p.volume_edited.connect(self._volume_moved)
        p.preset_clicked.connect(self._fx_preset_clicked)
        self.boost.changed.connect(self._edited)
        self.reverse.toggled.connect(self._edited)
        self.preset.currentIndexChanged.connect(
            lambda __: self._on_preset(self.preset.currentData()))
        # (a click, on the one that's showing too)
        self.preset.activated.connect(lambda __: self._preset_picked(self.preset.currentData()))
        self._matching_preset()

    def ensure_advanced_pages(self):
        if self._eq is not None:
            return
        v, ev = self._cards_layout, self._eq_layout
        self._eq = EqPanel(False, "sounds", "Flat (off)", [0.0] * 7)
        self._eq.lbl_for.hide()
        self._eq.cb_target.hide()
        ev.addWidget(self._eq)
        ev.addStretch(1)

        for etype, cls in voicefx.REGISTRY.items():
            if etype == "pitch":   # the Pitch slider on Trim & speed does this, better
                continue
            if etype == "backdrop":   # sounds behind your voice: the mic's, not a sound's
                continue
            row = EffectRow(cls, {})
            row.changed.connect(lambda t=etype: self._effect_edited(t))
            self._rows[etype] = row
        # in Edit voice's groups, so the long list reads in parts; add-ons' last
        grouped = {t for _t, types in GROUPS for t in types}
        for title, types in (*GROUPS,
                             (ADDON_GROUP, [t for t in self._rows if t not in grouped])):
            rows = [self._rows[t] for t in types if t in self._rows]
            if rows:
                head = section_label(title)
                v.addWidget(head)
                self.groups.append((head, rows))
            for row in rows:
                v.addWidget(row)
        self._load_advanced()
        self._eq.changed.connect(self._eq_edited)

    @property
    def rows(self):
        self.ensure_advanced_pages()
        return self._rows

    @property
    def eq(self) -> EqPanel:
        self.ensure_advanced_pages()
        assert self._eq is not None
        return self._eq

    def set_two_cols(self, on: bool):
        """Speed & loudness and the knobs in two columns (Advanced, wide) or one."""
        if on == self._two_cols:
            return
        self._two_cols = on
        self.trim_cols.setDirection(QBoxLayout.Direction.LeftToRight if on
                                    else QBoxLayout.Direction.TopToBottom)
        knobs = list(self.knobs.values())
        g = self._knob_grid
        for k in knobs:
            g.removeWidget(k)
        rows = (len(knobs) + 1) // 2 if on else len(knobs)
        for i, k in enumerate(knobs):
            g.addWidget(k, i % rows, i // rows)
        for c in range(2):
            g.setColumnStretch(c, 1 if (on or c == 0) else 0)

    @staticmethod
    def _slot(*widgets: QWidget) -> QWidget:
        """Widgets that move together between Simple's cards and Advanced's pages."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        for x in widgets:
            lay.addWidget(x)
        return w

    def show_saves_over(self, over: bool):
        """What Save does to the sound's file (EditControl._saves_over), under the trim.
        Mostly it only picks the part that plays: someone hunted for the cut file."""
        self.trim_kept.setText((
            _("Saving replaces your file with the part between the handles, as an MP3. The "
              "old file goes to the Recycle Bin.") if over else
            _("Your file stays whole: only the part between the handles plays."))
            + " " + line_tip())

    def _new_trim(self, meta: SoundMeta | None, at: int = -1) -> TrimPanel:
        """The trim for `meta`'s sound (its waveform is that sound's). Its peaks come
        from a worker: reading them off a paged-out cache froze Edit for seconds."""
        length = original_length(meta) if meta is not None else 0.0
        trim = TrimPanel([], length)
        self._trim_gen += 1
        if meta is not None and length > 0:
            gen = self._trim_gen

            def work():
                busy.emit(self.peaks_read, gen, original_peaks(meta)[0])
            threading.Thread(target=work, daemon=True, name="edit-waveform").start()
        if at < 0:
            self.trim_layout.addWidget(trim)   # in the layout first: shown with no parent,
        else:
            self.trim_layout.insertWidget(at, trim)
        trim.setVisible(length > 0)     # it flashed up as a window of its own
        self.trim_hint.setVisible(length <= 0)
        self.trim_kept.setVisible(length > 0)
        trim.changed.connect(self._edited)
        trim.wave.picked.connect(self._pick_part)
        trim.wave.level_moved.connect(self._level_moved)
        return trim

    def _on_peaks(self, gen: int, peaks):
        if gen == self._trim_gen:   # still the same sound's trim
            self.trim.wave.set_peaks(peaks)

    def set_sound(self, meta: SoundMeta):
        """Show another sound (Edit sound reused, EditControl.edit): its trim and fx."""
        if self.part is not None:   # (the last sound's splice: back to a whole sound)
            self.part = None
            self.volume.set_value(self._pad_volume)
            self._show_part_mode()
            self.part_picked.emit(None)
        old = self.trim
        self.trim = self._new_trim(meta, self.trim_layout.indexOf(old))
        self.trim_layout.removeWidget(old)
        old.hide()
        old.deleteLater()
        # the window reused: the last sound's deleted preset is gone for good, and the
        # list has the presets saved since (in another Edit window too)
        self._deleted = None
        self._before_preset = None   # (the last sound's)
        self.undo_row.hide()
        self._fill_presets()
        self.load(meta.fx or {})
        self._matching_preset()
        if self.compact:
            self.set_compact(True)
        self.trim_replaced.emit()

    def set_compact(self, on: bool):
        """Advanced's Effects column: only the effects that are on now (Add effect brings
        in more), no group headings. One switched off there stays until the next time
        the list is drawn, so a slip of the mouse doesn't make it vanish."""
        self.compact = on
        shown = 0
        for head, rows in self.groups:
            for row in rows:
                row.setVisible(not on or row.chk.isChecked())
                shown += row.chk.isChecked()
            head.setVisible(not on)
        # two or more on: folded to their names, so they and Add effect fit (as they
        # were, back in Simple)
        for row in self.rows.values():
            if on and shown > 1 and row.chk.isChecked() and not row._folded:
                row.set_folded(True)
                self._folded_here.add(row)
            elif not on and row in self._folded_here:
                row.set_folded(False)
        if not on:
            self._folded_here.clear()
        self.addon_hint.setVisible(not on)
        self.add_effect.setVisible(on)

    def turn_on(self, etype: str, on: bool = True):
        """Add effect's tile: switch `etype` on (open, in view) or off."""
        if not on and self._eq is None:
            self._effects.pop(etype, None)
            self._edited()
            return
        row = self.rows.get(etype)
        if row is None:
            return
        row.chk.setChecked(on)   # (its changed signal edits the fx)
        if on:
            row.setVisible(True)
            row.set_folded(False)
        elif self.compact:
            row.setVisible(False)

    def eq_off(self):
        """The equalizer flat and off (the summary's ×)."""
        self._gains = [0.0] * len(self._gains)
        if self._eq is not None:
            self._eq.set_gains(self._gains, "Flat (off)")
        else:
            self._edited()

    def on_count(self) -> int:
        if self._eq is None:
            return sum(bool(cfg.get("on")) for cfg in self._effects.values())
        return sum(r.chk.isChecked() for r in self._rows.values())

    def load(self, fx: dict):
        """Show settings `fx` (the trim too); a splice picked keeps showing its own."""
        f = soundfx.clean(fx)
        self._whole = {k: f[k] for k in soundfx.PART_FX}
        self._loading = True
        try:
            self.trim.blockSignals(True)
            self.trim.load(f)   # (a splice still picked shows its own: _pick_part)
            self.trim.blockSignals(False)
        finally:
            self._loading = False
        self._voice = f["voice"]
        self._show_voice()
        if self.part is None:
            self._show_knobs(f)
        else:
            self._show_part(self.part)

    def _show_knobs(self, f: dict):
        """The speed, pitch, boost, Play backwards, equalizer, effects and knobs as in
        (cleaned) settings `f`, without `changed`."""
        widgets = (self.speed, self.pitch, self.boost, self.keep, self.reverse)
        for w in widgets:
            w.blockSignals(True)
        ls, lp, lkeep, _lk = self._layer
        keep = not f["tape"] if lkeep is None else lkeep
        self.speed.set_value(f["speed"] * ls)
        self.pitch.set_value(f["pitch"] + lp)
        self.boost.set_value(f["gain_db"])
        self.keep.setChecked(keep)
        self._shown = (f["speed"], f["pitch"], f["tape"],
                       self.speed.value(), self.pitch.value(), keep)
        self.reverse.setChecked(f["reverse"])
        self._gains = list(f["eq"])
        self._effects = dict(f["effects"])
        self._load_advanced()
        for w in widgets:
            w.blockSignals(False)
        self._live = f["live"]
        self._show_live()
        self._boost_hint()
        self._pitch_note()

    def _load_advanced(self):
        eq = self._eq
        if eq is None:
            return
        blocked = eq.blockSignals(True)
        eq.set_gains(self._gains, next((n for n, g in EQ_PRESETS.items() if g == self._gains),
                                        CUSTOM))
        eq.blockSignals(blocked)
        for etype, row in self._rows.items():
            cfg = self._effects.get(etype)
            row.load(cfg if cfg and cfg.get("on") else {"on": False})

    def _eq_edited(self, gains, on, _target, _preset):
        self._gains = list(gains) if on else [0.0] * len(gains)
        self._edited()

    def _effect_edited(self, etype: str):
        row = self._rows[etype]
        if row.chk.isChecked():
            self._effects[etype] = row.state()
        else:
            self._effects.pop(etype, None)
        self._edited()

    def _knobs(self) -> dict:
        """What the speed, pitch, boost, equalizer, effects and knobs say now (soundfx's
        PART_FX: what a splice can have of its own)."""
        speed, pitch, tape = self._own_tuning()
        return {"speed": round(speed, 3), "pitch": round(pitch, 2),
                "tape": tape, "gain_db": round(self.boost.value(), 2),
                "reverse": self.reverse.isChecked(),
                "eq": list(self._gains), "effects": dict(self._effects),
                "live": self._live}

    # ------------------------------------------------------------------ a splice's own
    def _pick_part(self, i):
        """The waveform picked splice `i` (None: the whole sound): the panels show its
        own settings, and edits go to it."""
        wave = self.trim.wave
        i = i if i is not None and 0 <= i < len(wave.splices) else None
        if i is not None and i != self.part:
            usage.used("edit-splice-own")
        if self.part is None and i is not None:   # the whole sound's, kept till it's back
            self._whole = self._knobs()
            self._pad_volume = self.volume.value()
        if i != self.part:   # (a preset clicked off goes back to what THIS one had)
            self._before_preset = None
        self.part = i
        if i is None:
            if not self._loading:   # (load shows the sound's own next)
                self._show_knobs(soundfx.clean(self._whole))
            self.volume.set_value(self._pad_volume)
        else:
            self._show_part(i)
        self._show_part_mode()
        self._light_presets()
        self._matching_preset()
        self.part_picked.emit(i)

    def _show_part(self, i: int):
        p = self.trim.wave.parts[i] if i < len(self.trim.wave.parts) else {}
        self._show_knobs(soundfx.clean({k: p[k] for k in soundfx.PART_FX if k in p}))
        self.volume.set_value(float(p.get("volume", 1.0)) * 100)

    def _show_part_mode(self):
        """A splice's own settings have no voice: that's the whole sound's."""
        on = self.part is None
        self.voice.setEnabled(on and self._pick_voice is not None)
        self.voice_off.setEnabled(on)
        self.voice.setToolTip(_("Says this sound in a voice from the Voice tab, the way your "
                                "mic sounds with it: a voice changer voice, an AI voice or "
                                "your own voice combo") if on else
                              _("A voice is for the whole sound: click outside the splices "
                                "to get back to it"))

    def _level_moved(self, i: int):
        """A splice's level line dragged on the waveform: its Volume slider shows it."""
        if i == self.part:
            p = self.trim.wave.parts[i] if i < len(self.trim.wave.parts) else {}
            self.volume.blockSignals(True)
            self.volume.set_value(float(p.get("volume", 1.0)) * 100)
            self.volume.blockSignals(False)

    def _volume_moved(self):
        if self.part is None:
            self.volume_edited.emit()   # the pad's
        else:
            self._edited()              # the splice's own

    def _save_part(self):
        """The panels' settings into the picked splice's (its fades kept)."""
        wave, i = self.trim.wave, self.part
        if i is None or i >= len(wave.parts):
            return
        old = wave.parts[i]
        wave.parts[i] = soundfx.clean_part({
            **self._knobs(), "volume": self.volume.value() / 100,
            **{k: old[k] for k in ("fade_in", "fade_out", "fade_in_from", "fade_out_to", "line",
                                   "fade_in_to", "fade_out_from")
               if k in old}})

    def set_live_layer(self, speed: float, pitch: float, keep: bool | None, knobs: dict):
        """Live controls' speed, pitch and knobs, on every sound as it plays: the sliders
        show them added to this sound's own, as Live controls show the playing sound's
        own added to theirs (Nightcore there reads 1.30x and Bass +3 here too)."""
        tuning = abs(speed - 1) >= 1e-3 or abs(pitch) >= 1e-3
        layer = (float(speed), float(pitch), bool(keep) if tuning else None,
                 liveknobs.clean({k: v for k, v in (knobs or {}).items()
                               if k != liveknobs.VOLUME.key}))
        if layer == self._layer:
            return
        own = self._knobs()   # read with the old layer
        old, self._layer = self._layer, layer
        if self._moving_layer:   # the splices sound as they did: theirs are their own
            wave = self.trim.wave
            wave.parts = [soundfx.clean_part(_rebased(p, old, layer)) for p in wave.parts]
        if self.part is None:
            self._show_knobs(soundfx.clean(own))
        else:
            self._show_part(self.part)
        self._matching_preset()

    def _move_layer(self, speed: float, pitch: float, keep: bool | None, knobs: dict):
        """Live controls take these values (the window's controller, layer_moved)."""
        self._moving_layer = True
        try:
            self.layer_moved.emit(speed, pitch, keep, knobs)
            self.set_live_layer(speed, pitch, keep, knobs)
        finally:
            self._moving_layer = False
        self._edited()

    def _layer_off(self):
        if self._layer != NO_LAYER:
            self._move_layer(1.0, 0.0, True, {})

    def live_layer(self) -> tuple:
        return self._layer

    def has_live_layer(self) -> bool:
        return self._layer != NO_LAYER

    def put_live_layer(self, layer):
        """Undo: Live controls back as they were (the splices came back with the sound's
        settings: left alone)."""
        speed, pitch, keep, knobs = layer
        self.layer_moved.emit(speed, pitch, keep, knobs)
        self.set_live_layer(speed, pitch, keep, knobs)

    def _tuning_moved(self):
        """Speed, pitch or Keep pitch moved. While Live controls have a speed or pitch on,
        the main track's are theirs: the sliders and Live controls are one setting, and
        taking it off leaves the sound as it was (never its opposite, saved on the sound).
        A splice's are its own."""
        if self.part is not None or self._layer[2] is None or self._shown is None:
            self._edited()
            return
        own_speed, own_pitch, tape = self._shown[:3]
        speed, pitch, keep = self.panel.values()
        self._shown = (own_speed, own_pitch, tape, speed, pitch, keep)
        self._move_layer(speed / own_speed, pitch - own_pitch, keep, self._layer[3])

    def _own_tuning(self) -> tuple[float, float, bool]:
        """(speed, pitch, tape) of the sound's own: the sliders less Live controls'.
        A slider not moved since it was shown gives back the value it showed. Moved under
        a speed from Live controls: what's left must sound like the sliders, so it raises
        the pitch as theirs does when Keep pitch is off."""
        ls, lp, _keep, _k = self._layer
        speed, pitch, keep = self.speed.value(), self.pitch.value(), self.keep.isChecked()
        sh = self._shown
        moved = sh is None or abs(speed - sh[3]) >= 1e-6
        own_speed = sh[0] if sh and not moved else speed / ls
        own_pitch = sh[1] if sh and abs(pitch - sh[4]) < 1e-6 else pitch - lp
        layered = moved and abs(ls - 1) >= 1e-3
        tape = sh[2] if sh and keep == sh[5] and not layered else not keep
        if layered and abs(own_speed - 1) < 1e-3:
            tape = False
        return (min(max(own_speed, soundfx.SPEED_RANGE[0]), soundfx.SPEED_RANGE[1]),
                min(max(own_pitch, soundfx.PITCH_RANGE[0]), soundfx.PITCH_RANGE[1]), tape)

    def set_own_speed(self, speed: float):
        """The sound's own speed to `speed` (keep pitch back on), shown with Live
        controls' on top."""
        ls, _lp, lkeep, _k = self._layer
        self._set_tuning(speed * ls, self.pitch.value(),
                         True if lkeep is None else self.keep.isChecked())

    def set_own_pitch(self, pitch: float):
        self.pitch.set_value(pitch + self._layer[1])

    def _with_layer(self, amounts: dict, sign: int) -> dict:
        """Knob `amounts` with Live controls' added (sign 1) or taken off (-1)."""
        out = dict(amounts)
        for q in liveknobs.PARAMS:
            v = out.get(q.key, 0.0) + sign * self._layer[3].get(q.key, 0.0)
            out[q.key] = min(max(v, q.lo), q.hi)
        return liveknobs.clean(out)

    def _show_live(self):
        """The sound's Live controls stages on the knobs (merged into one set), with
        Live controls' own on top."""
        self.panel.set_knobs(self._with_layer(soundfx.live_merged(self._live), 1))
        self._light_presets()

    def knob_values(self) -> dict[str, float]:
        """The Live controls knobs that are off 0 (as shown: Live controls' added)."""
        return self.panel.knob_values()

    def own_knobs(self) -> dict[str, float]:
        """The knobs the sound has of its own: shown, less Live controls'."""
        return self._with_layer(self.knob_values(), -1)

    def set_own_knob(self, key: str, value: float):
        self.knobs[key].set_value(value + self._layer[3].get(key, 0.0))

    def _knobs_edited(self):
        """A knob moved. One Live controls have on, on the main track: theirs moves
        (_tuning_moved says why). Else it's this one's own: its Live controls stages become
        one, these knobs less Live controls' (and the volume they were saved with, which
        has no slider here)."""
        ls, lp, lkeep, layer = self._layer
        shown = self.knob_values()
        if self.part is None and layer:
            own = soundfx.live_merged(self._live)
            layer = liveknobs.clean({k: shown.get(k, 0.0) - own.get(k, 0.0) for k in layer})
        vol = 1.0
        for st in self._live:
            vol *= st.get(liveknobs.VOLUME.key, liveknobs.VOLUME.default) / 100
        own = {}
        for q in liveknobs.PARAMS:
            own[q.key] = min(max(shown.get(q.key, 0.0) - layer.get(q.key, 0.0), q.lo), q.hi)
        stage = liveknobs.clean({**own, liveknobs.VOLUME.key: vol * 100})
        self._live = [stage] if stage else []
        if layer != self._layer[3]:
            self._move_layer(ls, lp, lkeep, layer)
        else:
            self._edited()

    def _fx_preset_on(self, name: str) -> bool:
        """The knobs (and the speed and pitch, if it sets them) are the preset's, as
        Live controls lights it."""
        p = liveknobs.PRESETS[name]
        want = liveknobs.clean(p)
        want.pop(liveknobs.VOLUME.key, None)
        if self.knob_values() != want:
            return False
        t = liveknobs.tuning(p)
        return t is None or (abs(self.speed.value() - t[0]) < 1e-3
                             and abs(self.pitch.value() - t[1]) < 1e-3
                             and self.keep.isChecked() == t[2])

    def _light_presets(self):
        self.panel.light(self._fx_preset_on)

    def _set_tuning(self, speed: float, pitch: float, keep: bool):
        self.panel.set_tuning(speed, pitch, keep)

    def _preset_picked(self, name: str):
        """A preset picked from the list on the main track: the sound is that and nothing
        else, so Live controls' don't stay on top of it (None: plain; Nightcore: not
        1.69x). The one already showing changes nothing."""
        p = soundfx.PRESETS.get(name) or (self.mine.get(name[len(MINE):])
                                          if name.startswith(MINE) else None)
        if self.part is None and p and soundfx.key(self._heard()) != soundfx.key(p):
            self._layer_off()

    def _heard(self) -> dict:
        """What the panels show (the sound's, or a picked splice's), with Live controls'."""
        own = self._untrimmed()
        if self._layer == NO_LAYER:
            return own
        speed, pitch, keep = self.panel.values()
        knobs = self.knob_values()
        return soundfx.clean({**own, "speed": speed, "pitch": pitch,
                              "tape": not keep and abs(speed - 1) >= 1e-3,
                              "live": [knobs] if knobs else []})

    def _under_layer(self, p: dict) -> dict:
        """Settings of a splice's own that sound like `p` with Live controls' on top."""
        f = soundfx.clean(p)
        if self._layer == NO_LAYER:
            return f
        ls, lp, lkeep, _k = self._layer
        stage = self._with_layer(soundfx.live_merged(f["live"]), -1)
        speed = f["speed"] / ls
        return soundfx.clean({**f, "speed": speed, "pitch": f["pitch"] - lp,
                              "tape": (f["tape"] if lkeep is None else not lkeep)
                              and abs(speed - 1) >= 1e-3,
                              "live": [stage] if stage else []})

    def _fx_preset_clicked(self, name: str, on: bool):
        """Live controls' preset: sets its knobs, and its speed and pitch when it has
        them; clicked again (lit), back to how they were before it. Picked while another
        is on, it takes that one's place. On the main track while Live controls are on,
        it's clicked there (_tuning_moved says why), unless the sound has some of its
        own under them: both together would never be the preset, so theirs go off."""
        usage.used("edit-preset")
        own_speed, own_pitch, _tape = self._own_tuning()
        if (self.part is None and self._layer != NO_LAYER
                and (self.own_knobs() or abs(own_speed - 1) >= 1e-3
                     or abs(own_pitch) >= 1e-3)):
            self._layer_off()
        if self.part is None and self._layer != NO_LAYER:
            self._moving_layer = True
            try:
                self.layer_preset.emit(name, on)
            finally:
                self._moving_layer = False
            self._edited()
            return
        p = liveknobs.PRESETS[name]
        t = liveknobs.tuning(p)
        if on:
            was = self._before_preset
            if was is None:   # (one the sound was saved with)
                was = next(((n, ({}, (1.0, 0.0, True))) for n in liveknobs.PRESETS
                            if self._fx_preset_on(n)), None)
            before = liveknobs.before_preset(p, self.knob_values(), self.panel.values(),
                                          (liveknobs.PRESETS[was[0]], was[1]) if was else None)
            self._before_preset = (name, before)
            knobs = p
            self._set_tuning(*(t if t is not None else before[1]))
        else:
            was, self._before_preset = self._before_preset, None
            knobs, before_tuning = (was[1] if was and was[0] == name
                                    else ({}, (1.0, 0.0, True)))
            if t is not None:
                self._set_tuning(*before_tuning)
        self.panel.set_knobs(knobs)
        self._knobs_edited()

    def _show_voice(self):
        from soundboard.features.sounds.voicepicker import describe
        self.voice.setText(describe(self._voice) if self._voice else _("Pick a voice"))
        self.voice_off.setVisible(bool(self._voice))

    def set_voice(self, voice: dict):
        """Put a voice on the sound ({} takes it off)."""
        self._voice = soundfx.clean_voice(voice)
        self._show_voice()
        self._edited()

    def _open_voices(self):
        if self._pick_voice is None:
            return
        got = self._pick_voice(self._voice)
        if got is not None:
            self.set_voice(got)

    def fx(self) -> dict:
        knobs = self._knobs() if self.part is None else self._whole
        f = {**self.trim.trim_fx(), **knobs, "voice": self._voice}
        # (splices only marked change nothing, but stay with the sound)
        return {} if soundfx.is_neutral(f) and not f["splices"] else soundfx.clean(f)

    def _boost_hint(self):
        db = self.boost.value()
        self.boost_hint.setText(_("⚠ Very loud: this clips on purpose (deep-fried territory). "
                                  "Preview it at low volume first.") if db > 6 else
                                _("Above 0 dB the sound gets louder until it clips."))

    def _edited(self):
        if self.part is not None and not self._loading:
            self._save_part()
        self._boost_hint()
        self._pitch_note()
        self._light_presets()
        self._matching_preset()
        self.changed.emit()

    def _pitch_note(self):
        self.panel.show_pitch_note()

    def _untrimmed(self) -> dict:
        """What the panels show (the sound's, or a picked splice's): no trim, no voice
        (a layer of its own: presets don't set it). Live controls' knobs are effects:
        Advanced's Effects column."""
        return soundfx.clean(self._knobs())

    def _matching_preset(self):
        cur = soundfx.key(self._heard())   # a preset never changes the trim
        name = next((n for n, p in soundfx.PRESETS.items() if soundfx.key(p) == cur),
                    next((MINE + n for n, p in self.mine.items() if soundfx.key(p) == cur),
                         CUSTOM))
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(max(0, self.preset.findData(name)))
        self.preset.blockSignals(False)
        self.delete_preset.setVisible(name.startswith(MINE))

    def _fill_presets(self):
        """The built-in presets (Live controls' first, by their shown names), then yours
        (Live controls' too: the same list), then Custom."""
        self.mine = mypresets.load("sound")
        self._mine_live = set()   # yours that are Live controls' (saved as "live")
        for name, p in mypresets.load("live").items():
            if mypresets.find("sound", name) is None:
                self.mine[name] = soundfx.from_live(p)
                self._mine_live.add(name)
        self.preset.blockSignals(True)
        self.preset.clear()
        for name in soundfx.PRESETS:
            self.preset.addItem(preset_name(name), name)
        if self.mine:
            self.preset.insertSeparator(self.preset.count())
            for name in self.mine:
                self.preset.addItem(name, MINE + name)
        self.preset.addItem(_("Custom"), CUSTOM)
        self.preset.blockSignals(False)

    def _ask_preset_name(self, text: str) -> str:
        """A name for one of your presets, or "" if cancelled. A built-in preset's name
        is taken; so is another of yours, unless you agree to replace it."""
        title, parent = _("Save as preset"), self.fx_page.window()
        builtin = {n.casefold() for n in (*soundfx.PRESETS, *map(preset_name, soundfx.PRESETS))}
        while True:
            name = mypresets.clean_name(modalframe.ask_text(parent, title, _("Name:"), text) or "")
            if not name:
                return ""
            if name.casefold() in builtin:
                modalframe.notice(parent, title, _(
                    "“{name}” is a built-in preset's name. Pick another one.", name=name))
                text = name
                continue
            other = mypresets.find("sound", name) or mypresets.find("live", name)
            if other is None:
                return name
            if modalframe.confirm(parent, title, _(
                    "You already have a preset called “{name}”. Replace it?", name=other),
                    _("Replace")):
                return other
            text = name

    def _save_preset(self):
        """"Save as preset": these effects (not the trim or the voice) under a name, in
        the Preset list of every sound from now on, and in Live controls' My presets
        too when it can play them (speed, pitch and the knobs only)."""
        parent = self.fx_page.window()
        live = soundfx.to_live(self._untrimmed())
        if mypresets.full("live" if live is not None else "sound"):
            modalframe.notice(parent, _("Save as preset"), ngettext(
                "You have {n} preset, the most there can be. Delete one first.",
                "You have {n} presets, the most there can be. Delete one first.",
                mypresets.MAX_PRESETS))
            return
        n, base = 1, _("My preset")
        while mypresets.find("sound", f"{base} {n}"):
            n += 1
        name = self._ask_preset_name(f"{base} {n}")
        if name:   # (one name, one kind: an old one of the other kind goes)
            for kind in mypresets.KINDS:
                if mypresets.find(kind, name) is not None:
                    mypresets.remove(kind, mypresets.find(kind, name) or name)
        if name and (mypresets.put("live", name, live) if live is not None
                     else mypresets.put("sound", name, self._untrimmed())):
            self._fill_presets()
            self._matching_preset()
            busy.flash(self.save_preset, _("✓ Saved"))

    def _delete_preset(self):
        """Take the picked preset of yours out; Undo puts it back until the dialog
        closes."""
        name = str(self.preset.currentData() or "")
        if not name.startswith(MINE):
            return
        name = name[len(MINE):]
        kind = "live" if name in self._mine_live else "sound"
        got = mypresets.remove(kind, name)
        if got is None:
            return
        self._deleted = (kind, name, *got)
        self.undo_text.setText(_("Deleted “{name}”", name=name))
        self.undo_row.show()
        self._fill_presets()
        self._matching_preset()

    def _undo_delete(self):
        if self._deleted is not None:
            kind, name, at, p = self._deleted
            mypresets.put(kind, name, p, at)
        self._deleted = None
        self.undo_row.hide()
        self._fill_presets()
        self._matching_preset()

    def reset_all(self):
        """Every effect off, the voice too (the trim stays), and Live controls' over this
        sound, the splices' own too. A splice picked: just its own."""
        self._before_preset = None
        self._layer_off()
        if self.part is not None:
            self._show_knobs(soundfx.neutral())
            self.volume.set_value(100)
            self._edited()
            return
        self.trim.wave.clear_own()
        self.load(self.trim.trim_fx())
        self._matching_preset()
        self.changed.emit()

    def _on_preset(self, name: str):
        usage.used("edit-preset")
        self._before_preset = None
        p = soundfx.PRESETS.get(name) or (self.mine.get(name[len(MINE):])
                                          if name.startswith(MINE) else None)
        if p and self.part is not None:   # on the picked splice only, and just that heard
            self._show_knobs(self._under_layer(p))
            self._edited()
        elif p:
            self.load({**p, **self.trim.trim_fx(), "voice": self._voice})
            self.changed.emit()
        self.delete_preset.setVisible(name.startswith(MINE))


class EditDialog(EditDialogParts, QDialog):
    """Edit one sound. Nothing is written to the SoundMeta until `apply()`;
    `hotkeys_changed` fires after a capture so the owner can re-register the (paused)
    global hotkeys. After exec(), `as_copy` says whether "Save a copy" was
    chosen (then apply() goes onto the copy, and the original stays as it was).

    preview_cb(sid, volume, fx, (fade_in, fade_out, levels), done) plays the sound, with
    these (unsaved) effects and fades, to your headphones only."""
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose work
    hotkeys_changed = Signal()
    picture_fetched = Signal(int, object, str)   # (which try, QImage or None, why not)
    source_forgotten = Signal(object)   # Details → Delete info: saved at once, Save or Cancel
    effects_reset = Signal()      # Reset effects: a playing sound goes plain at once
    advanced_changed = Signal(bool)   # the Simple | Advanced switch was clicked
    splice_saved = Signal(object, str)   # a splice's menu: (its effects, name) as a new pad
    volume_line_changed = Signal()   # its volume line (set_volume_line)

    def __init__(self, meta: SoundMeta, hotkeys: Hotkeys, preview_cb, parent=None,
                 tab: str = "sound", others=None, pick_voice=None, save_hook=None,
                 stop_render=None, advanced: bool = False):
        """save_hook(dialog) -> True when Save was handled and the window stays open (a
        slow render, shown here: show_render); stop_render(sid): its ✕. `advanced`:
        open in the Advanced view (features/sounds/editadvanced.py)."""
        super().__init__(parent)
        self.save_hook, self.stop_cb = save_hook, stop_render
        fit.watch(self)   # grows to fit its text (ui/kit/fit.py)
        # but its edges drag: Advanced is a big window, and on a small screen it has to
        # go smaller than it opened (its pages scroll, so a bigger one leaves no gaps)
        self.setWindowFlag(Qt.WindowType.MSWindowsFixedSizeDialogHint, False)
        self.setWindowTitle(_("Edit sound"))
        self.meta = meta
        self.others = others   # () -> every sound on the board, for the same-name warning
        self.hotkeys = hotkeys
        self.hotkey = meta.hotkey
        self.color = meta.color
        self.as_copy = False
        lay = self._lay = QVBoxLayout(self)
        # Simple: one page that scrolls, no tabs (the few controls people use; the
        # rest is in Advanced, and the summary at its top shows whatever is on)
        self.simple = QScrollArea()
        self.simple.setWidgetResizable(True)
        self.simple.setFrameShape(QScrollArea.Shape.NoFrame)
        lay.addWidget(self.simple, 1)
        self.switch = ModeSwitch(False)   # Simple | Advanced, at the page's top
        self.switch.picked.connect(self._switch_picked)
        self.adv: AdvancedView | None = None   # made the first time Advanced is picked
        self.adv_scroll: QScrollArea | None = None   # around it: a screen too small for it
        self._simple_size: QSize | None = None

        # Simple, top to bottom: how the pad looks (picture, name, colour), its trim,
        # how it plays (the rare options folded), then its speed and effects. Every
        # card fills the page's width; long translations wrap their rows (Flow).
        basics = QWidget()
        page = self._page = QVBoxLayout(basics)
        page.setContentsMargins(2, 2, 8, 2)   # (room for the scroll bar)
        page.setSpacing(10)
        self._head = QHBoxLayout()   # Bun, "Edit sound" and what's on, the switch
        self._head.setSpacing(8)
        page.addLayout(self._head)

        def card(title: str = "") -> QVBoxLayout:
            c = QFrame()
            c.setProperty("soundEditor", True)
            c.setObjectName("setcard")   # (its buttons and boxes keep their fill)
            v = QVBoxLayout(c)
            v.setContentsMargins(14, 12, 14, 14)
            v.setSpacing(8)
            if title:
                v.addWidget(section_label(title))
            page.addWidget(c)
            return v

        def labelled(text: str, *fields: QWidget) -> QWidget:
            """A label and its fields as one piece of a Flow row (they wrap together)."""
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            if text:
                lbl = QLabel(text)
                lbl.setObjectName("muted")
                lbl.setBuddy(fields[0])
                h.addWidget(lbl)
            for f in fields:
                h.addWidget(f)
            return w

        # ---- the pad: its picture beside its name, colours and where it came from
        look = card()
        g = self._look = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(14)
        g.setVerticalSpacing(6)
        g.setColumnStretch(1, 1)
        look.addLayout(g)
        self.picture: QImage | str | None = None   # None: as it is, "": removed
        self._pic_gen = 0
        self.pic_view = QLabel()   # the picture as it'll be on Save (or the pad's colour)
        self.pic_view.setFixedSize(THUMB, THUMB)
        self.pic_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pic_view.setAccessibleName(_("Picture"))
        g.addWidget(self.pic_view, 0, 0, 4, 1, Qt.AlignmentFlag.AlignTop)
        name_lbl = QLabel(_("Name"))
        name_lbl.setObjectName("muted")
        g.addWidget(name_lbl, 0, 1)
        self.name = QLineEdit(meta.name)
        f = self.name.font()
        f.setPointSizeF(f.pointSizeF() + 1.5)
        f.setWeight(QFont.Weight.DemiBold)
        self.name.setFont(f)
        self.name.setCursorPosition(0)   # a long name shows its start; it scrolls in its box
        name_lbl.setBuddy(self.name)
        g.addWidget(self.name, 1, 1)
        hotkey_label = QLabel(_("Hotkey"))
        hotkey_label.setObjectName("muted")
        g.addWidget(hotkey_label, 0, 2)
        # same name as another pad: allowed, but two "Airhorn"s are hard to tell apart
        self.name_hint = hint_label(_("⚠ Another sound already has this name."))
        self.name_hint.hide()
        g.addWidget(self.name_hint, 2, 1)
        self.name.textChanged.connect(self._check_name)
        self.name.textChanged.connect(self._update_title)
        self._update_title()

        # Change picture ▾ (a file, a link, remove), then the colours; they wrap
        crow_w = QWidget()
        crow = Flow(crow_w, gap=5)
        self.btn_picture = QPushButton(_("Change picture"))
        icons.set_icon(self.btn_picture, "image")
        pic_menu = QMenu(self.btn_picture)
        pic_menu.setToolTipsVisible(True)
        self.btn_pic_file = pic_menu.addAction(_("From a file…"))
        self.btn_pic_file.setToolTip(_("From a file (you can also drop a picture on the pad)"))
        icons.set_icon(self.btn_pic_file, "folder")
        self.btn_pic_file.triggered.connect(
            lambda: (usage.used("pad-picture-file"), self._picture_from_file()))
        self.btn_pic_link = pic_menu.addAction(_("From a link…"))
        self.btn_pic_link.setToolTip(
            _("From a link: a picture's address, a YouTube video or a web page"))
        icons.set_icon(self.btn_pic_link, "browser")
        self.btn_pic_link.triggered.connect(
            lambda: (usage.used("pad-picture-link"), self._picture_from_link()))
        self.btn_pic_link.setVisible(not net.offline())   # no dead entry
        self.btn_pic_clear = pic_menu.addAction(_("Remove picture"))
        icons.set_icon(self.btn_pic_clear, "trash")
        self.btn_pic_clear.triggered.connect(lambda: self._set_picture(""))
        self.btn_picture.setMenu(pic_menu)
        crow.addWidget(self.btn_picture)
        self.pic_note = QLabel()   # "Getting the picture…"
        self.pic_note.setObjectName("muted")
        crow.addWidget(self.pic_note)
        rule = QFrame()
        rule.setObjectName("rule")   # (a card's thin divider)
        rule.setFixedSize(1, 24)
        rule.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        crow.addWidget(rule)
        self.swatches = []
        self.swatch_group = QButtonGroup(self)   # exclusive: one colour is checked
        for c in PAD_COLORS:
            b = QPushButton()
            b.setFixedSize(24, 24)
            b.setCheckable(True)
            name = COLOUR_NAMES.get(c, c)
            b.setToolTip(name)
            b.setAccessibleName(_("{name} colour", name=name))
            b.clicked.connect(lambda __=False, c=c: self._set_color(c))
            self.swatch_group.addButton(b)
            self.swatches.append((b, c))
            crow.addWidget(b)
        # any other colour: a colour wheel; the button wears the custom colour once picked
        self.custom_swatch = QPushButton()
        self.custom_swatch.setFixedSize(24, 24)
        self.custom_swatch.setCheckable(True)
        self.custom_swatch.setToolTip(_("Custom colour…"))
        self.custom_swatch.setAccessibleName(_("Custom colour"))
        self.custom_swatch.clicked.connect(self._pick_custom)
        self.swatch_group.addButton(self.custom_swatch)
        crow.addWidget(self.custom_swatch)
        g.addWidget(crow_w, 3, 1, 1, 2)
        self.picture_fetched.connect(self._on_picture_fetched)

        # where a downloaded sound came from (soundboard.sounds.sourceinfo), under them
        self._source_at = 4
        self.btn_source = self.source_row = None
        self._fill_source()

        # ---- the trim, right under its name: the part of the sound that plays
        self.simple_trim = card(_("Trim"))

        # ---- how it plays: the hotkey is what most people open this for
        play = card(_("Playback"))
        # the pad's volume: shown as Live controls' slider in the Speed & loudness card
        # (effects.volume, with its typed value and quick buttons); kept here
        self.vol = QSlider(Qt.Orientation.Horizontal, self)
        self.vol.setRange(0, 200)
        self.vol.setValue(round(meta.volume * 100))   # int() made 0.29 read as 28 %
        self.vol.hide()

        self.hk_btn = QPushButton()
        self.hk_btn.clicked.connect(self._capture)
        self.hk_btn.setAccessibleName(_("Hotkey"))
        icons.set_icon(self.hk_btn, "keyboard")
        self.hk_btn.setMinimumWidth(140)   # room for "Ctrl+Shift+F12", not the whole row
        self.hk_clear = QPushButton(_("Clear"))
        self.hk_clear.setProperty("quiet", True)
        self.hk_clear.clicked.connect(lambda: self._set_hk(""))
        # no hotkey, nothing to clear: hidden then, its place kept (nothing moves when
        # a key is set)
        keep = self.hk_clear.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.hk_clear.setSizePolicy(keep)
        self._set_hk(self.hotkey)

        self.mode = QComboBox()
        # the default stops the other sounds (an old "solo" sound shows as it too)
        self.mode.addItem(_("Solo: stops the other sounds first (loops keep playing)"), "restart")
        self.mode.addItem(_("Overlap: every press plays a new copy"), "overlap")
        self.mode.addItem(_("Toggle: press again stops it"), "toggle")
        self.mode.addItem(_("Queue: waits for the sounds playing to finish"), "queue")
        self.mode.setCurrentIndex(max(0, self.mode.findData(meta.mode)))
        no_wheel(self.mode)

        self.loop = QCheckBox(_("Loop until stopped"))
        self.loop.setChecked(meta.loop)
        prow_w = QWidget()
        prow = Flow(prow_w, gap=16)   # one line when it fits, labelled rows when not
        hotkey_label.setBuddy(self.hk_btn)
        g.addWidget(labelled("", self.hk_btn, self.hk_clear), 1, 2)
        prow.addWidget(labelled(_("On press"), self.mode))
        prow.addWidget(self.loop)
        play.addWidget(prow_w)

        # the rare ones, folded: hold, only others, then the fades, wait and cooldown.
        # Folded, the line says which of them are on (why a pad plays differently)
        mrow = QHBoxLayout()
        mrow.setSpacing(8)
        self.more = QPushButton(_("More playback options"))
        self.more.setProperty("quiet", True)
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        icons.set_icon(self.more, "fold", "muted", size=14)
        self.more.clicked.connect(lambda: self._show_more(self.timing.isHidden()))
        self.more.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        mrow.addWidget(self.more)
        self.more_note = QLabel()
        self.more_note.setObjectName("muted")
        self.more_note.setWordWrap(True)
        mrow.addWidget(self.more_note, 1)
        mrow.addStretch(0)
        play.addLayout(mrow)

        self.timing = QWidget()   # behind More playback options
        tv = QVBoxLayout(self.timing)
        tv.setContentsMargins(0, 4, 0, 0)
        tv.setSpacing(10)
        self.hold = QCheckBox(_("Hold to play: stops when you let go of its hotkey"))
        self.hold.setToolTip(_("Plays only while its hotkey or MIDI pad is held down, like an "
                               "air horn. Clicking the pad still plays it through."))
        self.hold.setChecked(meta.hold)
        tv.addWidget(self.hold)
        self.only_them = QCheckBox(_("Only others hear it, not played in my headphones"))
        self.only_them.setToolTip(_("It still goes out to others (Discord, the game, OBS…); you "
                                    "just don't hear it yourself (Preview still plays it to you)"))
        self.only_them.setChecked(meta.only_them)
        tv.addWidget(self.only_them)
        tv.addWidget(section_label(_("Timing")))
        tg = QGridLayout()
        tg.setHorizontalSpacing(24)
        tg.setVerticalSpacing(12)
        tv.addLayout(tg)
        # its volume line (SoundMeta.volume_line), dragged on the waveform; the Fade
        # sliders set its fades (and follow it)
        self.volume_line = [list(pt) for pt in meta.volume_line]
        self._lining = False   # the sliders being set from the line (or a load)
        self.fade_in = self._fade_cell(tg, 0, 0, _("Fade in"), meta.fade_in,
                                       _("Starts silent and rises to full volume over this long"))
        self.fade_out = self._fade_cell(tg, 0, 1, _("Fade out"), meta.fade_out,
                                        _("Stopping it fades it out over this long instead of "
                                          "cutting it; a sound that isn't looping also fades "
                                          "over its last seconds. Stop everything still cuts "
                                          "straight away."))
        self.delay = self._fade_cell(tg, 1, 0, _("Wait first"), meta.delay,
                                     _("Waits this long after the press before it plays, say "
                                       "for a punchline. Stop everything cancels it."),
                                     MAX_DELAY_S)
        self.cooldown = self._fade_cell(tg, 1, 1, _("Cooldown"), meta.cooldown,
                                        _("After it starts, presses are ignored for this long, "
                                          "so nobody can spam it"), MAX_COOLDOWN_S)
        play.addWidget(self.timing)
        self.timing.hide()
        for chk in (self.hold, self.only_them):
            chk.toggled.connect(self._more_note)
        for sl in (self.fade_in, self.fade_out, self.delay, self.cooldown):
            sl.valueChanged.connect(self._more_note)
        self._set_color(self.color)

        # ---- its speed and loudness, then its effects (Reset effects at the end of
        # that card's heading: it goes to Advanced's Effects with them)
        self.simple_speed = card(_("Speed & loudness"))
        fx_card = QFrame()
        fx_card.setObjectName("setcard")
        fx_card.setProperty("soundEditor", True)
        self.simple_fx = QVBoxLayout(fx_card)
        self.simple_fx.setContentsMargins(14, 12, 14, 14)
        self.simple_fx.setSpacing(8)
        self._fx_head = QHBoxLayout()
        self._fx_head.setSpacing(8)
        self._fx_head.addWidget(section_label(_("Effects")))
        self._fx_head.addStretch(1)
        self.simple_fx.addLayout(self._fx_head)
        page.addWidget(fx_card)
        page.addStretch(1)

        self.effects = EffectsPanel(
            meta.fx, meta, (lambda v: pick_voice(v, self)) if pick_voice else None)
        self.effects.setParent(self)
        eff = self.effects
        self.simple_trim.addWidget(eff.trim_box)
        # Advanced's pages (its sections); Simple doesn't show them. Kept hidden under
        # the window, never parentless: freeing the window frees them (a parentless page
        # outlived every spare Edit sound a theme switch dropped)
        self._fx_scrolls = []
        for pg in (eff.trim_page, eff.fx_page, eff.eq_page):
            scroll = QScrollArea(self)
            scroll.hide()
            scroll.setWidgetResizable(True)
            scroll.setWidget(pg)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            self._fx_scrolls.append(scroll)
        self.effects.trim_replaced.connect(lambda: self.adv and self.adv.retrim())
        # the Volume slider is the pad's
        eff.volume.set_value(self.vol.value())
        eff.volume_edited.connect(lambda: self.vol.setValue(round(eff.volume.value())))
        self.vol.valueChanged.connect(   # (a splice picked: the slider is its own then)
            lambda val: eff.part is None and abs(eff.volume.value() - val) > 0.5
            and eff.volume.set_value(val))

        # the top: Bun at his DJ desk, "Edit sound" over what's on (a chip each, ×
        # takes it off), then the switch. The name is in its own box below: a long
        # one here pushed the trim off a small window
        self.summary = Summary(eff)
        self.summary.set_sound(meta)
        self.bun = bunacts.EditBunny()
        self.bun.set_height(44)
        self._head.addWidget(self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(4)
        words.addStretch(1)
        self.title = QLabel(_("Edit sound"))
        self.title.setObjectName("helptitle")
        words.addWidget(self.title)
        words.addWidget(self.summary)
        words.addStretch(1)
        self._head.addLayout(words, 1)
        self._head.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.simple.setWidget(basics)
        self._place(False)
        self._more_note()

        # Undo / Redo (the system's keys: Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y) for the trim,
        # the effects and the fades; a drag is one step. A text box keeps its own.
        self._history: list[tuple[str, int, int, str, str]] = []
        self._hpos = 0
        self._restoring = False
        self._htimer = QTimer(self)
        self._htimer.setSingleShot(True)
        self._htimer.setInterval(HISTORY_MS)
        self._htimer.timeout.connect(self._record)

        # what the effects add up to, on its own line (hidden when there are none)
        self.fx_note = QLabel()
        self.fx_note.setObjectName("muted")
        self.fx_note.setWordWrap(True)
        # its line kept while it's empty: an effect switched on showed it, the pages
        # above lost its height and their scroll bars flashed on and off
        keep_line = self.fx_note.sizePolicy()
        keep_line.setRetainSizeWhenHidden(True)
        self.fx_note.setSizePolicy(keep_line)
        lay.addWidget(self.fx_note)
        # while the playing sound is made again with the changed effects (show_live)
        self.live_bar = QProgressBar()
        self.live_bar.setObjectName("downloadprogress")   # the theme's thin bar
        self.live_bar.setRange(0, 1000)
        self.live_bar.setTextVisible(False)
        self.live_bar.setFixedHeight(4)
        self.live_bar.setAccessibleName(_("Applying to the playing sound"))
        # its line is kept too: dragging the trim of a playing sound shows and hides it
        # again and again, and the waveform jumped under the pointer each time
        keep_line = self.live_bar.sizePolicy()
        keep_line.setRetainSizeWhenHidden(True)
        self.live_bar.setSizePolicy(keep_line)
        self.live_bar.hide()
        lay.addWidget(self.live_bar)
        measured(self.fx_note, self._note_room)
        self.effects.changed.connect(self._fx_note)
        self.effects.changed.connect(self._tune_bun)
        self._tune_bun()
        self._fx_note()

        # the footer, the same in both views: Preview on the left; Cancel and Save on
        # the right, Save's ▾ beside it for Save a copy
        prev = self.btn_preview = QPushButton(_("Preview"))
        icons.set_icon(prev, "headphones")
        prev.setToolTip(_("Preview (only you hear it)"))
        prev.setAccessibleName(_("Preview (only you hear it)"))

        def play_preview(_checked=False, fx: dict | None = None):
            """With `fx`: the sound with those effects (one splice), not the draft's."""
            busy.set_busy(prev, True)
            self._say(_("Rendering the effects…"), 0)

            def done(ok, ms=1500):
                busy.set_busy(prev, False)
                if ok:
                    self._say(_("▶  Playing"), ms)
                else:   # the window's corner card says why: the summary comes back
                    self._saying = False
                    self._fx_note()
            got = preview_cb(self.meta.id, self.vol.value() / 100,
                             self.effects.fx() if fx is None else fx, self.fade_line(), done)
            if got != "rendering":
                busy.set_busy(prev, False)
                self._say(_("Not loaded yet: try again in a moment") if got == "missing"
                          else _("▶  Playing"), 1500)
        prev.clicked.connect(play_preview)
        self.play_preview = play_preview

        foot = self._bb = QWidget()   # Cancel, Save ▾ (hidden while a render shows)
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(8)
        self.btn_cancel = QPushButton(_("Cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        fl.addWidget(self.btn_cancel)
        save_pair = QHBoxLayout()
        save_pair.setSpacing(0)   # one control in two halves, each with its own focus ring
        self.btn_save = QPushButton(_("Save"))
        self.btn_save.setObjectName("primary")   # the one filled button
        self.btn_save.setProperty("split", "left")
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(lambda: self._save(False))
        save_pair.addWidget(self.btn_save)
        self.btn_save_more = QPushButton()
        self.btn_save_more.setObjectName("primary")
        self.btn_save_more.setProperty("split", "right")
        self.btn_save_more.setAutoDefault(False)
        icons.set_icon(self.btn_save_more, "fold_open", "on_accent", size=14)
        self.btn_save_more.setToolTip(_("More ways to save"))
        self.btn_save_more.setAccessibleName(_("More ways to save"))
        save_menu = self._save_menu = QMenu(self.btn_save_more)
        save_menu.setToolTipsVisible(True)
        self.btn_copy = save_menu.addAction(_("Save a copy"))
        self.btn_copy.setToolTip(_("Keep this sound as it is and add the edited version as "
                                   "a new pad"))
        icons.set_icon(self.btn_copy, "copy")
        self.btn_copy.triggered.connect(lambda: self._save(True))
        self.btn_save_more.clicked.connect(self._open_save_menu)
        save_pair.addWidget(self.btn_save_more)
        # its icon made the arrow half 1 px taller than Save and Cancel
        self.btn_save_more.setFixedHeight(self.btn_save.sizeHint().height())
        fl.addLayout(save_pair)
        # in Simple's Effects heading (Advanced: its Effects section): every effect off,
        # so a playing sound goes plain again at once (and a slow voice stops)
        self.btn_reset = QPushButton(_("Reset effects"))
        self.btn_reset.setObjectName("resetfx")
        icons.set_icon(self.btn_reset, "reload", size=14)
        self.btn_reset.setToolTip(_("Turn every effect off (the trim stays). "
                                    "A playing sound goes back to plain at once."))

        def reset_all():
            usage.used("pad-effects-reset")
            self.effects.reset_all()
            self.effects_reset.emit()
        self.btn_reset.clicked.connect(reset_all)
        from soundboard.ui.kit.glow import Halo
        self._reset_glow = Halo(self.btn_reset, pad=5)   # lit while there's anything to reset
        self._fx_head.addWidget(self._reset_glow)
        self.effects.changed.connect(self._light_reset)
        self._light_reset()
        brow = QHBoxLayout()
        brow.setSpacing(8)
        brow.addWidget(prev)
        brow.addStretch(1)
        brow.addWidget(foot)
        self._brow = brow
        self.player: Any = None   # the board's player, an EditPlayer (set_player)
        lay.addLayout(brow)

        # after Save, while a slow render runs: how far it is, ✕ to stop it, and Close
        # (it keeps going: the pad shows it). The edits wait, greyed, until it's done.
        rend = self.render_box = QWidget()
        rl = QVBoxLayout(rend)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.render_words = QLabel()
        rl.addWidget(self.render_words)
        bar_row = QHBoxLayout()
        bar_row.setSpacing(8)
        self.render_bar = QProgressBar()
        self.render_bar.setObjectName("downloadprogress")   # the theme's thin bar
        self.render_bar.setRange(0, 1000)
        self.render_bar.setTextVisible(False)
        self.render_bar.setFixedHeight(6)
        self.render_bar.setAccessibleName(_("Applying the effects"))
        bar_row.addWidget(self.render_bar, 1)
        self.render_stop = icon_button("close", _("Stop, keep the old effects"))
        self.render_stop.clicked.connect(lambda: self.stop_cb and self.stop_cb(self.meta.id))
        bar_row.addWidget(self.render_stop)
        rl.addLayout(bar_row)
        rhint = QLabel(_("You can close this window: it keeps going, and the pad shows "
                         "how far it is."))
        rhint.setObjectName("muted")
        rhint.setWordWrap(True)
        rl.addWidget(rhint)
        close_row = QHBoxLayout()
        close_row.addStretch(1)
        self.render_close = QPushButton(_("Close"))
        self.render_close.clicked.connect(self.reject)   # saved already: nothing to undo
        close_row.addWidget(self.render_close)
        rl.addLayout(close_row)
        rend.hide()
        lay.addWidget(rend)
        self.setMinimumWidth(self._simple_min_w())
        # (not self.screen(): before it's shown that can be a screen already gone)
        first = QApplication.primaryScreen()
        room_h = first.availableGeometry().height() if first is not None else SIMPLE_H + 80
        self.resize(max(SIMPLE_W, self.minimumWidth()), min(SIMPLE_H, room_h - 80))
        self.effects.changed.connect(self._note_change)
        self.fade_in.valueChanged.connect(self._note_change)
        self.fade_out.valueChanged.connect(self._note_change)
        self.fade_in.valueChanged.connect(lambda: self._slid("in"))
        self.fade_out.valueChanged.connect(lambda: self._slid("out"))
        self._hook_wave()
        self.effects.trim_replaced.connect(self._hook_wave)
        QShortcut(QKeySequence.StandardKey.Undo, self, self.undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, self.redo)
        self._remember()
        if advanced:
            self.set_advanced(True)


    def _update_title(self):
        name = self.name.text().strip() or self.meta.name
        self.setWindowTitle(_("Edit sound: {name}", name=name) if name else _("Edit sound"))

    def _tune_bun(self):
        """Bun at the top mixes at the sound's speed, stretched up or squashed by its
        pitch; a change sends him off to snip (the trim) or twist a knob (the rest)."""
        f = self.effects.fx()
        self.bun.tune(float(f.get("speed", 1.0)), float(f.get("pitch", 0.0)))
        trim = self.effects.trim.trim_fx()
        rest = soundfx.clean({k: v for k, v in f.items() if k not in trim})
        was, self._bun_was = getattr(self, "_bun_was", None), (trim, rest)
        if was is None:
            return
        if was[0] != trim:
            self.bun.busy(bunacts.SNIP)
        elif was[1] != rest:
            self.bun.busy(bunacts.KNOB)

    def load(self, meta: SoundMeta, tab: str = "sound"):
        """Show another sound, as a new window would: EditControl.edit reuses a closed
        one (building one took ~200 ms each time)."""
        for child in self.findChildren(QDialog):   # its Details / hotkey boxes
            child.close()
        self.meta = meta
        self.hotkey = meta.hotkey
        self.as_copy = False
        self.setResult(0)
        self.name.setText(meta.name)
        self.name.setCursorPosition(0)
        self._check_name()   # same text as the last sound: textChanged doesn't fire
        self._update_title()
        self.picture = None
        self._set_picture(None)
        self._fill_source()
        self.vol.setValue(round(meta.volume * 100))
        self._set_hk(self.hotkey)
        self.mode.setCurrentIndex(max(0, self.mode.findData(meta.mode)))
        self.loop.setChecked(meta.loop)
        self.hold.setChecked(meta.hold)
        self.only_them.setChecked(meta.only_them)
        self._lining = True   # (the sliders show its fades: they don't move its line)
        try:
            for sl, value in ((self.fade_in, meta.fade_in), (self.fade_out, meta.fade_out),
                              (self.delay, meta.delay), (self.cooldown, meta.cooldown)):
                sl.setValue(int(round(min(max(value, 0.0), sl.maximum() / 10) * 10)))
        finally:
            self._lining = False
        self.set_volume_line(meta.volume_line)
        self._set_color(meta.color)
        self.effects.set_sound(meta)
        self.summary.set_sound(meta)
        self.show_render(None)   # (EditControl.edit shows this sound's, if it has one)
        self.live_bar.hide()
        self._light_reset()   # (set_sound loads without the changed signal)
        for scroll in (self.simple, *self._fx_scrolls):
            scroll.verticalScrollBar().setValue(0)
        self._show_more(False)
        busy.set_busy(self.btn_preview, False)
        self._saying = False
        self._said = getattr(self, "_said", 0) + 1   # a "Playing" still timing out
        self._fx_note()
        self.show_tab(tab)
        self._remember()

    TABS = ("sound", "trim", "effects", "eq")

    def show_tab(self, tab: str):
        """Bring `tab` ("sound", "trim", "effects", "eq") into view, in either view:
        Simple scrolls to its card (it has no equalizer: that's Advanced's), Advanced
        shows its section (the trim is always on show there)."""
        i = self.TABS.index(tab) if tab in self.TABS else 0
        if tab == "eq" and not self.advanced():
            self.set_advanced(True)
        if self.advanced():
            assert self.adv is not None
            if i:
                self.adv.show_page(i - 1)
            return
        lay = (None, self.simple_trim, self.simple_fx, None)[i]
        card = lay.parentWidget() if lay is not None else None
        if card is None:
            self.simple.verticalScrollBar().setValue(0)
        else:
            self._page.activate()
            self.simple.ensureWidgetVisible(card, 0, 12)

    def _show_more(self, on: bool):
        """More playback options: hold, only others, the fades, wait and cooldown,
        folded (the line beside it says which are on) or open."""
        self.timing.setVisible(on)
        icons.set_icon(self.more, "fold_open" if on else "fold", "muted", size=14)
        self._more_note()
        if on:   # once it's laid out (shown just now, it has no height yet)
            QTimer.singleShot(0, lambda: qt_valid(self) and self.simple.ensureWidgetVisible(
                self.timing, 0, 12))

    def _more_note(self, *_a):
        """Folded More playback options: the ones that aren't as a new pad has them,
        so someone can tell why this pad plays differently."""
        on = []
        if self.hold.isChecked():
            on.append(_("Hold to play"))
        if self.only_them.isChecked():
            on.append(_("Only others hear it"))
        for sl, name in ((self.fade_in, _("Fade in")), (self.fade_out, _("Fade out")),
                         (self.delay, _("Wait first")), (self.cooldown, _("Cooldown"))):
            if sl.value() > 0:
                on.append(_("{name} {seconds} s", name=name, seconds=f"{sl.value() / 10:g}"))
        self.more_note.setText(" · ".join(on))
        self.more_note.setVisible(bool(on) and self.timing.isHidden())

    def _open_save_menu(self):
        """Save's ▾: its menu, right-aligned over it (the footer is the window's
        bottom edge: under it, the menu fell off a window at the screen's bottom)."""
        m, b = self._save_menu, self.btn_save_more
        size = m.sizeHint()
        top_right = b.mapToGlobal(QPoint(b.width(), 0))
        m.popup(QPoint(top_right.x() - size.width(), top_right.y() - size.height() - 4))

    def _save(self, copy: bool):
        """Save (onto this pad) or Save a copy (a new pad; this one stays as it was)."""
        self.as_copy = copy
        self.accept()

    def _place(self, advanced: bool):
        """Put the sliders that both views show where this one has them: the speed,
        volume and knobs in Simple's cards, or back on Advanced's pages; and Reset
        effects beside whichever Effects heading is on show."""
        eff = self.effects
        moves = ((eff.speed_slot, self.simple_speed, eff.speed_col, eff.pitch),
                 (eff.volume_slot, self.simple_speed, eff.loud_col, eff.boost),
                 (eff.knob_slot, self.simple_fx, eff.fx_page.layout(), eff.panel.preset_box))
        for slot, simple, page, before in moves:
            parent = slot.parentWidget()
            old = parent.layout() if parent is not None else None
            for lay in (old, *(old.findChildren(QVBoxLayout) if old is not None else ())):
                i = lay.indexOf(slot) if lay is not None else -1
                if i >= 0:
                    take_out(lay, i)
                    break
            if advanced:
                page.insertWidget(page.indexOf(before), slot)
            else:
                simple.addWidget(slot)
            slot.show()
        if not advanced:
            eff.set_two_cols(False)   # (Advanced sets its own as it's sized)
        glow = getattr(self, "_reset_glow", None)
        if glow is not None:
            for head in (self._fx_head, self.adv.fx_head if self.adv is not None else None):
                if head is not None and (i := head.indexOf(glow)) >= 0:
                    take_out(head, i)
            if advanced and self.adv is not None:
                self.adv.fx_head.addWidget(glow)
            else:
                self._fx_head.addWidget(glow)
            glow.show()

    # ------------------------------------------------------------------ Advanced
    def advanced(self) -> bool:
        return self.adv is not None and not self.adv.isHidden()

    def _switch_picked(self, on: bool):
        if on != self.advanced():
            self.set_advanced(on)
            self.advanced_changed.emit(on)

    def set_advanced(self, on: bool):
        """The Advanced view (a bigger window: the waveform pinned over one section at
        a time) or the Simple one (one page). The same widgets move between them, so
        nothing is lost: not the draft, its Undo, the selection or where it plays."""
        if on == self.advanced():
            return
        self.setUpdatesEnabled(False)   # (painted once, when everything is in its place)
        try:
            self._show_view(on)
        finally:
            self.setUpdatesEnabled(True)

    def _show_view(self, on: bool):
        screen = fit.screen_room(self)
        if on:
            self.effects.ensure_advanced_pages()
            if self.adv is None:
                self.adv = AdvancedView(self)
                self.adv.switch.picked.connect(self._switch_picked)
                self._history_moved()
                # the whole view scrolls when the window is smaller than it (a small
                # screen): Save and Cancel stay on the screen
                scroll = self.adv_scroll = QScrollArea(self)
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QScrollArea.Shape.NoFrame)
                scroll.setWidget(self.adv)
                self._lay.insertWidget(self._lay.indexOf(self.simple) + 1, scroll, 1)
            assert self.adv_scroll is not None
            self._simple_size = self.size()
            usage.used("pad-effects")   # (the name only: usage.py) the effects editor
            frame = self.frameGeometry().size() - self.size()
            room_w = screen.width() - frame.width()
            room_h = screen.height() - frame.height()
            w = min(ADV_W, room_w - 48)
            h = min(ADV_H, room_h - 48)
            self.simple.hide()
            self._place(True)
            self.adv.attach(self._fx_scrolls, w)
            self.adv.show()
            self.adv_scroll.show()
            if self.player is not None:
                self.player.show()
            self.setMinimumSize(min(ADV_MIN_W, room_w), min(ADV_MIN_H, room_h))
            self.resize(w, h)
        else:
            assert self.adv is not None and self.adv_scroll is not None
            self.adv.detach()
            self.adv.hide()
            self.adv_scroll.hide()
            if self.player is not None:
                self.player.hide()
            self._place(False)
            self.simple.show()
            self._page.activate()   # (its least width with the cards back in it)
            self.setMinimumSize(self._simple_min_w(), 0)
            # and once it's laid out: a hidden page's sizes can still be stale here
            QTimer.singleShot(0, lambda: qt_valid(self) and not self.advanced()
                              and self.setMinimumWidth(self._simple_min_w()))
            self.resize(self._simple_size or QSize(max(SIMPLE_W, self.minimumWidth()),
                                                   SIMPLE_H))
        self._move_bun(on)
        if not on:   # (Bun is back on Simple's top line: its width counts too)
            self.setMinimumSize(self._simple_min_w(), 0)
        self.switch.set_advanced(on)
        if self.adv is not None:
            self.adv.switch.set_advanced(on)
        self._fx_note()   # (Advanced's effects line; Simple has its summary)
        if self.isVisible() and on and self.adv is not None:
            self.adv.settle()
        if self.isVisible():   # all of it on the screen
            g = self.frameGeometry()
            x = min(max(g.x(), screen.left()), screen.right() - g.width())
            y = min(max(g.y(), screen.top()), screen.bottom() - g.height())
            self.move(max(x, screen.left()), max(y, screen.top()))

    def _move_bun(self, advanced: bool):
        """Bun goes with the view: the start of Simple's top line, or of Advanced's
        (before the pad's picture and name)."""
        i = self._head.indexOf(self.bun)
        if i >= 0:
            take_out(self._head, i)
        adv = self.adv
        if adv is not None and (j := adv.top.indexOf(self.bun)) >= 0:
            take_out(adv.top, j)
        if advanced and adv is not None:
            adv.top.insertWidget(0, self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self._head.insertWidget(0, self.bun, 0, Qt.AlignmentFlag.AlignVCenter)
        self.bun.show()

    def set_player(self, player: QWidget):
        """The board's player (features/sounds/editplayer.py), the Now playing strip over the
        footer: a big window covers the board's own, and the song had to be paused from
        somewhere. Advanced only: Simple stays the small window it was."""
        self._lay.insertWidget(self._lay.indexOf(self._brow), player)
        player.setVisible(self.advanced())
        self.player = player

    def _simple_min_w(self) -> int:
        """Simple's least width: its page whole beside its scroll bar (long languages
        too, its rows wrap), and never under SIMPLE_MIN_W."""
        m = self._lay.contentsMargins()
        page = self.simple.widget()
        whole = ((page.minimumSizeHint().width() if page is not None else 0)
                 + self.simple.verticalScrollBar().sizeHint().width())
        # (on the scroll area too, so the window's size hint counts the page: a wide
        # player under it then can't make Simple wider than it was)
        self.simple.setMinimumWidth(whole)
        return max(SIMPLE_MIN_W, whole + m.left() + m.right())

    def showEvent(self, e):
        super().showEvent(e)
        try:   # (nothing in a Qt override may raise)
            # the page grows once its cards are shown, and the scroll area makes it that
            # tall only one pass later: till then every row was squeezed into the old
            # height (the name box half shut, Start over the waveform) for the first
            # ~0.3 s on screen. Settled here, before the first paint.
            for _i in range(4):
                QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            if self.adv is not None and self.advanced():
                self.adv.settle()
        except Exception:  # noqa: BLE001
            log.debug("Edit sound's first layout failed", exc_info=True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        try:   # (nothing in a Qt override may raise)
            if self.adv is not None and self.advanced():
                self.adv.set_wide(self.adv.fits(self.width()))
            self._note_room()
        except Exception:  # noqa: BLE001
            log.debug("Advanced re-layout failed", exc_info=True)

    # ------------------------------------------------------------------ undo / redo
    def _snap(self) -> tuple[str, int, int, str, str]:
        return (json.dumps(self.effects.fx(), sort_keys=True),
                self.fade_in.value(), self.fade_out.value(), json.dumps(self.volume_line),
                json.dumps(self.effects.live_layer(), sort_keys=True))

    def _remember(self):
        """Start the history afresh (a sound opened): how it is now is the first step."""
        self._htimer.stop()
        self._history, self._hpos = [self._snap()], 0
        self._history_moved()

    def _note_change(self, *_a):
        if not self._restoring:
            self._htimer.start()   # a drag's many changes: one step when it settles
            self._history_moved()

    def _record(self):
        snap = self._snap()
        if snap == self._history[self._hpos]:
            return
        del self._history[self._hpos + 1:]
        self._history.append(snap)
        del self._history[:-HISTORY_STEPS]
        self._hpos = len(self._history) - 1
        self._history_moved()

    def _flush(self):
        if self._htimer.isActive():
            self._htimer.stop()
            self._record()

    def undo(self):
        self._flush()
        if self._hpos > 0:
            usage.used("edit-undo")
            self._hpos -= 1
            self._restore(self._history[self._hpos])
        self._history_moved()

    def redo(self):
        self._flush()
        if self._hpos < len(self._history) - 1:
            usage.used("edit-redo")
            self._hpos += 1
            self._restore(self._history[self._hpos])
        self._history_moved()

    def _history_moved(self):
        """Advanced's Undo and Redo: lit only when there's a step to go back or forward
        (a change still settling counts as one to undo)."""
        adv = getattr(self, "adv", None)   # (made later than the history starts)
        if adv is not None:
            settling = self._htimer.isActive()
            adv.show_undo(self._hpos > 0 or settling,
                               not settling and self._hpos < len(self._history) - 1)

    def _restore(self, snap: tuple[str, int, int, str, str]):
        fx, fade_in, fade_out, line, layer = snap
        self._restoring = True
        try:
            self.effects.load(json.loads(fx))
            self.effects.put_live_layer(json.loads(layer))
            self.effects._matching_preset()
            if self.effects.compact:
                self.effects.set_compact(True)
            self._lining = True
            try:
                self.fade_in.setValue(fade_in)
                self.fade_out.setValue(fade_out)
            finally:
                self._lining = False
            self.set_volume_line(json.loads(line))
            self.effects.changed.emit()   # the summary, Reset's glow, a playing sound
        finally:
            self._restoring = False


    def fades(self) -> tuple[float, float]:
        return self.fade_in.value() / 10, self.fade_out.value() / 10

    def fade_line(self) -> tuple[float, float, list]:
        """The fades and the volume line ([]: the plain fades), as preview_cb takes them."""
        return (*self.fades(), [list(pt) for pt in self.volume_line])

    def set_volume_line(self, line: list, fades: tuple[float, float] | None = None):
        """The sound's volume line (SoundMeta.volume_line; []: the plain fades), dragged
        on the waveform (with the `fades` it makes: the sliders follow) or put back by
        Undo."""
        line = volumeline.clean(line)
        if fades is not None:
            self._lining = True
            try:
                for sl, v in ((self.fade_in, fades[0]), (self.fade_out, fades[1])):
                    sl.setValue(int(round(min(max(v, 0.0), sl.maximum() / 10) * 10)))
            finally:
                self._lining = False
        if line != self.volume_line:
            self.volume_line = line
            self.volume_line_changed.emit()
            self._note_change()
        self._show_line()

    def _line_length(self) -> float:
        wave = self.effects.trim.wave
        return max(wave.end - wave.start, 0.0)

    def _slid(self, which: str):
        """A Fade slider moved: its fade on the volume line (one of its own only)."""
        if self._lining or self._restoring:
            self._show_line()
            return
        if self.volume_line:
            seconds = (self.fade_in if which == "in" else self.fade_out).value() / 10
            line = volumeline.with_fade(self.volume_line, which, seconds,
                                        self._line_length())
            if line != self.volume_line:
                self.volume_line = line
                self.volume_line_changed.emit()
        self._show_line()

    def _hook_wave(self):
        """The trim's waveform shows the volume line and drags it (again after
        set_sound makes a new trim)."""
        self.effects.trim.wave.lined.connect(
            lambda line, fi, fo: self.set_volume_line(line, (fi, fo)))
        self._show_line()

    def _show_line(self):
        self.effects.trim.wave.set_line(self.volume_line, self.fades())

    def accept(self):
        """Save. A slow effects render keeps the window open to show it (save_hook)."""
        if not self.as_copy and self.save_hook is not None and self.save_hook(self):
            return
        super().accept()


    def _count_saved(self):
        """Which settings this save changed, by name only (usage.py), so Simple can show
        the ones people use."""
        m = self.meta
        was, now = soundfx.clean(m.fx), soundfx.clean(self.effects.fx())
        knobs = ("speed", "pitch", "tape", "live", "gain_db", "reverse", "eq", "effects",
                 "voice")
        changed: dict[str, bool] = dict(zip(
            ("speed", "pitch", "keep-pitch", "knobs", "boost", "reverse", "eq", "effects",
             "voice"), (was[k] != now[k] for k in knobs)))
        changed.update({
            "name": self.name.text().strip() not in ("", m.name),
            "colour": self.color != m.color, "picture": self.picture is not None,
            "hotkey": self.hotkey != m.hotkey, "press": self.mode.currentData() != m.mode,
            "loop": self.loop.isChecked() != m.loop, "hold": self.hold.isChecked() != m.hold,
            "only-them": self.only_them.isChecked() != m.only_them,
            "volume": self.vol.value() != round(m.volume * 100),
            "trim": (was["start"], was["end"]) != (now["start"], now["end"]),
            "fades": self.fade_line() != (m.fade_in, m.fade_out, m.volume_line),
            "wait": self.delay.value() != round(m.delay * 10),
            "cooldown": self.cooldown.value() != round(m.cooldown * 10)})
        for k, on in changed.items():
            if on:
                usage.used(f"edit-{k}")
        usage.used("edit-copy" if self.as_copy else
                   "edit-advanced-saved" if self.advanced() else "edit-saved")

    def apply(self, target: SoundMeta | None = None):
        self._count_saved()
        m = target or self.meta
        if not self.as_copy:   # (Name Tag, Painter)
            if self.name.text().strip() not in ("", m.name):
                achievements.bump("renamed")
            if self.color != m.color:
                achievements.bump("recoloured")
        m.name = self.name.text().strip() or m.name
        m.volume = self.vol.value() / 100
        m.mode = self.mode.currentData()
        m.loop = self.loop.isChecked()
        m.hold = self.hold.isChecked()
        m.only_them = self.only_them.isChecked()
        m.delay = self.delay.value() / 10
        m.cooldown = self.cooldown.value() / 10
        m.hotkey = self.hotkey
        m.color = self.color
        m.fade_in, m.fade_out = self.fades()
        m.volume_line = [list(pt) for pt in self.volume_line]
        m.fx = self.effects.fx()
        if self.picture == "":
            thumbs.clear(m)
        elif self.picture is not None:
            thumbs.set_image(m, self.picture)
