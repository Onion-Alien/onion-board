"""Send feedback's "What would you improve?" box (ui/kit/dialogs/feedbackdialog.py) and what it
sends (usage.improve / other_tag)."""
from types import SimpleNamespace

import pytest

from conftest import process_events
from usage_flat import name

from soundboard.core.community import feedback
from soundboard.core.reports import usage
from soundboard.ui.kit import busy
from soundboard.ui.kit.dialogs import feedbackdialog


def test_other_tag_keeps_the_words_and_drops_anything_personal():
    assert usage.other_tag("More anime sounds, please!") == "more-anime-sounds-please"
    assert usage.other_tag("mail me at a.b@example.com or 0211234567") == "mail-me-at-or"
    assert usage.other_tag("see https://example.com/x and www.example.org") == "see-and"
    assert usage.other_tag("Mehr Geräusche bitte") == "mehr-geräusche-bitte"
    assert usage.other_tag("   ") == ""
    long = usage.other_tag("word " * 100)
    assert len(long) <= usage.OTHER_MAX and long.endswith("word")


def test_improve_sends_only_known_names_and_the_tidied_other(monkeypatch):
    sent = []
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda f: True)
    monkeypatch.setattr(usage, "send", lambda events, install="": (
        sent.append((events, install)) or True))
    # only usage's own threads run inline (patching threading.Thread itself breaks
    # any other thread that starts meanwhile)
    monkeypatch.setattr(usage, "threading", SimpleNamespace(
        Thread=lambda target, args, kwargs, **kw:
        SimpleNamespace(start=lambda: target(*args, **kwargs))))
    cfg = SimpleNamespace(stats_id="abc")
    assert usage.improve(cfg, ["looks", "nonsense", "other"], "Dark mode me@example.com")
    assert [name(e) for e in sent[0][0]] == ["improve/looks", "improve/other/dark-mode"]
    # anonymous: a one-off tag per send, never the one from this PC's ID
    tag = sent[0][1]
    assert tag and tag != usage.user_tag("abc")
    sent.clear()
    usage.improve(cfg, ["sounds"], "typed but Other not ticked")
    assert [name(e) for e in sent[0][0]] == ["improve/sounds"]
    assert sent[0][1] not in {tag, usage.user_tag("abc")}


def test_follow_ups_go_under_their_pick_and_only_known_names(monkeypatch):
    sent = []
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda f: True)
    monkeypatch.setattr(usage, "send", lambda events, install="": (
        sent.append((events, install)) or True))
    # only usage's own threads run inline (patching threading.Thread itself breaks
    # any other thread that starts meanwhile)
    monkeypatch.setattr(usage, "threading", SimpleNamespace(
        Thread=lambda target, args, kwargs, **kw:
        SimpleNamespace(start=lambda: target(*args, **kwargs))))
    picks = ["bugs", "bugs/crashes", "sounds/made-up", "looks/crowded", "sounds", "sounds/music"]
    usage.improve(SimpleNamespace(stats_id="abc"), picks, bugs="Crashes when I alt-tab")
    assert [name(e) for e in sent[0][0]] == [
        "improve/sounds", "improve/sounds/music",
        "improve/bugs", "improve/bugs/said/crashes-when-i-alt-tab"]
    long = usage.other_tag("bug " * 100, usage.BUGS_MAX)   # bugs get more room than Other
    assert usage.OTHER_MAX < len(long) <= usage.BUGS_MAX


def test_every_follow_up_is_a_counted_name():
    more = feedbackdialog.follow_ups()
    assert set(more) == set(usage.IMPROVE_MORE)
    for key, subs in more.items():
        assert [k for k, _t in subs] == list(usage.IMPROVE_MORE[key])


def test_improve_sends_nothing_when_the_count_is_off(monkeypatch):
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda f: False)
    monkeypatch.setattr(usage, "send", lambda payload: 1 / 0)
    assert not usage.improve(SimpleNamespace(stats_id="abc"), ["sounds"])


def test_every_pick_is_a_counted_name():
    # ("other" is what older versions send: the text box took its place)
    assert [k for k, _t in feedbackdialog.picks()] == [k for k in usage.IMPROVE if k != "other"]


