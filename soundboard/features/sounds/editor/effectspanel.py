"""Trim, waveform, effects and preset controls shared by both sound editor views."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox,
                               QBoxLayout, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

from soundboard.core.reports import usage
from engine.dsp import liveknobs, soundfx
from soundboard.features.effects import mypresets
from engine.dsp import voicefx
from engine.dsp.eq import PRESETS as EQ_PRESETS
from soundboard.sounds.library import (SoundMeta, original_length, original_peaks)
from soundboard.ui.kit import busy
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.panels.panel import (EqPanel, hint_label, icon_button, section_label)
from soundboard.ui.kit.panels.panellayouts import Flow
from soundboard.features.effects.soundpanel import SoundPanel, name_of, popup_slider, preset_name
from soundboard.features.sounds.editor.trim import TrimPanel
from soundboard.features.sounds.editor.waveform import line_tip
from soundboard.features.effects.effectrow import ADDON_GROUP, GROUPS, EffectRow
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.i18n import _, ngettext
from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit.layout.steadyscroll import sided

COL_GAP = 32   # px between Advanced's two columns of sliders
CUSTOM = "Custom"   # the preset box's item data when no preset matches
MINE = "mine:"      # before your own presets' names in the preset box's item data
SPEED = voicefx.Param("speed", _("Speed"), *soundfx.SPEED_RANGE, 1.0, "x", 0.05)
PITCH = voicefx.Param("pitch", _("Pitch"), *soundfx.PITCH_RANGE, 0.0, " st", 1)
BOOST = voicefx.Param("gain_db", _("Boost"), *soundfx.GAIN_RANGE, 0.0, " dB", 1)
VOLUME = voicefx.Param("volume", _("Volume"), 0, 200, 100, "%", 1)   # the pad's (meta.volume)
VOLUME_QUICK = (50, 100, 150, 200)


def _page() -> tuple[QWidget, QVBoxLayout]:
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(sided(w, 0, 4, 8, 0))   # (Advanced's sections: the panel has the room)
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
        self.mine: dict[str, dict] = {}   # your own presets (mypresets.py)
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

    def _new_trim(self, meta: SoundMeta | None, at: int = -1,
                  peaks=None) -> TrimPanel:
        """The trim for `meta`'s sound (its waveform is that sound's). Its peaks come
        from a worker: reading them off a paged-out cache froze Edit for seconds."""
        length = original_length(meta) if meta is not None else 0.0
        init_peaks = peaks if (peaks is not None and len(peaks) > 0) else []
        has_peaks = len(init_peaks) > 0
        trim = TrimPanel(init_peaks, length)
        self._trim_gen += 1
        if meta is not None and length > 0 and not has_peaks:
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
        if gen == self._trim_gen and len(peaks):   # still the same sound's trim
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

    def reload_file(self, meta: SoundMeta, fx: dict, peaks=None, fine_peaks=None):
        """Refresh the waveform after a cut was permanently deleted from `meta`'s file,
        keeping all other unsaved draft settings in place."""
        old = self.trim
        self.trim = self._new_trim(meta, self.trim_layout.indexOf(old), peaks=peaks)
        self.trim_layout.removeWidget(old)
        old.hide()
        old.deleteLater()
        if fine_peaks is not None and len(fine_peaks):
            self.trim.wave.set_fine(fine_peaks)
        self.trim.load(soundfx.clean(fx))
        self.trim_replaced.emit()
        self.changed.emit()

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
        from soundboard.features.sounds.editor.voicepicker import describe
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
