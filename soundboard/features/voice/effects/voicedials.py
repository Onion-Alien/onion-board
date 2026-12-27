"""Direct controls for the voice editor. All edits go through the existing effect rows."""
from __future__ import annotations

import logging
import math

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QBoxLayout, QGridLayout, QLabel,
                               QSizePolicy, QVBoxLayout, QWidget)

from engine.dsp import voicefx
from soundboard.core.reports import usage
from soundboard.features.effects.effectrow import KEEP
from soundboard.features.effects.fxcontrols import ParamSlider, param_text
from soundboard.i18n import _
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit.controls.knob import Knob, SWEEP
from soundboard.ui.kit.panels.panel import card, hint_label, section_label
from soundboard.ui.kit.visuals import art

log = logging.getLogger(__name__)
STARTERS = ("Deep voice", "Chipmunk", "Robot", "Ghost", "Alien", "Demon")
CENTER = Qt.AlignmentFlag.AlignCenter
# Pitch does something while any of these is off zero
SHIFTS = ("semitones", "size", "tune", "blur")


class _Starter(QAbstractButton):
    """A built-in voice as an editable starting point."""
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.setText(voicefx.shown(name))
        self.setToolTip(self.text())
        self.setAccessibleName(self.text())
        self.setCheckable(True)
        # (a click leaves no focus edge: it would look picked after a dial moved on)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.picture = art.pixmap(art.voice_key(name), 128)

    def sizeHint(self):
        return QSize(120, 100 + self.fontMetrics().height())

    def minimumSizeHint(self):
        return QSize(90, self.sizeHint().height())

    def paintEvent(self, event):
        t = theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        hot = self.underMouse() or self.isDown()
        chosen = self.isChecked()
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(t["accent_hi"]), 2) if chosen or self.hasFocus()
                 else Qt.PenStyle.NoPen)
        p.setBrush(QColor(t["item_hover" if chosen else "btn_hover" if hot else "btn"]))
        p.drawRoundedRect(box, 12, 12)
        if self.picture:
            p.drawPixmap(round((self.width() - 76) / 2), 9, 76, 76, self.picture)
        font = p.font()
        font.setWeight(font.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(t["text_hi"]))
        text = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                         self.width() - 12)
        p.drawText(self.rect().adjusted(4, 86, -4, -5), CENTER, text)
        p.end()


