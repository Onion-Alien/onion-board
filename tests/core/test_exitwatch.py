"""exitwatch.py: why the last run ended without closing itself."""
import json
import logging
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from soundboard import __version__
from soundboard.core.diagnostics import applog, exitwatch
from soundboard.core.reports import usage


@pytest.fixture(autouse=True)
def this_pc(monkeypatch):
    """Never this PC's own Windows log (pc_attrs' tests put the real one back)."""
    real = exitwatch.pc_attrs
    monkeypatch.setattr(exitwatch, "pc_attrs", dict)
    return real


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    monkeypatch.setitem(applog._state, "log_path", tmp_path / applog.LOG_NAME)
    yield tmp_path
    exitwatch.stopped()


def _native(stack_file=r"D:\Apps\OnionBoard\engine\playback\engine.py"):
    return ("Windows fatal exception: access violation\n\n"
            "Thread 0x0000aaaa (most recent call first):\n"
            '  File "soundboard\\online\\radio.py", line 12 in run\n\n'
            "Current thread 0x0000bbbb (most recent call first):\n"
            '  File "PySide6\\QtCore.py", line 3 in exec\n'
            f'  File "{stack_file}", line 1090 in _callback\n'
            '  File "soundboard\\core\\app.py", line 500 in main\n')


def test_a_clean_quit_leaves_nothing_to_explain(app_dir):
    w = exitwatch.start(app_dir)
    state, native = exitwatch.read_last(app_dir)
    assert state["pid"] == w.state["pid"] and state["version"] == __version__
    assert not state["quitting"] and native == ""
    exitwatch.quitting()
    assert exitwatch.read_last(app_dir)[0]["quitting"] is True
    exitwatch.stopped()
    assert exitwatch.read_last(app_dir) == ({}, "")
    assert not (app_dir / exitwatch.NATIVE).exists()


def test_writes_from_every_thread_land_and_none_after_a_clean_quit(app_dir):
    """The UI thread, the heartbeat and hangwatch's thread all write the black box: one
    at a time (on its one .tmp file two lost each other's write), and a late note from
    hangwatch can't bring it back after a clean quit (the next start saw a crash)."""
    import threading
    w = exitwatch.start(app_dir)
    lost = []
    real_replace = exitwatch.os.replace

    def replace(a, b):
        try:
            real_replace(a, b)
        except OSError as e:
            lost.append(e)
            raise

    exitwatch.os.replace = replace
    try:
        stop = time.monotonic() + 0.5
        jobs = [lambda: w.note_stuck("soundboard/x.py:1", 6.0), w.note_unstuck, w.quitting]

        def hammer(job):
            while time.monotonic() < stop:
                job()
        threads = [threading.Thread(target=hammer, args=(j,)) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        exitwatch.os.replace = real_replace
    assert not lost
    assert exitwatch.read_last(app_dir)[0]["quitting"] is True
    exitwatch.stopped()
    w.note_stuck("soundboard/x.py:1", 6.0)   # hangwatch, a moment too late
    assert exitwatch.read_last(app_dir) == ({}, "")


def test_faulthandler_is_armed_early_and_exitwatch_takes_over(app_dir):
    """app.py reads the last run's native-crash.txt, then arm_faulthandler before the
    window is built (a native crash while Qt/modules load is caught); ExitWatch's own
    handle replaces the early one at start()."""
    (app_dir / exitwatch.NATIVE).write_text("old run's stacks", encoding="utf-8")
    _, native = exitwatch.read_last(app_dir)
    assert native == "old run's stacks"        # app.py reads it first...
    exitwatch.arm_early(app_dir)               # ...then arms faulthandler (a fresh file)
    assert exitwatch._early_native is not None
    assert (app_dir / exitwatch.NATIVE).read_text(encoding="utf-8") == ""
    w = exitwatch.start(app_dir)               # ExitWatch's own handle takes over
    assert exitwatch._early_native is None and w._native is not None
    exitwatch.stopped()


def test_a_native_crash_names_the_error_and_our_deepest_line():
    assert exitwatch.native_summary(_native()) == ("access-violation",
                                                   "engine/playback/engine.py:1090")
    assert exitwatch.diagnose({}, _native(), [], 0) == (
        "native-crash", "access-violation@engine/playback/engine.py:1090")
    assert exitwatch.native_summary(
        "Windows fatal exception: code 0xc0000409\n\nCurrent thread 0x1 (most recent "
        "call first):\n  <no Python frame>\n") == ("fast-fail", "")
    assert exitwatch.native_summary("Fatal Python error: Aborted\n") == ("aborted", "")
    # two folders down (the tabs' own folders) is still ours
    assert exitwatch.native_summary(
        _native(r"D:\Apps\OnionBoard\soundboard\ui\apps\appspanel.py")) == (
        "access-violation", "soundboard/ui/apps/appspanel.py:1090")


@pytest.mark.parametrize("path", [
    "soundboard/features/setup/wizard/cablestep.py",
    "soundboard/ui/kit/controls/knob.py",
    "soundboard/ui/window/tabs/tabcontrol.py",
    "soundboard/core/startup/earlystart.py",
    "soundboard/core/runtime/uigc.py",
    "soundboard/core/diagnostics/hangwatch.py",
    "soundboard/core/reports/usagetrace.py",
    "soundboard/core/upkeep/updates.py",
    "soundboard/core/userdata/backup.py",
    "soundboard/core/community/achievements.py",
    "soundboard/online/network/netrelay.py",
    "soundboard/online/youtube/ytworker.py",
    "soundboard/online/tools/ffmpegget.py",
    "soundboard/online/services/store.py",
    "soundboard/ui/bun/draw/bunny.py",
    "soundboard/ui/bun/games/pongsounds.py",
    "soundboard/sounds/decode/decoding.py",
    "soundboard/speech/ai/aivoice.py",
    "soundboard/control/api/remote.py",
])
def test_nested_frames_keep_only_the_package_path(path):
    from soundboard.core.reports import usagereports, usagetrace

    full = "outside/prefix/" + path
    summary = exitwatch.native_summary(_native(full.replace("/", "\\")))
    assert summary == ("access-violation", f"{path}:1090")
    assert exitwatch._STUCK_WHERE.fullmatch(f"{path}:1090")
    assert usagetrace.text_frame(full, "42", "update") == f"{path}:42:update"
    assert usagereports._where(f'  File "{full}", line 42, in update') == f"{path}:42"


def test_unrelated_deep_trees_are_not_application_frames():
    from soundboard.core.reports import usagetrace

    for path in ("soundboard/other/folder/tmp/file.py",
                 "soundboard/features/setup/unknown/file.py",
                 "soundboard/features/setup/wizard/tmp/file.py",
                 "soundboard/core/startup/tmp/file.py",
                 "soundboard/online/network/unknown/file.py",
                 "soundboard/ui/bun/unknown/file.py",
                 "soundboard/ui/bun/draw/tmp/file.py"):
        assert not exitwatch._STUCK_WHERE.fullmatch(f"{path}:1")
        assert path not in usagetrace.text_frame(path, "1", "update")


def _events(*items):
    out = []
    for provider, data in items:
        d = "".join(f"<Data>{x}</Data>" for x in data)
        out.append('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
                   f"<System><Provider Name='{provider}'/></System>"
                   f"<EventData>{d}</EventData></Event>")
    return "\r\n".join(out)


def test_windows_log_events_for_this_pid_only():
    err = ["OnionBoard.exe", "1.9.9.0", "0x1", "Qt6Core.dll", "6.11", "0x2", "c0000005",
           "0x1c8d8", "0x1f40", "0x1dd", r"C:\x\OnionBoard.exe"]
    other_pid = list(err)
    other_pid[8] = "0x10"
    other_app = ["python.exe", *err[1:]]
    hang = ["OnionBoard.exe", "1.9.9.0", "1f40", "01dd", "4294967295"]
    xml = _events(("Application Error", other_pid), ("Application Error", other_app),
                  ("Application Error", err), ("Application Hang", hang))
    assert exitwatch.parse_events(xml, 0x1F40) == [
        {"kind": "windows-error", "code": "access-violation", "module": "Qt6Core.dll",
         "offset": "0x1c8d8"},
        {"kind": "not-responding", "code": "", "module": "", "offset": ""}]
    assert exitwatch.parse_events("garbage <Event>not xml", 5) == []


@pytest.mark.parametrize("state, events, booted, want", [
    ({}, [{"kind": "windows-error", "code": "0xdeadbeef", "module": ""}], 0,
     ("windows-error", "0xdeadbeef")),
    ({"quitting": True}, [{"kind": "not-responding", "code": "", "module": ""}], 0,
     ("not-responding", "")),
    ({"quitting": True, "stuck_s": 30}, [], 0, ("while-closing", "")),
    ({"quitting": True, "closed_by_windows": True, "alive": 100}, [], 200,
     ("windows-closed", "")),
    ({"stuck_s": 12.5, "alive": 100}, [], 200, ("frozen", "")),
    ({"stuck_s": 0, "alive": 100}, [], 200, ("pc-restarted", "")),
    ({"stuck_s": 0, "alive": 300}, [], 200, ("ended", "")),
    ({}, [], 0, ("ended", "")),
])
def test_the_why_most_certain_first(state, events, booted, want):
    assert exitwatch.diagnose(state, "", events, booted) == want


def test_check_last_counts_it_and_saves_a_report_not_counted_twice(app_dir, monkeypatch):
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    (app_dir / applog.LOG_NAME).write_text(
        "x Onion Board 1.9.8 starting\nold line\nlast words\n"
        "x Onion Board 1.9.9 starting\nthis run\n", encoding="utf-8")
    now = time.time()
    (app_dir / exitwatch.STATE).write_text(json.dumps(
        {"version": "1.9.8", "pid": 42, "started": now - 60, "alive": now,
         "stuck_s": 0, "quitting": True, "run": "r-0123456789ab"}), encoding="utf-8")
    (app_dir / exitwatch.NATIVE).write_text(_native(), encoding="utf-8")
    state, native = exitwatch.read_last(app_dir)
    exitwatch.start(app_dir)   # this run's black box replaces the files...
    assert exitwatch.read_last(app_dir)[1] == ""
    event, path = exitwatch.check_last(
        app_dir, state, native, usage.event("unclean_exit", version="1.9.8"))
    assert event["attrs"] == {"version": "1.9.8", "why": "native-crash",
                              "detail": "access-violation@engine/playback/engine.py:1090",
                              "closing": "yes", "lasted_s": 60,
                              "trace": ["soundboard/core/app.py:500:main",
                                        "engine/playback/engine.py:1090:_callback",
                                        "PySide6.QtCore:3:exec"]}
    # read with the run that crashed (it came in with no run, so its events couldn't
    # be matched), not with this fresh start's place and screen
    assert event["from_run"] == "r-0123456789ab"
    assert not {"seq", "since_start_s", "ctx"} & event.keys()
    text = path.read_text(encoding="utf-8")
    assert "Why:      native-crash" in text and "Closing:  yes" in text
    assert "last words" in text and "this run" not in text   # the last run's log only
    # already counted as unclean-exit/: not again as an error/ report
    assert usage.problems(app_dir, 0) == ([], path.stat().st_mtime)


@pytest.mark.parametrize("closed_by_windows, booted", [(True, 0.0), (False, 1e12)])
def test_ended_by_windows_or_a_restart_is_not_a_problem(app_dir, monkeypatch,
                                                        closed_by_windows, booted):
    """A log-off, a PC restart or the update installer ending the app mid-quit came in
    as unclean-exit/…/while-closing and …/pc-restarted: false alarms."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: booted)
    w = exitwatch.start(app_dir)
    if closed_by_windows:   # Windows asked, the quit started, then Windows ended it
        exitwatch.closed_by_windows()
        exitwatch.quitting()
    state, native = exitwatch.read_last(app_dir)
    assert state.get("closed_by_windows", False) is closed_by_windows
    w._stop.set()   # ...and the process is ended here, before stopped()
    assert exitwatch.check_last(
        app_dir, state, native, usage.event("unclean_exit", version="1.9.8")) == (None, None)
    assert not list((app_dir / applog.REPORTS_DIR).glob("crash-*.txt"))


def test_an_installer_that_didnt_start_takes_the_mark_back(app_dir):
    """Marked before the update installer starts (it can end the app before it's back);
    when it couldn't start, the app goes on and a later crash counts again."""
    w = exitwatch.start(app_dir)
    exitwatch.closed_by_windows()
    exitwatch.staying()
    state, _native = exitwatch.read_last(app_dir)
    assert "closed_by_windows" not in state
    w.stopped()


def test_the_heartbeat_notes_a_stuck_window(app_dir, monkeypatch):
    monkeypatch.setattr(exitwatch, "HEARTBEAT_S", 0.02)
    exitwatch.start(app_dir, lambda: 9.0)
    # one read that saw it: a second one can land while the heartbeat swaps the file in,
    # which Windows refuses (read_last then says {}, as it would for no file)
    seen, deadline = None, time.time() + 5
    while seen != 9.0 and time.time() < deadline:
        seen = exitwatch.read_last(app_dir)[0].get("stuck_s")
        time.sleep(0.02)
    assert seen == 9.0


def test_a_native_error_that_was_caught_is_cleared_at_the_next_heartbeat(app_dir, caplog):
    w = exitwatch.start(app_dir)
    w._native.write(_native())   # as faulthandler would, for an error someone caught
    w._native.flush()
    with caplog.at_level("WARNING"):
        w._survived()
    assert exitwatch.read_last(app_dir)[1] == ""
    assert "caught and survived" in caplog.text
    w._survived()   # nothing new: nothing logged twice
    assert caplog.text.count("caught and survived") == 1


def test_a_caught_native_error_says_which_and_from_where(app_dir, monkeypatch):
    """The count only said that one was caught: neither the error nor its line."""
    from soundboard.core.reports import usagelog
    counter = usagelog._Counter()
    logger = logging.getLogger(exitwatch.__name__)
    monkeypatch.setattr(logger, "handlers", [counter])
    w = exitwatch.start(app_dir)
    user = "C:/" + "Users" + "/someone/"
    home = user + "AppData/Local/Programs/OnionBoard/_internal/"
    w._native.write(
        _COM + "Windows fatal exception: access violation\n\n"
        "Stack (most recent call first):\n"
        f'  File "{home}comtypes/client/dynamic.py", line 12 in __getattr__\n'
        '  File "soundboard\\control\\winkeys.py", line 459 in _hook\n'
        '  File "threading.py", line 994 in run\n'
        f'  File "{user}secret.py", line 3 in mine\n')
    w._native.flush()
    w._survived()
    w.stopped()
    (one,) = [p["attrs"] for p in counter.waiting.values()]
    assert one["native"] == "access-violation"
    assert one["trace"] == ["<outside>", "threading:994:run",
                            "soundboard/control/winkeys.py:459:_hook",
                            "comtypes.client.dynamic:12:__getattr__"]
    assert "someone" not in str(one)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own errors")
def test_a_real_caught_error_says_which_and_from_where(tmp_path):
    """The real thing, in a Python of its own: a bad read that ctypes turns into an OSError."""
    code = ("import ctypes, logging, sys; from pathlib import Path\n"
            "from soundboard.core.diagnostics import exitwatch\n"
            "from soundboard.core.reports import usagelog\n"
            "c = usagelog._Counter(); logging.getLogger().addHandler(c)\n"
            "w = exitwatch.start(Path(sys.argv[1]))\n"
            "try:\n    ctypes.string_at(8)\nexcept OSError:\n    pass\n"
            "w._survived(); w.stopped()\n"
            "print([p['attrs'] for p in c.waiting.values()])\n")
    root = Path(exitwatch.__file__).parents[3]
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=root, timeout=60,
                         capture_output=True, text=True, check=True).stdout
    assert "'native': 'access-violation'" in out
    assert "'ctypes:" in out and ":string_at'" in out


_COM = ("Windows fatal exception: code 0x8001010d\n\n"
        "Thread 0x00004bbc (most recent call first):\n"
        '  File "threading.py", line 359 in wait\n'
        '  File "soundboard\\sounds\\boards\\thumbs.py", line 259 in _read_loop\n')


def test_a_thread_that_was_only_running_is_never_blamed():
    """No stack for the crashing thread: it crashed on a thread Python doesn't know (a
    driver's, Qt's). The relay thread listed first was only waiting in select, so the
    count names the DLL from Windows' log, not that line."""
    dump = ("Windows fatal exception: access violation\n\n"
            "Thread 0x0000265c (most recent call first):\n"
            '  File "soundboard\\online\\network\\netrelay.py", line 309 in _pipe\n'
            '  File "threading.py", line 994 in run\n')
    assert exitwatch.native_summary(dump) == ("access-violation", "")
    assert exitwatch.diagnose({}, dump, [], 0.0) == ("native-crash", "access-violation")
    events = [{"kind": "windows-error", "code": "access-violation", "module": "Qt6Core.dll"}]
    kind, tag = exitwatch.diagnose({}, dump, events, 0.0)
    assert kind == "native-crash" and tag.startswith("access-violation@")   # (split: not
    assert tag.endswith("Qt6Core.dll")                                      # an e-mail)
    # our own line on the crashing thread, and the DLL after it: the line is often only
    # where Python was (the event loop) when the DLL's own code crashed
    kind, tag = exitwatch.diagnose({}, _native(), events, 0.0)
    assert kind == "native-crash"
    assert tag.startswith("access-violation@engine/playback/engine.py:1090@")
    assert tag.endswith("Qt6Core.dll")


def test_the_report_says_where_in_the_dll():
    """The fault's offset in the DLL goes in the saved report (to look the function
    up), never in the count's tag."""
    events = [{"kind": "windows-error", "code": "access-violation", "module": "Qt6Gui.dll",
               "offset": "0x1c8d8"}]
    kind, tag = exitwatch.diagnose({}, _native(), events, 0.0)
    assert "0x1c8d8" not in tag
    text = exitwatch.report_text({}, _native(), events, kind, tag, "")
    assert "Qt6Gui.dll+0x1c8d8" in text


def test_where_in_the_dll_is_read_from_windows_own_words(app_dir, monkeypatch):
    """Windows writes the offset as 16 hex digits with no 0x. Only 0x... was taken, so no
    crash ever said where in the DLL it was."""
    data = ["OnionBoard.exe", "2.15.0.0", "6849acf5", "python313.dll", "3.13.5150.1013",
            "6849ac8c", "c0000005", "0000000000157469", "0x1f40", "0x1dd94e0f9fca40d"]
    events = exitwatch.parse_events(_events(("Application Error", data)), 0x1F40)
    assert [(e["module"], e["offset"]) for e in events] == [("python313.dll", "0x157469")]
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)
    event, path = exitwatch.check_last(app_dir, {}, _native(), usage.event("unclean_exit"))
    assert event["attrs"]["offset"] == "0x157469"
    assert "python313.dll+0x157469" in path.read_text(encoding="utf-8")


