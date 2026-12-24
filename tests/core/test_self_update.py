"""The update card in the real MainWindow (offscreen): found → Update now → downloaded
→ Restart to update → installer started and the app quits; and the note on the next
start. No network and no installer run: updates.download / start_install are faked."""
import pytest

from conftest import process_events
from PySide6.QtWidgets import QPushButton

from soundboard.ui.kit.dialogs import modalframe
from soundboard.ui.kit import toast
from soundboard import __version__
from soundboard.core.upkeep import updates
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen


@pytest.fixture
def window(main_window):  # noqa: F811
    return main_window


@pytest.fixture
def boxes(monkeypatch):
    """Answer every update box (a modalframe.ModalDialog) with the button named in `boxes.answers`
    (title -> button text); `boxes.shown` lists (title, [button texts])."""
    class Boxes:
        answers: dict[str, str] = {}
        shown: list[tuple[str, list[str]]] = []
    b = Boxes()
    b.answers, b.shown = {}, []

    def exec_(box):
        made = [x for x in box.frame.findChildren(QPushButton) if x is not box.frame.close_btn]
        texts = [x.text() for x in made]
        b.shown.append((box.windowTitle(), texts))
        want = b.answers.get(box.windowTitle())
        if want in texts:
            made[texts.index(want)].click()
        return 0
    monkeypatch.setattr(modalframe.ModalDialog, "exec", exec_)
    monkeypatch.setattr(modalframe, "_opened", lambda dlg: None)   # (answered in exec)
    return b


def _rel():
    return updates.Release("99.0.0", "https://github.com/x", "Fixes.",
                           updates.DOWNLOADS + "v99.0.0/OnionBoardSetup.exe", "a" * 64, 10)


def test_update_now_downloads_then_restarts_into_the_installer(window, boxes, qapp,
                                                               monkeypatch, tmp_path):
    setup = tmp_path / "OnionBoardSetup-99.0.0.exe"
    setup.write_bytes(b"MZ")

    def download(rel, progress, cancelled):
        progress(5, 10)
        return setup
    started, quit_ = [], []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", download)
    monkeypatch.setattr(updates, "start_install",
                        lambda path, sha256, version, hidden=False: started.append(path))
    monkeypatch.setattr(window, "quit_app", lambda: quit_.append(1))
    boxes.answers = {"Update available": "Update now", "Install the update": "Restart now"}

    window.updctl._on_update(_rel(), "", True)    # "Check now" found it: the dialog opens
    assert boxes.shown[0][0] == "Update available" and "Release page" in boxes.shown[0][1]
    assert process_events(qapp, lambda: quit_)
    assert started == [setup] and quit_ == [1]
    assert window.btn_update.accessibleName() == "Restart to update"
    assert window.cfg.update_pending == "99.0.0"


def _launch_check(window, qapp, monkeypatch, rel):
    """The check as the app starts (check_updates(launch=True)) finding `rel`."""
    from soundboard.addons import watchaddon
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: rel)
    monkeypatch.setattr(watchaddon, "check_update", lambda: None)
    window.updctl.check_updates(launch=True)
    assert process_events(qapp, lambda: window.updctl.release is not None)


@pytest.fixture
def installer(window, monkeypatch, tmp_path):
    """A faked download and installer: `installer.started` lists the installers run,
    `installer.got` the downloads."""
    setup = tmp_path / "OnionBoardSetup-99.0.0.exe"
    setup.write_bytes(b"MZ")

    class Fake:
        started: list = []
        got: list = []
    f = Fake()
    f.started, f.got = [], []
    f.setup = setup
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", lambda rel, p, c: f.got.append(rel) or setup)
    monkeypatch.setattr(updates, "start_install",
                        lambda path, sha256, version, hidden=False: f.started.append(path))
    monkeypatch.setattr(window, "quit_app", lambda: None)
    window.show()
    return f


def test_found_as_the_app_starts_it_installs_itself(window, boxes, qapp, monkeypatch,
                                                   installer):
    _launch_check(window, qapp, monkeypatch, _rel())
    assert process_events(qapp, lambda: installer.started)
    assert boxes.shown == []                     # no question: it just restarts into it
    assert "downloading it now" in toast.shown(window)[-1].text()
    assert window.cfg.update_pending == "99.0.0"


