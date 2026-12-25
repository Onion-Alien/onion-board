"""bootmark.py: the start-up breadcrumb that catches a start that never made it."""
from __future__ import annotations

import os

import pytest

from soundboard.core.startup import bootmark, earlystart


@pytest.fixture(autouse=True)
def _no_early_loading_screen(monkeypatch):
    """Tests here run main.py in this process: never its early loading screen (the real
    single-instance lock, a QApplication, the stall watch): tests/core/test_earlystart.py."""
    monkeypatch.setattr(earlystart, "show", lambda *a, **k: False)


def test_a_leftover_breadcrumb_names_the_run(tmp_path):
    assert bootmark.read(tmp_path) == ("", 0)   # nothing to say
    path = bootmark.mark("1.9.28", tmp_path)
    assert path == tmp_path / bootmark.NAME
    assert bootmark.read(tmp_path) == ("1.9.28", os.getpid())
    bootmark.clear(tmp_path)
    assert bootmark.read(tmp_path) == ("", 0)
    assert not (tmp_path / bootmark.NAME).exists()


def test_start_reads_the_last_run_before_leaving_this_one(tmp_path):
    bootmark.mark("1.9.27", tmp_path)     # the run before, still here
    bootmark.start("1.9.28", tmp_path)    # this run: read then replace
    assert bootmark.previous() == ("1.9.27", os.getpid())
    assert bootmark.read(tmp_path) == ("1.9.28", os.getpid())
    bootmark.clear(tmp_path)              # this run reached its running state
    bootmark.start("1.9.28", tmp_path)    # so the next run has nothing to explain
    assert bootmark.previous() == ("", 0)


def test_a_broken_or_odd_file_is_ignored(tmp_path):
    for text in ("not json", "", "{}", '{"version": ""}', '{"version": "<script>"}',
                 '{"version": 12}'):
        (tmp_path / bootmark.NAME).write_text(text, encoding="utf-8")
        assert bootmark.read(tmp_path) == ("", 0)


def test_clear_is_harmless_when_there_is_nothing(tmp_path):
    bootmark.clear(tmp_path)
    bootmark.clear(tmp_path)


def test_every_one_off_command_leaves_no_breadcrumb():
    """Each command app.main() handles and exits before the breadcrumb is cleared (the
    installer's --install-addon, say) is in main.py's _ONE_OFF, or the next normal start
    counts a startup-failed for a run that only did its job."""
    import re
    from pathlib import Path

    from soundboard.core import app
    assert list(app.ONE_OFF_COMMANDS) == list(bootmark.ONE_OFF)
    root = Path(__file__).resolve().parent.parent.parent
    assert "bootmark.ONE_OFF" in (root / "main.py").read_text(encoding="utf-8")
    # nothing else in main() looks at a "--flag" before the breadcrumb is cleared, however
    # it's written (a one-off command there would leave a breadcrumb behind)
    src = (root / "soundboard" / "core" / "app.py").read_text(encoding="utf-8")
    body = src[src.index("\ndef main():"):]
    early = body[:body.index("from soundboard.core.startup import bootmark")]
    assert "ONE_OFF_COMMANDS" in early
    assert not re.findall(r'"--[a-z-]+"', early), re.findall(r'"--[a-z-]+"', early)


def test_the_installers_mark_says_files_are_being_replaced(tmp_path):
    """tools/packaging/installer/OnionBoard.iss leaves installing.txt beside the exe while
    it replaces the files; a fresh one means "installing now",
    one left by a setup that died doesn't."""
    assert not bootmark.installing(tmp_path)
    mark = tmp_path / bootmark.INSTALLING
    mark.write_text("setup", encoding="utf-8")
    made = mark.stat().st_mtime
    assert bootmark.installing(tmp_path, now=made + 5)
    assert not bootmark.installing(tmp_path, now=made + bootmark.INSTALLING_STALE_S + 1)
    assert not bootmark.installing()   # from source (not frozen): never


def _run_main(monkeypatch, tmp_path, argv, app_module):
    """main.py as the installed app (frozen, OnionBoard.exe in tmp_path), with
    soundboard.core.app swapped for `app_module` so nothing real starts."""
    import runpy
    import sys
    from pathlib import Path
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OnionBoard.exe"))
    monkeypatch.setattr(sys, "argv", ["OnionBoard.exe", *argv])
    monkeypatch.setitem(sys.modules, "soundboard.core.app", app_module)
    started = []
    monkeypatch.setattr(bootmark, "start", lambda *a, **k: started.append(a))
    root = Path(__file__).resolve().parent.parent.parent
    runpy.run_path(str(root / "main.py"), run_name="__main__")
    return started


def test_started_while_the_installer_replaces_files_it_quits_quietly(monkeypatch, tmp_path):
    """A double-click while an update installed loaded half-copied libraries: Python's
    "Unhandled exception in script" box (ImportError: shiboken6/libshiboken does not
    exist), one per click. Now it quits at once; the installer opens it when it's done."""
    import types

    import pytest
    ran = []
    app = types.ModuleType("soundboard.core.app")
    app.main = lambda: ran.append(1)
    (tmp_path / bootmark.INSTALLING).write_text("setup", encoding="utf-8")
    with pytest.raises(SystemExit) as out:
        _run_main(monkeypatch, tmp_path, [], app)
    assert out.value.code == 0 and ran == []
    # the installer's own helper commands still run while it installs
    assert _run_main(monkeypatch, tmp_path, ["--usage-count", "off"], app) == [] and ran == [1]
    # no installer: the app starts as always
    (tmp_path / bootmark.INSTALLING).unlink()
    ran.clear()
    assert _run_main(monkeypatch, tmp_path, [], app) and ran == [1]


def test_files_replaced_while_it_loads_quit_quietly_too(monkeypatch, tmp_path):
    """The mark came while the heavy import ran: nothing is shown either (without the
    mark, the box says what to do: a real broken install must still say so)."""
    import types

    import pytest

    from soundboard.core.startup import brokenstart
    boxes = []
    monkeypatch.setattr(brokenstart, "_message_box", lambda text: boxes.append(text) or False)
    monkeypatch.setattr(brokenstart, "WAIT_S", 0.0)

    class Half(types.ModuleType):   # its import fails half-way, like half-copied Qt
        def __getattr__(self, name):
            raise ImportError("shiboken6/libshiboken does not exist")

    def mark_then(*a, **k):
        (tmp_path / bootmark.INSTALLING).write_text("setup", encoding="utf-8")
    monkeypatch.setattr(bootmark, "start", mark_then)
    import runpy
    import sys
    from pathlib import Path
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OnionBoard.exe"))
    monkeypatch.setattr(sys, "argv", ["OnionBoard.exe"])
    monkeypatch.setitem(sys.modules, "soundboard.core.app", Half("soundboard.core.app"))
    main_py = str(Path(__file__).resolve().parent.parent.parent / "main.py")
    with pytest.raises(SystemExit) as out:
        runpy.run_path(main_py, run_name="__main__")
    assert out.value.code == 0 and boxes == []
    (tmp_path / bootmark.INSTALLING).unlink()
    monkeypatch.setattr(bootmark, "start", lambda *a, **k: None)
    with pytest.raises(SystemExit) as out:
        runpy.run_path(main_py, run_name="__main__")
    assert out.value.code == 1 and len(boxes) == 1 and "install Onion Board again" in boxes[0]


