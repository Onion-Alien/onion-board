"""The anonymous usage count (soundboard/core/reports/usage.py): on for new installs, off for
copies from before it existed, off when the installer's box is unticked, never sent
from source, without a key or while switched off, and it says only what SECURITY.md
says it does."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
from types import SimpleNamespace

import pytest

from soundboard import __version__, i18n
from soundboard.core import app
from soundboard.core.diagnostics import applog
from soundboard.core.userdata import reset
from soundboard.core.reports import usage, usageevents
from soundboard.sounds import library
from soundboard.online.network import net
from soundboard.sounds.library import Config, SoundMeta
from test_mainwindow import window  # noqa: F401 - the real window, offscreen
from usage_flat import name, names
from test_voicepanel import panel  # noqa: F401 - the Voice tab, offscreen


@pytest.fixture
def sent(app_dir, monkeypatch):
    """The requests the count would make (nothing really goes online)."""
    out = []

    class Answer:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None, feature=""):
        out.append((req, feature))
        return Answer()
    monkeypatch.setattr(net, "urlopen", urlopen)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delenv("ONIONBOARD_NO_STATS", raising=False)
    monkeypatch.setattr(usage, "threading", SimpleNamespace(Thread=_Inline))
    monkeypatch.setattr(usage, "_used", set())
    monkeypatch.setattr(usage, "_use_counts", {})
    monkeypatch.setattr(usage, "_open_mark", None)
    net.configure_features()
    yield out
    net.configure_features()


class _Inline:
    def __init__(self, target, **kw):
        self.target = target

    def start(self):
        self.target()

    def join(self, timeout=None):
        pass


def _names(events) -> list[str]:
    return [line for e in events for line in names(e)]


def _quit(cfg, app_dir=None) -> bool | None:
    """What a quit does with the count: gather, (save), send, wait. None: nothing went."""
    going = usage.at_quit(cfg, app_dir=app_dir)
    if going is None:
        return None
    going.start()
    return going.finish()


def _wire(req) -> list[dict]:
    """A request's events as the dicts the tests read: `path` is its short line (usage_flat),
    `ref` the tag it went with."""
    message = json.loads(req.data.decode("utf-8"))
    return [{"path": line, "event": not line.startswith("/"), "ref": message.get("install", "")}
            for e in message["events"] for line in names(e, message["version"], message["os"])]


ABOUT = ("age/", "route/", "sounds/", "played/", "open/", "lang/", "lang-windows/",
         "used/", "os/", "launches/", "downloads/", "theme/", "achievements/",
         "ach-score/")


def _hits(req, about=False) -> list[dict]:
    """The hits sent; without the daily picture of how it's used unless `about`."""
    hits = _wire(req)
    return [h for h in hits if about or not h["path"].startswith(ABOUT)]


def test_a_new_install_counts_once_a_day(sent):
    cfg = Config()
    saved = []
    usage.maybe_send(cfg, lambda apply: (apply(), saved.append(1)))
    assert len(sent) == 1 and saved == [1]
    req, feature = sent[0]
    assert feature == usage.FEATURE and req.full_url == usage.ENDPOINT
    hits = _hits(req)
    assert [h["path"] for h in hits] == [f"/app/{__version__}", "first-start"]
    assert len(cfg.stats_id) == 32 and cfg.stats_id not in req.data.decode("utf-8")
    # the same short tag on every count, so one person's days link up (not the ID itself)
    assert {h["ref"] for h in hits} == {usage.user_tag(cfg.stats_id)}
    assert usage.user_tag(cfg.stats_id) != cfg.stats_id and len(usage.user_tag("x")) == 14
    # nothing but these fields leaves the PC
    assert set(json.loads(req.data.decode("utf-8"))) == {
        "schema", "app", "version", "os", "install", "run", "events"}
    usage.maybe_send(cfg)   # the same day: nothing
    assert len(sent) == 1
    cfg.stats_sent -= usage.EVERY_S   # a day later: only the daily one
    usage.maybe_send(cfg)
    assert [h["path"] for h in _hits(sent[1][0])] == [f"/app/{__version__}"]


@pytest.mark.parametrize("answer, path", [
    ("youtube", "first-start/heard-youtube"),
    ("  You Tube ", "first-start/heard-youtube"),
    ("my friends", "first-start/heard-friend"),
    ("Discord server", "first-start/heard-other-discord-server"),
    ("twitch.tv", "first-start/heard-other-twitch-tv"),
    ("", "first-start"),
    # typed answers that don't read like a name are dropped, not sent
    ("me@example.com", "first-start"),
    ("021 555 1234", "first-start"),
    ("https://example.com/x", "first-start"),
    ("asdfghjkl", "first-start"),
    ("<script>", "first-start"),
    ("one two three four", "first-start"),
    ("a" * 40, "first-start"),
    # YouTube, Reddit and Google's own "which one?" box
    ("youtube: MrBeast6000", "first-start/heard-youtube-mrbeast6000"),
    ("youtube: @Some_Channel", "first-start/heard-youtube-some-channel"),
    ("reddit: r/soundboards", "first-start/heard-reddit-soundboards"),
    ("google: free soundboard for discord", "first-start/heard-google-free-soundboard-for-discord"),
    ("youtube: ", "first-start/heard-youtube"),
    ("youtube: me@example.com", "first-start/heard-youtube"),
    ("google: call 021 555 1234", "first-start/heard-google"),
    ("reddit: https://example.com/x", "first-start/heard-reddit"),
    ("youtube: qwrtzpsdfg", "first-start/heard-youtube"),
    ("google: one two three four five", "first-start/heard-google"),
])
def test_first_start_says_where_they_heard(sent, answer, path):
    cfg = Config(stats_heard=answer)
    usage.maybe_send(cfg)
    assert [h["path"] for h in _hits(sent[0][0])] == [f"/app/{__version__}", path]
    cfg.stats_sent -= usage.EVERY_S   # only ever once
    usage.maybe_send(cfg)
    assert [h["path"] for h in _hits(sent[1][0])] == [f"/app/{__version__}"]


def test_the_count_waits_while_the_pc_is_short_of_memory(sent, monkeypatch):
    from soundboard.core.diagnostics import hangwatch
    monkeypatch.setattr(usage, "MEMORY_FULL", 90)   # conftest's is never reached
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 93)
    cfg = Config()
    usage.maybe_send(cfg)
    assert sent == [] and not cfg.stats_sent   # still due: a later check sends it
    usage.maybe_send(cfg, one=usage.event("update_now", to="x"))   # an event goes anyway
    assert len(sent) == 1
    monkeypatch.setattr(hangwatch, "memory_load", lambda: 89)
    usage.maybe_send(cfg)
    assert len(sent) == 2 and cfg.stats_sent


def test_update_now_is_one_event(sent):
    cfg = Config(stats_sent=1.0)
    usage.maybe_send(cfg, one=usage.update_event("9.9.9"))
    (hit,) = _hits(sent[0][0])
    assert hit["event"] and hit["path"] == f"update-now/{__version__}-to-9.9.9"
    assert cfg.stats_sent == 1.0   # not the daily one


@pytest.mark.parametrize("why", ["switched off", "offline", "source", "no key", "dev pc"])
def test_nothing_is_sent(sent, monkeypatch, why):
    cfg = Config()
    if why == "switched off":
        net.configure_features(["usage_stats"])
    elif why == "offline":
        net.configure_features(offline=True)
    elif why == "source":
        monkeypatch.delattr(sys, "frozen")
    elif why == "dev pc":
        monkeypatch.setenv("ONIONBOARD_NO_STATS", "1")
    else:
        monkeypatch.setattr(usage, "ENDPOINT", "")
    usage.maybe_send(cfg)
    usage.maybe_send(cfg, one=usage.event("update_now", to="x"))
    assert sent == [] and cfg.stats_sent == 0.0


def test_a_failed_send_tries_again_next_time(sent, monkeypatch):
    def down(*a, **k):
        raise urllib.error.URLError("no internet")
    monkeypatch.setattr(net, "urlopen", down)
    cfg = Config()
    usage.maybe_send(cfg)
    assert cfg.stats_sent == 0.0


def test_new_installs_are_on_and_older_configs_are_off(app_dir):
    assert Config.load().net_off == []   # a first start
    Config(net_off=["radio"]).save()
    assert Config.load().net_off == ["radio"]
    raw = Config(net_off=["radio"]).to_raw()
    raw.pop("stats_id")   # saved by a version from before the count
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    cfg = Config.load()
    assert cfg.net_off == ["radio", "usage_stats"]
    cfg.save()   # and it stays off once this version saved it
    cfg.net_off.remove("usage_stats")   # until they switch it on
    cfg.save()
    assert Config.load().net_off == ["radio"]


def test_an_old_config_without_privacy_settings_is_off_too(app_dir):
    raw = Config().to_raw()
    for k in (*library.PRIVACY_KEYS, "stats_id"):
        raw.pop(k)
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")
    assert "usage_stats" in Config.load().net_off


def test_a_settings_reset_never_switches_it_back_on(app_dir):
    """Nor any other switch: a reset keeps how the app goes online."""
    Config(net_off=["usage_stats", "radio"]).save()
    reset.reset([reset.SETTINGS])
    assert Config.load().net_off == ["usage_stats", "radio"]


@pytest.fixture
def cli(app_dir, monkeypatch):
    monkeypatch.setattr(app, "APP_DIR", app_dir)
    monkeypatch.setattr(applog, "setup", lambda d: d / "log")
    monkeypatch.setattr(net, "urlopen", lambda *a, **k: pytest.fail("went online"))
    yield app_dir


def test_the_installer_box(cli):
    assert app.set_usage_count(False) == 0   # unticked on a first install
    cfg = Config.load()
    assert cfg.net_off == ["usage_stats"] and cfg.setup_done is False
    assert app.set_usage_count(True) == 0   # ticked on a later install
    assert Config.load().net_off == []
    Config(net_off=["radio"], sound_vol=0.42).save()
    assert app.set_usage_count(False) == 0
    cfg = Config.load()
    assert cfg.net_off == ["radio", "usage_stats"] and cfg.sound_vol == 0.42
    assert app.set_usage_count(True, "Reddit") == 0   # the "where did you hear" page
    cfg = Config.load()
    assert cfg.stats_heard == "Reddit" and cfg.net_off == ["radio"]
    assert app.set_usage_count(True) == 0   # no answer keeps the last one
    assert Config.load().stats_heard == "Reddit"


def _body(req) -> dict:
    return json.loads(req.data.decode("utf-8"))


def test_unticking_sends_one_anonymous_opt_out(sent, app_dir, monkeypatch):
    """Count me in going from on to off says so once, with nothing that ties it to the
    person (no ID, tag or session), then nothing more."""
    monkeypatch.setattr(app, "APP_DIR", app_dir)
    monkeypatch.setattr(applog, "setup", lambda d: d / "log")
    assert app.set_usage_count(False) == 0          # unticked on a first install
    ((req, feature),) = sent
    assert feature == usage.FEATURE
    body = _body(req)   # no install tag, no run
    assert set(body) == {"schema", "app", "version", "os", "events"}
    assert _names(body["events"]) == ["opt-out/installer"]
    assert Config.load().net_off == ["usage_stats"] and not Config.load().stats_id
    net.configure_features()
    assert app.set_usage_count(False) == 0          # unticked again on an update: already off
    assert len(sent) == 1
    Config(net_offline=True).save()                 # Offline mode: never
    assert app.set_usage_count(False) == 0 and len(sent) == 1
    net.configure_features()
    assert not usage.opt_out("somewhere-else") and len(sent) == 1
    assert usage.opt_out("settings")
    assert _names(_body(sent[-1][0])["events"]) == ["opt-out/settings"]


def test_a_new_install_sends_one_installed_count_with_its_id(sent, app_dir, monkeypatch):
    """The installer's last step with Count me in ticked: one `installed` with the tag the
    first start then sends too, so an install that never starts shows. Only once, and
    never for a copy counted before (an update or a reinstall over old settings)."""
    monkeypatch.setattr(app, "APP_DIR", app_dir)
    monkeypatch.setattr(applog, "setup", lambda d: d / "log")
    assert app.set_usage_count(True, "Reddit") == 0
    ((req, feature),) = sent
    body = _body(req)
    assert feature == usage.FEATURE and _names(body["events"]) == ["installed"]
    cfg = Config.load()
    assert cfg.stats_id and cfg.stats_installed and body["install"] == usage.user_tag(cfg.stats_id)
    usage.maybe_send(cfg)   # the app's first count: the same tag, and its first start
    assert _body(sent[1][0])["install"] == body["install"]
    assert "first-start/heard-reddit" in _names(_body(sent[1][0])["events"])
    assert app.set_usage_count(True) == 0 and len(sent) == 2   # ticked again: nothing
    Config(stats_sent=5.0, stats_id="a" * 32).save()   # a reinstall over old settings
    assert app.set_usage_count(True) == 0 and len(sent) == 2


@pytest.mark.parametrize("why", ["unticked", "offline", "tor", "no-stats", "source"])
def test_the_installed_count_follows_every_switch(sent, app_dir, monkeypatch, why):
    monkeypatch.setattr(app, "APP_DIR", app_dir)
    monkeypatch.setattr(applog, "setup", lambda d: d / "log")
    if why == "unticked":
        assert app.set_usage_count(False) == 0
        sent.clear()   # its one anonymous opt-out
        assert not usage.installed(Config.load())
    else:
        if why == "offline":
            Config(net_offline=True).save()
        elif why == "tor":
            Config(net_mode=net.TOR).save()
            monkeypatch.setattr(net, "_mode", net.TOR)
            monkeypatch.setattr(net, "configure_from", lambda cfg: None)
        elif why == "no-stats":
            monkeypatch.setenv("ONIONBOARD_NO_STATS", "1")
        else:
            monkeypatch.setattr(sys, "frozen", False, raising=False)
        assert app.set_usage_count(True) == 0
    assert sent == []


def test_no_opt_out_in_tor_mode(sent, monkeypatch):
    """SECURITY.md: the opt-out is never sent in Tor mode, from Settings either (the
    installer's path already checked; Settings' switch didn't)."""
    monkeypatch.setattr(net, "_mode", net.TOR)
    assert not usage.opt_out("settings") and not sent
    monkeypatch.setattr(net, "_mode", net.DIRECT)
    assert usage.opt_out("settings") and len(sent) == 1