@pytest.fixture
def in_tray(window, installer, monkeypatch):
    """Started with Windows: the tray icon only. `in_tray.started` lists (installer,
    hidden), `in_tray.said` the tray's messages; `in_tray.talking` is a call going on."""
    from types import SimpleNamespace
    from engine.capture import appaudio
    from soundboard.ui.window import updatecontrol
    f = SimpleNamespace(started=[], said=[], talking=False)
    monkeypatch.setattr(updates, "start_install", lambda path, sha256, version, hidden=False:
                        f.started.append((path, hidden)))
    monkeypatch.setattr(window, "tray", SimpleNamespace(
        showMessage=lambda title, text, *a: f.said.append(text), isVisible=lambda: True,
        hide=lambda: None))
    monkeypatch.setattr(appaudio, "someone_talking", lambda: f.talking)
    monkeypatch.setattr(updatecontrol, "QUIET_MS", 20)
    window.hide()
    return f


def test_started_into_the_tray_it_installs_itself_and_goes_back_there(
        window, boxes, qapp, monkeypatch, installer, in_tray):
    """It downloaded at every start with Windows, then waited for a click in a window
    nobody opened: those people stayed on their old version for weeks."""
    _launch_check(window, qapp, monkeypatch, _rel())
    assert process_events(qapp, lambda: in_tray.started)
    assert in_tray.started == [(installer.setup, True)] and boxes.shown == []
    assert window.cfg.update_pending == "99.0.0"
    assert not any("ready to install" in t for t in in_tray.said)


@pytest.mark.parametrize("busy", ["game", "sound", "call"])
def test_in_the_tray_it_waits_for_a_quiet_moment(window, boxes, qapp, monkeypatch, installer,
                                                 in_tray, busy):
    from soundboard.core import tips
    from soundboard.ui.window import updatecontrol
    monkeypatch.setattr(updatecontrol, "QUIET_TELL", 3)
    on = [True]
    monkeypatch.setattr(tips, "fullscreen_in_front", lambda: busy == "game" and on[0])
    monkeypatch.setattr(window.engine, "playing",
                        lambda: {"x": (0.5, False)} if busy == "sound" and on[0] else {})
    in_tray.talking = busy == "call"
    _launch_check(window, qapp, monkeypatch, _rel())
    assert process_events(qapp, lambda: window.updctl._quiet_tries >= 5)
    assert in_tray.started == []
    assert sum("ready to install" in t for t in in_tray.said) == 1   # said once
    on[0] = in_tray.talking = False
    assert process_events(qapp, lambda: in_tray.started)
    assert in_tray.started == [(installer.setup, True)] and boxes.shown == []


def test_the_window_opened_meanwhile_leaves_it_to_the_card(window, boxes, qapp, monkeypatch,
                                                           installer, in_tray):
    in_tray.talking = True
    _launch_check(window, qapp, monkeypatch, _rel())
    assert process_events(qapp, lambda: window.updctl._quiet_tries >= 1)
    window.show()
    in_tray.talking = False
    process_events(qapp, lambda: False, timeout=0.3)
    assert in_tray.started == [] and boxes.shown == []
    assert window.btn_update.accessibleName() == "Restart to update"


def test_an_install_that_didnt_finish_waits_an_hour_then_tries_by_itself(
        window, boxes, qapp, monkeypatch, installer):
    """It used to wait for a click for good, so one bad moment left people behind."""
    ctl = window.updctl
    window.cfg.update_pending = "99.0.0"         # the start right after it
    assert ctl._can_auto(_rel()) is False
    window.cfg.update_pending = ""
    ctl._remember_failure("99.0.0", "restart", "files-in-use")
    assert ctl._can_auto(_rel()) is False        # no loop of closing and opening
    tries, again = window.cfg.update_failures["99.0.0"]
    window.cfg.update_failures["99.0.0"] = [tries, again - 3601]
    assert ctl._can_auto(_rel()) is True


def test_a_version_that_just_failed_waits_for_a_click(window, boxes, qapp, monkeypatch,
                                                     installer):
    window.updctl._remember_failure("99.0.0", "restart", "files-in-use")
    _launch_check(window, qapp, monkeypatch, _rel())
    process_events(qapp, lambda: False, timeout=0.3)
    assert installer.got == [] and installer.started == []
    assert window.btn_update.accessibleName() == "Update to 99.0.0"


def test_unticked_or_found_later_it_only_offers(window, boxes, qapp, monkeypatch, installer):
    window.cfg.update_auto = False
    _launch_check(window, qapp, monkeypatch, _rel())
    window.cfg.update_auto = True
    window.updctl.release = None
    window.updctl._on_update(_rel(), "", False)  # the hourly check: the card only
    process_events(qapp, lambda: False, timeout=0.3)
    assert installer.got == [] and installer.started == []