def test_a_native_crash_says_what_was_read_of_discords_files(app_dir, monkeypatch, tmp_path):
    from soundboard.features.setup import discordcfg
    monkeypatch.setattr(discordcfg, "_TABLES", {})
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    exitwatch.start(app_dir)
    try:
        # the second one's index block (100 bytes at 0, compressed) is damaged
        broken = (b"\xff" * 100 + b"\x01" * 4900 + b"\0\0\0\x64" + b"\0" * 36
                  + bytes.fromhex("57fb808b247547db"))
        for name, body in (("1.ldb", b"x" * 3000), ("2.ldb", broken)):
            f = tmp_path / name
            f.write_bytes(body)
            for _ in range(2):   # (a table read before isn't read again)
                discordcfg.file_store(f)
        # saved by itself: the crash can come while a table is being read
        assert exitwatch.read_last(app_dir)[0]["discord"]["kb"] == 4
        state = dict(exitwatch._current[0].state)
    finally:
        exitwatch.stopped()
    event, path = exitwatch.check_last(app_dir, state, _native(), usage.event("unclean_exit"))
    assert {k: v for k, v in event["attrs"].items() if k.startswith("discord")} == {
        "discord_tables": 2, "discord_bad": 1, "discord_kb": 4}
    assert "Discord:  tables 2, bad 1, kb 4" in path.read_text(encoding="utf-8")
    # only a native crash's
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert not [k for k in event["attrs"] if k.startswith("discord")]


@pytest.mark.parametrize("seen", [None, "full", {"tables": "C:\\x", "bad": -1, "kb": True}])
def test_discord_numbers_that_make_no_sense_are_left_out(seen):
    assert exitwatch.discord_attrs({"discord": seen}) == {}


def test_a_dump_of_a_harmless_code_cut_off_by_a_crash_is_a_crash():
    """Walking another thread's frames for a harmless code crashed mid-line: not harmless,
    and named after the crash, not the code that set off the dump."""
    cut = _COM + ('  File "numpy\\_core\\fromnumeric.py", line 0 in max\n'
                  "  File Windows fatal exception: access violation\n\n")
    assert not exitwatch.only_harmless(cut)
    assert exitwatch.diagnose({}, cut, [], 0.0) == ("native-crash", "access-violation")


def test_the_line_is_the_crashs_own_not_a_harmless_code_before_it():
    """A harmless COM code on one thread, then a real crash on another before the next
    heartbeat cleared the file: each wrote only its own thread's stack. The count names
    the crash and the line on ITS thread, never the line the COM code was raised on."""
    com = ("Windows fatal exception: code 0x8001010d\n\n"
           "Stack (most recent call first):\n"
           '  File "soundboard\\ui\\kit\\seek.py", line 30 in paintEvent\n'
           '  File "soundboard\\core\\app.py", line 500 in main\n\n')
    crash = ("Windows fatal exception: access violation\n\n"
             "Stack (most recent call first):\n"
             '  File "engine\\dsp\\voicefx\\cleanmic.py", line 406 in _send\n'
             '  File "threading.py", line 994 in run\n')
    assert exitwatch.native_summary(com + crash) == ("access-violation",
                                                     "engine/dsp/voicefx/cleanmic.py:406")
    # the crash's thread unknown to Python: no line, not the COM code's
    unknown = "Windows fatal exception: access violation\n\nStack (most recent call first):\n" \
              "  <no Python frame>\n"
    assert exitwatch.native_summary(com + unknown) == ("access-violation", "")
    # and a crash first, a harmless code after it: still the crash's line
    assert exitwatch.native_summary(crash + "\n" + com) == (
        "access-violation", "engine/dsp/voicefx/cleanmic.py:406")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own exceptions")
def test_faulthandler_never_walks_the_other_threads(tmp_path):
    """A real (caught) access violation through arm_early. Only this thread's stack: the
    walk over other running threads is what crashed the app on a harmless COM code."""
    folder = tmp_path / "soundboard"
    folder.mkdir()
    script = folder / "crasher.py"
    script.write_text(textwrap.dedent(f"""
        import ctypes, pathlib, sys, threading, time
        sys.path.insert(0, {str(Path(exitwatch.__file__).parents[3])!r})
        from soundboard.core.diagnostics import exitwatch
        exitwatch.arm_early(pathlib.Path({str(tmp_path)!r}))
        threading.Thread(target=time.sleep, args=(30,), daemon=True, name="parked").start()
        time.sleep(0.2)
        try:
            ctypes.string_at(0)   # ctypes turns it into an OSError: the process lives
        except OSError:
            pass
        """), encoding="utf-8")
    subprocess.run([sys.executable, "-I", str(script)], check=True, timeout=60,
                   capture_output=True)
    dump = (tmp_path / exitwatch.NATIVE).read_text(encoding="utf-8")
    assert "time.sleep" not in dump and "Thread 0x" not in dump, dump
    err, where = exitwatch.native_summary(dump)
    assert err == "access-violation"
    assert where.startswith("soundboard/crasher.py:")


def test_a_harmless_windows_code_is_not_a_warning_or_a_crash(app_dir, caplog):
    """0x8001010d is COM saying "not now" and catching it itself: faulthandler still
    writes it down, but it's no warning, and no reason a run ended."""
    w = exitwatch.start(app_dir)
    w._native.write(_COM)
    w._native.flush()
    with caplog.at_level("WARNING"):
        w._survived()
    assert "caught and survived" not in caplog.text
    assert exitwatch.read_last(app_dir)[1] == ""   # cleared all the same
    assert exitwatch.only_harmless(_COM)
    assert exitwatch.diagnose({}, _COM, [], 0.0) == ("ended", "")
    # a real crash alongside it still counts
    both = _COM + "\n" + _native()
    assert not exitwatch.only_harmless(both)
    assert exitwatch.diagnose({}, both, [], 0.0)[0] == "native-crash"
    assert not exitwatch.only_harmless("Windows fatal exception: code 0xc0000005\n")
    assert not exitwatch.only_harmless("")


@pytest.mark.parametrize("code", ["0x80010108", "0x80010012", "0x80010002", "0x80040155"])
def test_a_failed_call_to_another_program_is_not_a_warning_or_a_crash(app_dir, caplog, code):
    """COM raises these inside itself and answers the call with them. On a thread of its
    own there's no stack at all, only the code."""
    dump = f"Windows fatal exception: code {code}\n\n"
    w = exitwatch.start(app_dir)
    w._native.write(dump)
    w._native.flush()
    with caplog.at_level("WARNING"):
        w._survived()
    assert "caught and survived" not in caplog.text
    assert exitwatch.diagnose({}, dump, [], 0.0) == ("ended", "")
    # a crash after it is still one, and so is a run Windows says such a code ended
    assert exitwatch.diagnose({}, dump + _native(), [], 0.0)[0] == "native-crash"
    events = [{"kind": "windows-error", "code": code, "module": "KERNELBASE.dll"}]
    assert exitwatch.diagnose({}, dump, events, 0.0)[0] == "windows-error"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own COM")
def test_a_real_failed_com_call_is_an_answer_and_no_warning(tmp_path):
    """The real thing, in a Python of its own: an object whose thread has left COM. Each
    call only fails, though faulthandler writes a "fatal exception" for it."""
    code = textwrap.dedent("""
        import ctypes, logging, sys, threading
        from ctypes import byref, c_void_p
        from pathlib import Path
        from engine.capture.appcom import CLSCTX_ALL, GUID, Com, ComError
        from soundboard.core.diagnostics import exitwatch
        from soundboard.core.reports import usagelog
        ole = ctypes.OleDLL("ole32")
        DICTIONARY = GUID.of("EE09B103-97E0-11CF-978F-00A02463E06F")
        IDISPATCH = GUID.of("00020400-0000-0000-C000-000000000046")
        stream, made, leave = c_void_p(), threading.Event(), threading.Event()

        def other():
            ole.CoInitializeEx(None, 2)
            obj = c_void_p()
            ole.CoCreateInstance(byref(DICTIONARY), None, CLSCTX_ALL, byref(IDISPATCH), byref(obj))
            ole.CoMarshalInterThreadInterfaceInStream(byref(IDISPATCH), obj, byref(stream))
            made.set()
            leave.wait(30)
            ole.CoUninitialize()

        c = usagelog._Counter()
        logging.getLogger().addHandler(c)
        w = exitwatch.start(Path(sys.argv[1]))
        ole.CoInitializeEx(None, 0)
        t = threading.Thread(target=other)
        t.start()
        made.wait(30)
        ptr = c_void_p()
        ole.CoGetInterfaceAndReleaseStream(stream, byref(IDISPATCH), byref(ptr))
        leave.set()
        t.join()
        n = ctypes.c_uint()
        try:
            Com(ptr.value).call(3, (c_void_p,), byref(n))   # GetTypeInfoCount
        except ComError as e:
            print("answer", hex(e.hr))
        print("written", (Path(sys.argv[1]) / exitwatch.NATIVE).read_text().split("\\n")[0])
        w._survived()
        w.stopped()
        print("counted", [p["attrs"] for p in c.waiting.values()])
        """)
    root = Path(exitwatch.__file__).parents[3]
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=root, timeout=60,
                         capture_output=True, text=True, check=True).stdout
    assert "answer 0x80010012" in out or "answer 0x80010108" in out, out
    assert "written Windows fatal exception: code 0x80010" in out, out
    assert "counted []" in out, out