def test_the_box_asks_sends_and_thanks(qapp, monkeypatch, sent_messages):
    calls, opened = [], []
    monkeypatch.setattr(usage, "improve", lambda cfg, picks: calls.append(picks))
    monkeypatch.setattr(busy.QDesktopServices, "openUrl", lambda u: opened.append(u.toString())
                        or True)
    dlg = feedbackdialog.FeedbackDialog(SimpleNamespace())
    dlg.show()
    assert not dlg.send_btn.isEnabled() and dlg.anon_note.isVisible()
    dlg.boxes["speed"].setChecked(True)
    assert dlg.send_btn.isEnabled()
    dlg.boxes["speed"].setChecked(False)
    dlg.text.setPlainText("  a dark theme ")      # words alone are enough
    assert dlg.send_btn.isEnabled()
    dlg.contact.setText("someone")
    assert not dlg.anon_note.isVisible()         # with a name in it, it isn't
    dlg.boxes["speed"].setChecked(True)
    dlg.send_btn.click()
    assert not dlg.sent
    dlg.send_btn.click()                         # pressed again on its way: sent once
    assert process_events(qapp, lambda: dlg.sent)
    assert sent_messages == [{"kind": "feedback", "ref": dlg.ref, "text": "a dark theme",
                              "contact": "someone", "picks": ["speed"]}]
    assert calls == [["speed"]] and not opened   # nothing opens the browser by itself
    assert dlg.thanks_text.isVisible() and not dlg.text.isVisible()
    assert dlg.discord_btn.objectName() == "primary"
    dlg.discord_btn.click()
    assert opened == [feedback.DISCORD_URL] and not dlg.isVisible()


def test_a_failed_send_keeps_what_was_typed(qapp, monkeypatch, sent_messages):
    from soundboard.online.services import messages
    works = messages.send

    def offline(*_a, **_k):
        raise TimeoutError("timed out")
    monkeypatch.setattr(messages, "send", offline)
    monkeypatch.setattr(usage, "improve", lambda *a, **k: None)
    dlg = feedbackdialog.FeedbackDialog(SimpleNamespace())
    dlg.show()
    dlg.text.setPlainText("more goats")
    dlg.send_btn.click()
    assert process_events(qapp, lambda: dlg.failed.isVisible())
    assert "internet" in dlg.failed.text() and dlg.text.toPlainText() == "more goats"
    ref = dlg.ref
    monkeypatch.setattr(messages, "send", works)
    dlg.send_btn.click()
    assert process_events(qapp, lambda: dlg.sent)
    assert sent_messages[0]["ref"] == ref   # the same one: the server keeps it once
    dlg.close()


def test_closing_it_while_sending_is_fine(qapp, monkeypatch):
    import threading
    from soundboard.online.services import messages
    go, done = threading.Event(), threading.Event()
    monkeypatch.setattr(messages, "send", lambda *a, **k: (go.wait(5), done.set()))
    dlg = feedbackdialog.FeedbackDialog(SimpleNamespace())
    dlg.show()
    dlg.text.setPlainText("bye")
    dlg.send_btn.click()
    dlg.close()
    process_events(qapp, lambda: False, timeout=0.2)
    go.set()
    assert process_events(qapp, done.is_set)
    process_events(qapp, lambda: False, timeout=0.2)


def test_ticking_a_pick_opens_its_follow_ups(qapp):
    from PySide6.QtWidgets import QApplication

    def settle():
        for _ in range(3):
            QApplication.processEvents()
    dlg = feedbackdialog.FeedbackDialog(SimpleNamespace())
    dlg.show()
    settle()
    closed = dlg.height()
    assert not any(p.isVisible() for p in dlg.more.values())
    dlg.boxes["looks"].setChecked(True)
    settle()
    assert dlg.height() > closed               # grows with its follow-ups
    dlg.boxes["looks"].setChecked(False)
    settle()
    assert dlg.height() == closed              # and shrinks back, no gap left
    dlg.boxes["bugs"].setChecked(True)
    assert "bugs" not in dlg.more               # bugs: words only
    assert not dlg.more["sounds"].isVisible()
    dlg.sub_boxes["sounds/music"].setChecked(True)    # its pick isn't ticked: not sent
    assert dlg.chosen() == ["bugs"]
    dlg.deleteLater()


@pytest.mark.parametrize("key", list(feedbackdialog.follow_ups()))
def test_follow_up_height_settles_during_the_checkbox_change(qapp, key):
    dlg = feedbackdialog.FeedbackDialog(SimpleNamespace())
    dlg.show()
    for _ in range(4):
        qapp.processEvents()
    closed = dlg.height()
    for _ in range(3):
        dlg.boxes[key].click()
        opened = dlg.height()
        assert opened > closed
        for _ in range(4):
            qapp.processEvents()
            assert dlg.height() == opened
        dlg.boxes[key].click()
        assert dlg.height() == closed
        for _ in range(4):
            qapp.processEvents()
            assert dlg.height() == closed
    dlg.deleteLater()