def test_found_behind_the_loading_screen_it_installs_before_the_window(
        window, boxes, qapp, monkeypatch, installer):
    from soundboard.ui.bun.brand import splash
    said = []
    monkeypatch.setattr(splash, "set_status", lambda text="", progress=None:
                        said.append((text, progress)))
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: _rel())

    def download(rel, progress, cancelled):
        progress(5, 10)
        return installer.setup
    monkeypatch.setattr(updates, "download", download)
    assert window.updctl.update_at_start() is True
    assert installer.started == [installer.setup] and boxes.shown == []
    # (no "Checking…" when GitHub's answer was already in: check_early)
    assert said[0] in (("Checking for updates…", None), ("Updating to 99.0.0…", 0.0))
    assert ("Updating to 99.0.0… 50%", 0.5) in said
    assert said[-1] == ("Installing Onion Board 99.0.0…", 1.0)
    assert window.cfg.update_pending == "99.0.0"


def _closing_marks(monkeypatch):
    """exitwatch's "an installer closes the app" mark, as calls: "closing" / "staying"."""
    from soundboard.core.diagnostics import exitwatch
    marks = []
    monkeypatch.setattr(exitwatch, "closed_by_windows", lambda: marks.append("closing"))
    monkeypatch.setattr(exitwatch, "staying", lambda: marks.append("staying"), raising=False)
    return marks


def test_a_slow_installer_start_never_freezes_the_window(window, boxes, qapp, monkeypatch,
                                                        installer):
    """Windows checking the downloaded installer held start_install for good: the window
    froze until it was ended, and that was counted as a freeze and an unclean exit."""
    import threading
    import time
    marks = _closing_marks(monkeypatch)
    held, quit_ = threading.Event(), []
    seen = []

    def slow(path, sha256, version, hidden=False):
        seen.append(list(marks))   # what exitwatch was told before it started
        held.wait(3)
    monkeypatch.setattr(updates, "start_install", slow)
    monkeypatch.setattr(window, "quit_app", lambda: quit_.append(1))
    t0 = time.monotonic()
    window.updctl._start_install(_rel(), installer.setup)
    assert time.monotonic() - t0 < 1.0          # back at once: the window keeps going
    window.updctl._start_install(_rel(), installer.setup)   # a second click: nothing more
    assert process_events(qapp, lambda: seen)
    assert seen == [["closing"]] and quit_ == []
    held.set()
    assert process_events(qapp, lambda: quit_)
    assert quit_ == [1] and marks == ["closing"]


def test_a_held_up_thread_start_never_freezes_the_window(window, boxes, qapp, monkeypatch,
                                                         installer):
    """2.7.1: the window froze 10-30 s in Thread.start (it waits, with no limit, for the
    new thread to run) as the update check began, with the whole app held up. The check,
    the download and the installer start hand their work over and go on at once."""
    import threading
    import time
    orig = threading.Thread.start
    asked = []

    def held(self):
        if self.name.startswith("update"):
            asked.append(self.name)
            time.sleep(3)
        orig(self)
    monkeypatch.setattr(threading.Thread, "start", held)
    gate = threading.Event()
    monkeypatch.setattr(updates, "check", lambda *a, **k: gate.wait(5) and None)
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", lambda rel, p, c: gate.wait(5) and None)
    monkeypatch.setattr(updates, "start_install",
                        lambda path, sha256, version, hidden=False: gate.wait(5))
    monkeypatch.setattr(window, "quit_app", lambda: None)
    t0 = time.monotonic()
    window.updctl.release = _rel()
    window.updctl.check_updates(force=True)
    window.updctl.download_update()
    window.updctl._start_install(_rel(), installer.setup)
    assert time.monotonic() - t0 < 1.0 and asked == []
    gate.set()
    assert process_events(qapp, lambda: not window.updctl._installing)


def test_an_installer_that_wont_start_says_so_and_stays(window, boxes, qapp, monkeypatch,
                                                       installer):
    marks = _closing_marks(monkeypatch)
    quit_ = []

    def fail(path, sha256, version, hidden=False):
        raise OSError("blocked")
    monkeypatch.setattr(updates, "start_install", fail)
    monkeypatch.setattr(window, "quit_app", lambda: quit_.append(1))
    window.updctl._start_install(_rel(), installer.setup)
    assert process_events(qapp, lambda: window.updctl._update_err)
    assert window.updctl._update_err and quit_ == []
    assert marks == ["closing", "staying"] and window.cfg.update_pending == ""
    window.updctl._start_install(_rel(), installer.setup)   # clicked again: it tries again
    assert process_events(qapp, lambda: window.updctl._update_fails == 2)


