"""A usage report counts once, however its send goes: the answer late or lost, the app ended
half way, or a quit while another count is on its way. With a real server on this PC."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtCore import QTimer

from soundboard.core.reports import usage
from soundboard.online.network import net
from soundboard.online.services import micreport
from soundboard.sounds.config import Config
from conftest import closed_port, process_events
from test_mainwindow import window  # noqa: F401  (the real MainWindow fixture)


class Counter:
    """Takes every report at once. `answers`: it says so, else only once let go()."""

    def __init__(self):
        self.got: list[dict] = []
        self.refused: list[dict] = []
        self.answers = True
        self.status = 200   # what it says; from 400 on it kept nothing
        self.never: list[dict] = []   # these get a 400, whatever `status` is
        self._go = threading.Event()
        counter = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                kind = self.headers["X-Onion-Kind"]   # the mic set-up log is plain text
                message = {"events": [{"name": f"mic-log {kind}"}]} if kind else json.loads(body)
                status = 400 if message in counter.never else counter.status
                (counter.got if status < 400 else counter.refused).append(message)
                if not counter.answers:
                    counter._go.wait(10)
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except OSError:   # it didn't wait
                    pass

            def log_message(self, *_a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def let_go(self):
        self._go.set()

    def wait_for(self, n: int):
        end = time.monotonic() + 5
        while len(self.got) < n and time.monotonic() < end:
            time.sleep(0.01)
        assert len(self.got) >= n

    def once(self) -> list[dict]:
        """The events in what arrived, a message that came again left out."""
        out: list[dict] = []
        for m in self.got:
            if m not in out:
                out.append(m)
        return [e for m in out for e in m["events"]]


def count_of(events, name: str, word: str = "") -> int:
    return sum(e.get("count", 1) for e in events if e["name"] == name
               and (not word or word in (e.get("attrs") or {}).values()))


@pytest.fixture
def counter(app_dir, monkeypatch):
    c = Counter()
    monkeypatch.setattr(usage, "ENDPOINT", c.url)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("ONIONBOARD_NO_STATS", raising=False)
    monkeypatch.setattr(usage, "_memory_full", lambda: False)
    monkeypatch.setattr(usage, "QUIT_WAIT_S", 0.3)
    for name, empty in (("_used", set()), ("_use_counts", {}), ("_pending", []),
                        ("_ones", [])):
        monkeypatch.setattr(usage, name, empty, raising=False)
    monkeypatch.setattr(usage, "_open_mark", None)
    monkeypatch.setattr(usage, "_going", None, raising=False)
    net.configure_features()
    yield c
    c.let_go()
    c.server.shutdown()
    c.server.server_close()
    net.configure_features()


def used_it(cfg):
    for _ in range(8):
        usage.used("youtube")
    usage.note(usage.event("run.end", lasted_s=2210))
    usage.note(usage.event("warned", type="KeyError"))


def board() -> Config:
    return Config(stats_sent=1e18, stats_problems_seen=1.0, stats_tabs=["radio"])


def quit_app(cfg, killed: bool = False) -> Config:
    """MainWindow.shutdown's steps for the count, and the next start's settings. `killed`:
    ended once the report went, before anything more was saved."""
    going = usage.at_quit(cfg)
    cfg.save()
    if going is not None:
        going.start()
        if not killed and going.finish():
            cfg.save()
    return Config.load()


def next_start(cfg, counter):
    """The next start's count, once it has gone."""
    counter.answers = True
    counter.let_go()
    usage.maybe_send(cfg)
    if usage._going is not None:   # (nothing waited)
        usage._going.thread.join(5)


@pytest.mark.parametrize("why", ["late", "killed"])
def test_a_report_that_arrived_unheard_counts_once(counter, why):
    counter.answers = why == "killed"
    cfg = board()
    used_it(cfg)
    cfg = quit_app(cfg, killed=why == "killed")
    counter.wait_for(1)
    next_start(cfg, counter)
    assert counter.got[1] == counter.got[0]   # the very same message, not a new one
    events = counter.once()
    assert count_of(events, usage.FEATURE_USED, "youtube") == 8
    assert count_of(events, "run.end") == count_of(events, "warned") == 1
    assert count_of(events, usage.TAB, "radio") == 1
    assert cfg.stats_unsent == []