class VoiceDial(Knob):
    """The kit knob with a larger face, scale marks and a lit pointer."""
    reset_asked = Signal()   # double-clicked: the exact starting value, not the nearest step

    def __init__(self, size=100, colour="accent_hi"):
        super().__init__()
        self.colour = colour
        self.setFixedSize(size, size)
        self.valueChanged.connect(self._used)

    def _used(self):
        self.valueChanged.disconnect(self._used)
        usage.used_once("voice-edit-dial")
        log.info("voice editor: turned dial")

    def mouseDoubleClickEvent(self, e):
        super().mouseDoubleClickEvent(e)
        if e.button() == Qt.MouseButton.LeftButton:
            self.reset_asked.emit()

    def sizeHint(self):
        return self.size()

    def minimumSizeHint(self):
        return self.size()

    def _frac(self, pos):
        # Pitch has more travel above zero than below. Neutral is still at noon.
        if self.minimum() < 0 < self.maximum():
            limit = self.maximum() if pos >= 0 else -self.minimum()
            return .5 + .5 * pos / limit
        return super()._frac(pos)

    def paintEvent(self, event):
        t = theme.T
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 100, self.height() / 100)
        p.translate(50, 50)
        hot = self.underMouse() or self.isSliderDown()
        lit = QColor(t[self.colour if self.isEnabled() else "muted"])
        top = 90 + SWEEP / 2
        pos, rest = self._frac(self.value()), self._frac(self.rest())

        def ray(f, radius):
            angle = math.radians(top - SWEEP * f)
            return QPointF(radius * math.cos(angle), -radius * math.sin(angle))

        def arc(start, end, colour):
            p.setPen(QPen(colour, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(-39, -39, 78, 78), round(16 * (top - SWEEP * start)),
                      round(16 * SWEEP * (start - end)))

        if self.width() >= 80:
            for i in range(33):
                major = i % 4 == 0
                p.setPen(QPen(QColor(t["muted" if major else "border_hi"]), 1.5))
                p.drawLine(ray(i / 32, 44), ray(i / 32, 49 if major else 46))
        arc(0, 1, QColor(t["border_hi"]))
        if pos != rest:
            arc(rest, pos, lit)
        p.setBrush(lit)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(ray(pos, 39), 3.5, 3.5)
        face = QLinearGradient(0, -32, 0, 32)
        face.setColorAt(0, QColor(t["btn_hover"]))
        face.setColorAt(1, QColor(t["inset"]))
        p.setBrush(face)
        p.setPen(QPen(lit if hot or (self.hasFocus() and self._ring)
                      else QColor(t["border_hi"]), 2 if hot or self._ring else 1))
        p.drawEllipse(QPointF(), 32, 32)
        p.setPen(QPen(QColor(t["text_hi"]), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(ray(pos, 13), ray(pos, 26))
        p.end()


class _Control(QWidget):
    """A dial for one setting of an effect row, with its name and value."""
    def __init__(self, row, key, title, ends, colour):
        super().__init__()
        self.row = row
        self.q = next(q for q in row.cls.params if q.key == key)
        self.step = self.q.step or .01
        self.dial = VoiceDial(colour=colour)
        self.dial.setRange(round(self.q.lo / self.step), round(self.q.hi / self.step))
        self.dial.notch = 0
        self.dial.setAccessibleName(title)
        self.dial.setToolTip(voicefx.shown(row.cls.description))
        self.dial.valueChanged.connect(lambda pos: self._write(round(self.step * pos, 6)))
        self.dial.reset_asked.connect(lambda: self._write(0))
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        self.readout = QLabel()
        self.readout.setObjectName("tabcardtitle")
        name = section_label(title)
        hint = hint_label("  ·  ".join(ends))
        for w in (name, hint, self.readout):
            w.setAlignment(CENTER)
            w.setMinimumWidth(0)
            w.setWordWrap(True)
        box.addWidget(name)
        box.addWidget(hint)
        box.addWidget(self.dial, 0, CENTER)
        box.addWidget(self.readout)

    def _heard(self, cfg):
        """The effect reaches the voice (Pitch has a Mix of its own, apart from the dials)."""
        return cfg["on"] and (self.row.cls.type != "pitch" or cfg["mix"] > 0
                              or cfg["under"] > 0)

    def sync(self):
        cfg = self.row.state()
        value = cfg[self.q.key] if self._heard(cfg) else 0
        with QSignalBlocker(self.dial):
            self.dial.setValue(round(value / self.step))
        self.readout.setText(param_text(self.q, value))
        self.dial.setAccessibleDescription(self.readout.text())

    def _write(self, value):
        cfg = self.row.state()
        if value == (cfg[self.q.key] if self._heard(cfg) else 0):
            return
        if self.row.cls.type == "pitch":
            if not self._heard(cfg):
                # the dials showed "no change": settings kept from before stay out of it
                cfg.update(dict.fromkeys(SHIFTS, 0))
                cfg["mix"] = cfg["mix"] or 1
            cfg[self.q.key] = value
            # Pitch and size share one effect: leave it on while anything in it is used
            cfg["on"] = any(cfg[k] for k in SHIFTS)
        else:
            cfg.update({self.q.key: value, "on": bool(value)})
        self.row.load(cfg)
        self.sync()
        self.row.changed.emit()


class VoiceDials(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 6, 0, 0)
        box.setSpacing(10)
        self.starters = [_Starter(name) for name in STARTERS]
        box.addWidget(section_label(_("Start from")))
        self.faces = QGridLayout()
        self.faces.setSpacing(10)
        box.addLayout(self.faces)
        for b in self.starters:
            b.clicked.connect(lambda checked, name=b.name: self._start(name))
        frame, layout = card(_("Your voice"), icon="sliders")
        help_text = hint_label(_("Drag up or down. Double-click: back to no change"))
        help_text.setWordWrap(True)
        help_text.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        assert frame.heading_row is not None
        frame.heading_row.addWidget(help_text, 1)
        box.addWidget(frame)
        self.bank = QGridLayout()
        self.bank.setSpacing(10)
        layout.addLayout(self.bank)
        parts = (
            ("pitch", "semitones", _("Pitch"), (_("lower"), _("higher"))),
            ("pitch", "size", _("Voice size"), (_("smaller"), _("bigger"))),
            ("growl", "amount", _("Growl"), (_("subtle"), _("monster"))),
            ("robot", "mix", _("Robot"), (_("clean"), _("robotic"))),
            ("echo", "mix", _("Echo"), (_("clear"), _("echo"))),
            ("reverb", "mix", _("Reverb"), (_("subtle"), _("strong"))),
        )
        self.controls = [_Control(panel.rows[t], key, title, ends,
                                  ("accent_hi", "accent2", "accent_link")[i // 2])
                         for i, (t, key, title, ends) in enumerate(parts)]
        self.mix = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.mix.setContentsMargins(12, 8, 12, 4)
        self.mix.setSpacing(24)
        layout.addLayout(self.mix)
        self.output = panel.rows["voice_output"]
        self.faders = []
        for q in self.output.cls.params:
            fader = ParamSlider(q, q.default, compact=False)
            fader.changed.connect(self._blend)
            self.mix.addWidget(fader, 1, Qt.AlignmentFlag.AlignTop)
            self.faders.append(fader)
        self.columns = 0
        self._arrange(6)

    def _arrange(self, columns):
        if columns == self.columns:
            return
        self.columns = columns
        self.mix.setDirection(QBoxLayout.Direction.TopToBottom if columns < 6
                              else QBoxLayout.Direction.LeftToRight)
        self.mix.setSpacing(8 if columns < 6 else 32)
        for grid, widgets in ((self.faces, self.starters), (self.bank, self.controls)):
            for i in range(6):
                grid.setColumnStretch(i, int(i < columns))
            for i, w in enumerate(widgets):
                grid.addWidget(w, i // columns, i % columns)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        self._arrange(6 if width >= 730 else 3 if width >= 385 else 2)

    def _blend(self):
        cfg = {f.q.key: f.value() for f in self.faders}
        cfg["on"] = any(f.value() != f.q.default for f in self.faders)
        self.output.load(cfg)
        self.output.changed.emit()

    def _start(self, name):
        """One undoable edit, retaining the live voice to restore when testing ends."""
        panel = self.panel
        panel._flush()
        panel._clear_fresh()
        panel._drop_ai_note()
        preset = voicefx.PRESETS[name]
        for t, row in panel.rows.items():
            if t not in KEEP:
                row.load(preset.get(t))
        panel._set_mix(None)
        editor = panel.advanced_editor
        editor._select(("fx", ""))
        panel._edited()
        panel._flush()
        editor.sync()
        usage.used("voice-edit-starter")
        log.info("voice editor: applied starting voice")

    def sync(self):
        cfg = self.output.state() if self.output.chk.isChecked() else {}
        for fader in self.faders:
            fader.set_value(cfg.get(fader.q.key, fader.q.default))
        for control in self.controls:
            control.sync()
        for b in self.starters:
            b.setChecked(self._is_voice(voicefx.PRESETS[b.name]))

    def _is_voice(self, preset):
        """The voice is this one as it comes: no other effect, order, layer or setting."""
        rows = {t: r for t, r in self.panel.rows.items() if t not in KEEP and r.chk.isChecked()}
        if rows.keys() != preset.keys() or any(self.panel._mix.values()):
            return False
        return all(abs(cfg[q.key] - preset[t].get(q.key, q.default)) <= 1e-6
                   for t, row in rows.items() for cfg in (row.state(),) for q in row.cls.params)