def test_the_installer_marks_the_files_and_clears_it_before_opening_the_app():
    from pathlib import Path
    iss = (Path(__file__).resolve().parent.parent.parent / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text(encoding="utf-8")
    assert "{app}" + chr(92) + bootmark.INSTALLING in iss
    steps = iss[iss.index("procedure CurStepChanged"):]
    assert steps.index("StartInstallingMark") < steps.index("CheckInternalNotInUse")
    assert "EndInstallingMark" in iss[iss.index("procedure DeinitializeSetup"):]
    # both [Run] lines that open the app clear it first (or the app they open quits)
    run = iss[iss.index("[Run]"):iss.index("[UninstallRun]")]
    opens = [ln for ln in run.splitlines() if not ln.startswith(";") and (
        "postinstall" in ln or "Check: Relaunch" in ln)]
    assert len(opens) == 2 and all("BeforeInstall: EndInstallingMark" in ln for ln in opens)


def test_two_setups_never_replace_the_files_at_once():
    """Opened twice, or by a copy opened during its own update: the second deleted what the
    first had just put in, and the app it opened had no PySide6.QtNetwork (or, with the
    second giving up half-way, 46 of its 465 files). Tried for real with two installers."""
    from pathlib import Path
    iss = (Path(__file__).resolve().parent.parent.parent / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text(encoding="utf-8")

    def body(name):
        at = iss.index(name)
        return iss[at:iss.index("\nend;\n", at)]
    # refused before anything is closed, deleted or marked
    prepare = body("function PrepareToInstall")
    assert prepare.index("if not TakeInstallLock") < prepare.index("StopDiscordHelper")
    assert "DLLGetLastError = 183" in body("function TakeInstallLock")
    # and the refused one never opens the app in the middle of the other's copying
    lock = body("function TakeInstallLock")
    said = [lock.index(s) for s in ("OtherSetup := False", "NewMutex(", "OtherSetup := True")]
    assert said == sorted(said)
    assert "Relaunch and not FilesIn and not OtherSetup and" in body("procedure DeinitializeSetup")
    # let go of with the mark, and never the mark of the setup that came after
    end = body("procedure EndInstallingMark")
    assert "InstallingMark := ''" in end and "CloseHandle(InstallLock)" in end
    # what one cut off half-way left would fail every later update
    check = body("procedure CheckInternalNotInUse")
    assert check.index("_internal.chk") < check.index("InternalFree(Tries)")
    # with no _internal beside it, it's the only copy: put back, before "nothing there, done"
    left = check[check.index("if DirExists(ExpandConstant('{app}\\_internal.chk'))"):]
    both, only = left[:left.index("InternalFree(Tries)")].split("else if RenameFile(", 1)
    assert "if DirExists(ExpandConstant('{app}\\_internal')) then" in both and "DelTree(" in both
    assert "DelTree(" not in only
    assert (check.index("RenameFile(")
            < check.index("if not DirExists(ExpandConstant('{app}\\_internal'))"))


def test_the_uninstaller_removes_the_app_folder_the_mark_made():
    # StartInstallingMark makes {app} itself (ForceDirectories), so Setup finds it there
    # and only removes it on uninstall when told to: an empty folder stayed behind
    from pathlib import Path
    iss = (Path(__file__).resolve().parent.parent.parent / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text(encoding="utf-8")
    mark = iss[iss.index("procedure StartInstallingMark"):]
    assert "ForceDirectories(ExpandConstant('{app}'))" in mark[:mark.index("\nend;\n")]
    dirs = iss[iss.index("\n[Dirs]\n") + 1:]
    dirs = dirs[:dirs.index("\n[")]
    entries = [ln for ln in dirs.splitlines()[1:] if ln and not ln.startswith(";")]
    assert any(ln.startswith('Name: "{app}";') and "uninsalwaysuninstall" in ln
               for ln in entries), entries


def test_the_check_comes_before_anything_a_half_copied_install_can_fail(monkeypatch, tmp_path):
    """Started while the installer copies files, even bootmark (and what it imports) may
    be half there: the mark is checked first, with only os, sys and time."""
    import runpy
    import sys
    from pathlib import Path

    import pytest
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "OnionBoard.exe"))
    monkeypatch.setattr(sys, "argv", ["OnionBoard.exe"])
    import soundboard
    monkeypatch.setitem(sys.modules, "soundboard.core.startup.bootmark", None)  # importing it fails
    monkeypatch.delattr(soundboard, "bootmark", raising=False)
    (tmp_path / bootmark.INSTALLING).write_text("setup", encoding="utf-8")
    main_py = str(Path(__file__).resolve().parent.parent.parent / "main.py")
    with pytest.raises(SystemExit) as out:
        runpy.run_path(main_py, run_name="__main__")
    assert out.value.code == 0


def test_installmark_needs_nothing_but_os_sys_and_time():
    """The installer copies Python itself first (python3*.dll, VCRUNTIME, base_library.zip):
    the check can't need any other library, which may not be copied yet."""
    import ast
    from pathlib import Path

    from soundboard.core.upkeep import installmark
    tree = ast.parse(Path(installmark.__file__).read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
             for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree)
              if isinstance(n, ast.ImportFrom) and n.module}
    assert names <= {"__future__", "os", "sys", "time"}, names
    assert bootmark.ONE_OFF is installmark.ONE_OFF