def test_behind_the_loading_screen_the_mark_comes_first(window, boxes, qapp, monkeypatch,
                                                         installer):
    marks = _closing_marks(monkeypatch)
    seen = []
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: _rel())
    monkeypatch.setattr(updates, "start_install",
                        lambda path, sha256, version, hidden=False: seen.append(list(marks)))
    assert window.updctl.update_at_start() is True
    assert seen == [["closing"]]


def test_nothing_new_or_slow_the_app_opens_as_usual(window, qapp, monkeypatch, installer):
    import threading
    from soundboard.ui.bun.brand import splash
    from soundboard.ui.window import updatecontrol
    said = []
    monkeypatch.setattr(splash, "set_status", lambda text="", progress=None:
                        said.append(text))
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: None)
    assert window.updctl.update_at_start() is False and said[-1] == ""
    assert window.updctl.start_checked   # (the check after the window is up skips)
    hold = threading.Event()
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: hold.wait(5))
    monkeypatch.setattr(updatecontrol, "START_CHECK_S", 0.2)
    window.updctl.start_checked = False
    assert window.updctl.update_at_start() is False and not window.updctl.start_checked
    hold.set()
    assert installer.started == []


def test_the_start_asks_github_while_the_window_is_built(window, qapp, monkeypatch,
                                                       installer):
    """check_early (MainWindow.__init__) asks GitHub before the window is built, so the
    loading screen doesn't wait for the answer afterwards: update_at_start uses it, with
    no second question and no "Checking for updates…"."""
    import threading
    from soundboard.ui.bun.brand import splash
    said, asked = [], []
    answered = threading.Event()

    def check(cfg, force=False, launch=False):
        asked.append(launch)
        answered.set()
    monkeypatch.setattr(splash, "set_status", lambda text="", progress=None: said.append(text))
    monkeypatch.setattr(updates, "check", check)
    window.updctl.check_early()
    assert answered.wait(5)   # (meanwhile: the window is built)
    assert process_events(qapp, lambda: window.updctl._early_done.is_set())
    assert window.updctl.update_at_start() is False and window.updctl.start_checked
    assert asked == [True] and "Checking for updates…" not in said


def test_a_slow_github_waits_from_when_it_was_asked(window, qapp, monkeypatch, installer):
    """GitHub hasn't answered: the loading screen gives up START_CHECK_S after check_early
    asked, not START_CHECK_S after the window was built (the build's time counts)."""
    import threading
    import time
    from soundboard.ui.window import updatecontrol
    hold = threading.Event()
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: hold.wait(5))
    monkeypatch.setattr(updatecontrol, "START_CHECK_S", 0.5)
    window.updctl.check_early()
    time.sleep(0.4)   # building the window
    t0 = time.monotonic()
    assert window.updctl.update_at_start() is False and not window.updctl.start_checked
    assert time.monotonic() - t0 < 0.4
    hold.set()


def test_into_the_tray_the_start_doesnt_ask_early(window, monkeypatch, installer):
    import sys
    from soundboard.core.startup.autostart import TRAY_ARG
    asked = []
    monkeypatch.setattr(updates, "check", lambda *a, **k: asked.append(1))
    monkeypatch.setattr(sys, "argv", [*sys.argv, TRAY_ARG])
    window.updctl.check_early()
    assert window.updctl._early is None and asked == []


def test_a_failed_download_at_start_opens_the_app_with_the_card(window, qapp, monkeypatch,
                                                                installer):
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: _rel())

    def fail(rel, progress, cancelled):
        raise updates.UpdateError("nope")
    monkeypatch.setattr(updates, "download", fail)
    assert window.updctl.update_at_start() is False
    assert process_events(qapp, lambda: window.updctl.release is not None)
    assert installer.started == [] and window.btn_update.isVisible()


def _slow_start(window, monkeypatch, second):
    """The loading screen's download is too slow; `second` is the one behind the window."""
    import time
    from soundboard.ui.window import updatecontrol
    calls = []

    def download(rel, progress, cancelled):
        calls.append(cancelled)
        if len(calls) > 1:
            return second(progress)
        progress(4, 10)
        end = time.monotonic() + 5
        while not cancelled() and time.monotonic() < end:
            time.sleep(0.01)
        raise updates.UpdateError("cancelled", "cancelled")
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: _rel())
    monkeypatch.setattr(updates, "download", download)
    monkeypatch.setattr(updatecontrol, "START_DOWNLOAD_S", 0.2)
    t0 = time.monotonic()
    assert window.updctl.update_at_start() is False   # the app opens
    assert time.monotonic() - t0 < 3
    return calls