def test_a_qt_fatal_is_kept_for_the_next_start(tmp_path, monkeypatch):
    """A real qFatal (a QThread freed while it runs) through applog's Qt message handler:
    the process ends with Windows' fast-fail (0xC0000409, in Qt6Core.dll), which
    faulthandler never sees and before the log writer gets the line. qt-fatal.txt has
    what Qt said and our line, and the next start counts both."""
    folder = tmp_path / "soundboard"
    folder.mkdir()
    script = folder / "qtkiller.py"
    script.write_text(textwrap.dedent(f"""
        import pathlib, sys
        sys.path.insert(0, {str(Path(exitwatch.__file__).parents[3])!r})
        import shiboken6
        from PySide6.QtCore import QCoreApplication, QThread
        from soundboard.core.diagnostics import applog
        app = QCoreApplication([])
        applog.install_hooks(pathlib.Path({str(tmp_path)!r}) / applog.LOG_NAME, "9.9.9")

        def free_it():
            t = QThread()
            t.setObjectName("my-private-name")
            t.start()
            shiboken6.delete(t)   # Qt: "QThread: Destroyed while thread ... is still running"

        free_it()
        """), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(script)], timeout=60, capture_output=True)
    if sys.platform == "win32":
        assert r.returncode & 0xFFFFFFFF == 0xC0000409, (hex(r.returncode), r.stderr)
    assert r.returncode != 0
    state, native = exitwatch.read_last(tmp_path)
    qt = state["qt_fatal"]
    assert "Destroyed while thread" in qt["message"] and qt["thread"] == "MainThread"
    assert qt["frames"][-1].startswith("soundboard/qtkiller.py:") and \
        qt["frames"][-1].endswith(":free_it")

    monkeypatch.setitem(applog._state, "log_path", tmp_path / applog.LOG_NAME)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "fast-fail", "module": "Qt6Core.dll"}])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    try:
        exitwatch.start(tmp_path)   # this run starts with none of the last run's
        assert not (tmp_path / exitwatch.QT_FATAL).exists()
        event, path = exitwatch.check_last(
            tmp_path, state, native, usage.event("unclean_exit", version="9.9.9"))
    finally:
        exitwatch.stopped()
    attrs = event["attrs"]
    assert attrs["why"] == "windows-error"
    assert attrs["detail"] == "@".join(("fast-fail", "Qt6Core.dll"))
    assert attrs["qt_fatal"] == "qthread-destroyed-while-thread-is-still-running"
    assert attrs["qt_thread"] == "MainThread"
    assert attrs["qt_where"].startswith("soundboard/qtkiller.py:")
    assert "my-private-name" not in json.dumps(event)   # the quoted name stays local
    text = path.read_text(encoding="utf-8")
    assert "Qt ended it (qFatal)" in text and "my-private-name" in text


def test_a_qt_fatal_key_keeps_only_qts_own_words():
    key = exitwatch.qt_fatal_key
    assert key("QThread: Destroyed while thread 'bob' is still running") == \
        "qthread-destroyed-while-thread-is-still-running"
    assert key('ASSERT failure in QList::at: "index out of range", '
               r"file D:\Apps\bob\x.h, line 459") == "assert-failure-in-qlist-at-file-d-h-line"
    assert key("") == "" and len(key("word " * 50)) <= 60


def test_a_clean_quit_or_a_new_start_drops_the_qt_fatal(app_dir):
    (app_dir / exitwatch.QT_FATAL).write_text("message: old\nthread: Dummy-3\n",
                                              encoding="utf-8")
    state, _ = exitwatch.read_last(app_dir)
    assert exitwatch.qt_fatal_attrs(state) == {"qt_fatal": "old", "qt_thread": "Dummy-N"}
    exitwatch.start(app_dir)
    assert not (app_dir / exitwatch.QT_FATAL).exists()
    exitwatch.note_qt_fatal(app_dir, "again")
    exitwatch.stopped()
    assert not (app_dir / exitwatch.QT_FATAL).exists()
    assert exitwatch.qt_fatal_attrs({}) == {}


def test_closing_is_sent_with_a_windows_error(app_dir, monkeypatch):
    """A windows-error wins over while-closing, so whether a quit had started is its own
    attribute: a crash at close and one hours in are told apart."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "fast-fail", "module": "Qt6Core.dll"}])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    now = time.time()
    state = {"version": "1", "pid": 7, "started": now - 5, "alive": now, "quitting": True}
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["closing"] == "yes"
    state["quitting"] = False
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert "closing" not in event["attrs"]


def test_stuck_where_is_recorded_for_not_responding_and_frozen(app_dir, monkeypatch):
    """HangWatch notes where the UI thread froze so a Not Responding kill or frozen exit
    says which line was stuck (and clears it once the window responds again)."""
    w = exitwatch.start(app_dir)
    exitwatch.note_stuck("soundboard/ui/window/mainwindow.py:867", 6.2)
    state, _ = exitwatch.read_last(app_dir)
    assert state["stuck_where"] == "soundboard/ui/window/mainwindow.py:867"
    assert state["stuck_s"] == 6.2
    assert exitwatch.diagnose(
        state, "", [{"kind": "not-responding", "code": "", "module": "", "offset": ""}], 0.0
    ) == ("not-responding", "soundboard/ui/window/mainwindow.py:867")
    assert exitwatch.diagnose(state, "", [], 0.0) == (
        "frozen", "soundboard/ui/window/mainwindow.py:867")
    text = exitwatch.report_text(state, "", [], "not-responding",
                                 "soundboard/ui/window/mainwindow.py:867", "")
    assert "Window stuck at: soundboard/ui/window/mainwindow.py:867" in text
    exitwatch.note_unstuck()
    cleared, _ = exitwatch.read_last(app_dir)
    assert "stuck_where" not in cleared and cleared["stuck_s"] == 0.0
    # tampered or non-soundboard paths in last-run.json are never sent
    assert exitwatch.diagnose(
        {"stuck_s": 9.0, "stuck_where": "other/secret.py:1"}, "", [], 0.0
    ) == ("frozen", "")
    w.stopped()


def test_quitting_step_is_persisted_on_slow_shutdown_and_diagnosed(app_dir, monkeypatch):
    """quitting_step() records the active shutdown step in memory (zero UI-thread disk
    I/O); if shutdown takes longer than QUITTING_BEAT_S, the heartbeat persists it."""
    monkeypatch.setattr(exitwatch, "QUITTING_BEAT_S", 0.02)
    w = exitwatch.start(app_dir)
    exitwatch.quitting()
    exitwatch.quitting_step("tor.shutdown")
    seen, deadline = "", time.time() + 5
    while seen != "tor.shutdown" and time.time() < deadline:
        seen = exitwatch.read_last(app_dir)[0].get("quit_step", "")
        time.sleep(0.02)
    assert seen == "tor.shutdown"
    state, _ = exitwatch.read_last(app_dir)
    assert exitwatch.diagnose(state, "", [], 0.0) == ("while-closing", "tor.shutdown")
    text = exitwatch.report_text(state, "", [], "while-closing", "tor.shutdown", "")
    assert "Closing step: tor.shutdown" in text
    # when a windows-error happens during shutdown, closing_step goes in attrs too
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "access-violation", "module": "Qt6Gui.dll",
         "offset": "0x1c8d8"}])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["closing"] == "yes"
    assert event["attrs"]["closing_step"] == "tor.shutdown"
    assert event["attrs"]["offset"] == "0x1c8d8"
    assert "0x1c8d8" not in event["attrs"]["detail"]
    w.stopped()


# ------------------------------------------------------------- the screens (screenkeep)

NO_SCREENS_APP = r'''
import ctypes, json, pathlib, sys
from ctypes import wintypes as wt
sys.path.insert(0, sys.argv[1])
from PySide6.QtCore import qFatal
from PySide6.QtWidgets import QApplication, QWidget
from soundboard.core.diagnostics import applog
from soundboard.win import screenkeep
app = QApplication([])
applog.install_hooks(pathlib.Path(sys.argv[2]) / applog.LOG_NAME, "9.9.9")
keep = "keep" in sys.argv
if keep:
    assert screenkeep.install()
print(json.dumps([s.name() for s in app.screens()]), flush=True)
w = QWidget(); w.winId()
u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
k.VirtualProtect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, ctypes.c_void_p)
addr = ctypes.cast(u.EnumDisplayMonitors, ctypes.c_void_p).value
assert k.VirtualProtect(addr, 8, 0x40, ctypes.byref(wt.DWORD()))
ctypes.memmove(addr, b"\xb8\x01\x00\x00\x00\xc3", 6)   # Windows lists no monitor
u.SendMessageW(wt.HWND(screenkeep._observer(screenkeep._user32())), 0x7E, 32, 0)
app.processEvents()
if keep:   # it kept the screens: Qt's own words from the reports, by hand
    qFatal("Cannot create window: no screens available")
x = QWidget(); x.winId()   # Qt without it: "Cannot create window: no screens available"
'''


def _no_screens_run(tmp_path, *args):
    r = subprocess.run(
        [sys.executable, "-c", NO_SCREENS_APP, str(Path(exitwatch.__file__).parents[3]),
         str(tmp_path), *args],
        env={**__import__("os").environ, "QT_QPA_PLATFORM": "windows"}, timeout=60,
        capture_output=True, text=True, creationflags=0x08000000)
    assert r.returncode & 0xFFFFFFFF == 0xC0000409, (hex(r.returncode), r.stdout, r.stderr)
    return json.loads(r.stdout.splitlines()[0])   # the monitors' names, to look for


def _next_start(tmp_path, monkeypatch):
    state, native = exitwatch.read_last(tmp_path)
    monkeypatch.setitem(applog._state, "log_path", tmp_path / applog.LOG_NAME)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "fast-fail", "module": "Qt6Core.dll"}])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    event, path = exitwatch.check_last(tmp_path, state, native,
                                       usage.event("unclean_exit", version="9.9.9"))
    return event, path


windows_x64 = pytest.mark.skipif(
    sys.platform != "win32" or __import__("platform").machine().upper() != "AMD64",
    reason="Windows x64 only")


@windows_x64
def test_qt_losing_every_screen_says_so_at_the_next_start(tmp_path, monkeypatch):
    """The reports' crash, for real: no monitor, Qt drops its screens and the next
    window ends the app. The next start says screenkeep wasn't on and Windows listed no
    monitor, and never a monitor's name."""
    names = _no_screens_run(tmp_path)
    event, path = _next_start(tmp_path, monkeypatch)
    attrs = event["attrs"]
    assert attrs["qt_fatal"] == "cannot-create-window-no-screens-available"
    assert attrs["screen_keep"] == "no" and attrs["screen_held"] == 0
    assert attrs["screen_stood_in"] == 0
    assert attrs["screen_monitors"] == 0
    assert "screen_change_s" not in attrs   # only screenkeep hears the change
    assert names and not any(n in json.dumps(event) for n in names)
    assert "Screens:  keep no, held 0, stood_in 0, monitors 0" in path.read_text(encoding="utf-8")


@windows_x64
def test_with_screenkeep_on_the_report_has_what_it_held(tmp_path, monkeypatch):
    names = _no_screens_run(tmp_path, "keep")
    event, _ = _next_start(tmp_path, monkeypatch)
    attrs = event["attrs"]
    assert attrs["screen_keep"] == "yes" and attrs["screen_held"] == 1
    assert attrs["screen_monitors"] == 0 and 0 <= attrs["screen_change_s"] <= 5
    assert not any(n in json.dumps(event) for n in names)


def test_the_heartbeat_keeps_the_screens(app_dir, monkeypatch):
    monkeypatch.setattr(exitwatch, "HEARTBEAT_S", 0.05)
    monkeypatch.setattr(exitwatch, "screen_status",
                        lambda: {"keep": "yes", "held": 2, "monitors": 1, "change_s": 40})
    try:
        exitwatch.start(app_dir)
        end = time.monotonic() + 5
        while time.monotonic() < end and "screens" not in exitwatch.read_last(app_dir)[0]:
            time.sleep(0.05)
        state = exitwatch.read_last(app_dir)[0]
    finally:
        exitwatch.stopped()
    assert exitwatch.screen_attrs(state) == {"screen_keep": "yes", "screen_held": 2,
                                             "screen_monitors": 1, "screen_change_s": 40}


def test_the_heartbeats_screen_count_makes_nothing_new():
    """Every heartbeat (HEARTBEAT_S) counts the monitors: each count made a struct
    class, and without the screen keeper a WinDLL too, garbage that piled up between
    the app's full collections."""
    import ctypes
    import gc
    if sys.platform != "win32":
        pytest.skip("Windows only")
    from soundboard.win import screenkeep

    def made():
        objs = gc.get_objects()
        return (sum(isinstance(o, ctypes.CDLL) for o in objs),
                sum(type(o) is type(ctypes.Structure) for o in objs))
    assert "monitors" in screenkeep.status()
    was = gc.isenabled()
    gc.disable()
    try:
        before = made()
        for _ in range(50):
            screenkeep.status()
        assert made() == before
    finally:
        if was:
            gc.enable()


@pytest.mark.parametrize("screens, want", [
    (None, {}),
    ({"keep": "maybe", "held": True, "monitors": -1, "change_s": "12",
      "name": "Generic PnP Monitor"}, {}),
    ({"keep": "no", "held": 0, "monitors": 0}, {"screen_keep": "no", "screen_held": 0,
                                                "screen_monitors": 0}),
])
def test_screen_attrs_send_only_counts_seconds_and_yes_no(screens, want):
    assert exitwatch.screen_attrs({"screens": screens}) == want


def test_a_qt_fatal_names_our_line_in_the_built_app(monkeypatch):
    r"""The built app names its code files from the bundle's root (`soundboard\ui\x.py`,
    no folder in front). Qt's fatal still gets our line, or a report can't say which of
    our calls made Qt give up."""
    import traceback
    frames = [traceback.FrameSummary("main.py", 84, "<module>"),
              traceback.FrameSummary(r"soundboard\core\app.py", 924, "main"),
              traceback.FrameSummary(r"soundboard\ui\window\notices\windowtoasts.py", 12, "toast"),
              traceback.FrameSummary(r"soundboard\core\diagnostics\applog.py", 227, "qt_handler"),
              traceback.FrameSummary(r"C:\src\soundboard\core\diagnostics\exitwatch.py", 357, "x")]
    monkeypatch.setattr(traceback, "extract_stack", lambda: frames)
    assert exitwatch._own_frames() == ["soundboard/core/app.py:924:main",
                                       "soundboard/ui/window/notices/windowtoasts.py:12:toast"]
    attrs = exitwatch.qt_fatal_attrs({"qt_fatal": {
        "message": "Cannot create window: no screens available", "thread": "MainThread",
        "frames": exitwatch._own_frames()}})
    assert attrs["qt_where"] == "soundboard/ui/window/notices/windowtoasts.py:12"
    assert attrs["qt_fatal"] == "cannot-create-window-no-screens-available"


def _hang_event(hang_type: str, when: str) -> str:
    """An Application Hang as wevtutil prints it on Windows 11: named fields, hex pid."""
    return ("<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>"
            "<Provider Name='Application Hang' Guid='{c631c3dc-c676-59e4-2db3-5c0af00f9675}'/>"
            f"<EventID>1002</EventID><TimeCreated SystemTime='{when}'/></System><EventData>"
            "<Data Name='AppName'>OnionBoard.exe</Data><Data Name='AppVersion'>2.13.0.0</Data>"
            "<Data Name='ProcessId'>0x1f40</Data><Data Name='TerminationTime'>4294967295</Data>"
            f"<Data Name='HangType'>{hang_type}</Data></EventData></Event>")


@pytest.mark.parametrize("said, want", [
    ("Cross-thread", "cross-thread"), ("Unknown", "unknown"),
    ("Top level window is idle", "top-level-window-is-idle"),
    ("C:\\somebody\\else", "other"), ("", None)])
def test_a_not_responding_exit_says_what_hung_and_if_the_whole_app_did(
        app_dir, monkeypatch, said, want):
    """Hangs came in with nothing but "not-responding". Windows' event also has the kind
    of hang, and its time against our last heartbeat tells a stuck window from an app
    standing still."""
    events = exitwatch.parse_events(_hang_event(said, "2026-01-02T03:04:05.1234567Z"), 0x1F40)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    event_at = 1767323045.0
    state = {"pid": 0x1F40, "started": event_at - 400, "alive": event_at - 95, "stuck_s": 0}
    event, path = exitwatch.check_last(app_dir, state, "", {"name": "unclean_exit"})
    assert event is not None and path is not None
    assert event["attrs"]["why"] == "not-responding"
    assert event["attrs"]["silent_s"] == 95
    assert event["attrs"].get("hang_type") == want
    assert "silent_s 95" in path.read_text(encoding="utf-8")
    assert "somebody" not in json.dumps(event)


def test_a_hang_event_without_its_time_or_kind_still_counts():
    """Older Windows: unnamed fields only."""
    ev = [{"kind": "not-responding", "code": "", "module": "", "offset": ""}]
    assert exitwatch.hang_attrs({"alive": 100.0}, ev) == {}
    assert exitwatch.hang_attrs({}, [{**ev[0], "at": 50.0}]) == {}
    assert exitwatch.hang_attrs({"alive": 100.0}, []) == {}


def test_a_hang_logged_while_closing_says_how_long_the_quit_ran_and_who_asked(
        app_dir, monkeypatch):
    """Every 2.15.0 not-responding exit was mid-quit, a second or so after the last
    check-in: Windows ended the quit. How long the quit had run, and whether Task
    Manager's End task asked for it, tell a slow quit from a hung one."""
    events = exitwatch.parse_events(
        _hang_event("Top level window is idle", "2026-01-02T03:04:05.1234567Z"), 0x1F40)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    w = exitwatch.start(app_dir)
    exitwatch.task_manager()
    exitwatch.quitting()
    state, native = exitwatch.read_last(app_dir)
    w._stop.set()
    event_at = 1767323045.0
    state.update(pid=0x1F40, started=event_at - 400, alive=event_at - 1,
                 quit_at=event_at - 3)
    event, path = exitwatch.check_last(app_dir, state, native, {"name": "unclean_exit"})
    attrs = event["attrs"]
    assert attrs["why"] == "not-responding" and attrs["closing"] == "yes"
    assert attrs["closed_by"] == "task-manager"
    assert attrs["closing_s"] == 3 and attrs["silent_s"] == 1
    assert "Task Manager" in path.read_text(encoding="utf-8")


def test_a_hang_logged_after_windows_asked_the_app_to_close_is_windows_ending_it(
        app_dir, monkeypatch):
    """A log-off, restart or installer asks first (the window answered, so it wasn't
    hung), then ends a quit that runs past its wait, which Windows can log as an
    Application Hang: like the same end with no hang logged, not the app's problem."""
    events = [{"kind": "not-responding", "code": "", "module": "", "offset": "",
               "hang_type": "top-level-window-is-idle", "at": 200.0}]
    state = {"quitting": True, "closed_by_windows": True, "alive": 199, "quit_at": 197}
    assert exitwatch.diagnose(state, "", events, 0) == ("windows-closed", "")
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    assert exitwatch.check_last(app_dir, state, "", {"name": "unclean_exit"}) == (None, None)


def test_a_quit_step_is_on_disk_at_once_not_at_the_next_check_in(app_dir, monkeypatch):
    """Task Manager's End task ends the app about half a second after it asks: the
    step the quit is on must be saved by then, not at the next check-in (QUITTING_BEAT_S
    later), or the report can't say where the quit was. Saved by the check-in's own
    thread, still: no disk on the window's thread."""
    monkeypatch.setattr(exitwatch, "QUITTING_BEAT_S", 30.0)
    w = exitwatch.start(app_dir)
    exitwatch.task_manager()
    exitwatch.quitting()
    for step in ("cfg.save", "Engine.shutdown"):
        exitwatch.quitting_step(step)
        seen, deadline = "", time.time() + 2
        while seen != step and time.time() < deadline:
            seen = exitwatch.read_last(app_dir)[0].get("quit_step", "")
            time.sleep(0.01)
        assert seen == step
    w.stopped()


def test_a_quit_step_is_saved_though_a_scanner_has_the_file_open(app_dir, monkeypatch):
    """Windows won't replace a file something has open (a virus scan, a backup): that save
    was dropped, and an app ended before the next check-in never said where its quit was."""
    monkeypatch.setattr(exitwatch, "QUITTING_BEAT_S", 30.0)
    w = exitwatch.start(app_dir)
    exitwatch.quitting()
    with open(app_dir / exitwatch.STATE, encoding="utf-8"):
        exitwatch.quitting_step("cfg.save")
        time.sleep(0.2)
    seen, deadline = "", time.time() + 2
    while seen != "cfg.save" and time.time() < deadline:
        time.sleep(0.05)
        seen = exitwatch.read_last(app_dir)[0].get("quit_step", "")
    w.stopped()
    assert seen == "cfg.save"


def test_a_quit_windows_ended_as_not_responding_says_which_step_it_was_on():
    """A hang Windows logs mid-quit names the quit's step (the window's hang watch is
    off by then, so there's never a stuck line); a stuck line still comes first."""
    events = [{"kind": "not-responding", "code": "", "module": "", "offset": ""}]
    state = {"quitting": True, "quit_step": "Engine.shutdown"}
    assert exitwatch.diagnose(state, "", events, 0) == ("not-responding", "Engine.shutdown")
    state["stuck_where"] = "soundboard/core/app.py:12"
    assert exitwatch.diagnose(state, "", events, 0) == (
        "not-responding", "soundboard/core/app.py:12")
    assert exitwatch.diagnose({"quit_step": "Engine.shutdown"}, "", events, 0) == (
        "not-responding", "")   # (a step from a quit that wasn't on: not trusted)


# ------------------------------------------------- what "ended" used to hide

def _ran(app_dir, **state):
    """A run that left its marks behind: running.txt and (with `state`) the black box."""
    (app_dir / usage.RUNNING).write_text("9.9.9", encoding="utf-8")
    now = time.time()
    (app_dir / exitwatch.STATE).write_text(json.dumps(
        {"version": "9.9.9", "pid": 42, "started": now - 600, "alive": now - 500,
         "stuck_s": 0, "quitting": False, "run": "r-0123456789ab", **state}), encoding="utf-8")


def _quiet_windows(monkeypatch, log="on", booted=0.0, signed_in=0.0):
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: booted)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: signed_in)
    monkeypatch.setattr(exitwatch, "crash_log", lambda: log, raising=False)


def _why(app_dir):
    state, native = exitwatch.read_last(app_dir)
    event, _ = exitwatch.check_last(app_dir, state, native,
                                    usage.event("unclean_exit", version="9.9.9"))
    return event and event["attrs"]


@pytest.mark.parametrize("left", ["zeros", "nothing"])
def test_a_power_cut_that_took_the_black_box_is_not_ended(app_dir, monkeypatch, left):
    """A real power cut (2.16.0, in a virtual PC): running.txt was there, and last-run.json
    came back as zeros (or not at all), written just before the PC started again. It was
    counted as "ended", with nothing else known."""
    _ran(app_dir)
    box = app_dir / exitwatch.STATE
    box.write_bytes(bytes(221)) if left == "zeros" else box.unlink()
    _quiet_windows(monkeypatch, booted=time.time() + 5)
    assert _why(app_dir) is None


def test_a_lost_black_box_without_a_restart_says_so(app_dir, monkeypatch):
    _ran(app_dir)
    import os
    now = time.time()
    (app_dir / exitwatch.STATE).write_bytes(bytes(221))
    os.utime(app_dir / usage.RUNNING, (now - 90, now - 90))
    os.utime(app_dir / exitwatch.STATE, (now - 60, now - 60))
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0, raising=False)
    _quiet_windows(monkeypatch, booted=now - 9000)
    attrs = _why(app_dir)
    assert {k: v for k, v in attrs.items() if k not in ("again_by", "again_s", "signed_in_s")} == {
        "version": "9.9.9", "why": "ended", "box": "blank", "crash_log": "on", "lasted_s": 30}


def test_end_task_is_remembered_even_before_shutdown_starts(app_dir, monkeypatch):
    # End task is recorded before the tray icon is hidden and shutdown begins.
    now = time.time()
    _ran(app_dir, started=now - 300, alive=now - 120, task_manager=True)
    _quiet_windows(monkeypatch, booted=now - 9000, signed_in=now - 6000)
    attrs = _why(app_dir)
    assert attrs["why"] == "ended" and "closing" not in attrs
    assert attrs["closed_by"] == "task-manager"


def test_signing_out_right_after_the_start_is_not_ended(app_dir, monkeypatch):
    """Started with Windows and signed out while it was still loading: Windows ends it
    without a word it could note down, and the PC never started again. So every such run
    was counted as "ended", as if something had killed it."""
    now = time.time()
    _ran(app_dir, started=now - 60, alive=now - 60)
    _quiet_windows(monkeypatch, booted=now - 9000, signed_in=now - 40)
    assert _why(app_dir) is None


def test_ended_says_how_it_was_opened_and_how_soon_again(app_dir, monkeypatch):
    """A run into the tray that was gone in seconds: nothing said whether that was right
    after signing in, or what had opened it."""
    from soundboard.core.diagnostics import openedby
    now = time.time()
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0)
    monkeypatch.setattr(exitwatch.usageevents, "since_start", lambda at=None: 5.0)
    monkeypatch.setattr(openedby, "by", lambda: "explorer")
    _ran(app_dir, started=now - 35, alive=now - 35, opened="tray", opened_by="script")
    _quiet_windows(monkeypatch, booted=now - 9000, signed_in=now - 7235)
    attrs = _why(app_dir)
    assert (attrs["why"], attrs["opened"], attrs["opened_by"]) == ("ended", "tray", "script")
    assert attrs["again_by"] == "explorer"
    assert attrs["signed_in_s"] in (7199, 7200) and attrs["again_s"] in (29, 30)
    # only our own words, whatever the file holds
    _ran(app_dir, opened="C:\\x", opened_by="game.exe")
    attrs = _why(app_dir)
    assert "opened" not in attrs and "opened_by" not in attrs


def test_a_qt_fatal_windows_never_logged_is_a_crash(app_dir, monkeypatch):
    """With Windows' error reporting service off nothing is logged, and Qt's own last
    words were sent under "ended"."""
    _ran(app_dir)
    (app_dir / exitwatch.QT_FATAL).write_text(
        "message: Cannot create window: no screens available\nthread: MainThread\n"
        "frame: soundboard/ui/kit/toast.py:12:show\n", encoding="utf-8")
    _quiet_windows(monkeypatch, log="off")
    attrs = _why(app_dir)
    assert (attrs["why"], attrs["detail"]) == ("native-crash",
                                              "qt-fatal@soundboard/ui/kit/toast.py:12")


@pytest.mark.parametrize("log", ["on", "off", "unread"])
def test_ended_says_whether_windows_would_have_logged_a_crash(app_dir, monkeypatch, log):
    _ran(app_dir)
    _quiet_windows(monkeypatch, log=log)
    attrs = _why(app_dir)
    assert (attrs["why"], attrs["crash_log"]) == ("ended", log)
    assert "box" not in attrs and "exited" not in attrs


def test_a_crash_windows_logs_a_moment_later_is_found(app_dir, monkeypatch):
    """Opened again at once after a crash: Windows' entry can come a second later."""
    _ran(app_dir, alive=time.time() - 3)
    _quiet_windows(monkeypatch)
    answers = [[], [{"kind": "windows-error", "code": "fast-fail", "module": "Qt6Core.dll"}]]
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: answers.pop(0))
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0, raising=False)
    assert _why(app_dir)["why"] == "windows-error"


DYING_APP = r'''
import ctypes, faulthandler, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from soundboard.core.diagnostics import exitwatch
from soundboard.core.reports import usagereports
d = Path(sys.argv[2])
exitwatch.read_last(d); exitwatch.arm_early(d)
usagereports.mark_running(d); exitwatch.start(d)
if sys.argv[3] == "python-fatal":
    ctypes.pythonapi.Py_FatalError(b"a made up one")
if sys.argv[3] == "clean":
    usagereports.mark_stopped(d); exitwatch.stopped()
'''


def _dies(app_dir, way):
    exe = Path(sys.base_prefix) / "pythonw.exe"   # no console: as the built app
    subprocess.run([str(exe), "-c", DYING_APP, str(Path(exitwatch.__file__).parents[3]),
                    str(app_dir), way], timeout=60, creationflags=0x00000008)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own C library")
def test_a_python_fatal_error_is_kept(app_dir, monkeypatch):
    """Python switches faulthandler off, writes its last words to an error stream a
    windowed app doesn't have, and aborts with nothing in Windows' log: always "ended"."""
    _dies(app_dir, "python-fatal")
    _quiet_windows(monkeypatch)
    attrs = _why(app_dir)
    assert (attrs["why"], attrs["detail"]) == ("native-crash", "a-made-up-one")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own C library")
def test_python_ending_without_a_quit_says_so_and_a_clean_one_leaves_nothing(
        app_dir, monkeypatch):
    _quiet_windows(monkeypatch)
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0, raising=False)
    _dies(app_dir, "return")
    attrs = _why(app_dir)
    assert (attrs["why"], attrs["exited"]) == ("ended", "yes")
    _dies(app_dir, "clean")
    assert list(app_dir.glob("*.txt")) == [] and not (app_dir / exitwatch.STATE).exists()


