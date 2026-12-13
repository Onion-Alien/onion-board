"""*Enjoying Onion Board?*: when it's due (enjoy.py), what it sends (usage.survey) and
the card (ui/window/enjoycontrol.py)."""
import time

import pytest
from conftest import own_module
from test_mainwindow import window  # noqa: F401  (the real MainWindow)

from soundboard.core import enjoy, usage
from soundboard.sounds.library import Config

DAY = 86400.0
NOON = time.mktime((2026, 10, 1, 12, 0, 0, 0, 0, -1))


@pytest.fixture(autouse=True)
def _fresh_run():
    enjoy.forget_run()
    yield
    enjoy.forget_run()


def busy(cfg, things):
    """`things` done in a fresh run."""
    enjoy.forget_run()
    enjoy.add(cfg, 0, 0)
    enjoy.add(cfg, things, 0)


def test_first_asked_after_enough_things_on_any_days():
    c = Config()
    busy(c, enjoy.FIRST - 1)
    assert not enjoy.due(c, NOON)   # one short
    busy(c, 1)
    assert enjoy.due(c, NOON)


def test_asked_again_after_more_use_and_weeks_then_stops():
    c = Config()
    busy(c, enjoy.FIRST)
    for n in range(1, enjoy.ASKS + 1):
        enjoy.asked(c, NOON)
        assert c.enjoy_asks == n and c.enjoy_state == "done" and not enjoy.due(c, NOON)
        busy(c, enjoy.AGAIN)
        assert not enjoy.due(c, NOON + (enjoy.AGAIN_DAYS - 1) * DAY)   # too soon
        if n < enjoy.ASKS:
            assert enjoy.due(c, NOON + enjoy.AGAIN_DAYS * DAY)
    assert not enjoy.due(c, NOON + 365 * DAY)   # ASKS times, then never


def test_more_time_alone_isnt_enough():
    c = Config()
    busy(c, enjoy.FIRST)
    enjoy.asked(c, NOON)
    busy(c, enjoy.AGAIN - 1)
    assert not enjoy.due(c, NOON + 365 * DAY)


def test_words_sent_means_never_again():
    c = Config()
    busy(c, enjoy.FIRST)
    enjoy.asked(c, NOON)
    enjoy.told(c)
    busy(c, enjoy.AGAIN * 5)
    assert not enjoy.due(c, NOON + 365 * DAY)
    assert c.enjoy_total == enjoy.FIRST   # stops counting too


def test_open_time_alone_never_asks(monkeypatch):
    """Hours open with nothing played or used: nothing counts."""
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda feature: True)
    monkeypatch.setattr(usage, "_use_counts", {})
    c = Config()
    for i in range(10):
        usage.open_tick(c, 1000.0 + i * 60)
    assert not c.enjoy_total and not enjoy.due(c, NOON + 30 * DAY)


def test_plays_and_features_used_count(monkeypatch):
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda feature: True)
    counts: dict = {}
    monkeypatch.setattr(usage, "_use_counts", counts)
    plays = [0]
    monkeypatch.setattr(usage, "total_plays", lambda cfg: plays[0])
    c = Config()
    usage.open_tick(c, 1000.0)   # the first tick only notes the totals
    plays[0] = 7
    counts["voice"] = 2
    usage.open_tick(c, 1060.0)
    assert c.enjoy_total == 9
    monkeypatch.setattr(usage, "enabled", lambda: False)   # count off: nothing piles up
    plays[0] = 50
    usage.open_tick(c, 1120.0)
    assert c.enjoy_total == 9


def test_an_older_versions_settings_carry_over():
    """Its per-date counts become the total; a showing it already did is the first."""
    c = Config(enjoy_days={"2026-10-01": 30, "2026-10-02": 40, "x": "nope", "y": None})
    assert enjoy.due(c, NOON) and c.enjoy_total == 70
    old = Config(enjoy_days={"2026-10-01": 30}, enjoy_state="done")
    assert not enjoy.due(old) and old.enjoy_asks == 1 and old.enjoy_at == 30
    busy(old, enjoy.AGAIN)
    assert enjoy.due(old, time.time() + enjoy.AGAIN_DAYS * DAY)


def test_bad_saved_values_dont_break_it():
    c = Config(enjoy_total="garbage", enjoy_asks=None, enjoy_at="x", enjoy_last="y",
               enjoy_days="garbage")
    busy(c, enjoy.FIRST)
    assert c.enjoy_total == enjoy.FIRST and enjoy.due(c, NOON)