def test_the_installer_copies_python_first_and_the_exe_last_moving_the_old_aside():
    """A copy stuck on the launcher's "Failed to load Python DLL" box (or started again
    the moment it was closed) kept OnionBoard.exe open: the silent update gave up (Abort)
    and rolled back, leaving no _internal. Now the old exe is renamed out of the way
    (Windows allows that while it runs) after closing what runs from {app}."""
    from pathlib import Path
    bs = chr(92)
    iss = (Path(__file__).resolve().parent.parent.parent / "tools" / "packaging" / "installer"
           / "OnionBoard.iss").read_text(encoding="utf-8")
    files = iss[iss.index("[Files]"):iss.index("[Icons]")]
    lines = [ln for ln in files.splitlines() if ln.startswith("Source:") and "dist" in ln]
    first, rest, last = lines[:3], lines[3], lines[-1]
    assert len(lines) == 5
    excludes = rest.split("Excludes:")[1]
    for want in ("*.dll", "*.pyd", "base_library.zip"):
        assert any(f"_internal{bs}{want}" in ln for ln in first)
        assert f"{bs}_internal{bs}{want}" in excludes   # not copied a second time
    assert f"{bs}{{#AppExeName}}.exe" in excludes
    assert "{#AppExeName}.exe" in last and "BeforeInstall: MoveOldExeAside" in last
    move = iss[iss.index("procedure MoveOldExeAside"):]
    move = move[:move.index("\nend;\n")]
    assert "BoardProcesses(True)" in move and "RenameFile(Exe, Old)" in move
    # the moved exe goes at the end, else at the next install or by the uninstaller
    assert "DeleteOldExe" in iss[iss.index("procedure CurStepChanged"):]
    for section in ("[InstallDelete]", "[UninstallDelete]"):
        part = iss[iss.index(section):]
        part = part[:part.index("\n[", 1)]
        assert "{#AppExeName}.exe.old*" in part, section


def test_start_remembers_when_the_last_breadcrumb_was_left(tmp_path):
    """usage.startup_failed compares it with when Windows last started: a PC shut down
    or restarted while the app loaded isn't a start that failed."""
    bootmark.mark("1.9.27", tmp_path)
    os.utime(tmp_path / bootmark.NAME, (1000.0, 1000.0))
    bootmark.start("1.9.28", tmp_path)
    assert bootmark.previous_at() == 1000.0
    bootmark.clear(tmp_path)
    bootmark.start("1.9.28", tmp_path)
    assert bootmark.previous_at() == 0.0   # nothing left: nothing to date


def test_stepping_aside_for_the_installer_takes_the_breadcrumb_away():
    """main.py quits on its own when the installer is replacing the files mid-import:
    a normal end, so it must not leave the breadcrumb for the next start to count."""
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent.parent / "main.py").read_text(encoding="utf-8")
    after = src[src.index("except Exception as exc:"):]
    block = after[:after.index("raise")]
    assert "bootmark.clear()" in block


