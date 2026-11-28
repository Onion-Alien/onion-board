"""Describe an original character voice, hear previews, and save one for typed speech."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFormLayout, QLineEdit,
                               QPushButton, QVBoxLayout, QWidget)

from soundboard.i18n import _
from soundboard.speech import customvoices, voicedesign
from soundboard.ui.kit import fit, icons, modals, theme, worker
from soundboard.ui.kit.modalframe import ModalFrame
from soundboard.ui.kit.panel import Flow, hint_label

PLAY_ID = "__designed_voice_preview"


class VoiceDesignDialog(QDialog):
    _previewed = Signal(object, str)
    _saved = Signal(str, str, str)

    def __init__(self, parent, engine):
        super().__init__(parent)
        fit.watch(modals.keep_open(self))
        self.setWindowTitle(_("Create a voice"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.engine = engine
        self.profile = customvoices.folder()
        self.saved_voice = ""
        self._request = None
        self._options = []
        self._created = None
        self._busy = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = ModalFrame(_("Create a voice"),
                           _("Describe a character voice. ElevenLabs generates previews "
                             "and speaks your typed lines using your credits."),
                           mascot="", icon="speech", close=False)
        outer.addWidget(frame)
        form = QFormLayout()
        form.setSpacing(8)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        try:
            key = voicedesign.read_key(self.profile)
        except OSError:
            key = ""
        self.key = QLineEdit(key)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(256)
        form.addRow(_("API key"), self.key)
        self.description = QLineEdit()
        self.description.setMaxLength(voicedesign.DESCRIPTION_LIMIT)
        form.addRow(_("Voice description"), self.description)
        self.voice_name = QLineEdit()
        self.voice_name.setMaxLength(60)
        form.addRow(_("Name"), self.voice_name)
        frame.body.addLayout(form)

        self.samples = QWidget()
        sample_row = Flow(gap=8)
        self.samples.setLayout(sample_row)
        self.choices = QButtonGroup(self)
        for i in range(3):
            b = QPushButton(_("Preview {n}", n=i + 1))
            b.setCheckable(True)
            icons.set_icon(b, "play")
            self.choices.addButton(b, i)
            sample_row.addWidget(b)
        self.choices.idClicked.connect(self._listen)
        frame.body.addWidget(self.samples)
        self.status = hint_label("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        frame.body.addWidget(self.status)

        self.cancel = frame.add_button(_("Close"))
        self.cancel.clicked.connect(self.reject)
        self.generate = frame.add_button(_("Generate previews"))
        self.generate.clicked.connect(self._generate)
        self.save = frame.add_button(_("Save"), primary=True)
        self.save.clicked.connect(self._save)
        self._previewed.connect(self._show_previews)
        self._saved.connect(self._save_finished)
        self.key.textChanged.connect(self._sync)
        self.description.textChanged.connect(self._sync)
        self.voice_name.textChanged.connect(self._sync)
        self.finished.connect(lambda: engine.stop(PLAY_ID))
        self.resize(500, 1)
        self.description.setFocus()
        self._sync()

    def _input(self):
        return self.description.text().strip(), self.key.text().strip()

    def _status(self, text="", tone=""):
        self.status.setText(text)
        theme.set_tone(self.status, tone)
        self.status.setVisible(bool(text))

    def _sync(self):
        current = self._input()
        ready = self._request == current and bool(self._options)
        running = bool(self._busy)
        if not ready:
            self.engine.stop(PLAY_ID)
        self.samples.setVisible(ready)
        self.samples.setEnabled(not running)
        self.key.setEnabled(not running)
        self.description.setEnabled(not running)
        self.voice_name.setEnabled(not running)
        self.generate.setEnabled(not running and all(current))
        self.save.setEnabled(not running and ready and self.choices.checkedId() >= 0
                             and bool(self.voice_name.text().strip()))
        self.cancel.setEnabled(self._busy != "save")

    def _generate(self):
        description, key = self._input()
        self._request = (description, key)
        self._options = []
        self._created = None
        self._busy = "preview"
        self._status(_("Loading…"))
        self._sync()
        worker.start(lambda: (voicedesign.previews(description, key), ""),
                     self._previewed, "voice-design-previews", owner=self,
                     error=lambda e: ([], str(e) if isinstance(e, voicedesign.DesignError)
                                       else _("Couldn't load the voice.")))

    def _show_previews(self, options, error):
        self._busy = ""
        self._options = options
        self.choices.setExclusive(False)
        for button in self.choices.buttons():
            button.setChecked(False)
            button.setVisible(self.choices.id(button) < len(options))
        self.choices.setExclusive(True)
        self._status(error, "error" if error else "")
        self._sync()

    def _listen(self, index):
        if self._input() != self._request or not 0 <= index < len(self._options):
            return
        data, rate = self._options[index].audio
        played = self.engine.play(PLAY_ID, data, 1.0, preview=True, src_rate=rate)
        if played is None:
            self._status(_("Pick your headphones in Settings → Audio to hear it."), "error")
        else:
            self._status()
        self._sync()

    def _save(self):
        name = self.voice_name.text().strip()
        desc, key = self._input()
        sample = self._options[self.choices.checkedId()]
        created = self._created
        profile = self.profile
        self.engine.stop(PLAY_ID)
        self._busy = "save"
        self._status(_("Loading…"))
        self._sync()

        def save():
            if any(cv.name.casefold() == name.casefold() for cv in customvoices.load()[0]):
                return "", "", _("Choose a different name.")
            alias = voicedesign.remember_key(profile, key)
            voice = created[2] if created and created[:2] == (name, sample.id) else ""
            if not voice:
                voice = voicedesign.create(name, desc, sample, key)
            try:
                customvoices.save_design(name, voice, alias)
            except OSError:
                return "", voice, _("Couldn't save that voice.")
            return customvoices.PREFIX + name, "", ""

        worker.start(save, self._saved, "voice-design-save", owner=self,
                     error=lambda e: ("", "", str(e) if isinstance(e, voicedesign.DesignError)
                                       else _("Couldn't save that voice.")))

    def _save_finished(self, saved, created, error):
        self._busy = ""
        if created:
            self._created = (self.voice_name.text().strip(),
                             self._options[self.choices.checkedId()].id, created)
        if not saved:
            self._status(error, "error")
            self._sync()
            return
        self.saved_voice = saved
        self.accept()

    def reject(self):
        if self._busy != "save":
            super().reject()
