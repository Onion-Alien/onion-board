"""An open pop-up whose words or parts change gets its new height in one go (fit.refit):
taller or shorter, never another height on the way, and no empty space kept."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QWidget

from conftest import process_events
from soundboard import i18n
from soundboard.core.diagnostics import applog
from soundboard.ui.kit.dialogs import crashdialog, feedbackdialog, reportdialog
from soundboard.ui.kit.layout import fit


class Heights(QObject):
    def __init__(self):
        super().__init__()
        self.seen = []

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Resize:
            self.seen.append(ev.size().height())
        return False


@pytest.fixture(params=["en", "de"])
def lang(request):
    was = i18n.current()
    i18n.set_language(request.param)
    yield request.param
    i18n.set_language(was)


@pytest.fixture
def steps(qapp, monkeypatch):
    """steps(dialog, window height) opens it; the function it gives does one change and
    checks the size after it."""
    kept = []

    def settle():
        for _ in range(10):
            qapp.processEvents()

    def open_(make, tall):
        window = QWidget()
        window.resize(1000, tall)
        monkeypatch.setattr(fit, "screen_room", lambda *_: window.geometry())
        window.show()
        d, watch = make(window), Heights()
        kept.extend((d, window))
        d.show()
        settle()
        d.installEventFilter(watch)
        width = d.width()

        def step(change) -> int:
            watch.seen.clear()
            change()
            settle()
            assert watch.seen in ([], [d.height()])   # one resize at most, to where it stays
            assert d.width() == width   # (in a low window it stretched across all of it)
            lay = (d.property(fit.INSIDE) or d).layout()   # (what scrolls, once it does)
            need = fit.needed_height(d, d.width()) if d.property(fit.SCROLLS) \
                else lay.totalHeightForWidth(d.width())
            assert d.height() == min(need, fit.room(d).height())
            return d.height()
        return d, step
    yield open_
    for w in kept:
        w.close()
        w.deleteLater()


@pytest.mark.parametrize("tall", [1000, 380])
def test_a_card_whose_words_come_later(steps, tall):
    """In a low window the card scrolls and its button stays, as when it opens too tall;
    fewer words again: no room kept for the others."""
    from PySide6.QtWidgets import QDialog, QVBoxLayout
    from soundboard.ui.kit.dialogs.modalframe import ModalFrame

    def make(above):
        d = QDialog(above)
        fit.watch(d)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(0, 0, 0, 0)
        d.frame = ModalFrame("A card", "What it does.")
        lay.addWidget(d.frame)
        d.words = d.frame.add_text("Short.")
        d.more = d.frame.add_text("Words that wrap onto many lines. " * 40)
        d.more.hide()
        d.done_btn = d.frame.add_button("Done")
        d.setMinimumWidth(480)
        fit.only_refit(d)
        return d
    d, step = steps(make, tall)

    def show_more(on):
        d.more.setVisible(on)
        fit.refit(d, d.words)
    opened = d.height()
    for _ in range(2):
        assert step(lambda: show_more(True)) > opened
        assert (d.frame.body_scroll is not None) == (tall == 380)
        foot = d.done_btn.mapToGlobal(d.done_btn.rect().bottomLeft()).y()
        assert foot <= d.parentWidget().geometry().bottom()
        assert step(lambda: show_more(False)) == opened


@pytest.mark.parametrize("tall", [1000, 420])
def test_the_crash_report(lang, steps, monkeypatch, tall):
    monkeypatch.setattr(crashdialog.QDesktopServices, "openUrl", lambda _url: False)
    rep = applog.Report(title="OSError: x", text="line\n" * 50)
    d, step = steps(lambda w: crashdialog.CrashDialog(rep, None, w), tall)
    opened = d.height()
    assert step(d.show_btn.click) > opened
    assert step(d.show_btn.click) == opened   # it kept the report's room, empty
    assert step(d.copy_btn.click) > opened
    step(d.github_btn.click)
    step(d.show_btn.click)
    step(d.show_btn.click)


@pytest.mark.parametrize("tall", [1000, 600, 420])
@pytest.mark.parametrize("which", ["feedback", "report"])
def test_the_message_boxes(qapp, lang, steps, monkeypatch, sent_messages, which, tall):
    """At 420 and 600 px what's in them scrolls: they shrank to 60 px and back each time."""
    from soundboard.online.services import messages
    from soundboard.core.reports import usage
    monkeypatch.setattr(usage, "improve", lambda *a: None)
    works = messages.send

    def fails(*_a, **_k):
        raise OSError("offline")
    box = feedbackdialog.FeedbackDialog if which == "feedback" else reportdialog.ReportDialog
    d, step = steps(lambda w: box(SimpleNamespace(), w), tall)
    if which == "report":
        assert process_events(qapp, lambda: d.log_text is not None)
        part = d.show_btn
    else:
        part = d.boxes["sounds"]
    d.text.setPlainText("words")
    opened = d.height()

    def send():
        d.send_btn.click()
        assert process_events(qapp, lambda: not d._sending)
    step(part.click)
    assert step(part.click) == opened
    monkeypatch.setattr(messages, "send", fails)
    step(send)
    assert not d.failed.isHidden()
    step(part.click)
    step(part.click)
    step(send)
    monkeypatch.setattr(messages, "send", works)
    assert step(send) < opened and d.sent