def test_update_now_fetches_its_own_copy_of_the_installer():
    from soundboard.core.upkeep import updates

    def asset(name, sha):
        return {"name": name, "browser_download_url": updates.DOWNLOADS + "v9/" + name,
                "digest": "sha256:" + sha * 64, "size": 5}
    both = {"assets": [asset(updates.ASSET, "a"), asset(updates.UPDATE_ASSET, "b")]}
    assert updates._installer(both)[0].endswith("/" + updates.UPDATE_ASSET)
    old = {"assets": [asset(updates.ASSET, "a")]}   # a release from before it
    assert updates._installer(old) == (updates.DOWNLOADS + "v9/" + updates.ASSET, "a" * 64, 5)


# -- tabs, problems and uninstall ------------------------------------------------------

@pytest.fixture(autouse=True)
def _no_pending():
    usage._pending.clear()
    usage._warned.clear()
    usage._failed.clear()
    yield
    usage._pending.clear()
    usage._warned.clear()
    usage._failed.clear()


def test_the_daily_count_says_which_tabs_were_opened_then_forgets_them(sent):
    cfg = Config(stats_sent=1.0)
    usage.tab_opened(cfg, "radio")
    usage.tab_opened(cfg, "voice")
    usage.tab_opened(cfg, "radio")          # once
    usage.tab_opened(cfg, "pocket")
    usage.tab_opened(cfg, "my secret tab")  # not a tab we know: never sent
    usage.maybe_send(cfg)
    paths = [h["path"] for h in _hits(sent[0][0])]
    assert paths == [f"/app/{__version__}", "tab/radio", "tab/voice", "tab/pocket"]
    assert cfg.stats_tabs == []
    usage.tab_opened(cfg, "sounds")
    usage.maybe_send(cfg)                  # the same day: kept for tomorrow
    assert len(sent) == 1 and cfg.stats_tabs == ["sounds"]


def test_the_send_thread_never_writes_the_settings(sent, monkeypatch):
    """The UI thread keeps adding to stats_* while a count is on its way: the thread
    only sends, and what it sent is cleared on the UI thread (on_sent), so a tab opened
    or a download counted meanwhile is still counted next time."""
    import threading
    writers = []

    class Watched(Config):
        def __setattr__(self, name, value):
            if name.startswith("stats_"):
                writers.append((name, threading.current_thread() is threading.main_thread()))
            super().__setattr__(name, value)
    monkeypatch.setattr(usage, "threading", threading)   # a real thread this time
    go, done, queued = threading.Event(), threading.Event(), []
    real = net.urlopen

    def slow(req, timeout=None, feature=""):
        go.wait(5)
        return real(req, timeout, feature)
    monkeypatch.setattr(net, "urlopen", slow)
    cfg = Watched(stats_sent=1.0)
    usage.tab_opened(cfg, "voice")
    usage.downloaded(cfg, "https://www.youtube.com/watch?v=x", "link", "add", True)
    writers.clear()
    usage.maybe_send(cfg, lambda apply: (queued.append(apply), done.set()))
    usage.tab_opened(cfg, "radio")           # the UI thread, while it's on its way
    usage.downloaded(cfg, "https://www.youtube.com/watch?v=y", "link", "add", True)
    go.set()
    assert done.wait(5)
    assert all(on_ui for __, on_ui in writers), writers   # the thread wrote nothing
    assert cfg.stats_tabs == ["voice", "radio"] and cfg.stats_downloads == 2
    (apply,) = queued
    apply()                                  # on the UI thread (the main window queues it)
    assert all(on_ui for __, on_ui in writers)
    assert cfg.stats_tabs == ["radio"] and cfg.stats_downloads == 1 and cfg.stats_sent > 1
    cfg.stats_sent -= usage.EVERY_S          # the next count: the tab opened meanwhile
    monkeypatch.setattr(usage, "threading", SimpleNamespace(Thread=_Inline))
    usage.maybe_send(cfg)
    assert "tab/radio" in [h["path"] for h in _hits(sent[-1][0])]


def test_kept_events_added_while_a_count_is_on_its_way_stay(sent):
    # daily not due
    cfg = Config(stats_sent=1e18, stats_events=[usage.event("warned", type="A", at=0)])
    queued = []
    usage.maybe_send(cfg, queued.append)
    usage.note(usage.event("warned", type="B"))   # meanwhile
    usage.remember(cfg)
    queued[0]()
    assert _names(cfg.stats_events) == [f"warned/{__version__}/B"]


def _report(app_dir, name, text, mtime):
    import os
    folder = app_dir / applog.REPORTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_text(text, encoding="utf-8")
    os.utime(f, (mtime, mtime))
    return f


def test_new_crash_and_freeze_reports_are_counted_once_never_sent(sent, app_dir):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1000.0)   # daily not due
    _report(app_dir, "crash-old.txt", "Onion Board crash report\nVersion:  1.0.0\n", 900)
    _report(app_dir, "crash-a.txt", "Onion Board crash report\nVersion:  1.9.6\n"
            "Fatal:    yes (the app could not continue)\n\nError\nC:\\Users\\Bob\\x", 2000)
    _report(app_dir, "crash-b.txt", "Onion Board crash report\nVersion:  1.9.6\n", 2001)
    _report(app_dir, "crash-c.txt", "Onion Board froze for 12 s\nVersion:  1.9.7\n", 2002)
    saved = []
    usage.maybe_send(cfg, lambda apply: (apply(), saved.append(1)), app_dir=app_dir)
    hits = _hits(sent[0][0])
    assert [h["path"] for h in hits] == [
        "crash/1.9.6/Unparsed", "error/1.9.6/Unparsed", "freeze/1.9.7"]   # never blank
    assert "Bob" not in sent[0][0].data.decode()
    assert cfg.stats_problems_seen == 2002 and saved == [1]
    usage.maybe_send(cfg, app_dir=app_dir)   # nothing new: nothing sent
    assert len(sent) == 1


def test_a_report_the_last_run_never_counted_says_it_was_that_runs(app_dir, monkeypatch):
    """A run ended while frozen never counts its own freeze report: the next start does,
    and says which run it was (from that run's last-run.json), so it isn't read as a freeze
    in the new run. Only a report saved since that run began; never one from this run."""
    import time
    from soundboard.core.diagnostics import exitwatch
    from soundboard.core.reports import usagereports
    monkeypatch.setattr(usagereports, "_last", ["", 0.0])
    born = usageevents.BORN_WALL
    freeze = "Onion Board froze for 12 s\nVersion:  1.9.7\n"
    _report(app_dir, "crash-older.txt", freeze, born - 900)   # two runs ago
    _report(app_dir, "crash-last.txt", freeze, born - 300)    # the last run's
    _report(app_dir, "crash-now.txt", freeze, time.time())    # this run's
    found, _newest = usagereports.problems(app_dir, 0.0)
    assert ["from_run" in e for e in found] == [False, False, False]   # nothing known yet

    last = "r-0123456789ab"
    usagereports.set_last_run({"run": last, "started": born - 600})
    older, was_last, now = usagereports.problems(app_dir, 0.0)[0]
    assert "from_run" not in older and "seq" not in older
    assert was_last["from_run"] == last and "seq" not in was_last
    assert "from_run" not in now and now["seq"] > 0
    body = usageevents.message([was_last, now], "u-0123456789ab", usageevents.RUN)
    assert [e.get("from_run") for e in body["events"]] == [last, None]

    for bad in ({}, {"run": "not an id", "started": 1.0}, {"run": last, "started": "x"}):
        usagereports.set_last_run(bad)   # a file anyone can edit: only an ID shaped like ours
        assert all("from_run" not in e for e in usagereports.problems(app_dir, 0.0)[0])
    # the run's own black box is where the next start reads it from
    watch = exitwatch.ExitWatch(app_dir)
    try:
        assert exitwatch.read_last(app_dir)[0]["run"] == usageevents.RUN
    finally:
        watch.stopped()
    assert "run" not in exitwatch.read_last(app_dir)[0]   # gone with a clean quit


def test_the_reports_folder_is_read_on_the_counts_thread(sent, app_dir, monkeypatch):
    """maybe_send runs on the UI thread a minute after each saved report, so on a PC
    that's already struggling: listing and reading the reports goes on the send's
    thread, and the window only gathers what's in memory."""
    import threading
    monkeypatch.setattr(usage, "threading", threading)   # a real thread this time
    _report(app_dir, "crash-a.txt", "Onion Board froze for 12 s\nVersion:  1.9.7\n", 2000)
    readers, real, done = [], usage.problems, threading.Event()

    def problems(*a, **k):
        readers.append(threading.current_thread() is threading.main_thread())
        return real(*a, **k)
    monkeypatch.setattr(usage, "problems", problems)
    cfg = Config(stats_sent=1e18, stats_problems_seen=1000.0)   # daily not due
    queued = []
    usage.maybe_send(cfg, lambda apply: (queued.append(apply), done.set()), app_dir=app_dir)
    assert done.wait(5)
    assert readers == [False]
    assert [h["path"] for h in _hits(sent[0][0])] == ["freeze/1.9.7"]
    queued[0]()   # on the UI thread
    assert cfg.stats_problems_seen == 2000


def _real_report(where_from: str) -> str:
    """A report as applog writes it, for an error raised in a soundboard file."""
    try:
        exec(compile("def f():\n    raise KeyError('D:/private/secret.wav')\nf()",
                     where_from, "exec"), {})
    except KeyError:
        import sys
        rep = applog.build_report(sys.exc_info(), where="tick")
    return rep.text.replace(f"Version:  {applog._state['version']}", "Version:  1.9.8")


def test_problem_events_say_where_in_our_code_never_the_message(tmp_path):
    f = tmp_path / "crash-x.txt"
    src = "D:\\private\\code\\engine\\playback\\engine.py"
    f.write_text(_real_report(src) + "\n\nLast 60 log lines\n------\n"
                 '  File "C:\\soundboard\\ui\\other.py", line 7, in g\nOSError: x\n',
                 encoding="utf-8")
    assert name(usage._report_event(f)) == ("error/1.9.8/KeyError@engine/playback/engine.py:2"
                                      "<engine/playback/engine.py:3")   # and its caller
    # the freeze from a real 1.9.7 report: its deepest line of our own code
    f.write_text("Onion Board froze for 6 s\nVersion:  1.9.7\nTime:  x\n\n"
                 "What it was doing\n-----------------\n"
                 '  File "main.py", line 22, in <module>\n'
                 '  File "soundboard\\ui\\window\\mainwindow.py", line 5898, in tick\n'
                 '  File "engine\\mic\\directmic.py", line 184, in make_ring\n'
                 '  File "pathlib\\_local.py", line 515, in stat\n', encoding="utf-8")
    assert name(usage._report_event(f)) == ("freeze/1.9.7@engine/mic/directmic.py:184"
                                      "<soundboard/ui/window/mainwindow.py:5898~_local.stat")


def test_a_freeze_says_where_the_window_was_never_another_thread(tmp_path):
    """hangwatch.py lists every other thread after the window's own stack; the
    place sent is the window's, and a thread start is blamed on its caller, not on
    threadnames.py's wrapper around Thread.start."""
    f = tmp_path / "freeze-x.txt"
    f.write_text("Onion Board froze for 6 s\nVersion:  1.9.20\nTime:  x\n\n"
                 "What it was doing\n-----------------\n"
                 '  File "main.py", line 22, in <module>\n'
                 '  File "soundboard\\ui\\window\\mainwindow.py", line 5898, in tick\n'
                 '  File "soundboard\\core\\runtime\\threadnames.py", line 70, in named_start\n'
                 '  File "threading.py", line 999, in start\n'
                 "\nOther threads\n-------------\n"
                 'Thread "audio" (12):\n'
                 '  File "soundboard\\core\\runtime\\threadnames.py", line 68, in named_run\n'
                 '  File "engine\\playback\\engine.py", line 400, in _loop\n'
                 'Thread "x" (13):\n'
                 '  File "soundboard\\core\\runtime\\threadnames.py", line 70, in named_start\n',
                 encoding="utf-8")
    assert name(usage._report_event(f)) == ("freeze/1.9.20@soundboard/ui/window/mainwindow.py:5898"
                                      "~threading.start")


def _freeze(f, lasted, window_cpu, others, inner='  File "threading.py", line 359, in wait\n'):
    f.write_text("Onion Board froze for 5 s\nVersion:  1.9.28\nTime:  x\n"
                 + (f"Lasted:   {lasted}\n" if lasted else "") + "\n"
                 "What it was doing\n-----------------\n"
                 '  File "D:\\private\\code\\soundboard\\ui\\window\\mainwindow.py", '
                 'line 50, in tick\n'
                 '  File "soundboard\\core\\runtime\\threadnames.py", line 70, in named_start\n'
                 '  File "engine\\mic\\voicesdk.py", line 80, in listen\n' + inner
                 + (f"\nWindow CPU: {window_cpu}%\n" if window_cpu is not None else "")
                 + "\nOther threads\n-------------\n" + others, encoding="utf-8")


def test_a_freeze_says_its_caller_what_it_waited_in_how_long_and_who_was_busy(tmp_path):
    """Enough to tell a freeze's cause from the count alone: the caller of the stuck
    line, the library call it was stuck in, how long it lasted, and whether the
    window was working itself, waiting on a busy thread, or everyone was waiting."""
    f = tmp_path / "crash-x.txt"
    hog = ('Thread "radio" (12), 95% CPU:\n'
           '  File "soundboard\\core\\runtime\\threadnames.py", line 68, in named_run\n'
           '  File "soundboard\\online\\radio.py", line 400, in _decode\n'
           'Thread "calm" (13), 0% CPU:\n'
           '  File "engine\\playback\\engine.py", line 9, in _loop\n')
    _freeze(f, "42 s", 1, hog)
    assert name(usage._report_event(f)) == (
        "freeze/1.9.28@engine/mic/voicesdk.py:80<soundboard/ui/window/mainwindow.py:50"
        "~threading.wait/lasted-30s-2m/busy-thread@soundboard/online/radio.py:400")
    _freeze(f, "7 s", 100, hog)
    assert name(usage._report_event(f)).endswith("/lasted-under-10s/busy-window")
    _freeze(f, "still frozen", 0, 'Thread "calm" (13), 2% CPU:\n'
            '  File "engine\\playback\\engine.py", line 9, in _loop\n')
    assert name(usage._report_event(f)).endswith("~threading.wait/never-ended/idle")
    # a thread on the CPU that ran none of its Python (waiting for Python's lock that
    # the window held) is never the one blamed; a thread that worked still is
    waiter = ('Thread "mic" (14), 93% CPU, likely waiting for Python\'s lock:\n'
              '  File "engine\\mic\\micring.py", line 709, in _loop\n')
    _freeze(f, "12 s", 0, waiter)
    assert name(usage._report_event(f)).endswith("/lasted-10-30s/busy-waiting")
    _freeze(f, "12 s", 0, waiter + hog)
    assert name(usage._report_event(f)).endswith("/busy-thread@soundboard/online/radio.py:400")
    # stuck in our own line (time.sleep has no frame): no library part
    _freeze(f, "12 s", 0, "", inner="")
    assert name(usage._report_event(f)) == ("freeze/1.9.28@engine/mic/voicesdk.py:80"
                                      "<soundboard/ui/window/mainwindow.py:50/lasted-10-30s/idle")
    # the whole app was held up, not the window alone (hangwatch.ALL_HELD_NOTE)
    _freeze(f, "12 s", 0, "", inner="\n(every thread was held up, this watch too)\n")
    assert name(usage._report_event(f)).endswith("/all-held/lasted-10-30s/idle")
    # ...by a deep garbage sweep (hangwatch.GC_SWEEP_NOTE)
    _freeze(f, "12 s", 0, "", inner="\n(every thread was held up, this watch too)\n"
            "\n(a full garbage sweep over the whole app ran meanwhile: 11.8 s)\n")
    assert name(usage._report_event(f)).endswith("/all-held/gc-sweep/lasted-10-30s/idle")
    assert usage._report_event(f)["attrs"]["gc_sweep_s"] == 11.8   # ...and how long it took
    # a short one came first and something else held the window: said too, never left out
    _freeze(f, "19 s", 0, "", inner="\n(a full garbage sweep over the whole app ran "
            "meanwhile: 0.0 s)\n")
    assert usage._report_event(f)["attrs"]["gc_sweep_s"] == 0.1
    # ...with nobody on the CPU (hangwatch.NO_CPU_NOTE)
    _freeze(f, "12 s", 0, "", inner="\n(every thread was held up, this watch too)\n"
            "\n(the app used no CPU meanwhile)\n")
    assert name(usage._report_event(f)).endswith("/all-held/no-cpu/lasted-10-30s/idle")
    # an older report (no Lasted / CPU lines): only what it has
    _freeze(f, "", None, hog)
    assert name(usage._report_event(f)) == ("freeze/1.9.28@engine/mic/voicesdk.py:80"
                                      "<soundboard/ui/window/mainwindow.py:50~threading.wait")
    assert "private" not in name(usage._report_event(f))


def test_a_freeze_end_is_noted_without_counting_the_report_again(tmp_path, monkeypatch):
    import os
    from soundboard.core.diagnostics import applog
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    path = applog.save_freeze(5, '  File "engine\\playback\\engine.py", line 9, in f\n')
    assert name(usage._report_event(path)).endswith("/never-ended")
    os.utime(path, (1_000_000, 1_000_000))
    applog.note_freeze_end(path, 23.4)
    assert path.stat().st_mtime == 1_000_000
    assert "Lasted:   23 s" in path.read_text(encoding="utf-8")
    assert name(usage._report_event(path)).endswith("/lasted-10-30s")
    applog.note_freeze_end(path, 99)                       # once only
    assert "Lasted:   23 s" in path.read_text(encoding="utf-8")


def test_an_error_says_its_caller_and_the_library_call_it_came_from(tmp_path):
    """Two errors that end on the same line of ours (2.0.4's TypeError at
    appspanel.py:352) are told apart by who called it and what raised it, like a
    freeze; still never the message."""
    f = tmp_path / "crash-x.txt"
    f.write_text("Onion Board crash report\nVersion:  2.0.4\n\nError\n-----\n"
                 "Traceback (most recent call last):\n"
                 '  File "C:\\x\\soundboard\\ui\\apps\\appspanel.py", line 380, in setGeometry\n'
                 "    self._place(rect, True)\n"
                 '  File "C:\\x\\soundboard\\ui\\apps\\appspanel.py", line 352, in _place\n'
                 "    item.setGeometry(QRect(x, y, w, h))\n"
                 '  File "C:\\Python\\Lib\\enum.py", line 1600, in __or__\n'
                 "    raise TypeError(private)\n"
                 "TypeError: D:/private/secret.wav\n", encoding="utf-8")
    assert name(usage._report_event(f)) == (
        "error/2.0.4/TypeError@soundboard/ui/apps/appspanel.py:352"
                                      "<soundboard/ui/apps/appspanel.py:380~enum.__or__")
    assert "private" not in name(usage._report_event(f))


def test_every_file_of_ours_counts_as_ours():
    """A problem report names the deepest of our own lines: every module of both packages
    has to match the rule, however many folders down it sits."""
    from pathlib import Path

    import soundboard
    root = Path(soundboard.__file__).parent.parent
    files = [p.relative_to(root).as_posix() for top in ("engine", "soundboard")
             for p in (root / top).rglob("*.py")]
    files.remove("engine/__init__.py")   # only a docstring: no line of it can fail
    assert files and not [f for f in files if not usage._OUR_FILE.fullmatch(f)]
    assert not [f for f in files
                if not usage._OUR_FRAME.search(f'  File "C:\\x\\{f}", line 1, in g')]


def test_problem_events_keep_paths_outside_our_package_out(tmp_path):
    f = tmp_path / "crash-x.txt"
    # an odd install folder named soundboard: deeper than our package, so not sent
    f.write_text(_real_report("D:\\soundboard\\Python\\Lib\\json\\decoder.py"),
                 encoding="utf-8")
    assert name(usage._report_event(f)) == "error/1.9.8/KeyError~decoder.f"   # its name only
    f.write_text(_real_report("D:\\soundboard\\python\\lib\\json\\decoder.py"),
                 encoding="utf-8")
    assert name(usage._report_event(f)) == "error/1.9.8/KeyError~decoder.f"   # lower case too
    f.write_text("Onion Board crash report\nVersion:  1.9.8\n\nError\n-----\nboom\n",
                 encoding="utf-8")
    assert name(usage._report_event(f)) == "error/1.9.8/Unparsed"   # never a blank one


def test_reports_from_before_counting_existed_arent_sent(sent, app_dir):
    cfg = Config(stats_sent=1e18)   # stats_problems_seen 0: an update to this version
    _report(app_dir, "crash-a.txt", "Onion Board crash report\nVersion:  1.9.5\n", 2000)
    usage.maybe_send(cfg, app_dir=app_dir)
    assert sent == [] and cfg.stats_problems_seen > 2000


def test_a_bug_in_a_loop_is_one_line_with_a_count(sent, app_dir):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0)
    for i in range(usage.MAX_PROBLEMS + 10):
        _report(app_dir, f"crash-{i:02}.txt", "Onion Board crash report\nVersion:  2.0.0\n",
                100 + i)
    usage.maybe_send(cfg, app_dir=app_dir)
    events = json.loads(sent[0][0].data)["events"]
    assert [(e["name"], e.get("count")) for e in events] == [
        ("error", usage.MAX_PROBLEMS), ("problems_dropped", 10)]
    assert cfg.stats_problems_seen == 100 + usage.MAX_PROBLEMS + 9


def test_a_run_that_never_closed_itself_is_an_unclean_exit(sent, app_dir):
    assert name(usage.mark_running(app_dir)) == ""       # first run
    assert name(usage.mark_running(app_dir)) == f"unclean-exit/{__version__}"   # never stopped
    usage.mark_stopped(app_dir)
    assert name(usage.mark_running(app_dir)) == ""       # stopped cleanly
    usage.note(usage.event("unclean_exit", version=__version__))
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0)
    usage.maybe_send(cfg, app_dir=app_dir)
    assert [h["path"] for h in _hits(sent[0][0])] == [f"unclean-exit/{__version__}"]
    assert usage._pending == [] and cfg.stats_events == []


_NATIVE = ("Windows fatal exception: access violation\n\n"
           "Current thread 0x1 (most recent call first):\n"
           '  File "engine\\playback\\engine.py", line 1090 in _callback\n')


def test_a_start_that_never_finished_is_counted_never_the_message(monkeypatch):
    """A run whose breadcrumb was left (bootmark.py) died during start-up: counted as
    startup-failed/<version>, with the native stacks faulthandler caught when there are
    any, or Windows' own error for that process."""
    from soundboard.core.diagnostics import exitwatch
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    assert name(usage.startup_failed("/x", "1.9.28", 42, _NATIVE)) == (
        "startup-failed/1.9.28/access-violation@engine/playback/engine.py:1090")
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "access-violation", "module": "Qt6Core.dll"}])
    event = name(usage.startup_failed("/x", "1.9.28", 42))   # (split: not an e-mail address)
    assert event.startswith("startup-failed/1.9.28/access-violation@")
    assert event.endswith("Qt6Core.dll")
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "not-responding", "code": "", "module": ""}])
    assert name(usage.startup_failed("/x", "1.9.28", 42)) == "startup-failed/1.9.28/not-responding"
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    assert name(usage.startup_failed("/x", "1.9.28", 42)) == "startup-failed/1.9.28/no-trace"


def test_a_start_cut_short_by_the_pc_restarting_isnt_counted(monkeypatch):
    """The breadcrumb was left before Windows last started: the PC was shut down,
    restarted or lost power while the app loaded (a start with Windows, say). Not the
    app's problem, the same as an unclean exit's `pc-restarted`: nothing is counted."""
    from soundboard.core.diagnostics import exitwatch
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 2000.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    assert name(usage.startup_failed("/x", "1.9.28", 42, started=1000.0)) == ""
    # left after Windows started (or no date known): still counted
    assert name(usage.startup_failed("/x", "1.9.28", 42, started=3000.0)) == (
        "startup-failed/1.9.28/no-trace")
    assert name(usage.startup_failed("/x", "1.9.28", 42)) == "startup-failed/1.9.28/no-trace"
    # a crash it left a trace of is still counted, restart or not
    assert name(usage.startup_failed("/x", "1.9.28", 42, _NATIVE, started=1000.0)).startswith(
        "startup-failed/1.9.28/access-violation@")


def test_a_start_cut_short_by_signing_out_isnt_counted(monkeypatch):
    """Signed out while the app loaded, or shut down with Fast Startup (Windows' clock
    then goes on, so boot_time is older than the start): counted as a start that died."""
    from soundboard.core.diagnostics import exitwatch
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 500.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 2000.0)
    assert usage.startup_failed("/x", "2.16.0", 42, started=1000.0, why="stage-window") is None
    assert usage.startup_failed("/x", "2.16.0", 42, started=3000.0, why="stage-window")


@pytest.mark.windows
def test_windows_says_when_the_user_signed_in():
    from soundboard.core.diagnostics import exitwatch
    at = exitwatch.logon_time()
    # 0 where nobody is signed in (a service); else after Windows started, and not ahead
    assert at == 0.0 or exitwatch.boot_time() - 5 <= at <= time.time() + 5


def test_a_start_that_died_silently_says_what_would_tell_a_crash_from_a_kill(monkeypatch):
    from soundboard.core.diagnostics import exitwatch
    from soundboard.core.reports import usagereports
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "crash_log", lambda: "on")
    monkeypatch.setattr(usagereports, "since_start", lambda: 5.0)
    attrs = usage.startup_failed("/x", "2.16.0", 42, started=time.time() - 65,
                                 why="stage-window")["attrs"]
    assert attrs["crash_log"] == "on" and 59 <= attrs["again_s"] <= 61
    # a file that didn't load says what was up with it instead
    attrs = usage.startup_failed("/x", "2.16.0", 42, file="gone",
                                 why="ModuleNotFoundError@soundboard/core/app.py:1")["attrs"]
    assert attrs["file"] == "gone" and "again_s" not in attrs


def test_a_handled_problem_is_counted_once_with_our_line_never_the_message():
    """errors.warn / html show a problem the app caught; usage.warned counts it, once
    per run, as the error's type and the deepest line of our own code it came from."""
    try:
        exec(compile("def f():\n    raise KeyError('D:/private/secret.wav')\nf()",
                     "D:\\private\\code\\engine\\playback\\engine.py", "exec"), {})
    except KeyError as e:
        usage.warned(e)
        usage.warned(e)   # the same (type, place) again: once
    assert _names(usage._pending) == [f"warned/{__version__}/KeyError@engine/playback/engine.py:2"]
    assert "secret" not in str(usage._pending[0])
    # a problem whose traceback is all another library's: the type only
    try:
        exec(compile("raise ValueError('x')", "C:\\Python\\Lib\\json\\decoder.py", "exec"), {})
    except ValueError as e:
        usage.warned(e)
    assert name(usage._pending[-1]) == f"warned/{__version__}/ValueError"
    usage.warned("an error string, no traceback")   # never counted
    assert len(usage._pending) == 2


def test_errors_counts_a_reportable_problem_but_not_the_pc_situation(monkeypatch):
    from soundboard.core.diagnostics import errors
    counted = []
    monkeypatch.setattr(usage, "warned", counted.append)
    errors.html(TypeError("boom in our code"))     # a bug: counted, offered a report
    assert [type(x).__name__ for x in counted] == ["TypeError"]
    errors.html(OSError(112, "no space"))          # the disk is full, not a bug
    assert len(counted) == 1


def test_a_noted_event_survives_a_failed_send_and_a_quit(sent, app_dir, monkeypatch):
    usage.note(usage.event("unclean_exit", version="2.0.0"))
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0)
    offline, real = [True], usage._post
    monkeypatch.setattr(usage, "_post", lambda *a: not offline[0] and real(*a))
    usage.maybe_send(cfg)
    assert _names(cfg.stats_events) == ["unclean-exit/2.0.0"]
    cfg.save()                                   # quit, start again
    cfg = Config.load()
    offline[0] = False
    usage.maybe_send(cfg)
    assert [h["path"] for h in _hits(sent[-1][0])] == ["unclean-exit/2.0.0"]
    assert cfg.stats_events == []


def test_a_quit_before_any_send_keeps_noted_events(app_dir):
    usage.note(usage.event("unclean_exit", version="2.0.0"))
    cfg = Config()
    usage.remember(cfg)   # MainWindow._remember_usage, at quit
    assert _names(cfg.stats_events) == ["unclean-exit/2.0.0"] and usage._pending == []
    for i in range(100):
        usage.note(usage.event("unclean_exit", version=f"{i}.0"))
    usage.remember(cfg)
    assert len(cfg.stats_events) == usage.MAX_PENDING   # never grows without end


def test_the_first_start_of_a_new_version_says_it_was_updated(sent):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0)
    usage.started(cfg)                     # never noted a version: not an update
    assert cfg.stats_version == __version__ and cfg.stats_events == []
    usage.started(cfg)                     # the same version again
    assert cfg.stats_events == []
    cfg.stats_version = "1.0.0"
    usage.started(cfg)
    usage.maybe_send(cfg)
    assert [h["path"] for h in _hits(sent[0][0])] == [f"updated/1.0.0-to-{__version__}"]
    cfg.stats_version = "not a version!"   # never sent as it is
    usage.started(cfg)
    assert cfg.stats_events == []