def test_a_report_that_never_arrived_goes_at_the_next_start(counter, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(usage, "ENDPOINT", f"http://127.0.0.1:{closed_port()}/")
        cfg = board()
        used_it(cfg)
        cfg = quit_app(cfg)
    assert counter.got == [] and len(cfg.stats_unsent) == 1
    usage.used("youtube")   # the next run's own use
    usage.used("youtube")
    cfg = quit_app(cfg)
    assert len(counter.got) == 2 and cfg.stats_unsent == []
    assert count_of(counter.once(), usage.FEATURE_USED, "youtube") == 10
    assert count_of(counter.once(), "run.end") == 1


def test_closing_while_a_count_is_on_its_way(counter, monkeypatch):
    """Closed about a minute after it started: the first count had just gone out."""
    monkeypatch.setattr(usage, "GOING_WAIT_S", 0.1, raising=False)
    counter.answers = False
    cfg = board()
    used_it(cfg)
    usage.maybe_send(cfg, on_sent=lambda _apply: None)   # (the closing window never runs it)
    counter.wait_for(1)
    usage.used("pause")
    cfg = quit_app(cfg)
    counter.wait_for(2)
    next_start(cfg, counter)
    events = counter.once()
    assert count_of(events, "run.end") == count_of(events, "warned") == 1
    assert count_of(events, usage.FEATURE_USED, "pause") == 1


def test_a_daily_count_with_no_answer_isnt_made_again(counter, monkeypatch):
    monkeypatch.setattr(usage, "TIMEOUT_S", 0.2)
    counter.answers = False
    cfg = board()
    cfg.stats_sent = 0
    used_it(cfg)
    usage.maybe_send(cfg)
    usage._going.thread.join(5)
    assert cfg.stats_sent   # today's went, as far as anyone knows
    next_start(cfg, counter)
    assert len(counter.got) == 2 and counter.got[0] == counter.got[1]
    assert count_of(counter.once(), usage.DAILY) == 1 and cfg.stats_unsent == []


def test_what_waits_stays_small_and_goes_when_switched_off(counter, monkeypatch):
    monkeypatch.setattr(usage, "_post", lambda *a: False)
    cfg = board()
    for _ in range(usage.MAX_UNSENT + 5):
        used_it(cfg)
        cfg = quit_app(cfg)
    assert len(cfg.stats_unsent) == usage.MAX_UNSENT
    assert cfg.stats_use_counts["youtube"] == 5 * 8   # the rest is still counted
    net.configure_features(off=["usage_stats"])
    usage.remember(cfg)
    assert cfg.stats_unsent == []


def ended(name: str = "usage-count"):
    """Every send on its way is done."""
    for t in threading.enumerate():
        if t.name == name:
            t.join(5)


ONE_OFFS = {
    "update": lambda cfg: usage.maybe_send(cfg, one=usage.update_event("9.9.9")),
    "step": lambda cfg: usage.step(cfg, "played-sound"),
    "thumb": lambda cfg: usage.survey("abc", "positive", "love it"),
    "picks": lambda cfg: usage.improve(cfg, ["sounds"]),
    "installed": lambda cfg: usage.installed(cfg),
}


def new_board() -> Config:
    return Config(stats_problems_seen=1.0, stats_started=1.0)


@pytest.mark.parametrize("status", [503, 429, None])
@pytest.mark.parametrize("what", ONE_OFFS)
def test_a_one_off_the_counter_couldnt_take_goes_once_later(counter, monkeypatch, what, status):
    """`status` None: nothing answers at that address at all."""
    cfg = new_board()
    with monkeypatch.context() as m:
        if status is None:
            m.setattr(usage, "ENDPOINT", f"http://127.0.0.1:{closed_port()}/")
        else:
            counter.status = status
        ONE_OFFS[what](cfg)
        ended()
        cfg.stats_sent = 1e18   # (no daily count in this test)
        cfg = quit_app(cfg)     # still down: it's in the settings
    assert counter.got == [] and len(cfg.stats_unsent) == 1
    [kept] = cfg.stats_unsent
    counter.status = 200
    next_start(cfg, counter)
    assert counter.got == [kept] and cfg.stats_unsent == []
    usage._going = None
    usage.maybe_send(cfg)
    quit_app(cfg)
    ended()
    assert counter.got == [kept]


def test_a_one_off_nobody_answered_goes_again_as_it_was(counter, monkeypatch):
    monkeypatch.setattr(usage, "TIMEOUT_S", 0.2)
    counter.answers = False
    cfg = board()
    ONE_OFFS["update"](cfg)
    ended()
    next_start(cfg, counter)
    assert len(counter.got) == 2 and counter.got[0] == counter.got[1]


@pytest.mark.parametrize("what", ["thumb", "picks"])
def test_feedback_nobody_answered_isnt_sent_twice(counter, monkeypatch, what):
    """It has no run ID, so a second one couldn't be told from a new answer."""
    monkeypatch.setattr(usage, "TIMEOUT_S", 0.2)
    counter.answers = False
    cfg = board()
    ONE_OFFS[what](cfg)
    ended()
    next_start(cfg, counter)
    assert len(counter.got) == 1 and cfg.stats_unsent == []


def test_a_one_off_the_counter_will_never_take_isnt_kept(counter):
    counter.status = 400
    cfg = board()
    ONE_OFFS["update"](cfg)
    ended()
    counter.status = 200
    next_start(cfg, counter)
    assert counter.got == [] and cfg.stats_unsent == []


@pytest.mark.parametrize("arrives", [True, False])
def test_closing_while_a_one_off_is_on_its_way(counter, monkeypatch, arrives):
    monkeypatch.setattr(usage, "QUIT_WAIT_S", 2.0)
    counter.answers = False
    counter.status = 200 if arrives else 503
    cfg = board()
    cfg.stats_tabs = []   # nothing else to send
    ONE_OFFS["update"](cfg)
    counter_has = counter.got if arrives else counter.refused
    end = time.monotonic() + 5
    while not counter_has and time.monotonic() < end:
        time.sleep(0.01)
    threading.Timer(0.3, counter.let_go).start()   # answered while the app closes
    cfg = quit_app(cfg)
    assert len(cfg.stats_unsent) == (0 if arrives else 1)
    assert len(counter_has) == 1   # not sent a second time meanwhile
    counter.status = 200
    next_start(cfg, counter)
    assert count_of(counter.got[0]["events"], "update_now") == 1 and len(counter.got) == 1


def test_no_one_off_goes_after_an_opt_out(counter):
    """Not one that waits in the settings, nor one that hadn't been looked at yet, not even
    once the count is on again. The opt-out itself isn't kept either."""
    counter.status = 503
    cfg = board()
    ONE_OFFS["update"](cfg)
    ended()
    usage.remember(cfg)
    assert len(cfg.stats_unsent) == 1
    ONE_OFFS["thumb"](cfg)
    ended()
    cfg.net_off = [usage.FEATURE]
    assert not usage.opt_out("settings")
    net.configure_features(cfg.net_off)
    counter.status = 200
    usage.remember(cfg)   # (Settings does, as the switch goes back on)
    cfg.net_off = []
    net.configure_features()
    usage.maybe_send(cfg)
    ended()
    assert counter.got == [] and cfg.stats_unsent == []


def test_only_a_few_one_offs_wait(counter):
    counter.status = 503
    cfg = board()
    for _ in range(usage.MAX_UNSENT + 5):
        ONE_OFFS["thumb"](cfg)
    ended()
    usage.remember(cfg)
    assert len(cfg.stats_unsent) == usage.MAX_UNSENT


def test_an_uninstall_isnt_kept(counter):
    counter.status = 503
    cfg = board()
    assert not usage.send_now(cfg, usage.uninstall_event())
    usage.remember(cfg)
    assert cfg.stats_unsent == []


def waiting_message(n: int, run: str = "r-0123456789ab") -> dict:
    [m] = usage._messages([usage.event("step", step=f"n{n}")], "u-0123456789ab", run)
    return m


@pytest.mark.parametrize("run", ["r-0123456789ab", ""])   # "": feedback has none
def test_a_message_the_counter_never_takes_holds_up_nothing(counter, run):
    bad, good = waiting_message(1, run), waiting_message(2)
    counter.never = [bad]
    cfg = board()
    cfg.stats_sent = 1.0   # the daily count is due
    cfg.stats_unsent = [bad, good]
    next_start(cfg, counter)
    assert counter.got[0] == good and cfg.stats_unsent == []
    assert count_of(counter.once(), usage.DAILY) == 1 and cfg.stats_sent > 1.0
    usage.maybe_send(cfg)
    ended()
    quit_app(cfg)
    assert counter.refused == [bad] and counter.got.count(good) == 1


def test_a_quit_drops_what_the_counter_never_takes(counter, monkeypatch):
    monkeypatch.setattr(usage, "QUIT_WAIT_S", 5.0)
    bad, good = waiting_message(1), waiting_message(2)
    counter.never = [bad]
    cfg = board()
    cfg.stats_tabs, cfg.stats_unsent = [], [bad, good]
    cfg = quit_app(cfg)
    assert counter.got == [good] and cfg.stats_unsent == []


@pytest.mark.parametrize("status", [403, 404, 408, 429, 500, 503, None])
def test_waiting_messages_a_later_send_may_deliver_all_stay(counter, monkeypatch, status):
    """`status` None: nothing answers at that address at all."""
    first, second = waiting_message(1), waiting_message(2)
    cfg = board()
    cfg.stats_unsent = [first, second]
    with monkeypatch.context() as m:
        if status is None:
            m.setattr(usage, "ENDPOINT", f"http://127.0.0.1:{closed_port()}/")
        else:
            counter.status = status
        next_start(cfg, counter)
    assert counter.got == [] and cfg.stats_unsent == [first, second]
    counter.status = 200
    next_start(cfg, counter)
    assert counter.got[:2] == [first, second] and cfg.stats_unsent == []


def test_nothing_goes_after_a_refused_one_once_switched_off(counter, monkeypatch):
    bad, good = waiting_message(1), waiting_message(2)
    counter.never = [bad]
    cfg = board()
    cfg.stats_unsent = [bad, good]
    post = usage._post

    def then_off(message, timeout):
        answer = post(message, timeout)
        net.configure_features(off=[usage.FEATURE])   # while the refusal comes in
        monkeypatch.setattr(net, "is_loopback", lambda host: False)   # (this PC has no switch)
        return answer
    monkeypatch.setattr(usage, "_post", then_off)
    next_start(cfg, counter)
    assert counter.refused == [bad] and counter.got == []


SENDS = {   # each has two messages or more to go
    "waiting": lambda cfg: usage.maybe_send(cfg),
    "daily": lambda cfg: usage.maybe_send(cfg),
    "one-off": lambda cfg: usage.improve(cfg, ["sounds", "bugs"]),
}


@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize("what", SENDS)
def test_unticking_count_me_in_stops_a_send_on_its_way(counter, window, qapp,  # noqa: F811
                                                       monkeypatch, what, again):
    """The box in Settings, while the counter still holds its first answer. `again`: ticked
    once more before that answer comes."""
    from soundboard.features.settings.settings import SettingsDialog
    monkeypatch.setattr(window, "_save_later", lambda: None)
    monkeypatch.setattr(usage, "MAX_EVENTS", 1)
    opted, opt_out = threading.Event(), usage.opt_out

    def slow_opt_out(where):   # its answer takes a while: until then net still allows the count
        opt_out(where)
        opted.wait(10)
    monkeypatch.setattr(usage, "opt_out", slow_opt_out)
    cfg = window.cfg
    cfg.net_off, cfg.stats_problems_seen, cfg.stats_sent = [], 1.0, 1e18
    cfg.stats_unsent = [waiting_message(1), waiting_message(2)] if what == "waiting" else []
    if what == "daily":
        cfg.stats_sent, cfg.stats_tabs = 1.0, ["radio"]
    d = SettingsDialog(window)
    try:
        counter.answers = False
        SENDS[what](cfg)
        counter.wait_for(1)
        first = counter.got[0]
        box = d.net_boxes[usage.FEATURE]
        box.setChecked(False)
        counter.wait_for(2)
        if again:
            box.setChecked(True)
        assert net.allowed(usage.FEATURE)
        counter.let_go()
        ended()
        usage._keep_ones(cfg)
        opted.set()
        ended("usage-opt-out")
        assert process_events(qapp, lambda: net.allowed(usage.FEATURE) == again)
        assert [m for m in counter.got if m != first] == [counter.got[1]]
        assert [e["name"] for e in counter.got[1]["events"]] == ["opt_out"]
        assert counter.got.count(first) == 1 and cfg.stats_unsent == []
    finally:
        opted.set()
        d.close()


@pytest.mark.parametrize("off", [{"off": [usage.FEATURE]}, {"offline": True}])
def test_a_quits_send_stops_once_its_not_allowed(counter, monkeypatch, off):
    """What it had left waits: only Count me in's own switch drops it (remember)."""
    first, second = waiting_message(1), waiting_message(2)
    counter.answers = False
    cfg = board()
    cfg.stats_tabs, cfg.stats_unsent = [], [first, second]
    going = usage.at_quit(cfg)
    going.start()
    counter.wait_for(1)
    net.configure_features(**off)
    counter.let_go()
    going.thread.join(5)
    going.finish()
    assert counter.got == [first] and cfg.stats_unsent == [second]


@pytest.fixture
def count_box(counter, window, qapp, monkeypatch):  # noqa: F811
    """Settings' real Count me in box, on, with every count and log going to `counter`."""
    from soundboard.features.settings.settings import SettingsDialog
    monkeypatch.setattr(window, "_save_later", lambda: None)
    monkeypatch.setattr(micreport, "URL", counter.url)
    monkeypatch.setattr(micreport, "_sends", 0)
    monkeypatch.setattr(micreport, "_mine", set())
    monkeypatch.setattr(micreport, "build", lambda kind, mic: "the log")
    monkeypatch.setattr(micreport, "_spawn", lambda run: threading.Thread(
        target=run, name="mic-log", daemon=True).start())
    monkeypatch.setattr(usage, "_timed", {})
    window.cfg.net_off, window.cfg.stats_problems_seen, window.cfg.stats_sent = [], 1.0, 1e18
    window.cfg.stats_unsent, window.cfg.stats_steps, window.cfg.stats_started = [], [], 1.0
    d = SettingsDialog(window)
    yield d.net_boxes[usage.FEATURE]
    counter.let_go()
    ended("usage-opt-out")
    told = threading.Event()   # Settings looks every 100 ms: net hears of it here, not later
    QTimer.singleShot(250, told.set)
    process_events(qapp, told.is_set)
    d.close()


def names(counter) -> list[str]:
    return [e["name"] for m in counter.got for e in m["events"]]


def thumb(w):
    w.enjoyctl.show()
    w.enjoyctl.up.click()
    w.enjoyctl.close()


PRESSES = {   # what's done -> the events it sends
    "picks": (lambda w: usage.improve(w.cfg, ["sounds"]), ["improve"]),
    "thumb": (thumb, ["feedback", "feedback"]),   # shown, positive
    "step": (lambda w: usage.step(w.cfg, "added-sound"), ["step"]),
    "mic log": (lambda w: micreport.send(w.cfg, "code-8", "Mic"), ["mic-log code-8"]),
}


@pytest.mark.parametrize("what", PRESSES)
def test_nothing_new_goes_while_the_opt_out_is_on_its_way(counter, count_box, window, qapp,  # noqa: F811
                                                          what):
    """Unticked, and the counter still holds the opt-out's answer. Ticked again: it goes."""
    do, sends = PRESSES[what]
    counter.answers = False
    count_box.setChecked(False)
    counter.wait_for(1)
    do(window)
    time.sleep(0.3)   # one that goes would be here by now
    assert net.allowed(usage.FEATURE)   # net hasn't heard yet
    assert names(counter) == ["opt_out"]
    counter.answers = True
    counter.let_go()
    assert process_events(qapp, lambda: not net.allowed(usage.FEATURE))
    do(window)
    time.sleep(0.3)
    assert names(counter) == ["opt_out"]
    count_box.setChecked(True)
    do(window)
    counter.wait_for(1 + len(sends))
    assert sorted(names(counter)[1:]) == sorted(sends)


def test_nothing_piles_up_while_the_opt_out_is_on_its_way(counter, count_box):
    """Ticked again before the answer comes, it would go with the next count."""
    counter.answers = False
    count_box.setChecked(False)
    counter.wait_for(1)
    usage.used("youtube")
    usage.note(usage.event("warned", type="KeyError"))
    usage.timed("download", 3.0)
    count_box.setChecked(True)
    assert "youtube" not in usage._used and not usage._pending and usage.timings() == []


def test_ticked_again_before_the_opt_outs_answer_it_all_goes_again(counter, count_box,
                                                                   window):  # noqa: F811
    counter.answers = False
    count_box.setChecked(False)
    counter.wait_for(1)
    count_box.setChecked(True)
    assert usage.improve(window.cfg, ["sounds"])
    counter.wait_for(2)
    assert names(counter) == ["opt_out", "improve"]


@pytest.mark.parametrize("again", [False, True])
def test_a_mic_log_being_made_when_its_unticked_never_goes(counter, count_box, window,  # noqa: F811
                                                           monkeypatch, again):
    """Making it takes seconds. `again`: ticked once more before it's ready."""
    ready, making = threading.Event(), threading.Event()

    def build(kind, mic):
        making.set()
        ready.wait(10)
        return "the log"
    monkeypatch.setattr(micreport, "build", build)
    counter.answers = False
    assert micreport.send(window.cfg, "code-8", "Mic")
    assert making.wait(5)
    count_box.setChecked(False)
    counter.wait_for(1)
    if again:
        count_box.setChecked(True)
    ready.set()
    ended("mic-log")
    assert names(counter) == ["opt_out"]