def test_a_slow_download_at_start_opens_the_app_and_installs_next_time(
        window, boxes, qapp, monkeypatch, installer):
    """Someone sat 6 minutes on the loading screen. It carries on behind the window, the
    app never restarts by itself then, and the next start installs what came."""
    import threading
    go = threading.Event()
    monkeypatch.setattr(updates, "cleanup_later", lambda: None)
    calls = _slow_start(window, monkeypatch, lambda p: go.wait(5) and installer.setup)
    ctl = window.updctl
    assert window.btn_update.state == "downloading" and window.btn_update.pct == 40
    ctl.after_update()
    assert "carries on in the background" in toast.shown(window)[-1].text()
    go.set()
    assert process_events(qapp, lambda: ctl._update_file is not None)
    process_events(qapp, lambda: False, timeout=0.2)
    assert len(calls) == 2 and installer.started == [] and boxes.shown == []
    assert window.btn_update.accessibleName() == "Restart to update"
    assert window.cfg.update_failures == {}
    monkeypatch.setattr(updates, "download", lambda rel, p, c: installer.setup)
    assert ctl.update_at_start() is True and installer.started == [installer.setup]


def test_a_slow_download_that_then_fails_only_says_so_on_the_card(
        window, boxes, qapp, monkeypatch, installer):
    def drop(progress):
        raise updates.UpdateError("dropped", "incomplete-download")
    told = []
    monkeypatch.setattr(window, "tell", lambda *a, **k: told.append(a))
    _slow_start(window, monkeypatch, drop)
    assert process_events(qapp, lambda: window.btn_update.state == "failed")
    assert told == [] and boxes.shown == [] and installer.started == []


def test_unticked_nothing_is_asked_at_start(window, monkeypatch, installer):
    asked = []
    monkeypatch.setattr(updates, "check", lambda *a, **k: asked.append(1))
    window.cfg.update_auto = False
    assert window.updctl.update_at_start() is False and asked == []


def test_the_loading_screen_says_updated_after_an_update():
    from soundboard.ui.bun.brand import splash
    splash._updated(__version__)
    assert splash._status == f"Updated to {__version__}"
    splash.set_status()
    splash._updated("0.0.1")   # (an update that didn't land: Starting…)
    assert splash._status == ""


def test_a_sound_playing_asks_first(window, boxes, qapp, monkeypatch, installer):
    monkeypatch.setattr(window.engine, "playing", lambda: {"x": (0.5, False)})
    boxes.answers = {"Install the update": "Later"}
    _launch_check(window, qapp, monkeypatch, _rel())
    assert process_events(qapp, lambda: boxes.shown)
    assert boxes.shown[0][0] == "Install the update" and installer.started == []


def test_later_keeps_the_download_for_the_pill(window, boxes, qapp, monkeypatch, tmp_path):
    setup = tmp_path / "OnionBoardSetup-99.0.0.exe"
    setup.write_bytes(b"MZ")
    started = []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", lambda rel, p, c: setup)
    monkeypatch.setattr(updates, "start_install",
                        lambda path, sha256, version, hidden=False: started.append(path))
    monkeypatch.setattr(window, "quit_app", lambda: None)
    boxes.answers = {"Update available": "Update now", "Install the update": "Later"}
    window.updctl._on_update(_rel(), "", True)
    assert process_events(qapp, lambda: window.updctl._update_file is not None)
    assert started == [] and window.cfg.update_pending == ""
    boxes.answers["Install the update"] = "Restart now"
    window.btn_update.click()              # the pill: straight to the restart question
    assert process_events(qapp, lambda: started)   # (on its own thread)
    assert started == [setup] and window.cfg.update_pending == "99.0.0"


def test_a_failed_download_says_so_and_tries_again(window, boxes, qapp, monkeypatch):
    calls = []

    def download(rel, progress, cancelled):
        calls.append(1)
        progress(50 * 1024 * 1024, 180 * 1024 * 1024)
        raise updates.UpdateError("the downloaded file isn't the one GitHub lists")
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", download)
    boxes.answers = {"Update available": "Update now"}
    window.updctl._on_update(_rel(), "", True)
    assert process_events(qapp, lambda: not window.updctl._downloading)
    t = toast.shown(window)[-1]
    assert "Couldn't update" in t.text() and t.card.action.text() == "Open the download page"
    card = window.btn_update
    # never stuck at a percent: the warn state, the reason in its tip
    assert card.state == "failed" and card.pct is None
    assert card.accessibleName() == "Couldn't update" and card.hint == "Click to try again"
    assert "isn't the one GitHub lists" in card.toolTip()
    assert window.updctl._update_file is None
    assert card.copy.isHidden()                      # one failure: no Copy error yet
    card.click()                                     # "Click to try again"
    assert process_events(qapp, lambda: len(calls) == 2 and not window.updctl._downloading)
    assert card.state == "failed" and not card.copy.isHidden()   # twice: Copy error
    card.copy.click()
    report = qapp.clipboard().text()
    assert "isn't the one GitHub lists" in report and _rel().asset_url in report
    assert "try 2" in report and "Traceback" in report