def test_survey_sends_fixed_names_and_cleaned_words(monkeypatch):
    sent = []
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage.net, "allowed", lambda feature: True)
    monkeypatch.setattr(usage, "send", lambda events, *a, **k: sent.append((events, k)))

    class Now:   # run the send thread inline
        def __init__(self, target, args, kwargs=None, **kw):
            self.go = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self.go()

    own_module(monkeypatch, usage, "threading", Thread=Now)   # (usage's alone)
    assert usage.survey("abc", "positive", "Love it! mail me@example.com 0211234567")
    assert usage.survey("abc", "negative")
    assert usage.survey("abc", "shown", "ignored")
    assert not usage.survey("abc", "made-up")
    assert usage.survey("abc", "uninstall-yes", "ignored")
    assert [e[0][0]["name"] for e in sent] == ["feedback"] * 4
    attrs = [e[0][0].get("attrs") for e in sent]
    assert attrs[0]["what"] == "positive" and "example.com" not in attrs[0]["said"]
    assert "0211234567" not in attrs[0]["said"] and attrs[0]["said"].startswith("love-it")
    assert attrs[1] == {"what": "negative"} and attrs[2] == {"what": "shown"}
    assert attrs[3] == {"what": "uninstall-yes"}
    assert {e[1]["install"] for e in sent} == {usage.user_tag("abc")}   # never this PC's ID
    monkeypatch.setattr(usage, "enabled", lambda: False)
    assert not usage.survey("abc", "positive")


def _ready(w, monkeypatch, sent):
    monkeypatch.setattr(usage, "enabled", lambda: True)
    monkeypatch.setattr(usage, "survey", lambda sid, what, said="": sent.append((what, said)))
    marks = w.enjoy_marks = []   # never this PC's registry
    monkeypatch.setattr(enjoy, "mark_uninstall", lambda: marks.append("mark"))
    monkeypatch.setattr(enjoy, "unmark_uninstall", lambda: marks.append("unmark"))
    monkeypatch.setattr(w, "isVisible", lambda: True)
    monkeypatch.setattr(w, "isActiveWindow", lambda: True)
    w.cfg.enjoy_total = enjoy.FIRST
    w.enjoyctl.due = True