def test_launches_are_counted_only_while_the_count_is_on(sent):
    cfg = Config()
    net.configure_features(off=["usage_stats"])
    usage.started(cfg)
    assert cfg.stats_launches == 0 and cfg.stats_version == __version__
    net.configure_features()
    for _ in range(3):
        usage.started(cfg)
    usage.maybe_send(cfg)
    assert "launches/2-5" in _paths(sent[0][0])
    assert cfg.stats_launches == 0         # counted: starts again
    cfg.stats_sent -= usage.EVERY_S        # left open all day: 0
    usage.maybe_send(cfg)
    assert "launches/0" in _paths(sent[1][0])


def test_downloads_say_the_site_and_how_many_never_the_link(sent):
    cfg = Config()
    net.configure_features(off=["usage_stats"])   # off: nothing piles up for later
    usage.downloaded(cfg, "https://www.tiktok.com/@me/video/1", "link", "add", True)
    assert cfg.stats_downloads == 0
    net.configure_features()
    usage.downloaded(cfg, "https://youtu.be/abc?si=secret", "search", "add", True)
    usage.downloaded(cfg, "https://music.youtube.com/watch?v=x", "search", "play", True)
    usage.downloaded(cfg, "https://example.org/my-file.mp3", "link", "add", False, "403")
    usage.downloaded(cfg, "https://youtu.be/b", "link", "add", False, "a made-up why")
    usage.maybe_send(cfg)
    paths = _paths(sent[0][0])
    assert "downloads/2-5" in paths
    # the TikTok link went while it was off: never sent later
    assert "used/dl-tiktok" not in paths and "used/dl-link" not in paths
    for k in ("dl-youtube", "dl-search", "dl-add", "dl-play",
              "dl-failed-other", "dl-failed-youtube", "dl-failed-why-403",
              "dl-failed-why-other"):
        assert f"used/{k}" in paths
    assert "used/dl-other" not in paths   # it failed: only dl-failed-other
    body = sent[0][0].data.decode("utf-8")
    assert "secret" not in body and "example.org" not in body and "my-file" not in body
    assert cfg.stats_downloads == 0       # counted: starts again
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)
    assert "downloads/0" in _paths(sent[1][0])


@pytest.mark.parametrize("url, site", [
    ("https://www.youtube.com/shorts/x", "youtube"), ("https://m.youtube.com/watch", "youtube"),
    ("https://vm.tiktok.com/abc", "tiktok"), ("https://soundcloud.com/a/b", "soundcloud"),
    ("https://twitter.com/a/status/1", "x"), ("https://x.com/a/status/1", "x"),
    ("https://old.reddit.com/r/a", "reddit"), ("https://www.myinstants.com/x", "myinstants"),
    ("https://notyoutube.com/x", "other"), ("not a link", "other"),
])
def test_download_sites_are_from_a_fixed_list(url, site):
    assert usage.download_site(url) == site
    assert f"dl-{site}" in usage.FEATURES and f"dl-failed-{site}" in usage.FEATURES


@pytest.mark.parametrize("n, b", [(0, "0"), (1, "1"), (5, "2-5"), (6, "6-20"), (21, "21-plus")])
def test_downloads_are_a_rough_bucket(n, b):
    assert usage.download_bucket(n) == b


@pytest.mark.parametrize("n, b", [(0, "0"), (1, "1"), (2, "2-5"), (5, "2-5"), (6, "6-plus")])
def test_launches_are_a_rough_bucket(n, b):
    assert usage.launch_bucket(n) == b


@pytest.mark.parametrize("platform, ver, tag", [
    ("win32", (10, 22631), "win11"), ("win32", (10, 19045), "win10"),
    ("win32", (6, 9600), "win-older"), ("linux", None, "linux"), ("darwin", None, "other")])
def test_the_system_is_only_a_rough_name(monkeypatch, platform, ver, tag):
    monkeypatch.setattr(usage.sys, "platform", platform)
    if ver:
        monkeypatch.setattr(usage.sys, "getwindowsversion",
                            lambda: SimpleNamespace(major=ver[0], build=ver[1]), raising=False)
    assert usage.os_tag() == tag


def test_problems_follow_the_switch(sent, app_dir):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0)
    _report(app_dir, "crash-a.txt", "Onion Board crash report\nVersion:  2.0.0\n", 2000)
    usage.note(usage.event("unclean_exit", version="2.0.0"))
    net.configure_features(off=["usage_stats"])
    usage.maybe_send(cfg, app_dir=app_dir)
    assert sent == []


def test_uninstall_count_command_line(sent, app_dir, monkeypatch):
    cfg = Config()
    cfg.stats_id = "a" * 32
    cfg.save()
    assert app.uninstall_count() == 0
    assert [h["path"] for h in _hits(sent[0][0])] == [f"uninstall/{__version__}"]
    assert _hits(sent[0][0])[0]["ref"] == usage.user_tag("a" * 32)


def test_uninstall_count_sends_nothing_when_switched_off_or_never_counted(sent, app_dir):
    assert app.uninstall_count() == 0   # no config: never counted
    cfg = Config()
    cfg.stats_id = "a" * 32
    cfg.net_off = ["usage_stats"]
    cfg.save()
    assert app.uninstall_count() == 0
    cfg.net_off, cfg.net_offline = [], True
    cfg.save()
    assert app.uninstall_count() == 0
    assert sent == []


def test_uninstall_count_never_fails_the_uninstall(sent, app_dir, monkeypatch):
    cfg = Config()
    cfg.stats_id = "a" * 32
    cfg.save()
    monkeypatch.setattr(usage, "send", lambda p: 1 / 0)
    assert app.uninstall_count() == 0


# ---- how it's used: buckets and fixed names only ----------------------------------

def _sound(i: int, plays: int = 0, hotkey: str = "") -> library.SoundMeta:
    return library.SoundMeta(id=f"s{i}", name=f"Secret name {i}", file=f"C:/x/{i}.wav",
                             plays=plays, hotkey=hotkey)


def _paths(req) -> list[str]:
    return [h["path"] for h in _hits(req, about=True)]


def test_the_daily_count_says_roughly_how_its_used(sent):
    cfg = Config(tabs_off=["upnext"], route="mic", language="de",
                 sounds=[_sound(i, plays=2) for i in range(12)])
    cfg.sounds[0].hotkey = "ctrl+f1"
    usage.used("voice-changer")
    usage.used("not-a-feature")   # never sent: only FEATURES
    usage.maybe_send(cfg)
    paths = _paths(sent[0][0])
    # 24 plays already: not a new install, so it's aged from its folder
    assert [p for p in paths if p.startswith(("route/", "sounds/", "played/", "lang/"))] == [
        "route/mic", "sounds/11-50", "played/0", f"lang/{i18n.current()}/picked"]
    assert {p for p in paths if p.startswith("used/")} == {"used/voice-changer", "used/hotkeys"}
    assert sum(p.startswith("age/") for p in paths) == 1
    body = sent[0][0].data.decode("utf-8")
    assert "Secret name" not in body and "ctrl+f1" not in body and "x/0.wav" not in body
    # the plays and features since then, a day later
    cfg.sounds[1].plays += 5
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)
    paths = _paths(sent[1][0])
    assert "played/1-10" in paths and "used/voice-changer" not in paths
    assert "used/hotkeys" in paths   # still set up


@pytest.mark.parametrize("n, b", [(0, "0"), (1, "1-10"), (10, "1-10"), (11, "11-50"),
                                  (50, "11-50"), (51, "51-plus"), (-3, "0")])
def test_counts_are_rough_buckets(n, b):
    assert usage.bucket(n) == b


@pytest.mark.parametrize("days, b", [(0, "day-1"), (0.9, "day-1"), (1, "days-2-7"),
                                     (6.9, "days-2-7"), (7, "days-8-30"),
                                     (30, "days-31-plus"), (400, "days-31-plus")])
def test_age_is_a_rough_bucket(days, b):
    assert usage.age_bucket(days) == b


def test_an_odd_language_or_route_isnt_sent_as_typed(sent):
    cfg = Config(route="somewhere-new", language="<script>")
    usage.maybe_send(cfg)
    paths = _paths(sent[0][0])
    assert f"lang/{i18n.current()}/picked" in paths
    assert not any(p.startswith("route/") for p in paths)
    assert "<script>" not in sent[0][0].data.decode("utf-8")


def test_the_daily_count_says_the_language_showing_and_windows_own(sent, monkeypatch):
    monkeypatch.setattr(i18n, "windows_language", lambda: "de-AT")
    i18n.in_language("de", lambda: usage.maybe_send(Config(language="de")))
    paths = _paths(sent[0][0])
    assert "lang/de/picked" in paths and "lang-windows/de" in paths
    # none picked: English, as the board doesn't follow Windows by itself yet
    assert usage.lang_attrs(Config()) == {"lang": "en", "lang_source": "default",
                                          "lang_windows": "de"}
    monkeypatch.setattr(i18n, "FOLLOW_WINDOWS", True)
    got = i18n.in_language("pt-BR", lambda: usage.lang_attrs(Config()))
    assert (got["lang"], got["lang_source"]) == ("pt-BR", "windows")
    # a Windows language the app doesn't come in, or a full locale: a shipped code only
    monkeypatch.setattr(i18n, "windows_language", lambda: "en-NZ")
    assert usage.lang_attrs(Config())["lang_windows"] == "en"
    monkeypatch.setattr(i18n, "windows_language", lambda: "kl-GL")
    assert usage.lang_attrs(Config())["lang_windows"] == "en"


def test_the_language_isnt_sent_with_the_count_off(sent, monkeypatch):
    monkeypatch.setenv("ONIONBOARD_NO_STATS", "1")
    usage.maybe_send(Config(language="de"))
    assert not sent


def test_a_new_install_sends_its_first_steps_once_each(sent):
    cfg = Config()
    usage.step(cfg, "added-sound")
    usage.step(cfg, "added-sound")
    usage.step(cfg, "played-sound")
    usage.step(cfg, "not-a-step")
    assert [p for (req, _f) in sent for p in _paths(req)] == [
        "step/added-sound", "step/played-sound"]
    usage.maybe_send(cfg)   # its first daily count: a day-old install
    assert "age/day-1" in _paths(sent[-1][0])


def test_adding_a_tab_is_sent_at_once_not_a_day_later(sent):
    """+ More tabs is used minutes in, after the first daily count went: waiting for
    the next one lost it for everyone who only tried the app once."""
    cfg = Config(stats_sent=1.0, stats_started=1.0, stats_steps=["added-sound"])
    usage.step(cfg, "added-radio-tab")
    usage.step(cfg, "added-radio-tab")
    usage.step(cfg, "added-voice-tab")   # every user starts with it: not a step
    assert [p for (req, _f) in sent for p in _paths(req)] == ["step/added-radio-tab"]


def test_a_copy_counted_before_never_sends_first_steps(sent):
    cfg = Config(stats_sent=1.0)
    usage.step(cfg, "played-sound")
    assert sent == [] and set(cfg.stats_steps) == set(usage.STEPS) and cfg.stats_started


def test_first_steps_obey_the_switch(sent):
    net.configure_features(off=[usage.FEATURE])
    cfg = Config()
    usage.step(cfg, "played-sound")
    assert sent == [] and cfg.stats_steps == []


def test_the_triggers_tab_counts_its_features(sent):
    """The Onion Watch add-on passes its feature names through BoardHost.count: sent as
    used/triggers-<name>, anything else dropped."""
    from soundboard.features.triggers.triggershost import BoardHost
    host = BoardHost.__new__(BoardHost)    # count() needs nothing of the window
    host.count("mode-colour")
    host.count("pack-import")
    host.count("D:/pics/secret.png")
    usage.maybe_send(Config(tabs_off=["upnext"]))
    used = {p for p in _paths(sent[0][0]) if p.startswith("used/")}
    assert used == {"used/triggers-mode-colour", "used/triggers-pack-import"}


def test_which_voice_is_counted_only_for_the_apps_own(sent, monkeypatch):
    """A built-in voice counts by name, once per switch-on or pick; any other only as own."""
    monkeypatch.setattr(usage, "_voice_on", {})
    monkeypatch.setattr(usage, "_voice_picked", {})
    usage.voice_used("voice", "Slowed + reverb")
    usage.voice_used("voice", "Slowed + reverb")      # a slider moved: the same switch-on
    usage.voice_used("voice", "My secret voice")
    usage.voice_used("voice", "", on=False)
    usage.voice_used("voice", "My secret voice")
    usage.voice_used("ai-voice", "bear")
    usage.voice_used("ai-voice", "my-0123abcd")
    usage.voice_used("nonsense", "bear")
    cfg = Config()
    usage.remember(cfg)
    got = {k: n for k, n in cfg.stats_use_counts.items() if "-used-" in k}
    assert got == {"voice-used-slowed-reverb": 1, "voice-used-own": 2,
                   "ai-voice-used-bear": 1, "ai-voice-used-own": 1}


def test_the_voice_changer_counts_once_per_switch_on_or_pick(sent, monkeypatch):
    """Moving a slider sends a settings change each step: none of those is another use."""
    monkeypatch.setattr(usage, "_voice_on", {})
    monkeypatch.setattr(usage, "_voice_picked", {})
    for _ in range(50):   # a slider drag while Slowed + reverb is on
        usage.voice_used("voice", "Slowed + reverb")
    usage.voice_used("voice", "My secret voice")      # another voice picked
    usage.voice_used("voice", "My other voice")       # and another of their own
    usage.voice_used("voice", "", on=False)
    usage.voice_used("voice", "My other voice")       # switched on again
    usage.voice_used("ai-voice", "bear")              # not the voice changer
    cfg = Config()
    usage.remember(cfg)
    assert cfg.stats_use_counts.get("voice-changer") == 4


def test_the_voice_names_counted_are_the_apps_voices():
    from soundboard.speech.ai.aivoicelist import BUILT_IN
    from engine.dsp.voicefx.builtin.presets import PRESETS
    assert [usage.voice_slug(k) for k in PRESETS] == list(usage.VOICES)
    assert [v["id"] for v in BUILT_IN] == list(usage.AI_VOICES)
    assert usage.OWN_VOICE not in usage.VOICES + usage.AI_VOICES


def test_a_phone_remote_counts_the_part_it_used():
    """Which part of the app a phone's button was for; a page only reading isn't counted."""
    from soundboard.control.api import remote
    assert remote.phone_part("play", {"id": "x"}) == "pads"
    assert remote.phone_part("radio_random", {}) == "radio"
    assert remote.phone_part("voice", {"on": "1"}) == "voice"
    assert remote.phone_part("voice", {}) == "" and remote.phone_part("status", {}) == ""
    parts = set(remote._PRESSED.values()) | set(remote._SET.values())
    assert parts == set(usage.PHONE_PARTS)
    assert set(remote._PRESSED) | set(remote._SET) <= set(remote.ACTIONS)
    assert all(f"phone-{k}" in usage.FEATURES for k in parts)


def test_features_used_survive_a_quit(app_dir):
    cfg = Config()
    usage._used.clear()
    usage.used("youtube")
    usage.remember(cfg)
    cfg.save()
    assert Config.load().stats_used == ["youtube"]


# ---- at a quit: what waits for the next count goes then ------------------------------

def test_a_quit_sends_what_waits_for_the_next_count(sent, app_dir):
    """Someone who never starts it again: their last day's features, tabs and
    one-off events still arrive. Never the daily count or its buckets."""
    cfg = Config(tabs_off=["upnext"], stats_sent=1e18, stats_problems_seen=1.0,
                 stats_tabs=["radio"],
                 stats_events=[usage.event("updated", **{"from": "2.0.0"})])
    usage.used("youtube")
    usage.note(usage.event("warned", type="KeyError"))
    assert _quit(cfg, app_dir) is True
    hits = _wire(sent[0][0])
    assert [h["path"] for h in hits] == ["used/youtube", "tab/radio",
                                         f"updated/2.0.0-to-{__version__}",
                                         f"warned/{__version__}/KeyError"]
    assert all(h["event"] and h["ref"] == usage.user_tag(cfg.stats_id) for h in hits)
    assert sent[0][1] == "usage_stats"
    assert cfg.stats_used == [] and cfg.stats_tabs == [] and cfg.stats_events == []
    assert cfg.stats_sent == 1e18                  # the daily count is still its own


def test_a_quit_before_the_first_count_sends_the_first_start_once(sent, app_dir):
    """Closed within the first minute: the first start still counts (marked at_quit), and
    the next start's daily count doesn't send it again."""
    cfg = Config(tabs_off=["upnext"], stats_problems_seen=1.0, stats_heard="YouTube")
    assert _quit(cfg, app_dir) is True
    assert _names(_body(sent[0][0])["events"]) == ["first-start/heard-youtube/at-quit"]
    assert cfg.stats_first_sent and not cfg.stats_sent
    assert usage.at_quit(cfg, app_dir=app_dir) is None   # a second quick quit: nothing waits
    usage.maybe_send(cfg)   # the next start's daily count
    assert not any(n.startswith("first-start") for n in _names(_body(sent[-1][0])["events"]))
    assert cfg.stats_sent


def test_a_quick_quit_that_cant_send_keeps_the_first_start_for_the_next(sent, app_dir,
                                                                       monkeypatch):
    real = usage._post
    monkeypatch.setattr(usage, "_post", lambda *a: False)
    cfg = Config(tabs_off=["upnext"], stats_problems_seen=1.0)
    assert _quit(cfg, app_dir) is False
    monkeypatch.setattr(usage, "_post", real)
    usage.maybe_send(cfg)   # the next start: the quit's own message, then the daily without it
    first, daily = (_names(_body(r)["events"]) for r, _f in sent)
    assert first == ["first-start/at-quit"]
    assert not any(n.startswith("first-start") for n in daily) and cfg.stats_sent


def test_a_quit_with_nothing_waiting_sends_nothing(sent, app_dir):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0, route="mic")
    assert usage.at_quit(cfg, app_dir=app_dir) is None
    assert sent == []


@pytest.mark.parametrize("why", ["off", "source"])
def test_a_quit_follows_the_switch(sent, app_dir, monkeypatch, why):
    cfg = Config(stats_sent=1e18, stats_tabs=["radio"])
    if why == "off":
        net.configure_features(off=["usage_stats"])
    else:
        monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert usage.at_quit(cfg, app_dir=app_dir) is None
    assert sent == [] and cfg.stats_tabs == ["radio"]


def test_a_quit_that_cant_send_keeps_it_all_for_the_next_count(sent, app_dir, monkeypatch):
    monkeypatch.setattr(usage, "_post", lambda *a: False)
    cfg = Config(tabs_off=["upnext"], stats_sent=1e18, stats_problems_seen=1.0,
                 stats_tabs=["radio"],
                 stats_used=["youtube"],
                 stats_events=[usage.event("unclean_exit", version="2.0.0")])
    assert _quit(cfg, app_dir) is False
    [kept] = cfg.stats_unsent
    assert _names(kept["events"]) == ["used/youtube", "tab/radio", "unclean-exit/2.0.0"]


def test_a_slow_quit_send_is_waited_for_only_briefly(sent, app_dir, monkeypatch):
    import threading
    import time
    gate = threading.Event()
    monkeypatch.setattr(usage, "threading", threading)
    monkeypatch.setattr(usage, "QUIT_WAIT_S", 0.2)
    monkeypatch.setattr(usage, "_post", lambda *a: gate.wait(5))
    cfg = Config(tabs_off=["upnext"], stats_sent=1e18, stats_tabs=["radio"])
    t0 = time.monotonic()
    assert _quit(cfg, app_dir) is False
    assert time.monotonic() - t0 < 2
    assert _names(cfg.stats_unsent[0]["events"]) == ["tab/radio"]
    gate.set()


def test_closing_the_window_sends_what_waits_and_saves(window, sent):  # noqa: F811
    window.cfg.tabs_off = ["upnext"]
    window.cfg.stats_sent = 1e18
    window.cfg.stats_tabs = ["radio"]
    window.shutdown()
    assert [p for r, _ in sent for p in _paths(r)] == ["tab/radio"]
    assert Config.load().stats_tabs == []


def test_a_slow_quit_is_out_of_sight_and_no_freeze(window, sent, qapp):  # noqa: F811
    # 2.3.1: a quit taking over 5 s, the window still showing, came in as a freeze
    # stuck in the quit count's wait
    from soundboard.core.diagnostics.hangwatch import HangWatch
    window.show()
    qapp.hangwatch = HangWatch(hang_s=60)
    try:
        window.shutdown()
        assert not window.isVisible()
        assert qapp.hangwatch._stop.is_set()
    finally:
        qapp.hangwatch.stop()
        del qapp.hangwatch


def _of(req, kind: str) -> list[dict]:
    return [e.get("attrs") or {} for e in _body(req)["events"] if e["name"] == kind]


def test_a_quit_says_how_the_app_is_set_up_by_then(sent, app_dir):
    """The daily count goes a minute into a new install's first start: no sounds yet, nothing
    set up. Someone who never starts it on another day stayed at that."""
    cfg = Config(stats_problems_seen=1.0)
    usage.maybe_send(cfg)
    [daily] = _of(sent[-1][0], "daily")
    assert (daily["sounds"], daily["played"]) == ("0", "0")
    cfg.sounds = [SoundMeta(id=str(i), name=str(i), file="x.wav", plays=1) for i in range(12)]
    cfg.route, cfg.overlay_on, cfg.stats_tabs = "cable", True, ["radio"]
    before = cfg.stats_sent, cfg.stats_plays
    assert _quit(cfg, app_dir) is True
    [closing] = _of(sent[-1][0], "closing")
    assert closing["sounds"] == closing["played"] == "11-50" and closing["route"] == "cable"
    assert closing.keys() == daily.keys()   # the same buckets, nothing new
    assert _of(sent[-1][0], "daily") == [] and (cfg.stats_sent, cfg.stats_plays) == before
    cfg.stats_sent = 1.0   # the next day's count still has those plays
    usage.maybe_send(cfg)
    assert _of(sent[-1][0], "daily")[0]["played"] == "11-50"


def test_a_quit_says_what_was_set_up_since_the_daily_count_once(sent, app_dir, monkeypatch):
    first, a, b = list(usage.FEATURES)[:3]
    on = [first]
    monkeypatch.setattr(usage, "features_now", lambda cfg: list(on))
    cfg = Config(stats_problems_seen=1.0)
    usage.maybe_send(cfg)
    assert [e["feature"] for e in _of(sent[-1][0], "feature.on")] == [first]
    on += [a]
    cfg.stats_tabs = ["radio"]
    assert _quit(cfg, app_dir) is True
    assert [e["feature"] for e in _of(sent[-1][0], "feature.on")] == [a]
    on += [b]   # opened and closed again that day: only what's new
    cfg.stats_tabs = ["radio"]
    assert _quit(cfg, app_dir) is True
    assert [e["feature"] for e in _of(sent[-1][0], "feature.on")] == [b]
    cfg.stats_sent = 1.0
    usage.maybe_send(cfg)   # the next day: all of it again
    assert {e["feature"] for e in _of(sent[-1][0], "feature.on")} == {first, a, b}


def test_closing_the_real_window_says_the_sounds_added_since(window, sent):  # noqa: F811
    window.cfg.stats_sent, window.cfg.stats_tabs = 1e18, ["sounds"]
    window.cfg.sounds = [SoundMeta(id=f"q{i}", name=f"q{i}", file="x.wav") for i in range(3)]
    window.shutdown()
    [closing] = [a for r, _ in sent for a in _of(r, "closing")]
    assert closing["sounds"] == "1-10"


def test_what_comes_in_during_a_quit_send_stays(sent, app_dir):
    cfg = Config(stats_sent=1e18, stats_problems_seen=1.0,
                 stats_events=[usage.event("warned", type="A")])
    going = usage.at_quit(cfg, app_dir=app_dir)
    going.start()
    cfg.stats_events = [*cfg.stats_events, usage.event("warned", type="B")]
    cfg.stats_tabs = ["apps"]
    assert going.finish() is True
    assert _names(cfg.stats_events) == [f"warned/{__version__}/B"] and cfg.stats_tabs == ["apps"]



# ---- how long it was open ------------------------------------------------------------

def test_open_time_adds_up_ticks_and_skips_sleep(sent):
    cfg = Config()
    usage.open_tick(cfg, now=1000)        # the start: nothing yet
    usage.open_tick(cfg, now=1300)        # 5 min
    usage.open_tick(cfg, now=1600)        # 5 min
    usage.open_tick(cfg, now=1600 + 3600)   # an hour's gap: the PC slept, not counted
    usage.open_tick(cfg, now=5200 + 300)  # 5 min
    assert cfg.stats_open_s == 900


def test_open_time_doesnt_pile_up_while_the_count_is_off(sent):
    cfg = Config(net_off=["usage_stats"])
    net.configure_features(cfg.net_off)
    usage.open_tick(cfg, now=0)
    usage.open_tick(cfg, now=300)
    assert cfg.stats_open_s == 0


def test_the_daily_count_says_roughly_how_long_it_was_open(sent):
    cfg = Config(stats_open_s=2 * 3600)
    usage.maybe_send(cfg)
    paths = [p for p in _paths(sent[0][0]) if p.startswith("open/")]
    assert paths == ["open/1-3h"]
    assert cfg.stats_open_s < 60    # counted: starts again from about nothing


@pytest.mark.parametrize("seconds, b", [(0, "under-15m"), (899, "under-15m"),
                                        (900, "15m-1h"), (3600, "1-3h"),
                                        (3 * 3600, "3-8h"), (8 * 3600, "8h-plus")])
def test_open_time_is_a_rough_bucket(seconds, b):
    assert usage.open_bucket(seconds) == b


def test_settings_that_are_set_count_every_day(monkeypatch):
    from soundboard.online.network import quality
    monkeypatch.setattr(quality, "current", quality.Prefs(keep_source=False))
    cfg = Config(sidebar_open=False, apps_categories=["Games", "Other", "Stream stuff"])
    assert {"source-off", "rail-shut", "apps-own-categories"} <= set(usage.features_now(cfg))
    monkeypatch.setattr(quality, "current", quality.Prefs())
    cfg = Config(sidebar_open=True, apps_categories=["Browsers", "Games", "Other"])
    assert not {"source-off", "rail-shut", "apps-own-categories"} & set(usage.features_now(cfg))
    assert set(usage.features_now(cfg)) <= set(usage.FEATURES)


def test_apps_built_in_categories_match_the_apps_tab():
    from soundboard.features.apps.appspanel import APP_CATEGORIES
    assert set(usage.APPS_BUILT_IN) == {*APP_CATEGORIES, "Other"}


def test_every_name_the_app_counts_is_in_features():
    """A usage.used("x") anywhere in the app whose name isn't in FEATURES is silently
    dropped: catch the typo here."""
    import re
    from pathlib import Path
    import engine
    import soundboard
    names = set()
    for f in [f for top in (engine, soundboard)
              for f in Path(top.__file__).parent.rglob("*.py")]:
        names |= set(re.findall(r'usage\.used\("([a-z0-9-]+)"', f.read_text(encoding="utf-8")))
    assert names and not names - set(usage.FEATURES)
    for k in ("normal", "streamer", "games", "all"):   # setupwizard.uses() keys
        assert f"use-{k}" in usage.FEATURES


def test_the_daily_count_goes_by_the_calendar_day():
    """8 pm, then 6 pm the next day: both days count (22 hours isn't a whole day)."""
    import time as _t
    eight_pm = _t.mktime((2026, 10, 12, 20, 0, 0, 0, 0, -1))
    assert usage.due(eight_pm, eight_pm + 22 * 3600)
    assert not usage.due(eight_pm, eight_pm + 60)            # the same evening
    assert usage.due(eight_pm, eight_pm + usage.EVERY_S)    # a whole day
    assert not usage.due(1e18, eight_pm)                     # the clock went back


def test_every_name_in_a_used_call_is_in_features():
    """usage.used("a" if x else "b"): every quoted name in the call, not only the first,
    and the f-string families' keys."""
    import re
    from pathlib import Path
    import engine
    import soundboard
    names = set()
    for f in [f for top in (engine, soundboard)
              for f in Path(top.__file__).parent.rglob("*.py")]:
        for call in re.findall(r'usage\.used\(((?:[^()]|\([^()]*\))*)\)',
                               f.read_text(encoding="utf-8")):
            # the names: the first argument, and each `else "…"` of a choice
            names |= set(re.findall(r'(?:^|\(|else)\s*"([a-z0-9-]+)"', call.strip()))
    assert {"mic-effect-said-no", "on-air-off", "get-ffmpeg-auto-failed"} <= names
    assert not names - set(usage.FEATURES)
    for k in usage.VOICE_TABS:
        assert f"voice-tab-{k}" in usage.FEATURES
    for k in usage.RECOVERY:
        assert f"recovery-{k}" in usage.FEATURES
    for k in (*usage.MIC_FAILS, *usage.RECOVERY_FAILS):
        assert f"recovery-failed-{k}" in usage.FEATURES
    for k in usage.MIC_FAILS:
        assert f"mic-effect-failed-{k}" in usage.FEATURES
        assert f"mic-effect-fix-failed-{k}" in usage.FEATURES


def test_mic_effect_failure_words_match_directmic():
    from engine.mic import directmic
    assert usage.MIC_FAILS == directmic.FAIL_KINDS
    # a translated message is never matched: plain text is "code-other"
    assert directmic.fail_kind(directmic.unfinished()) == "code-other"


def test_voice_tabs_and_recovery_actions_match_the_ui():
    import re
    from pathlib import Path

    from soundboard.features.setup.devices import audiorecovery
    assert set(audiorecovery.INSTALLS) <= set(usage.RECOVERY)
    from soundboard.features.voice import voicepanel
    src = Path(voicepanel.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'self\._section\("([a-z]+)"', src)) == set(usage.VOICE_TABS)


def test_network_background_and_helper_settings_count_every_day(monkeypatch):
    from engine.mic import michelper
    monkeypatch.setattr(michelper, "known", lambda same_dll=True: True)
    cfg = Config(net_mode="tor", net_offline=True, playing_background=True, route="mic")
    got = set(usage.features_now(cfg))
    assert {"net-tor", "net-offline", "playing-bg", "mic-helper"} <= got
    assert got <= set(usage.FEATURES)
    monkeypatch.setattr(michelper, "known", lambda same_dll=True: None)
    cfg = Config(net_mode="direct", route="cable")
    assert not {"net-proxy", "net-tor", "net-offline", "playing-bg", "mic-helper"} & set(
        usage.features_now(cfg))


def test_theme_is_a_built_in_name_or_other():
    assert usage.theme_tag("Dark") == "dark"
    assert usage.theme_tag("Cherry Blossom") == "cherry-blossom"
    assert usage.theme_tag("My secret theme") == "other"
    assert usage.about(Config(theme="High Contrast"), 0.0)[0]["theme"] == "high-contrast"


def test_press_modes_count_every_day_and_match_the_library():
    """A pad set to Overlap (one at a time is the default since 2.0): counted every day."""
    assert set(usage.PRESS_MODES) == set(library.MODES) - {"restart"}
    snd = library.SoundMeta(id="a", name="A", file="a.wav", mode="overlap")
    got = set(usage.features_now(Config(sounds=[snd])))
    assert "press-overlap" in got and got <= set(usage.FEATURES)
    plain = library.SoundMeta(id="b", name="B", file="b.wav")
    assert not any(k.startswith("press-") for k in usage.features_now(Config(sounds=[plain])))


def test_views_hotkeys_leveler_and_sound_voices_count_every_day():
    """A tab shown as a list, hotkeys kept from the game, a voice key,
    the leveler off and sounds with a voice: names only, every day they're set."""
    ai = library.SoundMeta(id="a", name="A", file="a.wav",
                           fx={"voice": {"name": "Robot", "ai": {"id": "x"}}})
    cfg = Config(pad_view="list", app_view="list", hotkeys_share=False,
                 voice_hotkeys={"Robot": "F9"}, voice_level=False, sounds=[ai])
    got = set(usage.features_now(cfg))
    assert {"view-list-sounds", "view-list-apps", "hotkeys-share-off",
            "voice-hotkeys", "voice-leveler-off", "sound-voice",
            "sound-ai-voice"} <= got
    assert got <= set(usage.FEATURES)
    fx = library.SoundMeta(id="b", name="B", file="b.wav", fx={"voice": {"name": "Robot"}})
    got = set(usage.features_now(Config(sounds=[fx])))
    assert "sound-voice" in got and "sound-ai-voice" not in got
    plain = set(usage.features_now(Config(sounds=[library.SoundMeta(id="c", name="C",
                                                                     file="c.wav")])))
    assert not {k for k in plain if k.startswith(("view-", "sound-", "voice-", "auto-",
                                                  "hotkeys-share"))}


def test_bun_games_are_counted_by_a_fixed_name():
    from soundboard.ui.bun.games import bunpong
    assert set(bunpong.games()) <= set(usage.BUN_GAMES)
    assert usage.game_tag("whack") == "whack" and usage.game_tag("chess") == "other"
    assert all(f"egg-game-{g}" in usage.FEATURES for g in usage.BUN_GAMES)


def test_addon_installs_are_counted_by_a_fixed_name(monkeypatch):
    """An add-on's install, failure and Repair: its id from ADDONS, anything else "other"."""
    from pathlib import Path

    from soundboard.addons import modules
    import soundboard
    shipped = Path(soundboard.__file__).parent.parent / "addons"
    with_steps = {m.id for m in modules.discover([shipped]) if m.install_steps}
    assert with_steps and with_steps <= set(usage.ADDONS)
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    for why, mid, broken in (("", "ai-voices", False), ("pip", "secret-addon", False),
                             ("", "live-voice", True)):
        monkeypatch.setattr(modules, "_install", lambda *a, why=why, **k: why)
        info = SimpleNamespace(id=mid, broken=broken, installed=not broken,
                               path=Path("nowhere"))
        assert modules.install(info, print) is (not why)
    assert seen == ["addon-installed-ai-voices", "addon-failed-other",
                    "addon-failed-other-pip", "addon-installed-live-voice", "addon-repaired"]
    assert set(seen) <= set(usage.FEATURES)


def test_getting_python_for_an_addon_is_counted(monkeypatch, tmp_path):
    from soundboard.online.tools import pyget
    seen = []
    monkeypatch.setattr(usage, "used", seen.append)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(pyget, "pc_python", lambda: None)
    monkeypatch.setattr(pyget, "get", lambda d, on_line: "py.exe")
    assert pyget.for_module(tmp_path, print) == "py.exe"

    def fails(d, on_line):
        raise pyget.GetError("no")
    monkeypatch.setattr(pyget, "get", fails)
    with pytest.raises(pyget.GetError):
        pyget.for_module(tmp_path, print)
    assert seen == ["addon-got-python", "addon-python-failed"]


@pytest.mark.parametrize("failure", ["broken", "get-failed"])
def test_ffmpeg_failure_survives_a_send_and_restart_until_verified_recovery(sent, app_dir, failure):
    cfg = Config()
    usage.ffmpeg_state(cfg, failure)
    if failure == "get-failed":
        usage.used("get-ffmpeg-auto-failed")
    usage.maybe_send(cfg)
    failed_hits = _hits(sent[0][0], about=True)
    expected = "used/ffmpeg-broken" if failure == "broken" else "used/get-ffmpeg-auto-failed"
    assert expected in {h["path"] for h in failed_hits}
    assert cfg.stats_ffmpeg_failed and cfg.save()

    # The daily send cleared its flags, but not the unresolved-failure marker.
    cfg = Config.load()
    assert cfg.stats_ffmpeg_failed and not cfg.stats_used
    usage.ffmpeg_state(cfg, "missing")
    usage.ffmpeg_state(cfg, "unknown")
    assert cfg.stats_ffmpeg_failed
    cfg.stats_sent -= usage.EVERY_S
    usage.ffmpeg_state(cfg, "ok")
    usage.maybe_send(cfg)
    recovered_hits = _hits(sent[1][0], about=True)
    assert "used/ffmpeg-recovered" in {h["path"] for h in recovered_hits}
    assert {h["ref"] for h in failed_hits} == {h["ref"] for h in recovered_hits}
    assert not cfg.stats_ffmpeg_failed

    # A later healthy start isn't another recovery.
    usage.ffmpeg_state(cfg, "ok")
    usage.remember(cfg)
    assert not cfg.stats_used


def test_ffmpeg_check_that_only_timed_out_is_neither_broken_nor_recovered(sent):
    cfg = Config()
    usage.ffmpeg_state(cfg, "slow")
    usage.ffmpeg_state(cfg, "ok")
    usage.remember(cfg)
    assert not cfg.stats_ffmpeg_failed and not cfg.stats_used
    cfg = Config(stats_ffmpeg_failed=True)   # broken before: still waiting for proof
    usage.ffmpeg_state(cfg, "slow")
    assert cfg.stats_ffmpeg_failed
    usage.ffmpeg_state(cfg, "get-failed")    # the get it started failed: that counts
    assert cfg.stats_ffmpeg_failed


def test_ffmpeg_first_install_and_healthy_reinstall_arent_recoveries(sent):
    cfg = Config()
    usage.ffmpeg_state(cfg, "missing")
    usage.ffmpeg_state(cfg, "ok")
    usage.remember(cfg)
    assert not cfg.stats_ffmpeg_failed and not cfg.stats_used


@pytest.mark.parametrize("off", ["switch", "offline", "tor", "source"])
def test_ffmpeg_recovery_doesnt_track_while_the_count_is_off(sent, monkeypatch, off):
    cfg = Config(stats_ffmpeg_failed=True)
    if off == "switch":
        net.configure_features(off=[usage.FEATURE])
    elif off == "offline":
        net.configure_features(offline=True)
    elif off == "tor":
        monkeypatch.setattr(net, "_mode", net.TOR)
    else:
        monkeypatch.setattr(sys, "frozen", False)
    usage.ffmpeg_state(cfg, "broken")
    usage.ffmpeg_state(cfg, "ok")
    usage.remember(cfg)
    assert not cfg.stats_ffmpeg_failed and not cfg.stats_used


def test_packs_settings_pages_and_ytdlp_buttons_count_by_fixed_names():
    """Free packs by their built-in id (a newer one is "other"), Settings' pages by
    their key, yt-dlp's buttons by their job: every name is in FEATURES."""
    from soundboard.sounds.boards import packs
    from soundboard.online.youtube import ytdl
    from soundboard.features.settings import connection
    ids = {p.id for p in packs.built_in()}
    assert ids and ids <= set(usage.PACKS)
    assert {usage.pack_tag(i) for i in ids} == ids
    assert usage.pack_tag("someone-elses-pack") == "other"
    assert {f"pack-added-{k}" for k in usage.PACKS} <= set(usage.FEATURES)
    for job in (ytdl.update, ytdl.reset, ytdl.force_newest):
        assert connection.YTDLP_COUNTS[job.__name__] in usage.FEATURES
    assert {f"settings-page-{k}" for k in usage.SETTINGS_PAGES} <= set(usage.FEATURES)


def test_pack_voice_server_and_edit_follow_counts_are_fixed_names():
    """A pack's Add, a failed download, links asked for later, the Voice tab's view,
    a voice server added (by the kinds Add a voice server offers) or its card, and Edit
    sound following a pad: every name is in FEATURES, so none is dropped."""
    from soundboard.speech.voices import customvoices
    kinds = {k for k, *_rest in customvoices.PRESETS}
    assert kinds == set(usage.VOICE_SERVERS)
    names = {*(f"pack-started-{k}" for k in usage.PACKS), "pack-failed",
             "pack-links-try-later",
             "voice-server-card", *(f"voice-server-added-{k}" for k in kinds),
             "edit-followed"}
    assert names <= set(usage.FEATURES)


def test_settings_pages_match_the_dialog():
    """A page added to Settings needs its name in SETTINGS_PAGES, or it's never counted."""
    import re
    from pathlib import Path
    from soundboard.features.settings import settings
    src = Path(settings.__file__).read_text(encoding="utf-8")
    start = src.index("        pages = ((")
    block = src[start:src.index("        self.categories = QListWidget()", start)]
    keys = set(re.findall(r'\("([a-z]+)", _\(', block))
    assert keys == set(usage.SETTINGS_PAGES)


def test_background_hidden_categories_and_stream_api_count_every_day():
    """The voice changer's Background (and board sounds in it), a category hidden from
    All, and the control API's chat commands and alerts: names only, while they're set."""
    bg = {"enabled": True, "effects": {"backdrop": {"on": True, "rain": 0.6,
                                                    "sounds": [{"id": "x", "level": 0.5}]}}}
    cfg = Config(voice_fx=bg, hidden_from_all=["Memes"], api_enabled=True,
                 api_stream={"chat": {"tts": True}, "alerts": {"follow": [{"sound": "a"}]}})
    got = set(usage.features_now(cfg))
    assert {"voice-background", "voice-background-sounds", "hidden-from-all",
            "api-chat-rules", "api-alerts"} <= got
    assert got <= set(usage.FEATURES)
    off = {"enabled": True, "effects": {"backdrop": {"on": True, "rain": 0, "talk": 1}}}
    cfg = Config(voice_fx=off, api_enabled=False, api_stream=cfg.api_stream)
    assert not {k for k in usage.features_now(cfg)
                if k.startswith(("voice-background", "api-", "hidden-"))}


def test_stream_api_counts_a_chat_command_and_an_alert_by_name(monkeypatch):
    from soundboard.control.api import streamapi
    monkeypatch.setattr(usage, "_used", set())
    monkeypatch.setattr(usage, "_use_counts", {})
    mw = type("Window", (), {})()   # anything a weak reference can point at
    streamapi._log(mw, "chat", user="someone", command="tts", text="hi")
    streamapi._log(mw, "alert", type="donation", user="someone", amount=5.0)
    streamapi._log(mw, "alert", type="follow", user="someone", amount=None)
    assert usage._used == {"api-chat-command", "api-alert-donation", "api-alert"}


def test_a_freeze_on_a_pc_short_of_memory_says_so(tmp_path):
    """hangwatch notes how full the PC's memory was and how fast the app page-faulted:
    the count says `mem-90` / `paging` (a PC swapping, not a bug), nothing below that."""
    f = tmp_path / "crash-x.txt"
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 96%\nPage faults: 5400/s\n")
    assert name(usage._report_event(f)).endswith("/lasted-10-30s/idle/mem-90/paging")
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 84%\nPage faults: 40/s\n")
    assert name(usage._report_event(f)).endswith("/lasted-10-30s/idle/mem-80")
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 55%\nPage faults: 40/s\n")
    assert name(usage._report_event(f)).endswith("/lasted-10-30s/idle")


def test_a_freeze_says_how_much_memory_the_app_itself_used(tmp_path):
    """So a slow leak can be told from a PC other programs filled: plain numbers, whatever
    the PC's own memory was at. A report from before these lines has none of them."""
    f = tmp_path / "crash-x.txt"
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 91%\nPage faults: 5400/s\n"
            "App memory: 412 MB, 95 MB of it in RAM\nApp memory once started: 161 MB\n"
            "App handles: 1234, threads: 21\n")
    a = usage._report_event(f)["attrs"]
    assert {k: a[k] for k in ("app_mb", "app_ram_mb", "app_start_mb", "handles", "threads")} == {
        "app_mb": 412, "app_ram_mb": 95, "app_start_mb": 161, "handles": 1234, "threads": 21}
    _freeze(f, "12 s", 0, "", inner="\nApp handles: 1234, threads: 81, 21 of them Python's\n"
            "Memory left on the PC: 7 MB\n")
    a = usage._report_event(f)["attrs"]
    assert (a["threads"], a["py_threads"], a["left_mb"]) == (81, 21, 7)
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 55%\nApp memory: 180 MB\n")
    a = usage._report_event(f)["attrs"]
    assert a["app_mb"] == 180 and "app_ram_mb" not in a and "app_start_mb" not in a
    _freeze(f, "12 s", 0, "", inner="\nPC memory in use: 91%\n")
    assert not {"app_mb", "app_ram_mb", "handles"} & set(usage._report_event(f)["attrs"])


def test_a_freeze_says_how_long_a_wait_for_pythons_lock_was(tmp_path):
    """Another thread taking the lock again and again, and Windows running the window too
    slowly (its memory on the disk), were both only "idle" at some random line."""
    from soundboard.core.diagnostics import hangwatch
    f = tmp_path / "crash-x.txt"
    _freeze(f, "12 s", 0, "", inner="\n" + hangwatch.LATE_NOTE.format(ms=279.6))
    assert usage._report_event(f)["attrs"]["lock_wait_ms"] == 280
    _freeze(f, "12 s", 0, "", inner="\nWindow CPU: 0%\n")
    assert "lock_wait_ms" not in usage._report_event(f)["attrs"]


def test_a_rare_loading_screen_is_counted_by_its_tier(monkeypatch):
    """Golden, Ice, Galaxy and Rainbow Bun: each has its name in FEATURES (one per key of
    splashacts.RARES), and a launch that showed one notes it; a plain one notes none."""
    from soundboard.ui.bun.brand import splash, splashacts
    assert tuple(splashacts.RARES) == ("rainbow", "galaxy", "ice", "gold")
    assert set(usage.SPLASH_RARES) == set(splashacts.RARES)
    assert {f"splash-{k}" for k in usage.SPLASH_RARES} <= set(usage.FEATURES)
    monkeypatch.setattr(splash, "_show", splashacts.Show(rare="ice"))
    assert splash.rare() == "ice"
    monkeypatch.setattr(splash, "_show", splashacts.Show())
    assert splash.rare() is None


def test_plain_themes_count_as_textures_off():
    """Textured is the default: only a board set to Plain sends `textures-off`."""
    assert "textures-off" not in usage.features_now(Config())
    assert "textures-off" in usage.features_now(Config(theme_texture=False))


def test_an_earned_achievement_is_counted_by_its_id_only(sent):
    usage.achieved("first_blood")
    usage.achieved("made_up_by_a_newer_version")
    assert usage._used == {"ach-first-blood"}
    from soundboard.core.community import achievements
    assert {usage.ach_tag(a.id) for a in achievements.ALL} <= set(usage.FEATURES)


def test_the_daily_count_says_roughly_how_many_achievements(sent):
    cfg = Config()
    assert usage.about(cfg, 1e9)[0]["achievements"] == "0"
    cfg.achievements = {"got": {"first_blood": 1, "critic": 2, "regular": 3}}
    assert usage.about(cfg, 1e9)[0]["achievements"] == "3-5"
    assert [usage.ach_bucket(n) for n in (1, 2, 6, 11, 21, 56)] == [
        "1-2", "1-2", "6-10", "11-20", "21-plus", "21-plus"]


def test_the_daily_count_says_roughly_the_achievement_score(sent):
    cfg = Config()
    assert usage.about(cfg, 1e9)[0]["ach_score"] == "0"
    # common 10 + common 10 + uncommon 25, and an id from a newer version adds nothing
    cfg.achievements = {"got": {"first_blood": 1, "critic": 2, "regular": 3, "new_one": 4}}
    assert usage.about(cfg, 1e9)[0]["ach_score"] == "1-50"
    assert [usage.score_bucket(n) for n in (51, 150, 151, 401, 1001, 2001, 3010)] == [
        "51-150", "51-150", "151-400", "401-1000", "1001-2000", "2001-plus", "2001-plus"]


def test_lite_twitch_and_achievement_pop_ups_count_every_day():
    cfg = Config(lite_mode=True, light_voice="off", twitch_token="t",
                 achievement_popups=True, achievement_sound=True)
    now = set(usage.features_now(cfg))
    assert {"lite-mode", "light-voice-off", "twitch-connected", "achievement-popups",
            "achievement-chime"} <= now <= set(usage.FEATURES)
    assert not {"lite-mode", "light-voice-on", "light-voice-off", "twitch-connected",
                "achievement-popups", "achievement-chime"} & set(usage.features_now(Config()))


def test_the_twitch_channel_only_when_ticked_and_connected(sent):
    cfg = Config(twitch_token="t", twitch_login="some_streamer")
    usage.maybe_send(cfg)   # connected, box not ticked: never the name
    assert not any("twitch-channel" in h["path"] for h in _hits(sent[-1][0], about=True))
    cfg.twitch_share = True
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)
    assert "twitch-channel/some_streamer" in [h["path"] for h in _hits(sent[-1][0])]
    cfg.twitch_token = ""   # disconnected: nothing, ticked or not
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)
    assert not any("twitch-channel" in h["path"] for h in _hits(sent[-1][0], about=True))
    cfg.twitch_token, cfg.twitch_login = "t", "../me@example.com"   # never a stray login
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)
    assert not any("twitch-channel" in h["path"] for h in _hits(sent[-1][0], about=True))


def test_a_long_send_goes_in_parts_the_server_takes(sent):
    events = [usage.event(usage.FEATURE_USED, feature=f"x{i}")
              for i in range(usage.MAX_EVENTS * 2 + 5)]
    assert usage.send(events)
    parts = [json.loads(req.data)["events"] for req, _f in sent]
    assert [len(p) for p in parts] == [usage.MAX_EVENTS, usage.MAX_EVENTS, 5]
    # no run: nothing that places them in one (usageevents.RUN_FIELDS)
    assert [e for p in parts for e in p] == [
        {k: v for k, v in e.items() if k not in usageevents.RUN_FIELDS} for e in events]


@pytest.mark.parametrize("kind", usage.MIC_TESTS)
def test_the_setup_guides_mic_test_is_one_fixed_name(sent, kind):
    """How the guide's mic test went: `used/mic-test-<kind>` and nothing about the mic,
    once a day however often it's tried (the network is blocked: `sent` records it)."""
    cfg = Config(mic_device="Headset Mic (Secret Brand)")
    usage.used(f"mic-test-{kind}")
    usage.used(f"mic-test-{kind}")
    usage.maybe_send(cfg)
    paths = _paths(sent[0][0])
    assert paths.count(f"used/mic-test-{kind}") == 1
    assert "Secret" not in sent[0][0].data.decode("utf-8")
    cfg.stats_sent -= usage.EVERY_S
    usage.maybe_send(cfg)   # the next day: not again unless it happened again
    assert f"used/mic-test-{kind}" not in _paths(sent[1][0])


@pytest.mark.parametrize("why", ["switched off", "source", "dev pc"])
def test_the_mic_test_count_obeys_the_switch(sent, monkeypatch, why):
    if why == "switched off":
        net.configure_features(["usage_stats"])
    elif why == "source":
        monkeypatch.delattr(sys, "frozen")
    else:
        monkeypatch.setenv("ONIONBOARD_NO_STATS", "1")
    cfg = Config()
    usage.used("mic-test-blocked")
    usage.maybe_send(cfg)
    assert usage.at_quit(cfg) is None
    assert sent == [] and cfg.stats_used == []


# -- failed(): what a vague failure count can add ----------------------------------------

def test_a_vague_failure_says_its_type_place_and_number_never_its_words():
    """dl-failed-why-other told nothing: failed() adds the error's type, our own line and
    the number it carried, never the message (a title, a path, a link)."""
    try:
        exec(compile("def f():\n    raise OSError(22, 'D:/private/secret.mp3')\nf()",
                     "D:\\private\\soundboard\\online\\youtube\\ytfetch.py", "exec"), {})
    except OSError as e:
        usage.failed("dl-other", *usage.error_detail(e))
        usage.failed("dl-other", *usage.error_detail(e))   # the same again: once
    assert _names(usage._pending) == [f"failed/{__version__}/dl-other/"
                              "OSError@soundboard/online/youtube/ytfetch.py:2/errno-22"]
    assert "secret" not in str(usage._pending[0]) and "private" not in str(usage._pending[0])


def test_error_detail_reads_the_numbers_an_error_carries():
    import urllib.error
    err = urllib.error.HTTPError("https://example.com/x", 410, "Gone", {}, None)
    assert usage.error_detail(err) == ["HTTPError", "http-410"]
    win = OSError(0, "x")
    win.winerror = 10013   # (what Windows sets)
    assert usage.error_detail(win)[1:] == ["err-10013"]
    win.winerror = 0xC0E90002 - (1 << 32)   # (a policy's block: a negative number)
    assert usage.error_detail(win)[1:] == ["err-3236495362"]
    from soundboard.online.youtube.ytsites import FetchError
    fetch = FetchError("The site refused it.")
    fetch.kind, fetch.raw = "ExtractorError", "ERROR: [youtube] x: HTTP Error 403: Forbidden"
    assert usage.error_detail(fetch) == ["ExtractorError", "http-403"]
    assert usage.error_detail(RuntimeError("[WinError 1450] odd")) == ["RuntimeError",
                                                                      "err-1450"]
    assert usage.error_detail(None) == []


@pytest.mark.parametrize("text, word", [
    ("Read timed out. (read timeout=20)", "read"),
    ("<urlopen error _ssl.c:983: The handshake operation timed out>", "handshake"),
    ("Connection to www.youtube.com timed out. (connect timeout=20)", "connect"),
    ("The connection timed out. Check your internet and try again.", "connect"),
    ("timed out", "other")])
def test_timeout_kind_says_which_wait_ran_out(text, word):
    assert usage.timeout_kind(Exception(text)) == word


def test_a_search_timeout_says_if_it_was_our_own_helper():
    from soundboard.online.youtube.ytsites import FetchError
    e = FetchError("The site took too long to answer. Try again.")
    e.kind = "helper-timeout"
    assert usage.failure_detail("timeout", e) == ["helper"]
    assert usage.failure_detail("private", e) == []   # its word says it already


def test_failed_sends_only_known_counts_and_safe_parts():
    usage.failed("not-a-count", "x")
    usage.failed("addon-other", "")   # nothing known: nothing sent
    usage.failed("addon-other", "live-voice", "has space", "https://example.com",
                 "D:/private/me", "KeyError@C:/Python/Lib/json.py:3", "http-500")
    assert _names(usage._pending) == [f"failed/{__version__}/addon-other/live-voice/http-500"]
    assert set(usage.FAILED) >= {"dl-other", "search-other", "search-timeout",
                                 "ffmpeg-broken", "ffmpeg-get", "mic-code-1", "mic-code",
                                 "addon-other", "audio-dll"}


def test_a_broken_ffmpeg_is_counted_with_why(sent):
    cfg = Config()
    usage.ffmpeg_state(cfg, "broken", "err-193", "scoop")
    assert _names(usage._pending) == [f"failed/{__version__}/ffmpeg-broken/err-193/scoop"]
    assert "ffmpeg-broken" in usage._used and cfg.stats_ffmpeg_failed


def test_the_message_has_real_fields(sent):
    """One send: who and what at the top, then events with a name, a level, a rounded time,
    fields and a count."""
    cfg = Config()
    usage.used("voice-changer")
    usage.used("voice-changer")
    usage.note(usage.event("warned", type="KeyError"))
    usage.maybe_send(cfg)
    body = json.loads(sent[0][0].data)
    assert (body["schema"], body["app"], body["version"]) == (2, "board", __version__)
    assert body["install"] == usage.user_tag(cfg.stats_id) and body["run"] == usage.RUN
    by_name = {e["name"]: e for e in body["events"]}
    assert by_name["daily"]["level"] == "info" and by_name["warned"]["level"] == "warn"
    assert by_name["daily"]["attrs"]["sounds"] == "0"
    assert all(e["t"] % usage.usageevents.TIME_STEP_S == 0 for e in body["events"])
    assert by_name["feature.used"]["attrs"] == {"feature": "voice-changer"}
    assert by_name["feature.used"]["count"] == 2


def test_uses_added_while_a_count_is_on_its_way_stay(sent):
    cfg = Config()
    queued = []
    usage.used("voice-changer")
    usage.maybe_send(cfg, queued.append)
    usage.used("voice-changer")   # meanwhile
    usage.remember(cfg)
    queued[0]()
    assert cfg.stats_used == ["voice-changer"] and cfg.stats_use_counts == {"voice-changer": 1}


def test_an_error_report_says_its_whole_chain_of_our_code(tmp_path):
    f = tmp_path / "crash-x.txt"
    f.write_text(
        "Onion Board crash report\nVersion:  1.9.8\nFatal:    no\n\nTraceback:\n"
        '  File "D:\\Bob\\soundboard\\core\\app.py", line 100, in main\n'
        "    run()\n"
        '  File "D:\\Bob\\engine\\playback\\engine.py", line 1090, in play\n'
        "    x[key]\n"
        "KeyError: 'D:\\Bob\\secret.mp3'\n", encoding="utf-8")
    e = usage._report_event(f, 1234567.0)
    assert e["level"] == "error" and e["t"] == 1234200
    assert e["attrs"] == {"version": "1.9.8", "type": "KeyError",
                          "file": "engine/playback/engine.py", "line": 1090, "func": "play",
                          "stack": ["soundboard/core/app.py:100:main",
                                    "engine/playback/engine.py:1090:play"],
                          "trace": ["soundboard/core/app.py:100:main",
                                    "engine/playback/engine.py:1090:play"],
                          "thread": "MainThread"}
    assert "Bob" not in json.dumps(e) and "secret" not in json.dumps(e)


def test_what_an_older_version_left_waiting_still_goes(sent):
    cfg = Config(stats_sent=1e18, stats_pending=["unclean-exit/2.0.0", 5])
    usage.maybe_send(cfg)
    assert [e["attrs"]["raw"] for e in json.loads(sent[0][0].data)["events"]] == [
        "unclean-exit/2.0.0"]
    assert cfg.stats_pending == [] and cfg.stats_events == []