def test_progress_fills_the_card_the_banner_and_settings(window, boxes, qapp):
    rel = _rel()
    rel.urgent = "sounds cut out after an hour"
    window.updctl._on_update(rel, "", False)
    window.updctl._downloading = True                       # (as download_update sets it)
    mb = 1024 * 1024
    window.updctl._on_update_progress(76 * mb, 180 * mb)
    card = window.btn_update
    assert card.state == "downloading" and card.pct == 42
    assert card.title == "Downloading 42%" and card.hint == "76 of 180 MB"
    assert window.urgent_prog.isVisibleTo(window.urgent_bar) and window.urgent_prog.value() == 42
    assert "76 of 180 MB" in window.urgent_sub.text() and window.urgent_btn.text() == "Cancel"
    assert window.updctl.update_status() == "Downloading 42% · 76 of 180 MB"
    window.updctl._on_update_progress(180 * mb, 180 * mb)
    assert card.pct == 100 and window.urgent_prog.value() == 100
    window.updctl._downloading = False


def test_cancel_stops_the_download(window, boxes, qapp, monkeypatch):
    import time
    started = []

    def download(rel, progress, cancelled):
        progress(1, 10)
        started.append(1)
        end = time.monotonic() + 5
        while not cancelled() and time.monotonic() < end:
            time.sleep(0.01)
        raise updates.UpdateError("cancelled")
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", download)
    window.updctl._on_update(_rel(), "", False)
    window.updctl.download_update()
    assert process_events(qapp, lambda: started)
    boxes.answers = {"Downloading the update": "Cancel download"}
    window.btn_update.click()                        # what's going on, and Cancel
    assert boxes.shown[-1][0] == "Downloading the update"
    assert process_events(qapp, lambda: not window.updctl._downloading)
    card = window.btn_update
    assert card.state == "available" and card.accessibleName() == "Update to 99.0.0"
    assert not any("Couldn't update" in t.text() for t in toast.shown(window))
    assert window.updctl._update_err == "" and window.updctl._update_fails == 0


def test_shut_the_update_is_one_rail_button(window, boxes):
    from soundboard.ui.rail import sidebar
    window.resize(1180, 720)
    window.show()
    window.updctl._on_update(_rel(), "", False)
    window.rail.set_open(False)
    card = window.btn_update
    assert not card.isHidden() and not card.is_card()
    assert card.width() == sidebar.BUTTON_W and "Update to 99.0.0" in card.toolTip()
    window.rail.set_open(True)
    assert card.is_card() and card.width() == window.rail.output.width()


def test_from_source_it_only_opens_the_page(window, boxes, monkeypatch):
    monkeypatch.setattr(updates, "can_install", lambda: False)
    window.updctl._on_update(_rel(), "", True)
    assert "Open the download page" in boxes.shown[0][1]
    assert "Update now" not in boxes.shown[0][1]


def test_next_start_says_whether_the_update_worked(window, boxes):
    window.cfg.setup_done = True
    window.cfg.whats_new_seen = __version__   # What's new seen: the plain note
    window.show()
    window.cfg.update_pending = __version__
    window.updctl.after_update()
    t = toast.shown(window)[-1]
    assert "up to date" in t.text() and t.card.action.text() == "What's new"
    assert window.cfg.update_pending == ""
    window.cfg.update_pending = "99.0.0"
    window.updctl.after_update()
    assert boxes.shown[-1][0] == "The update didn't finish" and window.cfg.update_pending == ""
    n = len(boxes.shown)
    window.updctl.after_update()                  # nothing pending: nothing to say
    assert len(boxes.shown) == n