def test_a_quit_cut_off_says_how_long_each_slow_step_took(app_dir, monkeypatch):
    """`closing_s` runs to when Windows wrote its log, seconds after End task had stopped
    the app: a quit cut off half a second in was read as one that took 6 s. The report has
    the app's own clock too, with each slow step's seconds."""
    now = [100.0]
    monkeypatch.setattr(exitwatch, "time", SimpleNamespace(
        monotonic=lambda: now[0], time=lambda: 1767323000.0 + now[0],
        strftime=time.strftime, localtime=time.localtime))
    w = exitwatch.start(app_dir)
    exitwatch.task_manager()
    exitwatch.quitting()

    def on_disk(step):
        end = time.monotonic() + 5
        while (exitwatch.read_last(app_dir)[0].get("quit_step") != step
               and time.monotonic() < end):
            time.sleep(0.01)
    for step, took in (("MoveControl.shut_down", 0.1), ("Config.save", 4.1), ("tor.shutdown", 1)):
        exitwatch.quitting_step(step)
        on_disk(step)
        now[0] += took
    exitwatch.quitting_step("MainWindow._finish_count_at_quit")
    on_disk("MainWindow._finish_count_at_quit")
    state, _native = exitwatch.read_last(app_dir)
    w._stop.set()
    w._wake.set()
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "not-responding", "code": "", "module": "", "offset": "",
         "at": state["quit_at"] + 11}])
    event, path = exitwatch.check_last(app_dir, state, "", {"name": "unclean_exit"})
    attrs = event["attrs"]
    assert attrs["closing_step"] == "MainWindow._finish_count_at_quit"
    assert attrs["closing_step_s"] == 0
    assert attrs["closing_ran_s"] == 5.2 and attrs["closing_s"] == 11
    assert attrs["closing_slow"] == ["Config.save:4.1", "tor.shutdown:1.0"]
    assert "Config.save:4.1" in path.read_text(encoding="utf-8")
    # nothing but our own step names and plain numbers is ever sent
    assert exitwatch.quit_attrs({"quit_slow": {"C:/x y": 2, "Config.save": "z"},
                                 "quit_step": "Config.save", "quit_step_s": "9",
                                 "quit_at": "?", "alive": 1}) == {}


# ------------------------------------------------------------------- the PC's memory

def test_a_crash_says_how_much_memory_was_left(app_dir, monkeypatch):
    """Qt ends the app when Windows has no memory left (Qt6Gui.dll, or a C++ exception):
    without these numbers it looks the same as a bug of ours."""
    from soundboard.core.diagnostics import hangwatch
    left = [900 << 20, 3 << 20, 40 << 20]
    monkeypatch.setattr(hangwatch, "memory_left",
                        lambda: left.pop(0) if len(left) > 1 else left[0])
    monkeypatch.setattr(hangwatch, "own_memory",
                        lambda: hangwatch.OwnMemory(310 << 20, None, 0))
    monkeypatch.setattr(exitwatch, "HEARTBEAT_S", 0.02)
    exitwatch.start(app_dir)
    state, deadline = {}, time.time() + 5
    while state.get("memory", {}).get("left") != 40 and time.time() < deadline:
        time.sleep(0.02)
        state, _ = exitwatch.read_last(app_dir)
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "cpp-exception", "module": "KERNELBASE.dll",
         "offset": "0xc56ca"}])
    event, path = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    attrs = event["attrs"]
    assert (attrs["left_mb"], attrs["left_low_mb"], attrs["app_mb"]) == (40, 3, 310)
    assert "Memory:   left_mb 40, left_low_mb 3, app_mb 310" in path.read_text(encoding="utf-8")


def _drawing_buffer(tmp_path, spoil: str) -> tuple[dict, str]:
    """A real window whose drawing buffer Windows refuses after `spoil`, in a process of its
    own with the app's own message handler and black box: (what the next start sends, the
    saved report)."""
    script = tmp_path / "buffer.py"
    script.write_text(textwrap.dedent(f"""
        import ctypes, pathlib, sys
        sys.path.insert(0, {str(Path(exitwatch.__file__).parents[3])!r})
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QWidget
        from soundboard.core.diagnostics import applog, exitwatch
        folder = pathlib.Path({str(tmp_path)!r})
        app = QApplication([])
        applog.install_hooks(folder / applog.LOG_NAME, "9.9.9")
        exitwatch.start(folder)
        w = QWidget()
        w.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        w.setAttribute(Qt.WA_ShowWithoutActivating)
        w.setAttribute(Qt.WA_TranslucentBackground)   # see-through and empty: nothing shows
        w.move(-9000, -9000)
        size = 300, 200
        """) + textwrap.dedent(spoil) + textwrap.dedent("""
        w.resize(*size)
        w.show()
        for _ in range(50):
            app.processEvents()
        """), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(script)], timeout=60, capture_output=True,
                       env={**os.environ, "QT_QPA_PLATFORM": "windows"})
    assert r.returncode & 0xFFFFFFFF == 0xC0000409, (hex(r.returncode), r.stderr)
    state, native = exitwatch.read_last(tmp_path)
    event, path = exitwatch.check_last(tmp_path, state, native, usage.event("unclean_exit"))
    assert event["attrs"]["qt_fatal"] == "createdib-createdibsection-failed"
    return event["attrs"], path.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' drawing buffers")
def test_a_window_qt_cant_draw_says_which_limit_was_hit(app_dir, tmp_path, monkeypatch):
    """Qt says the same words, "CreateDIBSection failed", with no GDI objects left and for
    a window of an impossible size: the numbers beside them tell the two apart."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [
        {"kind": "windows-error", "code": "fast-fail", "module": "Qt6Core.dll"}])
    full, huge = tmp_path / "full", tmp_path / "huge"
    full.mkdir()
    huge.mkdir()
    out, text = _drawing_buffer(full, """
        make = ctypes.windll.gdi32.CreateRectRgn
        while make(0, 0, 1, 1):
            pass
        """)
    assert out["gdi_objects"] > 9_000 and out["user_objects"] < 1_000
    assert (out["buffer_w"], out["buffer_h"]) == (300, 200)
    assert out["left_mb"] > 0 and out["app_mb"] > 0
    assert f"gdi_objects {out['gdi_objects']}" in text
    out, _text = _drawing_buffer(huge, "size = 40_000, 30_020")
    assert out["gdi_objects"] < 1_000
    assert (out["buffer_w"], out["buffer_h"]) == (40_000, 30_000)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' object counts")
def test_a_second_thread_gets_the_object_counts_too(monkeypatch):
    """Qt can end the app while the heartbeat's thread is still looking the Windows calls
    up: the report then went without the counts."""
    import ctypes
    from soundboard.core.diagnostics import procdetail
    monkeypatch.setattr(procdetail, "_api", None)
    real, seen = ctypes.WinDLL, []

    def slow(*a, **k):   # what another thread is told in the middle of it
        if not seen:
            seen.append(None)
            seen[0] = procdetail.gui_objects()
        return real(*a, **k)
    monkeypatch.setattr(ctypes, "WinDLL", slow)
    assert procdetail.gui_objects() is not None
    assert seen[0] is not None


def test_the_buffer_size_comes_only_from_qts_own_words():
    size = exitwatch._buffer_size
    assert size("createDIB: CreateDIBSection failed (1872x1057, format: 6)") == {
        "buffer_w": 1900, "buffer_h": 1100}
    assert size("Cannot create window (1872x1057)") == {} == size("")
    assert exitwatch.qt_fatal_attrs({"qt_fatal": {
        "message": "createDIB: CreateDIBSection failed (12x40, format: 6)"}}) == {
        "qt_fatal": "createdib-createdibsection-failed", "buffer_w": 0, "buffer_h": 0}


def test_the_numbers_at_the_end_win_over_the_last_heartbeats(app_dir, monkeypatch):
    """A heartbeat is up to 30 s old: what was left when Qt gave up is what counts."""
    monkeypatch.setattr(exitwatch, "memory_now", lambda: {"left": 2, "app": 900, "gdi": 9_990})
    exitwatch.note_qt_fatal(app_dir, "createDIB: CreateDIBSection failed (9x9, format: 6)")
    (app_dir / exitwatch.STATE).write_text(json.dumps({"run": "r-0123456789ab", "memory": {
        "left": 800, "low": 700, "app": 300, "gdi": 60, "user": 70}}), "utf-8")
    state, _ = exitwatch.read_last(app_dir)
    assert exitwatch.memory_attrs(state) == {"left_mb": 2, "left_low_mb": 2, "app_mb": 900,
                                             "gdi_objects": 9_990, "user_objects": 70}


@pytest.mark.parametrize("memory", [None, "full", {}, {"left": "C:\\x", "low": -1, "app": True}])
def test_memory_numbers_that_make_no_sense_are_left_out(memory):
    assert exitwatch.memory_attrs({"memory": memory}) == {}


# ----------------------------------------------------------- a run told only once

def _start_again(app_dir):
    """What a start does with the last run: read it, mark this one, explain it."""
    last = exitwatch.read_last(app_dir)
    unclean = usage.mark_running(app_dir)
    return exitwatch.check_last(app_dir, *last, unclean)[0]


def test_a_run_is_told_once_when_its_file_cant_be_replaced(app_dir, monkeypatch):
    """last-run.json held by another program stays the old run's: every start after it
    reported that same run again (one stuck quit was counted three times)."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0)
    now = time.time() - 9000
    (app_dir / exitwatch.STATE).write_text(json.dumps({
        "version": "2.16.0", "pid": 1, "run": "r-0123456789ab", "started": now - 535,
        "alive": now, "quitting": True, "quit_step": "AlertControl.discord_quit"}), "utf-8")
    (app_dir / "running.txt").write_text("2.16.0", "utf-8")
    first = _start_again(app_dir)
    assert first["from_run"] == "r-0123456789ab" and first["attrs"]["lasted_s"] == 535
    for _ in range(2):   # (the runs since couldn't write theirs, and were ended)
        again = _start_again(app_dir)
        assert "from_run" not in again and "lasted_s" not in again["attrs"]
        assert (again["attrs"]["why"], again["attrs"]["box"]) == ("ended", "old")
    # one that could write it is explained as always
    (app_dir / exitwatch.STATE).write_text(json.dumps({
        "pid": 2, "run": "r-ba9876543210", "started": now, "alive": now + 60}), "utf-8")
    assert _start_again(app_dir)["from_run"] == "r-ba9876543210"