# ---- counted once per real action, not once per slider step, request or refresh


def _counts(*keys: str) -> dict[str, int]:
    return {k: usage._use_counts.get(k, 0) for k in keys}


def test_used_once_counts_once_a_run(sent, monkeypatch):
    monkeypatch.setattr(usage, "_once", set())
    for _ in range(50):
        usage.used_once("remote-used-api")
    assert _counts("remote-used-api") == {"remote-used-api": 1}


def test_shown_counts_once_each_time_it_comes_up(sent, monkeypatch):
    monkeypatch.setattr(usage, "_showing", set())
    for _ in range(50):   # 50 refreshes while it shows
        usage.shown("voice-no-mic")
    usage.shown("voice-no-mic", False)
    usage.shown("voice-no-mic", False)
    usage.shown("voice-no-mic")   # back again: another time it was shown
    assert _counts("voice-no-mic") == {"voice-no-mic": 2}


def test_a_live_controls_slider_drag_counts_once(qapp, sent):
    from soundboard.features.effects.speedpitch import SpeedPitchButton
    b = SpeedPitchButton("sounds")
    try:
        b._open()
        s = b.pitch.slider
        for i in range(1, 51):   # a 50-step drag
            s.setValue(s.minimum() + i)
        b.set_fx({"bass": 3})
        for v in range(4, 54):   # and one on an effect
            b.set_fx({"bass": v / 10})
        assert _counts("live-changed-sounds", "live-pitch", "live-fx-bass") == {
            "live-changed-sounds": 1, "live-pitch": 1, "live-fx-bass": 1}
        b.pop.close()
        b._open()   # opened again: a new use
        s.setValue(s.value() - 1)
        assert _counts("live-changed-sounds", "live-pitch") == {
            "live-changed-sounds": 2, "live-pitch": 2}
    finally:
        b.pop.close()


def test_the_control_api_counts_once_a_run_not_every_request(qapp, sent, monkeypatch):
    from soundboard.control.api import remote
    monkeypatch.setattr(usage, "_once", set())
    c = remote.RemoteControl(lambda a, p: (200, {}))
    for _ in range(50):   # a Stream Deck asking for its keys and the state
        c._on_request(remote.Job("key_image", {"id": "s0"}))
        c._on_request(remote.Job("state", {}))
    assert _counts("remote-used-api", "remote-stream-deck") == {
        "remote-used-api": 1, "remote-stream-deck": 1}


def test_the_no_mic_strip_counts_once_while_it_shows(panel, sent, monkeypatch):  # noqa: F811
    panel = panel[0]
    monkeypatch.setattr(usage, "_showing", set())
    why = [panel._no_mic_text()]
    monkeypatch.setattr(panel, "problem", lambda: why[0])
    for _ in range(50):   # the status timer, while no mic opens
        panel.poll()
    assert _counts("voice-no-mic") == {"voice-no-mic": 1}
    why[0] = ""           # the mic opened
    panel.poll()
    why[0] = panel._no_mic_text()
    panel.poll()
    panel.poll()          # gone again
    assert _counts("voice-no-mic") == {"voice-no-mic": 2}


def test_the_muted_ring_counts_once_per_long_mute(qapp, sent, monkeypatch):
    from PySide6.QtWidgets import QPushButton, QWidget
    from soundboard.ui.rail import onaircard
    monkeypatch.setattr(usage, "_showing", set())
    now = [1000.0]
    monkeypatch.setattr(onaircard.time, "monotonic", lambda: now[0])
    power, connection = QPushButton(), QPushButton()
    power.setCheckable(True)
    power.setChecked(True)
    host = QWidget()
    host.resize(60, 200)
    out = onaircard.OutputBlock(power, connection)
    out.setParent(host)
    host.show()
    try:
        power.setChecked(False)
        for _ in range(50):   # the clock ticking, the card moving
            now[0] += 61
            out._muted_tick()
            out._follow_ring()
        assert _counts("muted-ring") == {"muted-ring": 1}
        power.setChecked(True)
        power.setChecked(False)
        now[0] += 61
        out._muted_tick()
        assert _counts("muted-ring") == {"muted-ring": 2}
    finally:
        host.close()


def test_the_mic_card_counts_unplugged_once_while_it_says_so(window, sent, monkeypatch):  # noqa: F811
    from engine.mic import directmic as dm
    from engine.playback import engine as eng
    w = window
    monkeypatch.setattr(usage, "_showing", set())
    monkeypatch.setattr(dm, "status", lambda name=None: "ready")
    monkeypatch.setattr(dm, "sound_only", lambda name: "")
    monkeypatch.setattr(eng, "virtual_outputs", lambda: [])
    w.cfg.route, w.cfg.mic_device = "mic", "My mic"
    gone = [True]
    monkeypatch.setattr(w.micctl, "mic_unplugged", lambda: gone[0])
    for _ in range(50):   # every status refresh
        w.micctl._show_mic_status("ready", "ok", False, "")
    assert w.mic_line.text() == "Is your headset plugged in?"
    gone[0] = False
    w.micctl._show_mic_status("ready", "ok", False, "")
    gone[0] = True
    w.micctl._show_mic_status("ready", "ok", False, "")
    assert _counts("mic-unplugged") == {"mic-unplugged": 2}


def test_the_voice_search_counts_once_a_search_not_a_letter(panel, sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "_showing", set())
    s = panel[0].fx.bar.search
    for t in ("r", "ro", "rob", "robo", "robot"):
        s.textEdited.emit(t)
        s.setText(t)
    s.clear()
    s.textEdited.emit("d")
    assert _counts("voice-search") == {"voice-search": 2}


def test_the_waveform_zoom_counts_once_per_sound_not_per_scroll(qapp, sent):
    from soundboard.features.sounds.editor.waveform import Waveform
    wave = Waveform([0.5] * 100, 10.0)
    wave.set_big(True)
    for i in range(50):   # a scroll: one zoom per notch (a touchpad sends many more)
        wave.zoom(1.25 if i % 2 else 0.8)
    assert _counts("edit-wave-zoom") == {"edit-wave-zoom": 1}
    other = Waveform([0.5] * 100, 4.0)   # the next sound edited
    other.set_big(True)
    other.zoom(1.25)
    assert _counts("edit-wave-zoom") == {"edit-wave-zoom": 2}


def test_the_settings_search_counts_once_a_search_not_each_pause(window, sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "_showing", set())
    w = window
    w.setctl.open_settings("audio")
    dlg = w.setctl._settings_dlg
    try:
        before = {k: v for k, v in usage._use_counts.items() if k.startswith("settings-page-")}
        for t in ("h", "ho", "hot", "hotk", "hotke", "hotkey"):   # typing, with pauses
            dlg._apply_search(t)
        assert _counts("settings-search") == {"settings-search": 1}
        # the search moved the page: no page counted as opened
        assert {k: v for k, v in usage._use_counts.items()
                if k.startswith("settings-page-")} == before
        for t in ("hotkeyzq", "hotkeyzqx", "hotkeyzqxw"):
            dlg._apply_search(t)
        assert _counts("settings-search-nothing") == {"settings-search-nothing": 1}
        dlg._apply_search("")   # emptied: the next one is a new search
        dlg._apply_search("mic")
        assert _counts("settings-search") == {"settings-search": 2}
    finally:
        dlg._apply_search("")
        w.setctl.close_settings()


def test_an_import_counts_add_files_once_not_once_a_file(window, sent, monkeypatch):  # noqa: F811
    from soundboard.sounds.library import SoundMeta
    monkeypatch.setattr(usage, "step", lambda *a, **k: None)   # (it sends, and empties the counts)
    imp = window.impctl
    imp._pending_imports = 50
    for i in range(50):   # a folder of 50 sounds dropped on the board
        imp.on_imported(SoundMeta(id=f"many{i}", name=f"n{i}", file="x.wav"), None, "")
    assert _counts("add-files") == {"add-files": 1}
    imp._pending_imports = 1   # the next import
    imp.on_imported(SoundMeta(id="one", name="one", file="x.wav"), None, "")
    assert _counts("add-files") == {"add-files": 2}


def test_needs_ffmpeg_counts_once_a_run_not_once_a_file(sent, monkeypatch):
    from soundboard.sounds.decode import decoding
    monkeypatch.setattr(usage, "_once", set())
    monkeypatch.setattr(decoding, "_ffmpeg", lambda: None)
    for i in range(50):   # every pad and file that needs it, at start and on import
        with pytest.raises(decoding.NeedsFFmpeg):
            with decoding._ffmpeg_source(f"sound{i}.m4a"):
                pass
    assert _counts("needs-ffmpeg") == {"needs-ffmpeg": 1}


def test_an_empty_or_cut_short_report_is_not_a_blank_error(tmp_path):
    """A crash-*.txt with no header (an app ended mid-write, or one read while it was
    written) was counted as error/<the reader's version>, with no type and no place."""
    f = tmp_path / "crash-x.txt"
    for text in ("", "Onion Bo", "\x00\x00\x00"):
        f.write_text(text, encoding="utf-8")
        assert usage._report_event(f) is None


def test_an_error_with_no_traceback_still_says_its_type(tmp_path):
    """An exception that was never raised prints only its last line: its type is read
    from that, never its message."""
    f = tmp_path / "crash-x.txt"
    f.write_text("Onion Board crash report\nVersion:  1.9.8\n\nError\n-----\n"
                 "soundboard.core.diagnostics.errors.BackupError: C private words\n",
                 encoding="utf-8")
    assert name(usage._report_event(f)) == "error/1.9.8/BackupError"


def test_reports_are_written_whole_or_not_at_all(tmp_path, monkeypatch):
    """Saved under another name, then renamed: the usage count never sees a half one,
    and two reports in the same second both stay."""
    monkeypatch.setitem(applog._state, "log_path", tmp_path / "onionboard.log")
    a = applog._save(applog.Report(title="a", text="Onion Board crash report\nA"))
    b = applog._save(applog.Report(title="b", text="Onion Board crash report\nB"))
    assert a and b and a != b
    assert a.read_text(encoding="utf-8").endswith("A")
    assert b.read_text(encoding="utf-8").endswith("B")
    folder = tmp_path / applog.REPORTS_DIR
    assert sorted(p.name for p in folder.iterdir()) == sorted([a.name, b.name])   # no .part


def test_noting_a_freeze_end_never_leaves_an_empty_report(tmp_path, monkeypatch):
    """note_freeze_end rewrote the report in place: an app ended between emptying it and
    putting the old time back left an empty report with a new time (a blank error)."""
    from soundboard.core.diagnostics import applog as al
    monkeypatch.setitem(al._state, "log_path", tmp_path / "onionboard.log")
    path = al.save_freeze(5, '  File "engine\\playback\\engine.py", line 9, in f\n')
    os.utime(path, (1_000_000, 1_000_000))
    real = os.replace

    def ended(*_a):
        raise OSError("ended here")
    monkeypatch.setattr(os, "replace", ended)
    al.note_freeze_end(path, 23.4)                 # cut off before the swap
    assert "froze for" in path.read_text(encoding="utf-8")   # the old one, whole
    assert path.stat().st_mtime == 1_000_000
    monkeypatch.setattr(os, "replace", real)


def test_a_start_that_died_is_never_a_blank_startup_failed(monkeypatch):
    """Nothing but the breadcrumb to go on: how far it got, its Python error, or at least
    no-trace (a breadcrumb from a version that didn't write these down)."""
    from soundboard.core.diagnostics import exitwatch
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    assert name(usage.startup_failed("/x", "2.9.9", 42, why="stage-window")) == (
        "startup-failed/2.9.9/stage-window")
    assert name(usage.startup_failed("/x", "2.9.9", 42)) == "startup-failed/2.9.9/no-trace"
    # a Python error is the answer, before Windows' log is even asked
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: 1 / 0)
    assert name(usage.startup_failed("/x", "2.9.9", 42,
                                     why="AttributeError@soundboard/core/app.py:650")) == (
        "startup-failed/2.9.9/AttributeError@soundboard/core/app.py:650")


def test_startup_failed_uses_qt_fatal_stall_and_prev_log(monkeypatch, tmp_path):
    """When starting.txt only has a stage (e.g. stage-window or stage-boot),
    startup_failed surfaces qt-fatal, startup-stall.txt, or a traceback in the
    previous run's log in the existing `<word>@soundboard/x.py:N` shape."""
    from soundboard.core.diagnostics import applog, exitwatch
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)

    # 1. qt-fatal recorded in last_run state
    qt_state = {"qt_fatal": {
        "message": "QThread: Destroyed while thread is still running",
        "category": "default",
        "thread": "MainThread",
        "frames": ["soundboard/core/app.py:751:main",
                   "soundboard/ui/window/mainwindow.py:120:__init__"],
    }}
    ev = usage.startup_failed(tmp_path, "2.10.0", 42, why="stage-window", state=qt_state)
    assert name(ev) == "startup-failed/2.10.0/qt-fatal@soundboard/ui/window/mainwindow.py:120"
    assert ev["attrs"]["qt_where"] == "soundboard/ui/window/mainwindow.py:120"

    # 2. startup-stall.txt from a hung/killed startup
    stall = (
        "Thread 0x1 (MainThread):\n"
        '  File "C:\\app\\_internal\\soundboard\\ui\\window\\mainwindow.py",'
        " line 245, in __init__\n"
    )
    assert name(usage.startup_failed(tmp_path, "2.10.0", 42, why="stage-window",
                                     stall=stall)) == (
        "startup-failed/2.10.0/stalled@soundboard/ui/window/mainwindow.py:245")

    # 3. Traceback in the previous run's onionboard.log (before this run's starting line)
    (tmp_path / applog.LOG_NAME).write_text(
        "2026-11-25 10:00:00 INFO Onion Board 2.10.0 starting\n"
        "Traceback (most recent call last):\n"
        '  File "C:\\app\\_internal\\soundboard\\core\\app.py", line 680, in main\n'
        '  File "C:\\app\\_internal\\soundboard\\core\\startup\\earlystart.py", line 64, in show\n'
        "OSError: secret user path\n"
        "2026-11-25 10:01:00 INFO Onion Board 2.10.0 starting\n",
        encoding="utf-8",
    )
    assert name(usage.startup_failed(tmp_path, "2.10.0", 42, why="stage-boot")) == (
        "startup-failed/2.10.0/OSError@soundboard/core/startup/earlystart.py:64")



def test_a_failed_downloads_site_is_its_own_field_only_from_the_fixed_list():
    assert usage._detail_fields(["ExtractorError", "site-soundcloud"]) == {"site": "soundcloud"}
    assert usage._detail_fields(["site-evil.example"]) == {}
