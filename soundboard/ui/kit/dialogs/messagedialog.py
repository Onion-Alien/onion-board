"""What *Send feedback* and *Report a problem* share: a box to type in, a line for how to
reply, sending it off the UI thread (online/services/messages.py), and the thank you that
takes the form's place, with the Discord as its main button."""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QLabel, QLineEdit, QPlainTextEdit, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)
import shiboken6

from soundboard.core.community import feedback
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.online.services import messages
from soundboard.ui.kit import busy
from soundboard.ui.kit.dialogs.modalframe import ModalDialog
from soundboard.ui.kit.visuals import icons

log = logging.getLogger(__name__)

TEXT_LINES = 4   # the box's height, in lines


class MessageDialog(ModalDialog):
    KEEP_OPEN = True   # a click outside doesn't close it: it would lose what they typed
    _answered = Signal(object)   # worker -> UI: the error, or None once it's sent

    def __init__(self, cfg, parent, title: str, **kw):
        super().__init__(parent, title, width=550, **kw)
        self.cfg = cfg
        self.sent = False
        self.ref = messages.new_ref()
        self._sending = False
        self.heading, self.hint = self.frame.heading, self.frame.subtitle
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._answered.connect(self._on_answer)
        self.pages = QStackedWidget()   # as wide as the card, whatever its page holds
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.frame.close_btn.setAutoDefault(False)   # (Enter is Send, never the ✕)

    # ---------------------------------------------------------------- the form's parts
    def _text_box(self, placeholder: str) -> QPlainTextEdit:
        box = self.text = QPlainTextEdit()
        box.setObjectName("saybox")
        box.setPlaceholderText(placeholder)
        box.setAccessibleName(placeholder)
        box.setTabChangesFocus(True)
        box.setFixedHeight(box.fontMetrics().lineSpacing() * TEXT_LINES + 24)
        box.textChanged.connect(self._limit)
        return box

    def _limit(self):
        said = self.text.toPlainText()
        if len(said) > messages.TEXT_MAX:
            self.text.textCursor().deletePreviousChar()
            if len(self.text.toPlainText()) > messages.TEXT_MAX:   # (a long paste)
                self.text.setPlainText(said[:messages.TEXT_MAX])

    def _contact_line(self) -> QLineEdit:
        line = self.contact = QLineEdit()
        line.setPlaceholderText(_("Want a reply? Your Discord name or e-mail (optional)"))
        line.setAccessibleName(line.placeholderText())
        line.setMaxLength(messages.CONTACT_MAX)
        return line

    def _error_line(self) -> QLabel:
        self.failed = QLabel()
        self.failed.setObjectName("error")
        self.failed.setTextFormat(Qt.TextFormat.PlainText)
        self.failed.setWordWrap(True)
        self.failed.hide()
        return self.failed

    # ---------------------------------------------------------------- sending
    def _post(self, btn, kind: str, **what) -> None:
        """Send it from a thread, `btn` busy meanwhile; `_on_answer` gets how it went."""
        if self._sending:
            return
        self._sending = True
        self._sent_with = btn
        self.failed.hide()
        self._release = busy.hold(btn, _("Sending…"))
        self._sync_send()
        ref, said = self.ref, self.text.toPlainText().strip()
        contact = self.contact.text().strip()

        def run():
            error: Exception | None = None
            try:
                messages.send(kind, ref, said, contact=contact, **what)
            except Exception as e:  # noqa: BLE001 - offline, server down: said in the box
                log.info("the message wasn't sent: %s", type(e).__name__)
                error = e
            busy.emit(self._answered, error, owner=self)   # (the box may be closed by now)
        threading.Thread(target=run, daemon=True, name="message").start()

    def _on_answer(self, error):
        self._sending = False
        self._release()
        self._sync_send()
        if error is None:
            self.sent = True
            self._thanks()
            return
        # only a failure: a message that went is never tied to this PC's count (usage.py)
        usage.used("message-send-failed")
        from soundboard.core.diagnostics import errors
        from soundboard.ui.kit.appearance import theme
        self.failed.setText(_("That didn't send, and what you typed is still here. {why}",
                              why=errors.plain(error)))
        theme.set_tone(self.failed, "error")
        self.failed.show()
        self._fit_height()

    def _sync_send(self):
        """What can be pressed now: nothing twice while it's on its way."""

    # ---------------------------------------------------------------- the thank you
    def _thanks(self):
        raise NotImplementedError

    def _show_thanks(self, heading: str):
        """The second page in the form's place, the footer emptied for its buttons."""
        form = self.pages.widget(0)
        assert form is not None   # the form, then the thanks
        # the stack is as tall as its tallest page: only the short thanks page is left in it
        self.pages.removeWidget(form)
        form.setParent(self)
        form.hide()
        self.heading.setText(heading)
        self.hint.hide()
        foot = self.frame.footer
        for i in reversed(range(foot.count())):
            # (taken out, not hidden in it: a hidden button left the row's room to the others)
            item = foot.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None:
                foot.removeWidget(w)
                w.hide()
        self.frame._lefts = 0
        self.discord_btn = self.frame.add_button(_("Join the Discord"), primary=True)
        icons.set_icon(self.discord_btn, "discord", "on_accent")
        self.discord_btn.clicked.connect(self.open_discord)

    def _thanks_done(self):
        self.done_btn = self.frame.add_button(_("Done"))
        self.done_btn.clicked.connect(self.accept)
        self._fit_height()
        self.discord_btn.setFocus()

    def _words(self, text: str) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.thanks_text = QLabel(text)
        self.thanks_text.setObjectName("helpbody")
        self.thanks_text.setTextFormat(Qt.TextFormat.PlainText)
        self.thanks_text.setWordWrap(True)
        self.thanks_text.setMinimumWidth(1)   # (as ModalFrame.add_text)
        v.addWidget(self.thanks_text, 0, Qt.AlignmentFlag.AlignTop)
        return w

    def open_discord(self):
        self._open(feedback.DISCORD_URL)

    def _open(self, url: str):
        if busy.open_url(url, window=self.parentWidget(),
                         failed=_("Couldn't open your browser. The page is")):
            self.accept()

    # ---------------------------------------------------------------- size
    def _fit_height(self):
        if not shiboken6.isValid(self):
            return
        page = self.pages.currentWidget()
        if page is not None:
            page_layout = page.layout()
            assert page_layout is not None   # both pages have a vertical layout
            page_layout.invalidate()
            page.updateGeometry()
        stack_layout = self.pages.layout()
        assert stack_layout is not None   # QStackedWidget owns its layout
        stack_layout.invalidate()
        self.pages.updateGeometry()
        card = self.frame.layout()
        assert card is not None   # the frame's own
        card.invalidate()
        card.activate()
        self.updateGeometry()
        lay = self.layout()
        assert lay is not None   # made in ModalDialog
        lay.activate()
        need = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else 0
        self.resize(self.width(), max(need, self.minimumSizeHint().height()))


def opened[D: MessageDialog](dlg: D) -> D:
    """Show the box (modal, not waited on: what plays keeps playing). Returns it."""
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg
