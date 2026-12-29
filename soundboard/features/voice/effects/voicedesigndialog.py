"""Voice tab → AI: describe a voice, and an AI service you have a key for picks the
voice changer's effects for it (soundboard.features.voice.effects.describe)."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLineEdit,
                               QPushButton, QVBoxLayout)

from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.services import aichat
from soundboard.ui.kit.layout import fit
from soundboard.ui.kit.dialogs import modals
from soundboard.ui.kit.appearance import theme
from soundboard.ui.kit import busy, worker
from soundboard.ui.kit.dialogs.modalframe import ModalFrame
from soundboard.ui.kit.panels.panel import hint_label
from soundboard.ui.kit.wheelguard import no_wheel
from soundboard.features.voice.effects import describe


def _saved_key(service: str) -> str:
    try:
        return aichat.read_key(service)
    except OSError:
        return ""


class VoiceDesignDialog(QDialog):
    """Once it's accepted: `mix`, the effects ({type: settings}), and `summary`, what
    the service says it made."""
    _made = Signal(object, str, str, str)
    _still_trying = Signal(str)   # the service's name: it's busy, and asked again

    def __init__(self, parent):
        super().__init__(parent)
        fit.watch(modals.keep_open(self))
        self.setWindowTitle(_("Create a voice"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.mix: dict = {}
        self.summary = ""
        self._busy = False
        self._stop = threading.Event()   # set: the answer being waited for isn't wanted
        self._pending_service = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = ModalFrame(_("Create a voice"),
                           _("Describe a voice. An AI service you have a key for picks "
                             "the voice changer's effects, and you can change any of "
                             "them after. Only your words are sent."),
                           mascot="", icon="speech", close=False)
        outer.addWidget(frame)
        form = QFormLayout()
        form.setSpacing(8)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.service = QComboBox()
        for s in aichat.SERVICES:
            self.service.addItem(s.name, s.id)
        no_wheel(self.service)
        form.addRow(_("AI service"), self.service)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(512)
        self.get_key = QPushButton(_("Get a key"))
        self.get_key.setAutoDefault(False)   # (Enter makes the voice)
        self.get_key.clicked.connect(lambda: busy.open_url(
            aichat.BY_ID[self._service()].keys, self.get_key, self))
        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        key_row.addWidget(self.key, 1)
        key_row.addWidget(self.get_key)
        key_box = QVBoxLayout()
        key_box.setSpacing(4)
        key_box.addLayout(key_row)
        key_box.addWidget(hint_label(_(
            "A long code you make on the service's website, not your password or chat "
            "login. Google Gemini has free ones.")))
        form.addRow(_("API key"), key_box)
        self.description = QLineEdit()
        self.description.setMaxLength(describe.LIMIT)
        self.description.setPlaceholderText(_("A raspy old pirate"))
        form.addRow(_("Voice description"), self.description)
        frame.body.addLayout(form)
        self.status = hint_label("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        frame.body.addWidget(self.status)

        self.cancel = frame.add_button(_("Close"))
        self.cancel.clicked.connect(self._cancel)
        self.finished.connect(lambda _r: self._stop.set())   # (Esc)
        self.make = frame.add_button(_("Make the voice"), primary=True)
        self.make.clicked.connect(self._make)
        self._made.connect(self._finished)
        self._still_trying.connect(self._service_busy)
        # start on the first service with a key saved
        for i, s in enumerate(aichat.SERVICES):
            if _saved_key(s.id):
                self.service.setCurrentIndex(i)
                break
        self.key.setText(_saved_key(self._service()))
        self.service.currentIndexChanged.connect(self._service_changed)
        self.key.textChanged.connect(self._key_changed)
        self.description.textChanged.connect(self._sync)
        self.description.returnPressed.connect(self._make)
        self.resize(500, 1)
        self.description.setFocus()
        self._status()
        self._sync()

    def _service(self) -> str:
        return str(self.service.currentData())

    def _service_changed(self):
        self.key.setText(_saved_key(self._service()))
        self._status()

    def _key_changed(self, text: str):
        """A key pasted for another service picks that service: each only takes its own."""
        key = aichat.clean_key(text)
        if key != text:
            self.key.setText(key)   # (comes back here)
            return
        service = aichat.service_of(key)
        if service and service != self._service():
            self.service.blockSignals(True)   # (picking one by hand fills in its saved key)
            self.service.setCurrentIndex(self.service.findData(service))
            self.service.blockSignals(False)
            self._status()
        self._sync()

    def _status(self, text="", tone=""):
        self.status.setText(text)
        theme.set_tone(self.status, tone)
        self.status.setVisible(bool(text))

    def _ready(self) -> bool:
        return (not self._busy and bool(self.key.text().strip())
                and bool(self.description.text().strip()))

    def _sync(self):
        busy = self._busy
        # Focus never lands on a control switched off below: Qt would hand it to Close,
        # which then becomes the default button, and the same Enter that started this
        # (or the next one) closes the dialog and throws the answer away.
        if busy and (self.make.hasFocus() or self.service.hasFocus()):
            self.description.setFocus()
        self.service.setEnabled(not busy)
        for w in (self.key, self.description):
            w.setReadOnly(busy)   # (not disabled: the description keeps the focus)
        self.make.setEnabled(self._ready())
        self.cancel.setText(_("Cancel") if busy else _("Close"))

    def _cancel(self):
        """Close; while it works, Cancel: it stops asking, and what was typed stays."""
        if not self._busy:
            self.reject()
            return
        self._stop.set()
        self._busy = False
        self._status()
        fit.shrink(self, 1)   # (no gap where the status was)
        self._sync()
        self.description.setFocus()   # (not left on Close: the next Enter would close it)

    def _service_busy(self, name: str):
        if self._busy:
            self._status(_("{name} is busy. Still trying…", name=name))

    def _make(self):
        if not self._ready():
            return
        service, key = self._service(), self.key.text().strip()
        description = self.description.text().strip()
        self._pending_service = service
        self._busy = True
        self._stop = stop = threading.Event()
        self._status(_("Loading…"))
        self._sync()

        def trying():
            busy.emit(self._still_trying, aichat.BY_ID[service].name, owner=self)

        def work():
            mix, summary = describe.make(description, service, key, trying, stop)
            if stop.is_set():
                return worker.SKIP
            try:
                aichat.remember_key(service, key)   # it worked: next time it's filled in
            except (OSError, ValueError):
                pass
            return mix, summary, "", ""

        worker.start(work, self._made, "voice-describe", owner=self,
                     error=lambda e: worker.SKIP if stop.is_set() else (
                         ({}, "", str(e), e.kind) if isinstance(e, aichat.AskError)
                         else ({}, "", _("Couldn't make that voice. Try describing "
                                         "it another way."), "error")))

    def _finished(self, mix, summary, error, fail_kind=""):
        if not self._busy:   # cancelled just as the answer came
            return
        self._busy = False
        if error or not mix:
            usage.used("voice-describe-failed")
            kind = fail_kind if fail_kind in usage.VOICE_DESCRIBE_FAILS else "error"
            usage.used(f"voice-describe-failed-{kind}")
            self._status(error, "error")
            self._sync()
            return
        usage.used("voice-describe-made")
        if self._pending_service in usage.AI_SERVICES:
            usage.used(f"voice-describe-made-{self._pending_service}")
        self.mix, self.summary = mix, summary
        self.accept()