def test_a_slow_start_writes_down_where_it_waited(tmp_path):
    import time
    bootmark.watch_stall(tmp_path, seconds=0.1)
    time.sleep(0.4)
    took, path = bootmark.stop_stall()
    assert took >= 0.3 and path == tmp_path / bootmark.STALL_NAME
    assert "test_a_slow_start_writes_down_where_it_waited" in path.read_text(encoding="utf-8")


def test_the_stall_file_names_each_thread_and_starts_fresh(tmp_path):
    import threading
    import time
    (tmp_path / bootmark.STALL_NAME).write_text("the last start's note", encoding="utf-8")
    done = threading.Event()
    t = threading.Thread(target=done.wait, name="splash", daemon=True)
    t.start()
    bootmark.watch_stall(tmp_path, seconds=0.05)
    time.sleep(0.3)
    _took, path = bootmark.stop_stall()
    done.set()
    text = path.read_text(encoding="utf-8")
    assert "(splash):" in text and "the last start's note" not in text
    assert "(startup-stall)" not in text   # not its own stack


def test_a_slow_starts_stacks_are_let_go_of_on_the_ui_thread():
    """Reading the threads' stacks on the watch's own thread could make it the last to hold
    what the code there had in its variables: a Qt object freed there corrupts the heap."""
    import threading
    from soundboard.core.runtime import uigc
    uigc.let_go()
    gone, go, inside = [], threading.Event(), threading.Event()

    class Held:
        def __del__(self):
            gone.append(threading.get_ident())

    def loading():
        held = Held()
        inside.set()
        go.wait(10)
        assert held is not None

    read = bootmark.traceback_of   # the code read finishes while its stack is being read

    def slow_read(frame, frames):
        text = read(frame, frames)
        if "in loading" in text:
            go.set()
            worker.join(10)
        return text
    worker = threading.Thread(target=loading, name="loader", daemon=True)
    worker.start()
    assert inside.wait(10)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bootmark, "traceback_of", slow_read)
        out = []
        watch = threading.Thread(target=lambda: out.append(bootmark._stacks()), daemon=True)
        watch.start()
        watch.join(10)
    assert "(loader)" in out[0]
    uigc.let_go()
    assert gone == [threading.get_ident()]