def test_a_slow_installer_delete_never_holds_up_the_start(window, monkeypatch):
    """A virus scanner can hold the old installer for 10-30 s while it's deleted:
    the window must not wait for that."""
    import threading
    import time
    from pathlib import Path
    updates.UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    setup = updates.UPDATES_DIR / "OnionBoardSetup-1.0.0.exe"
    setup.write_bytes(b"x")
    release, real_unlink = threading.Event(), Path.unlink

    def slow_unlink(self, *a, **k):
        release.wait(5)
        real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", slow_unlink)
    t0 = time.monotonic()
    window.updctl.after_update()
    assert time.monotonic() - t0 < 2
    release.set()
    for th in threading.enumerate():
        if th.name == "update-cleanup":
            th.join(5)
    assert not setup.exists()

# --------------------------------------------------------------------------- urgent fixes

def _urgent():
    rel = _rel()
    rel.urgent = "sounds cut out after an hour"
    return rel


def test_a_normal_update_has_no_banner(window, boxes):
    window.updctl._on_update(_rel(), "", False)
    assert window.urgent_bar.isHidden() and not window.btn_update.isHidden()


def test_an_urgent_fix_gets_a_banner_and_no_skip(window, boxes, qapp, monkeypatch, tmp_path):
    setup = tmp_path / "OnionBoardSetup-99.0.0.exe"
    setup.write_bytes(b"MZ")
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(updates, "download", lambda rel, p, c: setup)
    monkeypatch.setattr(window, "quit_app", lambda: None)
    window.updctl._on_update(_urgent(), "", False)          # the timed check found it
    assert not window.urgent_bar.isHidden()
    assert "sounds cut out after an hour" in window.urgent_lbl.text()
    assert window.urgent_btn.text() == "Update now"

    window.btn_update.click()                        # the pill's dialog: no Skip
    title, buttons = boxes.shown[-1]
    assert title == "Important fix available" and "Skip this version" not in buttons

    boxes.answers = {"Install the update": "Later"}
    window.urgent_btn.click()                        # the banner's Update now
    assert process_events(qapp, lambda: window.updctl._update_file is not None)
    assert not window.urgent_bar.isHidden()
    assert window.urgent_btn.text() == "Restart to update"


def test_hiding_the_banner_lasts_until_the_next_start(window, boxes):
    window.updctl._on_update(_urgent(), "", False)
    window.urgent_bar.close_btn.click()
    assert window.urgent_bar.isHidden()
    window.updctl._on_update(_urgent(), "", False)          # found again 6 hours later
    assert window.urgent_bar.isHidden()
    assert not window.btn_update.isHidden()          # the pill stays


def test_an_urgent_onion_watch_fix_gets_the_banner_on_its_tab_only(window, monkeypatch):
    from soundboard.addons import watchaddon
    calls = []
    monkeypatch.setattr(window.triggers, "offer_update", lambda o: calls.append(o))
    window.tabs.setCurrentIndex(0)                   # the Sounds tab
    window.updctl._on_watch_update(watchaddon.Offer("9.9.9", notes="Fixes."))
    assert window.urgent_bar.isHidden() and len(calls) == 1   # a normal one: the tab only
    window.updctl._on_watch_update(watchaddon.Offer("9.9.9", urgent="triggers stop firing"))
    assert window.urgent_bar.isHidden() and len(calls) == 2   # not on the Sounds tab
    window.tabs.setCurrentWidget(window.triggers)
    assert not window.urgent_bar.isHidden()
    assert "Onion Watch 9.9.9" in window.urgent_lbl.text()
    assert window.urgent_btn.text() == "Update Onion Watch"
    window.tabs.setCurrentIndex(0)                   # and gone again off it
    assert window.urgent_bar.isHidden()
    window.tabs.setCurrentWidget(window.triggers)
    window.urgent_btn.click()                        # updates there, banner gone
    assert window.tabs.currentWidget() is window.triggers
    assert window.urgent_bar.isHidden()


def test_the_start_check_lets_newer_add_ons_install_themselves(window, qapp, monkeypatch):
    from soundboard.addons import autoupdate, watchaddon
    from soundboard.online.network import net
    calls = []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(net, "allowed", lambda feature: True)
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: None)
    monkeypatch.setattr(watchaddon, "check_update", lambda: watchaddon.Offer("9.9.9"))
    monkeypatch.setattr(autoupdate, "check", lambda: calls.append("check") or autoupdate.Found(
        ai=autoupdate.aiaddon.Offer("9.9.9")))
    tab = window.triggers
    monkeypatch.setattr(tab, "auto_update", lambda o: calls.append(("watch", o.version)))
    monkeypatch.setattr(tab, "offer_update", lambda o: calls.append(("offer", o.version)))
    monkeypatch.setattr(window.voice.ai, "auto_update", lambda: calls.append("ai") or True)
    window.updctl.check_updates(launch=True)
    assert process_events(qapp, lambda: ("watch", "9.9.9") in calls and "ai" in calls)
    assert ("offer", "9.9.9") not in calls

    calls.clear()                          # unticked: only offered, as before
    window.cfg.update_auto = False
    window.updctl.check_updates(launch=True)
    assert process_events(qapp, lambda: ("offer", "9.9.9") in calls)
    assert "check" not in calls and ("watch", "9.9.9") not in calls


