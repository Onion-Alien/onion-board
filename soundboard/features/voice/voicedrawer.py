"""Edit voice's quick panel, slid out over both voice libraries: a voice's pitch and
bass, heard in your headphones only, then turned on. Nothing changes the live voice
until Turn on (the full effects editor is still on the card's menu)."""
from __future__ import annotations

from typing import NamedTuple

from PySide6.QtCore import QEasingCurve, QEvent, Qt, QVariantAnimation
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSlider, QVBoxLayout)

from engine.dsp import voicefx
from soundboard.i18n import _
from soundboard.ui.kit.panels.panel import light_reset
from soundboard.ui.kit.visuals import icons
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.effects.fxcontrols import param_text

SLIDE_MS = 165      # the panel sliding in or out
WIDTH_MIN, WIDTH_MAX = 238, 330   # px: the panel, a third of the Voice tab between these
PICTURE = 64        # px: the voice's picture at the top


class _Knob(NamedTuple):
    slider: QSlider
    param: voicefx.Param
    value: QLabel

    @property
    def scale(self) -> int:
        """Slider positions a unit (a half-semitone step: 2)."""
        return round(1 / self.param.step) if self.param.step else 1


class VoiceDrawer(QScrollArea):
    """The panel. `reveal(key, ai)` opens it on a voice changer voice or an AI voice;
    the sliders only make a draft (`draft()`), which Hear it plays and Turn on uses."""

    def __init__(self, owner, viewport):
        super().__init__(viewport)
        self._library = viewport
        self.owner = owner   # the VoicePanel
        self.key = ""
        self.ai = False
        self.effects: dict = {}            # the voice's effects when it opened
        self.initial: dict[str, int] = {}  # each slider's position when it opened
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._progress = 0.0
        self.slide = QVariantAnimation(self)
        self.slide.valueChanged.connect(self._place)
        self.slide.setDuration(SLIDE_MS)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.finished.connect(self._slid)

        body = QFrame()
        body.setObjectName("card")
        self.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(QLabel(_("Edit voice")), 1)
        close = QPushButton()
        icons.close_button(close, 28)
        close.clicked.connect(self.dismiss)
        top.addWidget(close)
        layout.addLayout(top)
        self.picture = QLabel()
        self.name = QLabel()
        self.name.setObjectName("section")
        self.detail = QLabel()
        self.detail.setObjectName("hint")
        for label in (self.picture, self.name, self.detail):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)

        self.knobs: dict[str, _Knob] = {}
        for kind, key, words in (("pitch", "semitones", _("Pitch")),
                                 ("tone", "bass", _("Bass"))):
            q = next(p for p in voicefx.REGISTRY[kind].params if p.key == key)
            row = QHBoxLayout()
            row.addWidget(QLabel(words), 1)
            value = QLabel()
            row.addWidget(value)
            layout.addLayout(row)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setAccessibleName(words)
            knob = self.knobs[kind] = _Knob(slider, q, value)
            slider.setRange(round(q.lo * knob.scale), round(q.hi * knob.scale))
            slider.valueChanged.connect(lambda _n, k=knob: (self._show_value(k),
                                                            self._light_reset()))
            no_wheel(slider)
            layout.addWidget(slider)

        actions = QHBoxLayout()
        self.listen = QPushButton(_("Hear it"))
        icons.set_icon(self.listen, "headphones")
        self.listen.clicked.connect(self.preview)
        actions.addWidget(self.listen)
        self.apply = QPushButton(_("Turn on"))
        self.apply.setObjectName("primary")
        self.apply.clicked.connect(self.commit_draft)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        reset = self.btn_reset = QPushButton(_("Reset"))
        reset.clicked.connect(self.reset)
        layout.addWidget(reset)
        layout.addStretch()
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self.dismiss)
        self.hide()
        viewport.installEventFilter(self)

    def _panel(self):
        return self.owner.ai if self.ai else self.owner.fx

    @staticmethod
    def _show_value(knob: _Knob):
        knob.value.setText(param_text(knob.param, knob.slider.value() / knob.scale))

    def _light_reset(self):
        light_reset(self.btn_reset, any(k.slider.value() != self.initial.get(kind, 0)
                                        for kind, k in self.knobs.items()))

    def reveal(self, key: str, ai: bool):
        """Open on voice `key` (an AI voice's id when `ai`), its sliders where it is now."""
        self.key, self.ai = key, ai
        panel = self._panel()
        tile = panel._tile[key]
        self.name.setText(tile.title)
        self.picture.setPixmap(tile.icon().pixmap(PICTURE, PICTURE))
        self.detail.setText(tile.detail)
        self.effects = self.owner.ai_fx.get(key, {}) if ai else panel.effects_of(key)
        self.listen.setEnabled(panel.previewer.available() if ai
                               else panel.play_sample is not None)
        for kind, knob in self.knobs.items():
            cfg = self.effects.get(kind, {})
            on = cfg.get("on")
            self.initial[kind] = round(cfg.get(knob.param.key, 0) * knob.scale) if on else 0
        self.reset()
        self.verticalScrollBar().setValue(0)
        self._animate(1.0)
        self.knobs["pitch"].slider.setFocus()

    def reset(self):
        """Every slider back where the voice had it."""
        for kind, knob in self.knobs.items():
            knob.slider.setValue(self.initial[kind])
            self._show_value(knob)   # (no valueChanged when it was there already)
        self._light_reset()

    def draft(self) -> dict:
        """The voice's effects with the sliders' changes in (only the ones moved)."""
        effects = dict(self.effects)
        for kind, knob in self.knobs.items():
            if knob.slider.value() != self.initial[kind]:
                effects[kind] = {**voicefx.defaults(kind), **effects.get(kind, {}),
                                 "on": True, knob.param.key: knob.slider.value() / knob.scale}
        return effects

    def preview(self):
        """Hear it: the draft, in your headphones only."""
        if self.ai:
            panel = self.owner.ai
            voice = next((v for v in panel.voices if v["id"] == self.key), None)
            if voice:
                panel.hear_card(voice, self.draft())
        else:
            self.owner.fx.hear(self.key, self.draft())

    def commit_draft(self):
        """Turn on: the voice, with the draft when a slider moved."""
        key, effects = self.key, self.draft()
        panel = self._panel()
        self.dismiss()
        if key not in panel._tile:   # (deleted while the panel was open)
            return
        if self.ai:
            if effects != self.effects:
                self.owner._ai_fx_edited(key, effects)
            panel.use(key)
            if self.owner.ai_edit is not None:
                self.owner._bind_ai_edit()
        elif effects != self.effects:
            panel.use_mix(effects)
        else:
            panel.pick(key)

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.Type.Resize and obj is self._library
                and not self.isHidden()):
            self._place(self._progress)
        return super().eventFilter(obj, event)

    def _place(self, progress: float):
        # Move over the library at full width so neither the cards nor the
        # editor controls reflow as the drawer slides.
        self._progress = progress
        view = self._library
        width = min(view.width(), WIDTH_MAX, max(WIDTH_MIN, self.owner.width() // 3))
        visible = round(width * progress)
        x = visible - width if self.isRightToLeft() else view.width() - visible
        self.setGeometry(x, 0, width, view.height())

    def _animate(self, target: float):
        self.slide.stop()
        self._place(self._progress)
        self.show()
        self.raise_()
        self.slide.setStartValue(self._progress)
        self.slide.setEndValue(target)
        self.slide.start()

    def dismiss(self):
        """Slide shut (the draft is dropped)."""
        if not self.isHidden():
            self._animate(0.0)

    def _slid(self):
        if not self.slide.endValue():
            # Otherwise Qt may focus the first control in the library and
            # scroll all the way back to the top.
            if self.focusWidget() and self.focusWidget().hasFocus():
                self.owner._scroll.setFocus()
            self.hide()