def test_the_stall_watch_survives_threads_busy_making_frames(tmp_path):
    """faulthandler's dump_traceback_later read the other threads' frames without
    Python's lock while they ran, and crashed the app on a slow start (the splash and
    the UI thread both busy). Snapshots every millisecond while threads start, recurse
    and end: the old watchdog crashed Python on this within seconds."""
    import threading
    import time
    stop = threading.Event()

    def churn(n=0):
        while not stop.is_set():
            if n < 30:
                churn(n + 1)
                return
            [i * i for i in range(50)]

    def deep(n):
        return 0 if n == 0 else deep(n - 1) + 1

    def spawner():
        while not stop.is_set():
            ts = [threading.Thread(target=deep, args=(400,)) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
    workers = [threading.Thread(target=f, daemon=True) for f in (churn, churn, spawner, spawner)]
    for w in workers:
        w.start()
    bootmark.watch_stall(tmp_path, seconds=0.001)
    time.sleep(2.0)
    note = tmp_path / bootmark.STALL_NAME
    deadline = time.monotonic() + 20   # (a busy PC: the first snapshot can take longer)
    while time.monotonic() < deadline and not (
            note.exists() and "churn" in note.read_text(encoding="utf-8")):
        time.sleep(0.05)
    _took, path = bootmark.stop_stall()
    stop.set()
    for w in workers:
        w.join(timeout=5)
    assert path is not None and "churn" in path.read_text(encoding="utf-8")


def test_no_faulthandler_watchdog_in_the_app():
    """dump_traceback_later's watchdog reads running threads' frames unlocked (see
    above): the app's own threads take stacks with sys._current_frames() instead."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent
    users = [str(p.relative_to(root)) for p in [root / "main.py",
                                               *(root / "engine").rglob("*.py"),
                                               *(root / "soundboard").rglob("*.py")]
             if "dump_traceback_later(" in p.read_text(encoding="utf-8")]
    assert users == []


def test_a_quick_start_leaves_no_stall_file(tmp_path):
    bootmark.watch_stall(tmp_path, seconds=30)
    took, path = bootmark.stop_stall()
    assert path is None and not (tmp_path / bootmark.STALL_NAME).exists()
    assert bootmark.stop_stall() == (0.0, None)   # twice is harmless


def _crumb(directory, version: str, pid: int) -> None:
    import json
    (directory / bootmark.NAME).write_text(json.dumps({"version": version, "pid": pid}),
                                           encoding="utf-8")


def test_two_copies_started_at_once_is_not_a_start_that_failed(tmp_path):
    """The Finish page opens the app and the new desktop icon is double-clicked while
    nothing is on screen yet: the second copy found the first one's breadcrumb, won the
    single-instance check, and counted the first (which quit as the second launch,
    exit code 0) as `startup-failed/` -- in the very first count, with no stack and
    no Windows error."""
    import subprocess
    import sys
    if os.name != "nt":
        import pytest
        pytest.skip("the process check is Windows only")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _crumb(tmp_path, "2.7.2", other.pid)     # the other copy, still loading
        assert bootmark.still_running(other.pid)
        bootmark.start("2.7.2", tmp_path)
        assert bootmark.previous() == ("", 0)    # nothing for this copy to report
        assert bootmark.previous_at() == 0.0
    finally:
        other.kill()
        other.wait()
    assert not bootmark.still_running(other.pid)
    # once that copy is gone without clearing its breadcrumb, it's a start that died
    _crumb(tmp_path, "2.7.2", other.pid)
    bootmark.start("2.7.2", tmp_path)
    assert bootmark.previous() == ("2.7.2", other.pid)
    bootmark.clear(tmp_path)


def test_the_copy_that_quits_leaves_the_other_copys_breadcrumb(tmp_path):
    """The losing copy's clear() must not take away the breadcrumb of the copy that goes
    on starting (whose own death while loading would go uncounted)."""
    _crumb(tmp_path, "2.7.2", os.getpid() + 1_000_000)   # left by the other copy since
    bootmark.clear(tmp_path)
    assert bootmark.read(tmp_path) == ("2.7.2", os.getpid() + 1_000_000)
    bootmark.mark("2.7.2", tmp_path)                     # this run's own
    bootmark.clear(tmp_path)
    assert not (tmp_path / bootmark.NAME).exists()
    (tmp_path / bootmark.NAME).write_text("not json", encoding="utf-8")
    bootmark.clear(tmp_path)                             # unreadable: nobody's, gone
    assert not (tmp_path / bootmark.NAME).exists()


def test_start_switches_automatic_garbage_collection_off(tmp_path):
    """Until the window is up (uigc.UiCollector), a collection ran on whichever thread
    allocated past the threshold, and one on the start-up stall watch's thread freed Qt
    objects there: an access violation. From the first thing a launch does, none runs."""
    import gc
    was = gc.isenabled()
    gc.enable()
    try:
        bootmark.start("2.9.2", tmp_path)
        assert not gc.isenabled()
    finally:
        (gc.enable if was else gc.disable)()


def test_a_start_that_died_says_how_far_it_got(tmp_path):
    """A start that died and left nothing else (no native stacks, no Windows error) was
    counted as a bare startup-failed/<version>: the breadcrumb now says how far it got."""
    bootmark.start("2.9.9", tmp_path)
    bootmark.stage("window", tmp_path)
    assert bootmark.why(tmp_path) == "stage-window"
    bootmark.start("2.9.9", tmp_path)                    # the next start reads it
    assert bootmark.previous()[0] == "2.9.9" and bootmark.previous_why() == "stage-window"


def test_a_python_error_before_the_reporter_is_named_with_our_line(tmp_path):
    """An error before applog's hooks are in leaves no crash report: its type and our own
    deepest file:line go in the breadcrumb (never its message)."""
    bootmark.start("2.9.9", tmp_path)
    try:
        raise AttributeError("a message naming someone")
    except AttributeError as exc:
        bootmark.failed(exc, tmp_path)
    said = bootmark.why(tmp_path)
    assert said.startswith("AttributeError")
    assert "someone" not in (tmp_path / bootmark.NAME).read_text(encoding="utf-8")
    bootmark.failed(SystemExit(0), tmp_path)   # an exit on purpose changes nothing
    assert bootmark.why(tmp_path) == said


def test_an_error_names_the_deepest_line_of_ours(tmp_path):
    """The frozen app's files sit under _internal: our own path from `soundboard/` on."""
    bootmark.start("2.9.9", tmp_path)
    code = compile("raise KeyError('x')", r"C:\app\_internal\soundboard\core\app.py", "exec")
    try:
        exec(code)
    except KeyError as exc:
        bootmark.failed(exc, tmp_path)
    assert bootmark.why(tmp_path) == "KeyError@soundboard/core/app.py:1"


def test_a_start_that_fails_in_the_engine_names_its_line(tmp_path):
    bootmark.start("2.9.9", tmp_path)
    for path, said in (
            (r"C:\app\_internal\engine\dsp\voicefx\builtin\robot.py",
             "KeyError@engine/dsp/voicefx/builtin/robot.py:1"),
            (r"C:\app\soundboard\engine\playback\engine.py",
             "KeyError@engine/playback/engine.py:1"),
            (r"D:\Jane\engine\secret.py", "KeyError"),       # somebody else's
            (r"D:\Jane\search_engine\playback\x.py", "KeyError")):
        try:
            exec(compile("raise KeyError('x')", path, "exec"))
        except KeyError as exc:
            bootmark.failed(exc, tmp_path)
        assert bootmark.why(tmp_path) == said
    stall = ('Thread 0x1 (MainThread):\n'
             '  File "C:\\app\\engine\\playback\\engine.py", line 90 in start\n')
    assert bootmark._STALL_FRAME_RE.findall(stall.replace(" in start", ", in start")) == [
        ("engine\\playback\\engine.py", "90")]


def test_stages_and_errors_never_touch_another_copys_breadcrumb(tmp_path):
    """Two copies start at once: the one that quits as the second launch must not write
    its stage or error over the breadcrumb of the copy that goes on."""
    bootmark.start("2.9.9", tmp_path)
    (tmp_path / bootmark.NAME).write_text('{"version": "2.9.9", "pid": 1}', encoding="utf-8")
    bootmark.stage("window", tmp_path)
    bootmark.failed(ValueError(), tmp_path)
    assert (tmp_path / bootmark.NAME).read_text(encoding="utf-8") == (
        '{"version": "2.9.9", "pid": 1}')
    bootmark.clear(tmp_path)


def test_a_stage_after_the_app_is_up_leaves_no_breadcrumb(tmp_path):
    bootmark.start("2.9.9", tmp_path)
    bootmark.clear(tmp_path)
    bootmark.stage("ready", tmp_path)
    bootmark.failed(ValueError(), tmp_path)
    assert not (tmp_path / bootmark.NAME).exists()


def test_odd_stage_or_error_text_is_never_read_out(tmp_path):
    (tmp_path / bootmark.NAME).write_text(
        '{"version": "2.9.9", "pid": 7, "stage": "Hi there!", "error": "a b@c"}',
        encoding="utf-8")
    assert bootmark.why(tmp_path) == ""
    (tmp_path / bootmark.NAME).write_text(
        '{"version": "2.9.9", "pid": 7, "error": "OSError@soundboard/core/app.py:12"}',
        encoding="utf-8")
    assert bootmark.why(tmp_path) == "OSError@soundboard/core/app.py:12"


def test_main_py_writes_down_an_error_that_ends_the_start():
    """main.py hands a start's escaping error to bootmark.failed, then re-raises it."""
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent.parent / "main.py").read_text(encoding="utf-8")
    assert text.count("bootmark.failed(exc)") == 2
    assert text.index("try:") < text.index("earlystart.show(")