def test_answered_behind_the_loading_screen_the_add_ons_are_still_asked(window, qapp,
                                                                      monkeypatch):
    """GitHub answered update_at_start in time (nothing new for the app): the check
    once the window is up skips the app's own but still lets newer add-ons install."""
    from soundboard.addons import autoupdate, watchaddon
    from soundboard.online.network import net
    calls = []
    monkeypatch.setattr(updates, "can_install", lambda: True)
    monkeypatch.setattr(net, "allowed", lambda feature: True)
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False:
                        calls.append("app") or None)
    monkeypatch.setattr(watchaddon, "check_update", lambda: watchaddon.Offer("9.9.9"))
    monkeypatch.setattr(autoupdate, "check", lambda: autoupdate.Found(
        ai=autoupdate.aiaddon.Offer("9.9.9"), trainer=autoupdate.aiaddon.Offer("0.9.9")))
    tab = window.triggers
    monkeypatch.setattr(tab, "auto_update", lambda o: calls.append(("watch", o.version)))
    monkeypatch.setattr(tab, "offer_update", lambda o: calls.append(("offer", o.version)))
    monkeypatch.setattr(window.voice.ai, "auto_update", lambda: calls.append("ai") or True)
    monkeypatch.setattr(window.voice.ai.sec_trained, "auto_update",
                        lambda o: calls.append(("trainer", o.version)) or True)
    window.cfg.update_check = window.cfg.update_auto = True
    assert window.updctl.update_at_start() is False and window.updctl.start_checked
    calls.clear()
    window.updctl.check_at_start()
    assert process_events(qapp, lambda: ("watch", "9.9.9") in calls and "ai" in calls
                          and ("trainer", "0.9.9") in calls)
    assert "app" not in calls and ("offer", "9.9.9") not in calls

    calls.clear()                          # updates unticked: nothing is asked at all
    window.cfg.update_check = False
    window.updctl.check_at_start()
    process_events(qapp, lambda: False, timeout=0.3)
    assert calls == []


def test_cooldown_keeps_history_when_another_target_fails(window, monkeypatch):
    monkeypatch.setattr(updates, "report_failure", lambda *args: None)
    controller = window.updctl
    controller._remember_failure("99.0.0", "download", "http-timeout")
    controller._remember_failure("99.0.0", "launch", "process-locked")
    assert controller._cooling_down("99.0.0")
    controller._remember_failure("99.0.1", "download", "http-timeout")
    assert not controller._cooling_down("99.0.1")
    assert controller._cooling_down("99.0.0")


def test_a_click_never_waits_for_the_cooldown(window, installer, boxes, qapp):
    """It only holds back the tries the app makes by itself."""
    ctl = window.updctl
    ctl._remember_failure("99.0.0", "download", "http-timeout")
    ctl._remember_failure("99.0.0", "download", "http-timeout")
    boxes.answers = {"Update available": "Update now", "Install the update": "Later"}
    ctl._on_update(_rel(), "", True)
    process_events(qapp, lambda: bool(installer.got), timeout=3)
    assert installer.got


def test_a_failed_download_at_start_is_tried_again_next_start(window, installer, monkeypatch):
    def drop(rel, progress, cancelled):
        raise updates.UpdateError("dropped", "incomplete-download")
    monkeypatch.setattr(updates, "check", lambda cfg, force=False, launch=False: _rel())
    monkeypatch.setattr(updates, "download", drop)
    window.cfg.update_auto = True
    assert window.updctl.update_at_start() is False
    monkeypatch.setattr(updates, "download", lambda rel, p, c: installer.setup)
    assert window.updctl.update_at_start() is True
    assert installer.started == [installer.setup]


def test_a_removed_installer_is_fetched_again(window, installer, boxes, qapp, tmp_path):
    ctl = window.updctl
    ctl.release, ctl._update_file = _rel(), tmp_path / "gone.exe"
    boxes.answers = {"Install the update": "Later"}
    ctl._start_install(_rel(), tmp_path / "gone.exe")
    process_events(qapp, lambda: bool(installer.got), timeout=3)
    assert installer.got and not installer.started
