"""*Report a problem*: what went wrong, typed here and sent from here, with or without the
app's log.

The two send buttons are the question: *Send with the log* or *Send without it*, and *See
what's in it* shows the very text that would go (online/services/messages.py log_text). Once
it's sent, the thank you gives its number and offers a public GitHub issue too, already
filled in with their words, never with the log."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPlainTextEdit, QVBoxLayout, QWidget

from soundboard import __version__
from soundboard.core.community import feedback
from soundboard.i18n import _
from soundboard.online.services import messages
from soundboard.ui.kit import busy
from soundboard.ui.kit.dialogs.messagedialog import MessageDialog, opened
from soundboard.ui.kit.panels.panellabels import hint_label


class ReportDialog(MessageDialog):
    _built = Signal(str)   # worker -> UI: the log's text

    def __init__(self, cfg, parent=None, *, about: str = "", extra: str = "",
                 kind: str = "problem", url: str = ""):
        """`about`: what it's about (an add-on, an error's title): shown, and sent with it.
        `extra`: more the place they came from knows, sent only with the log. `url`: an
        issue already filled in, for the GitHub button."""
        super().__init__(cfg, parent, _("Report a problem"), mascot="bun")
        self.about, self.kind, self._url = about, kind, url
        self.setWindowTitle(_("Report a problem"))
        self.log_text: str | None = None   # None: not put together yet
        self._waiting = False   # Send with the log was pressed before it was
        f = self.frame
        self.hint.setText(about or _("Tell us what went wrong and we'll fix it."))
        self.hint.setVisible(True)
        self.pages.addWidget(self._form())
        self.pages.addWidget(self._words(""))
        f.add_widget(self.pages)
        self.focus_first(self.text)
        self._built.connect(self._got_log)

        def build():
            busy.emit(self._built, messages.log_text(cfg, extra), owner=self)
        threading.Thread(target=build, daemon=True, name="report-log").start()

    def _form(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(self._text_box(_("What happened? What were you doing just before?")))
        self.text.textChanged.connect(self._changed)
        v.addWidget(self._contact_line())
        self.log_note = hint_label(_(
            "The app's log helps us find it. It can name your sounds, devices and programs. "
            "Your user name and PC name are taken out."))
        v.addWidget(self.log_note)
        self.details = QPlainTextEdit()
        self.details.setObjectName("saybox")
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.details.setFixedHeight(180)
        self.details.setAccessibleName(_("The app's log"))
        self.details.hide()
        v.addWidget(self.details)
        v.addWidget(self._error_line())
        f = self.frame
        self.send_btn = f.add_button(_("Send with the log"), primary=True)
        self.send_btn.clicked.connect(self.send_with_log)
        self.plain_btn = f.add_button(_("Send without it"))
        self.plain_btn.clicked.connect(self.send_plain)
        self.show_btn = f.add_button(_("See what's in it"), left=True)
        self.show_btn.setProperty("quiet", True)
        self.show_btn.clicked.connect(self._toggle_details)
        self._changed()
        return w

    def _changed(self):
        # from a failure the app already knows what broke: words are extra
        ok = bool(self.about or self.text.toPlainText().strip())
        for btn in (self.send_btn, self.plain_btn):
            if not self._sending:
                btn.setEnabled(ok)
            elif btn is not self._sent_with:   # (that one is busy: busy.hold's)
                btn.setEnabled(False)

    _sync_send = _changed

    def _toggle_details(self):
        on = self.details.isHidden()
        self.details.setVisible(on)
        self.show_btn.setText(_("Hide it") if on else _("See what's in it"))
        self._fit_height()

    def _got_log(self, text: str):
        self.log_text = text
        self.details.setPlainText(text)
        if self._waiting:
            self._waiting = False
            self.send_with_log()

    def send_with_log(self):
        if self._sending:
            return
        if self.log_text is None:   # (a moment: it's being read)
            self._waiting = True
            return
        self._post(self.send_btn, self.kind, about=self.about, log_=self.log_text)

    def send_plain(self):
        self._waiting = False
        self._post(self.plain_btn, self.kind, about=self.about)

    def _thanks(self):
        self.thanks_text.setText(_(
            "Your report number is {ref}. Say it on our Discord if you'd like to talk it "
            "through.\n\nHave a GitHub account? You can also open a public issue to follow the "
            "fix. It gets your words, never the log.", ref=self.ref))
        self.thanks_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._show_thanks(_("Sent. Thank you!"))
        self.github_btn = self.frame.add_button(_("Open a GitHub issue"))
        self.github_btn.clicked.connect(lambda: self._open(self.issue_url()))
        self._thanks_done()

    def issue_url(self) -> str:
        said = self.text.toPlainText().strip()
        if self._url:
            return feedback.with_words(self._url, said, self.ref)
        return feedback.problem_url(__version__, self.about, said=said, ref=self.ref)


def ask(cfg, parent=None, **about) -> ReportDialog:
    """Show the box over `parent`'s window (ReportDialog's arguments). Returns it."""
    return opened(ReportDialog(cfg, parent, **about))


def ask_about(window: QWidget | None, url: str = "") -> ReportDialog:
    """The box from anywhere (a "didn't work" card, an error's *Report it*), with what an
    already filled-in issue (`url`, errors.report_url) says."""
    title, body = feedback.issue_words(url)
    top = window.window() if window is not None else None
    return ask(getattr(top, "cfg", None), window, about=title, extra=body, url=url)