def test_failed_appends_safe_summary_to_local_log(tmp_path):
    """bootmark.failed writes the stage and type@file:line (never the message) to
    onionboard.log so a pre-applog failure still leaves a local trace."""
    bootmark.start("2.10.0", tmp_path)
    bootmark.stage("window", tmp_path)
    code = compile("raise RuntimeError('secret user path')",
                   r"C:\app\_internal\soundboard\ui\window\mainwindow.py", "exec")
    try:
        exec(code)
    except RuntimeError as exc:
        bootmark.failed(exc, tmp_path)
    log_text = (tmp_path / bootmark.LOG_NAME).read_text(encoding="utf-8")
    expected = "Startup failed (stage=window): RuntimeError@soundboard/ui/window/mainwindow.py:1"
    assert expected in log_text
    assert "secret user path" not in log_text


def test_an_older_starts_stall_file_isnt_the_last_ones(tmp_path):
    """A slow start that went fine leaves startup-stall.txt behind. The next copy, ended
    before its own watch began, was then counted as stalled where that older one waited."""
    stall = tmp_path / bootmark.STALL_NAME
    stall.write_text('Thread 0x1 (MainThread):\n  File "soundboard/ui/window/updatecontrol.py"'
                     ', line 332, in _wait_for\n', encoding="utf-8")
    old = stall.stat().st_mtime - 60
    os.utime(stall, (old, old))
    bootmark.start("2.14.1", tmp_path)
    bootmark.stage("window", tmp_path)
    bootmark.start("2.15.1", tmp_path)
    assert bootmark.previous()[0] == "2.14.1" and bootmark.previous_stall() == ""
    bootmark.clear(tmp_path)