@pytest.mark.parametrize("boot, logon, said", [(0, 0, None), (5000, 0, "yes"), (0, 5000, "yes"),
                                               (900, 900, None)])
def test_a_quit_cut_off_says_whether_the_pc_restarted(app_dir, monkeypatch, boot, logon, said):
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: float(boot))
    monkeypatch.setattr(exitwatch, "logon_time", lambda: float(logon))
    state = {"pid": 1, "started": 900.0, "alive": 1000.0, "quitting": True}
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["why"] == "while-closing"
    assert event["attrs"].get("pc_restarted") == said


@pytest.mark.parametrize("boot, said", [(0, None), (5000, "yes")])
def test_a_run_that_ended_frozen_says_for_how_long_and_whether_the_pc_restarted(
        app_dir, monkeypatch, boot, said):
    """Ended within seconds of the freeze, or after minutes of it, or by the PC going down:
    all three read the same before."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: float(boot))
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    state = {"pid": 1, "started": 100.0, "alive": 1000.0, "stuck_s": 95.4}
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert (event["attrs"]["why"], event["attrs"]["stuck_s"]) == ("frozen", 95)
    assert event["attrs"].get("pc_restarted") == said


def test_only_a_frozen_run_says_how_long_the_window_was_stuck(app_dir, monkeypatch):
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "LOOK_AGAIN_S", 0)
    state = {"pid": 1, "started": 100.0, "alive": 1000.0, "stuck_s": 0.0}
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["why"] == "ended" and "stuck_s" not in event["attrs"]


STUCK = ["soundboard/features/routing/routecontrol.py:86:set_route",
         "engine/playback/engineparts.py:181:held"]


@pytest.mark.parametrize("events, why", [([], "frozen"), (
    [{"kind": "not-responding", "code": "", "module": "", "offset": ""}], "not-responding")])
def test_a_run_that_ended_frozen_says_what_led_there(app_dir, monkeypatch, events, why):
    """The line alone was the lock every device call waits at: never who had called it."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)
    monkeypatch.setattr(exitwatch, "boot_time", lambda: 0.0)
    monkeypatch.setattr(exitwatch, "logon_time", lambda: 0.0)
    w = exitwatch.start(app_dir)
    many = [f"soundboard/x.py:{n}:f" for n in range(30)]
    w.note_stuck("engine/playback/engineparts.py:181", 6.0, many + STUCK)
    state, _ = exitwatch.read_last(app_dir)
    event, text = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["why"] == why
    assert event["attrs"]["stack"] == (many + STUCK)[-usage.usageevents.MAX_STACK:]
    w.note_unstuck()   # it answered again: a later end isn't about this
    assert "stuck_stack" not in exitwatch.read_last(app_dir)[0]
    w.stopped()


@pytest.mark.parametrize("stack", [
    None, "soundboard/x.py:1:f", 7, STUCK[-1:],
    [r"D:\private\x.py:1:f", "other/x.py:1:f", 5, None, "soundboard/x.py:1:f Bob's"]])
def test_only_our_own_lines_are_sent_as_the_way_there(app_dir, monkeypatch, stack):
    """last-run.json is a file anyone can edit: nothing but our files, lines and functions."""
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    state = {"pid": 1, "started": 100.0, "alive": 1000.0, "stuck_s": 95.4,
             "stuck_where": "engine/playback/engineparts.py:181", "stuck_stack": stack}
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert event["attrs"]["why"] == "frozen" and "stack" not in event["attrs"]


def _event(provider, number, *data, at="2026-12-26T19:00:29.0000000Z"):
    d = "".join(f"<Data>{x}</Data>" for x in data)
    return ('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
            f"<System><Provider Name='{provider}'/><EventID>{number}</EventID>"
            f"<TimeCreated SystemTime='{at}'/></System><EventData>{d}</EventData></Event>")


def test_a_native_crash_says_its_whole_stack(app_dir, monkeypatch):
    """`detail` is our deepest line. One PC's crash there was in what that line had called
    (the log, Windows' audio), and nothing said which."""
    native = ("Windows fatal exception: access violation\n\n"
              "Stack (most recent call first):\n"
              '  File "logging\\__init__.py", line 1777 in isEnabledFor\n'
              '  File "soundboard\\core\\app.py", line 278 in modules_prune\n'
              '  File "threading.py", line 994 in run\n'
              r'  File "D:\\Other\\bob\\secret.py", line 3 in mine' "\n")
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    event, _ = exitwatch.check_last(app_dir, {}, native, usage.event("unclean_exit"))
    assert event["attrs"]["detail"] == "access-violation@soundboard/core/app.py:278"
    assert event["attrs"]["trace"] == ["<outside>", "threading:994:run",
                                       "soundboard/core/app.py:278:modules_prune",
                                       "logging:1777:isEnabledFor"]
    assert "bob" not in json.dumps(event)


def test_a_crash_between_two_heartbeats_says_when_it_was(app_dir, monkeypatch):
    """A crash 29 s in was counted as "0 s": only the heartbeats' time was looked at."""
    data = ["OnionBoard.exe", "2.16.0.0", "0", "python313.dll", "3.13", "0", "c0000005",
            "0000000000157469", "0x1f40"]
    events = exitwatch.parse_events(_event("Application Error", 1000, *data), 0x1F40)
    crashed = events[0]["at"]
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: events)

    def lasted(started, alive):
        state = {"started": crashed - started, "alive": crashed - alive}
        event, _ = exitwatch.check_last(app_dir, state, _native(), usage.event("unclean_exit"))
        return event["attrs"]["lasted_s"]
    assert lasted(29, 29) == 29
    assert lasted(330, 12) == 330
    assert lasted(900, 600) == 300   # another time's: the heartbeat is what's known
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    assert lasted(60, 30) == 30


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own log")
def test_a_native_crash_says_if_the_pc_itself_is_in_trouble(app_dir, monkeypatch, this_pc):
    logs = {"Application": "".join((
                _event("Application Error", 1000, "OnionBoard.exe", "2.16.0"),
                _event("Application Error", 1000, "secretgame.exe", "1"),
                _event("Application Error", 1000, "SecretGame.exe", "1"),
                _event("Application Error", 1000, "firefox.exe", "1"))),
            "System": "".join((
                _event("Microsoft-Windows-WHEA-Logger", 19, "x"),
                _event("Microsoft-Windows-WHEA-Logger", 47, "x"),
                _event("Microsoft-Windows-WER-SystemErrorReporting", 1001, "0x1a")))}
    monkeypatch.setattr(exitwatch, "_event_log", lambda name, which, most: logs[name])
    monkeypatch.setattr(exitwatch, "windows_events", lambda pid: [])
    monkeypatch.setattr(exitwatch, "pc_attrs", this_pc)
    state = {"other_dlls": 3}
    event, path = exitwatch.check_last(app_dir, state, _native(), usage.event("unclean_exit"))
    assert {k: v for k, v in event["attrs"].items() if k.startswith(("pc_", "other_"))} == {
        "other_dlls": 3, "pc_crashes": 3, "pc_crashed_apps": 2, "pc_blue_screens": 1,
        "pc_hw_errors": 2}
    assert "secretgame" not in json.dumps(event).lower()
    assert "Other programs' files inside it: 3" in path.read_text(encoding="utf-8")
    # only a native crash's
    event, _ = exitwatch.check_last(app_dir, state, "", usage.event("unclean_exit"))
    assert not [k for k in event["attrs"] if k.startswith(("pc_", "other_"))]
    # a log that doesn't answer says nothing, rather than none
    monkeypatch.setattr(exitwatch, "_event_log", lambda name, which, most: None)
    assert this_pc() == {}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own log")
def test_windows_understands_what_its_log_is_asked(this_pc):
    """The real wevtutil: a question it can't read is an error, not "no crashes"."""
    said = this_pc()
    assert set(said) == {"pc_crashes", "pc_crashed_apps", "pc_blue_screens", "pc_hw_errors"}
    assert all(isinstance(v, int) and 0 <= v <= exitwatch.PC_EVENTS for v in said.values())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' list of loaded files")
def test_only_other_programs_files_are_counted(tmp_path, monkeypatch):
    import ctypes
    import shutil

    from soundboard.core.diagnostics import nativewhere
    before = nativewhere.others(tmp_path / "app")
    copy = tmp_path / "their" / "overlay.dll"
    copy.parent.mkdir()
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "version.dll", copy)
    dll = ctypes.WinDLL(str(copy))
    try:
        assert nativewhere.others(tmp_path / "app") == before + 1
        assert nativewhere.others(tmp_path / "their") == before   # the app's own folder
        w = SimpleNamespace(dir=tmp_path, state={}, _beats=0)   # (no heartbeat thread)
        note = exitwatch.ExitWatch._note_others
        note(w)
        assert exitwatch.other_dlls_attrs(w.state)["other_dlls"] >= before
        asked = []   # it takes a while: at the start, the first heartbeat, then now and then
        monkeypatch.setattr(nativewhere, "others", lambda _dir: asked.append(w._beats) or 7)
        for _ in range(3 * exitwatch.OTHERS_EVERY):
            note(w)
        assert asked == [2, 11, 21, 31]
    finally:
        free = ctypes.WinDLL("kernel32").FreeLibrary
        free.argtypes = (ctypes.c_void_p,)
        free(dll._handle)


def test_the_security_page_lists_every_number_a_native_crash_sends():
    said = (Path(__file__).resolve().parents[2] / "SECURITY.md").read_text(encoding="utf-8")
    for name in ("trace", "other_dlls", "pc_crashes", "pc_crashed_apps", "pc_blue_screens",
                 "pc_hw_errors", "offset", "discord_tables", "lasted_s"):
        assert f"`{name}`" in said, name
