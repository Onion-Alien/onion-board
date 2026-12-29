"""A usage report counts once, however its send goes: the answer late or lost, the app ended
half way, or a quit while another count is on its way. With a real server on this PC."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from soundboard.core.reports import usage
from soundboard.online.network import net
from soundboard.sounds.config import Config
from conftest import closed_port


class Counter:
    """Takes every report at once. `answers`: it says so, else only once let go()."""

    def __init__(self):
        self.got: list[dict] = []
        self.answers = True
        self._go = threading.Event()
        counter = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                counter.got.append(json.loads(body))
                if not counter.answers:
                    counter._go.wait(10)
                try:
                    self.send_response(200)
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
    for name, empty in (("_used", set()), ("_use_counts", {}), ("_pending", [])):
        monkeypatch.setattr(usage, name, empty)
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