def test_a_file_that_didnt_load_says_what_was_up_with_it(tmp_path):
    bootmark.start("2.16.0", tmp_path)
    bootmark.failed(ModuleNotFoundError("no", name="x", path=str(tmp_path / "x.pyd")), tmp_path)
    bootmark.start("2.16.0", tmp_path)
    assert bootmark.previous_file() == "gone"
    (tmp_path / bootmark.NAME).write_text('{"version": "1.0", "file": "C:/me"}', encoding="utf-8")
    bootmark.start("2.16.0", tmp_path)
    assert bootmark.previous_file() == ""   # only its own few words
    bootmark.clear(tmp_path)


def test_start_captures_previous_stall_before_watch_clears_it(tmp_path):
    """A startup-stall.txt left by a previous failed launch is read in bootmark.start()
    so startup_failed can name our deepest frame even after watch_stall unlinks it."""
    bootmark.start("2.10.0", tmp_path)
    bootmark.stage("window", tmp_path)
    stall_text = (
        "Thread 0x1 (MainThread):\n"
        '  File "C:\\app\\_internal\\soundboard\\core\\app.py", line 751, in main\n'
        '  File "C:\\app\\_internal\\soundboard\\ui\\window\\mainwindow.py",'
        " line 312, in __init__\n"
    )
    (tmp_path / bootmark.STALL_NAME).write_text(stall_text, encoding="utf-8")
    bootmark.start("2.10.0", tmp_path)
    assert bootmark.previous_stall() == stall_text
    assert bootmark.stall_frame(bootmark.previous_stall()) == (
        "soundboard/ui/window/mainwindow.py:312")
    bootmark.clear(tmp_path)

