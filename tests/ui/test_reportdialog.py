"""Report a problem (ui/kit/dialogs/reportdialog.py) and what it sends (messages.py)."""
import json
from types import SimpleNamespace

import pytest

from conftest import process_events

from soundboard.core.community import feedback
from soundboard.core.diagnostics import applog, errors
from soundboard.online.network import net
from soundboard.online.services import messages
from soundboard.ui.kit import busy
from soundboard.ui.kit.dialogs import reportdialog

CFG = SimpleNamespace(mic_device="Headset", mon_device="Speakers", route="mic", theme="Dark",
                      lite_mode=False)
real_send = messages.send   # (conftest swaps it for each test)


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(busy.QDesktopServices, "openUrl", lambda u: urls.append(u.toString())
                        or True)
    monkeypatch.setattr(applog, "log_excerpt", lambda n: "the last lines")
    return urls


def test_with_the_log_sends_exactly_what_it_shows(qapp, opened, sent_messages):
    d = reportdialog.ask(CFG)
    assert not d.send_btn.isEnabled() and not d.plain_btn.isEnabled()   # nothing said yet
    d.text.setPlainText("the radio stopped")
    d.show_btn.click()
    assert d.details.isVisible()
    d.send_btn.click()                   # at once: it waits for the log to be read
    assert process_events(qapp, lambda: d.sent)
    assert sent_messages[0]["log_"] == d.details.toPlainText() == d.log_text
    assert "Mic: Headset" in d.log_text and "the last lines" in d.log_text
    assert d.ref in d.thanks_text.text() and not opened
    d.github_btn.click()
    body = feedback.issue_words(opened[0])[1]
    assert "the radio stopped" in body and d.ref in body
    assert "Headset" not in body and "the last lines" not in body   # public: never the log


def test_without_it_the_log_stays_here(qapp, opened, sent_messages):
    d = reportdialog.ask(CFG)
    d.text.setPlainText("the radio stopped")
    d.plain_btn.click()
    assert not d.send_btn.isEnabled()    # one of them is enough
    assert process_events(qapp, lambda: d.sent)
    assert sent_messages == [{"kind": "problem", "ref": d.ref, "text": "the radio stopped",
                              "contact": "", "about": ""}]
    d.close()


def test_report_it_brings_the_errors_words(qapp, opened, sent_messages):
    url = errors.report_url(errors.Problem("It broke", detail="boom"), "Radio")
    d = reportdialog.ask_about(None, url)
    assert d.about == feedback.issue_words(url)[0] and d.hint.text() == d.about
    assert d.plain_btn.isEnabled()       # no words needed...
    d.text.setPlainText("it went quiet")
    d.plain_btn.click()
    assert process_events(qapp, lambda: d.sent)
    d.github_btn.click()
    title, body = feedback.issue_words(opened[0].replace("%20", " "))
    assert title == d.about and "boom" in body and d.ref in body
    assert "it went quiet" in body       # ...but they go along
    assert not d.isVisible()


def test_the_log_has_no_names_and_fits(monkeypatch):
    monkeypatch.setattr(applog, "log_excerpt",
                        lambda n: "me@example.com\n" + "é\n" * 100_000)
    text = messages.log_text(CFG, "more")
    assert len(text.encode("utf-8")) <= messages.LOG_BYTES and "Mic: Headset" in text
    monkeypatch.setattr(applog, "log_excerpt", lambda n: "mail me@example.com")
    assert "me@example.com" not in messages.log_text(CFG)


def test_what_goes_to_the_server(monkeypatch):
    got = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self):
            return b"{}"
    monkeypatch.setattr(messages.net, "urlopen",
                        lambda req, timeout, feature: got.append((req, feature)) or Answer())
    real_send("problem", "ABCD2345", "é" * 5000, contact="x" * 500, about="it")
    req, feature = got[0]
    body = json.loads(req.data)
    assert feature == net.MESSAGE and req.full_url == messages.URL
    assert len(body["text"]) == messages.TEXT_MAX and len(body["contact"]) == messages.CONTACT_MAX
    assert body["test"] is True          # a copy run from source is never a real report
    assert body["log"] == "" and body["ref"] == "ABCD2345"
    assert set(body) == {"ref", "kind", "app", "version", "os", "text", "contact", "about",
                         "picks", "log", "test"}


def test_offline_mode_stops_it(monkeypatch):
    monkeypatch.setattr(net.netconfig, "_offline", True)
    assert not net.allowed(net.MESSAGE)


def test_a_reports_number_reads_easily():
    ref = messages.new_ref()
    assert len(ref) == 8 and not set(ref) & set("IO01") and ref != messages.new_ref()