def test_card_thumb_then_words(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    assert c.maybe_show() and c.is_open and c.scrim.isVisibleTo(w)
    assert w.cfg.enjoy_asks == 1   # counted from the moment it shows
    c.up.click()
    assert c.is_open and c.said is not None
    c.said.setText("the voice changer")
    c.said.returnPressed.emit()   # Enter sends
    assert not c.is_open and w.cfg.enjoy_told
    assert sent == [("shown", ""), ("positive", ""), ("positive", "the voice changer")]
    assert c.maybe_show() and not c.is_open   # not again this run
    w.cfg.enjoy_total += enjoy.AGAIN * 10
    assert not enjoy.due(w.cfg, time.time() + 365 * DAY)   # they told us: never again


def test_no_words_can_be_asked_again(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.up.click()
    c.skip()
    assert not w.cfg.enjoy_told
    w.cfg.enjoy_total += enjoy.AGAIN
    assert enjoy.due(w.cfg, time.time() + enjoy.AGAIN_DAYS * DAY)


def test_the_words_step_asks_plainly(window, monkeypatch):  # noqa: F811
    """An example in a roomy box, Send the main button and Skip a quiet one on the left."""
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.up.click()
    assert c.said.placeholderText() and c.said.minimumHeight() >= 36
    from PySide6.QtWidgets import QPushButton
    buttons = {b.text(): b for b in c.frame.findChildren(QPushButton)}
    assert buttons["Send"].objectName() == "primary" and buttons["Skip"].property("quiet")
    c.close()


def test_closing_it_counts_as_dismissed(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.frame.close_btn.click()
    assert not c.is_open and w.cfg.enjoy_asks == 1
    assert sent == [("shown", ""), ("dismissed", "")]
    c.show()
    c.scrim.mousePressEvent(type("E", (), {"accept": lambda self: None})())   # a click outside
    assert not c.is_open and sent[-1] == ("dismissed", "")


def test_skip_after_a_thumb_sends_no_words(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.down.click()
    c.said.setText("")
    c.send_said()
    assert c.asked_uninstall and sent == [("shown", ""), ("negative", ""), ("uninstall-shown", "")]
    c._hide()


def test_thumb_down_with_words_just_thanks(window, monkeypatch):  # noqa: F811
    """Thumb down and a reason typed: sent, thanks, and no sorry card or uninstaller."""
    from soundboard.ui.window import enjoycontrol
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    ran = []
    monkeypatch.setattr(enjoycontrol.EnjoyControl, "uninstall", lambda self: ran.append(1))
    c = w.enjoyctl
    c.show()
    c.down.click()
    c.said.setText("too many buttons")
    c.said.returnPressed.emit()
    assert not c.is_open and not c.asked_uninstall and not ran
    assert sent == [("shown", ""), ("negative", ""), ("negative", "too many buttons")]


def test_thumb_down_no_reason_sorry_then_the_uninstaller(window, monkeypatch):  # noqa: F811
    """Thumb down and no reason (Send with nothing typed, Skip, ✕): the sorry card (no
    buttons), then the uninstaller by itself, or at once on its ✕."""
    from soundboard.ui.window import enjoycontrol
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    ran = []
    monkeypatch.setattr(enjoycontrol.EnjoyControl, "uninstall", lambda self: ran.append(1))
    c = w.enjoyctl
    c.show()
    c.down.click()
    c.said.returnPressed.emit()   # Send with nothing typed
    assert c.is_open and c.asked_uninstall and c.said is None and c._sorry.isActive()
    from PySide6.QtWidgets import QPushButton
    assert [b for b in c.frame.findChildren(QPushButton) if b is not c.frame.close_btn] == []
    assert sent == [("shown", ""), ("negative", ""), ("uninstall-shown", "")]
    c._sorry.timeout.emit()
    assert ran == [1]
    c._hide()
    for leave in (c.skip, lambda: c.frame.close_btn.click()):
        ran.clear()
        c.show()
        c.down.click()
        leave()   # Skip or ✕ under the words: the sorry card too
        assert c.asked_uninstall and sent[-1] == ("uninstall-shown", "")
        c.frame.close_btn.click()   # ✕ on the sorry card: the uninstaller at once
        assert ran == [1]
        c._hide()


def test_thumb_up_never_asks_to_uninstall(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.up.click()
    c.skip()
    assert not c.is_open and not c.asked_uninstall
    assert not any(what.startswith("uninstall-") for what, _ in sent)


def test_uninstall_runs_the_uninstaller_then_quits(window, monkeypatch, tmp_path):  # noqa: F811
    from soundboard.ui.window import enjoycontrol
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    exe = tmp_path / "unins000.exe"
    exe.write_bytes(b"")
    ran, later, opened = [], [], []
    monkeypatch.setattr(enjoycontrol, "uninstaller", lambda: exe)
    monkeypatch.setattr(enjoycontrol.subprocess, "Popen", lambda args, **k: ran.append(args))
    monkeypatch.setattr(enjoycontrol.QTimer, "singleShot", lambda ms, fn: later.append(fn))
    monkeypatch.setattr(enjoycontrol.busy, "open_url", lambda url, **k: opened.append(url))
    c = w.enjoyctl
    c.show()
    c.down.click()
    c.skip()
    c.uninstall()
    assert not c.is_open and sent[-1] == ("uninstall-yes", "")
    assert ran == [[str(exe)]] and later == [w.quit_app] and not opened
    assert w.enjoy_marks == ["mark"]   # the uninstaller turns it into the reinstall goodbye
    assert w.cfg.enjoy_uninstall == c.sid   # the next start says they came back, once
    w.cfg.enjoy_told = True   # (not due again: only the came-back step runs at start)
    c.start()
    assert sent[-1] == ("uninstall-came-back", "") and w.cfg.enjoy_uninstall == ""
    assert w.enjoy_marks == ["mark", "unmark"]   # not uninstalled after all: no goodbye
    c.start()
    assert sent[-1] == ("uninstall-came-back", "")
    assert sum(what == "uninstall-came-back" for what, _ in sent) == 1
    monkeypatch.setattr(enjoycontrol, "uninstaller", lambda: None)   # a source run
    c.show()
    c.down.click()
    c.skip()
    c.uninstall()
    assert opened == [enjoycontrol.INSTALLED_APPS] and len(later) == 1


def test_uninstaller_only_in_the_built_app(monkeypatch, tmp_path):
    from soundboard.ui.window import enjoycontrol
    monkeypatch.delattr(enjoycontrol.sys, "frozen", raising=False)
    assert enjoycontrol.uninstaller() is None
    monkeypatch.setattr(enjoycontrol.sys, "frozen", True, raising=False)
    monkeypatch.setattr(enjoycontrol.sys, "executable", str(tmp_path / "OnionBoard.exe"))
    assert enjoycontrol.uninstaller() is None
    (tmp_path / "unins000.exe").write_bytes(b"")
    assert enjoycontrol.uninstaller() == tmp_path / "unins000.exe"


def test_card_fits_a_narrow_window(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    w.resize(1280, 760)
    c = w.enjoyctl
    c.show()
    w.resize(440, 640)
    c._place()
    g = c.frame.geometry()
    assert g.left() >= 0 and g.right() < w.width() and g.bottom() < w.height()
    assert c.scrim.geometry() == w.rect()
    c.close()


def test_card_waits_for_a_calm_moment(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    w.overlay.is_open = True   # the in-game overlay up: wait
    try:
        assert not c.maybe_show() and not c.is_open
    finally:
        w.overlay.is_open = False
    monkeypatch.setattr(w, "isActiveWindow", lambda: False)   # another program in front
    assert not c.maybe_show()
    monkeypatch.setattr(w, "isVisible", lambda: False)   # in the tray: wait
    assert not c.maybe_show()
    monkeypatch.setattr(w, "isVisible", lambda: True)
    monkeypatch.setattr(w, "isActiveWindow", lambda: True)
    assert c.maybe_show() and c.is_open
    assert sent == [("shown", "")]
    c.close()


def test_gives_up_until_the_next_start(window, monkeypatch):  # noqa: F811
    from soundboard.ui.window import enjoycontrol
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    monkeypatch.setattr(w, "isActiveWindow", lambda: False)
    c = w.enjoyctl
    for _ in range(enjoycontrol.TRIES - 1):
        assert not c.maybe_show()
    assert c.maybe_show() and not c.is_open and not w.cfg.enjoy_asks   # asked next time


def test_never_asks_with_the_count_off_or_not_due(window, monkeypatch):  # noqa: F811
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    monkeypatch.setattr(usage, "enabled", lambda: False)
    assert w.enjoyctl.maybe_show() and not w.enjoyctl.is_open
    monkeypatch.setattr(usage, "enabled", lambda: True)
    w.enjoyctl.due = False
    assert w.enjoyctl.maybe_show() and not w.enjoyctl.is_open
    assert sent == []


def test_closing_after_a_thumb_up_still_counts_the_thumb(window, monkeypatch):  # noqa: F811
    """A thumb is sent the moment it's clicked: ✕, Esc or a click outside on the next
    card closes it with the thumb already counted (and never as dismissed)."""
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    for close in (lambda: c.frame.close_btn.click(), c.close,
                  lambda: c.scrim.mousePressEvent(type("E", (), {"accept": lambda self: None})())):
        sent.clear()
        c.show()
        c.up.click()
        close()
        assert not c.is_open and sent == [("shown", ""), ("positive", "")]


def test_thumb_down_offers_one_tap_reasons(window, monkeypatch):  # noqa: F811
    """A reason is one tap: sent as its fixed tag (any language), then thanks: no
    sorry card or uninstaller."""
    from PySide6.QtWidgets import QPushButton

    from soundboard.ui.window import enjoycontrol
    w, sent = window, []
    _ready(w, monkeypatch, sent)
    c = w.enjoyctl
    c.show()
    c.down.click()
    chips = [b for b in c.frame.findChildren(QPushButton) if b.objectName() == "filterchip"]
    assert [b.text() for b in chips] == [words() for _, words in enjoycontrol.REASONS]
    chips[1].click()
    assert sent[-1] == ("negative", "reason-mic")
    assert not c.is_open and not c.asked_uninstall
    c.show()
    c.up.click()   # a thumb up: just the box, no reasons
    assert not [b for b in c.frame.findChildren(QPushButton) if b.objectName() == "filterchip"]
    c.close()


def test_reason_tags_survive_the_word_cleaning():
    from soundboard.ui.window import enjoycontrol
    for tag, _words in enjoycontrol.REASONS:
        assert usage.other_tag(tag) == tag


def test_uninstall_mark_in_the_registry(monkeypatch):
    """mark_uninstall / unmark_uninstall: one DWORD under HKCU\\Software\\OnionBoard, which
    the uninstaller reads (a fake winreg here: never this PC's)."""
    store = {}

    class _Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Reg:
        HKEY_CURRENT_USER, KEY_SET_VALUE, REG_DWORD = 1, 2, 4

        def CreateKey(self, root, path):   # noqa: N802 - winreg's names
            return _Key(path)

        def OpenKey(self, root, path, *a):   # noqa: N802
            return _Key(path)

        def SetValueEx(self, k, name, _r, typ, value):   # noqa: N802
            store[(k.path, name)] = (typ, value)

        def DeleteValue(self, k, name):   # noqa: N802
            if (k.path, name) not in store:
                raise OSError("missing")
            del store[(k.path, name)]

    monkeypatch.setattr(enjoy, "winreg", _Reg())
    enjoy.mark_uninstall()
    assert store == {(r"Software\OnionBoard", "ThumbsDownUninstall"): (4, 1)}
    enjoy.unmark_uninstall()
    enjoy.unmark_uninstall()   # already gone: no error
    assert store == {}
    monkeypatch.setattr(enjoy, "winreg", None)   # not Windows: nothing to do
    enjoy.mark_uninstall()
    enjoy.unmark_uninstall()
