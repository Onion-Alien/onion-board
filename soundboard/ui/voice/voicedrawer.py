"""Quick, private pitch and tone edits for the two voice libraries."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QVariantAnimation, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSlider, QVBoxLayout)

from soundboard import voicefx
from soundboard.i18n import _
from soundboard.ui.kit import icons
from soundboard.ui.kit.wheelguard import no_wheel


class VoiceDrawer(QScrollArea):
    """Keep drafts separate from the live chain, including during a sample."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(0)
        self.slide = QVariantAnimation(self)
        self.slide.valueChanged.connect(self.setFixedWidth)
        self.slide.setDuration(165)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.finished.connect(self._finished)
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
        self.knobs = {}
        self.initial: dict[str, int] = {}
        self.effects: dict = {}
        self.key = ""
        self.ai = False
        for kind, param, text, scale, unit in (
                ("pitch", "semitones", _("Pitch"), 2, "st"),
                ("tone", "bass", _("Bass"), 1, "dB")):
            row = QHBoxLayout()
            row.addWidget(QLabel(text), 1)
            value = QLabel()
            row.addWidget(value)
            layout.addLayout(row)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setAccessibleName(text)
            slider.setRange(-12 * scale, 24 * scale if kind == "pitch" else 12)
            slider.valueChanged.connect(
                lambda n, v=value, s=scale, u=unit: v.setText(f"{n / s:+g} {u}"))
            no_wheel(slider)
            layout.addWidget(slider)
            self.knobs[kind] = (slider, param, scale, value, unit)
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
        reset = QPushButton(_("Reset"))
        reset.clicked.connect(self.reset)
        layout.addWidget(reset)
        layout.addStretch()
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self.dismiss)
        self.hide()

    def reveal(self, key: str, ai: bool):
        self.key, self.ai = key, ai
        panel = self.owner.ai if ai else self.owner.fx
        tile = panel._tile[key]
        self.name.setText(tile.title)
        self.picture.setPixmap(tile.icon().pixmap(64, 64))
        self.detail.setText(tile.detail)
        self.effects = (self.owner.ai_fx.get(key, {}) if ai else panel.effects_of(key))
        self.listen.setEnabled(panel.previewer.available() if ai else panel.play_sample is not None)
        for kind, (_slider, param, scale, _label, _unit) in self.knobs.items():
            cfg = self.effects.get(kind, {})
            self.initial[kind] = round(cfg.get(param, 0) * scale) if cfg.get("on") else 0
        self.reset()
        self.verticalScrollBar().setValue(0)
        self._animate(min(330, max(238, self.owner.width() // 3)))
        self.knobs["pitch"][0].setFocus()

    def reset(self):
        for kind, (slider, _param, scale, label, unit) in self.knobs.items():
            slider.setValue(self.initial[kind])
            label.setText(f"{slider.value() / scale:+g} {unit}")

    def draft(self) -> dict:
        effects = dict(self.effects)
        for kind, (slider, param, scale, _label, _unit) in self.knobs.items():
            if slider.value() != self.initial[kind]:
                effects[kind] = {**voicefx.defaults(kind), **effects.get(kind, {}),
                                 "on": True, param: slider.value() / scale}
        return effects

    def preview(self):
        if self.ai:
            panel = self.owner.ai
            voice = next((v for v in panel.voices if v["id"] == self.key), None)
            if voice:
                panel.hear_card(voice, self.draft())
        else:
            self.owner.fx.hear(self.key, self.draft())

    def commit_draft(self):
        key, effects = self.key, self.draft()
        panel = self.owner.ai if self.ai else self.owner.fx
        self.dismiss()
        if key not in panel._tile:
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

    def _animate(self, width: int):
        self.slide.stop()
        start = 0 if self.isHidden() else self.width()
        self.setFixedWidth(start)
        self.show()
        self.slide.setStartValue(start)
        self.slide.setEndValue(width)
        self.slide.start()

    def dismiss(self):
        if not self.isHidden():
            self._animate(0)

    def _finished(self):
        if not self.slide.endValue():
            self.hide()
