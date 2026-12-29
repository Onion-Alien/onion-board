"""An add-on's install going wrong (soundboard.addons.modules.install): the daily count
says why with a fixed word, a first install that failed leaves nothing half made, the
PC's own Python is only used when the add-ons' packages exist for it, and the live voice
helper's speech model download tries again."""
import socket
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import pytest
from usage_flat import name as flat_name

from soundboard.addons import modules
from soundboard.core.reports import usage
from soundboard.core.upkeep import updates
from soundboard.online.network import net, netrelay
from soundboard.online.tools import pyget

LIVE = Path(__file__).resolve().parent.parent.parent / "addons" / "live-voice"
PY = sys.executable
FAIL = "import sys; sys.exit(1)"
MAKE_VENV = ("import pathlib, sys; p = pathlib.Path('.venv/Scripts'); "
             "p.mkdir(parents=True, exist_ok=True); (p / 'python.exe').write_bytes(b'')")


def addon(path: Path, steps) -> modules.ModuleInfo:
    path.mkdir(parents=True, exist_ok=True)
    return modules.ModuleInfo(id="live-voice", name="Live voice", version="1", description="",
                              kind="service", path=path, install_steps=steps,
                              command=["{python}", "{dir}/helper.py"])


@pytest.fixture(autouse=True)
def no_waiting_between_tries(monkeypatch):
    monkeypatch.setattr(modules, "STEP_RETRY_WAIT_S", (0, 0), raising=False)


@pytest.fixture
def seen(monkeypatch):
    got = []
    monkeypatch.setattr(usage, "used", got.append)
    return got


# the steps the way module.json writes them, each run as a stand-in that fails (or makes
# the environment's python.exe): the words after the code are only its arguments
@pytest.mark.parametrize("step, why", [
    (["{base_python}", "-c", FAIL, "-m", "venv", "{dir}/.venv"], "venv"),
    (["{python}", "-c", FAIL, "-m", "pip", "install", "-r", "x.txt"], "pip"),
    (["{python}", "-c", FAIL, "{dir}/helper.py", "--download", "base.en"], "download"),
    (["{python}", "-c", FAIL], "step"),
])
def test_a_failed_step_is_counted_with_which_step(tmp_path, seen, step, why):
    m = addon(tmp_path / "live-voice", [step])
    assert not modules.install(m, print)
    assert seen == ["addon-failed-live-voice", f"addon-failed-live-voice-{why}"]
    assert set(seen) <= set(usage.FEATURES)


def test_add_ons_switched_off_python_not_got_and_a_hang_say_so(tmp_path, seen, monkeypatch):
    m = addon(tmp_path / "live-voice", [[PY, "-c", "import time; time.sleep(60)"]])
    monkeypatch.setattr(net, "allowed", lambda feature: False)
    assert not modules.install(m, print)
    monkeypatch.setattr(net, "allowed", lambda feature: True)

    def no_python(d, on_line):
        raise pyget.GetError("no")
    real_for_module = pyget.for_module
    monkeypatch.setattr(pyget, "for_module", no_python)
    assert not modules.install(m, print)
    monkeypatch.setattr(pyget, "for_module", real_for_module)
    monkeypatch.setattr(modules, "INSTALL_STEP_TIMEOUT_S", 0.5)
    assert not modules.install(m, print)
    assert seen[1::2] == ["addon-failed-live-voice-off", "addon-failed-live-voice-python",
                          "addon-failed-live-voice-timeout"]
    assert set(seen) <= set(usage.FEATURES)


def test_an_install_that_crashes_is_still_counted(tmp_path, seen, monkeypatch):
    def boom(d, on_line):
        raise OSError("disk gone")
    monkeypatch.setattr(pyget, "for_module", boom)
    with pytest.raises(OSError):
        modules.install(addon(tmp_path / "live-voice", [[PY, "-c", "pass"]]), print)
    assert seen == ["addon-failed-live-voice", "addon-failed-live-voice-other"]


def test_a_failed_first_install_leaves_no_half_made_environment(tmp_path, seen):
    """pip stopping halfway used to leave .venv\\Scripts\\python.exe, so the add-on
    looked installed (no Install button, the installer skipping it) without its
    packages."""
    m = addon(tmp_path / "live-voice", [[PY, "-c", MAKE_VENV], [PY, "-c", FAIL, "-m", "pip"]])
    assert not modules.install(m, print)
    assert not m.installed and not (m.path / ".venv").exists()


def test_an_install_cut_off_by_the_app_closing_isnt_taken_for_installed(tmp_path, seen):
    """The app closed or crashed while pip ran: nothing cleaned up, so the half-made
    .venv\\Scripts\\python.exe used to count as installed, and every voice then failed
    ("No module named 'numpy'") with no Install button to fix it."""
    m = addon(tmp_path / "live-voice", [[PY, "-c", MAKE_VENV]])
    (m.path / ".venv" / "Scripts").mkdir(parents=True)
    (m.path / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    (m.path / ".venv" / "half.txt").write_text("left by the cut-off install")
    (m.path / modules.INSTALLING).touch()   # what the closed app left behind
    assert not m.installed
    assert modules.install(m, print)        # pressing Install again starts it clean
    assert m.installed and not (m.path / modules.INSTALLING).exists()
    assert not (m.path / ".venv" / "half.txt").exists()


def test_an_install_leaves_no_mark_however_it_ends(tmp_path, seen):
    for steps in ([[PY, "-c", MAKE_VENV]], [[PY, "-c", MAKE_VENV], [PY, "-c", FAIL]]):
        m = addon(tmp_path / f"live-voice-{len(steps)}", steps)
        modules.install(m, print)
        assert not (m.path / modules.INSTALLING).exists()


@pytest.mark.parametrize("usable", [True, False])
def test_update_only_reuses_a_working_environment(tmp_path, monkeypatch, usable):
    m = addon(tmp_path / "live-voice", [["{base_python}", "-m", "venv", "{dir}/.venv"],
                                       ["{python}", "-m", "pip", "install", "example"]])
    exe = m.path / ".venv" / "Scripts" / "python.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    ran = []
    monkeypatch.setattr(pyget, "usable_venv", lambda folder: usable)

    def run(argv, *_, **_kw):
        ran.append(argv)
        return 0, []

    monkeypatch.setattr(modules, "_run_step", run)
    assert modules.install(m, print)
    assert [argv[2] for argv in ran] == (["pip"] if usable else ["venv", "pip"])
    assert ran[-1][0] == str(exe)


@pytest.mark.skipif(sys.platform != "win32" or sys.version_info[:2] not in pyget.GOOD,
                    reason="Windows add-on environment")
def test_update_while_the_addon_python_is_running(tmp_path, monkeypatch):
    m = addon(tmp_path / "live-voice", [["{base_python}", "-m", "venv", "{dir}/.venv"],
                                       ["{python}", "-m", "pip", "--version"]])
    folder = m.path / ".venv"
    subprocess.run([PY, "-m", "venv", str(folder)], check=True, timeout=60,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    monkeypatch.setattr(pyget, "for_module", lambda *_: pytest.fail("recreating a live venv"))
    exe = str(folder / "Scripts" / "python.exe")
    with subprocess.Popen([exe, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            assert modules.install(m, print)
            assert child.poll() is None
        finally:
            child.communicate(timeout=5)


def test_a_failed_update_keeps_the_working_environment(tmp_path, seen):
    m = addon(tmp_path / "live-voice", [[PY, "-c", FAIL, "-m", "pip"]])
    (m.path / ".venv" / "Scripts").mkdir(parents=True)
    (m.path / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    assert not modules.install(m, print)
    assert m.installed


def test_only_the_speech_model_failing_keeps_the_environment(tmp_path, seen):
    """Its packages are in: the helper gets the model itself the first time it starts."""
    m = addon(tmp_path / "live-voice", [[PY, "-c", MAKE_VENV],
                                        [PY, "-c", FAIL, "helper.py", "--download", "x"]])
    assert not modules.install(m, print)
    assert m.installed
    assert seen[-1] == "addon-failed-live-voice-download"


# ---------------------------------------------------------------- the PC's own Python
def fake_python(monkeypatch, platform="win-amd64", ensurepip=True, free_threaded=False):
    """subprocess.run as a Python 3.12 for `platform`: runs the probe pyget sends it
    (python -c CODE) here, with what that Python would answer."""
    import io
    import subprocess
    import sysconfig
    from contextlib import redirect_stdout

    def run(argv, **kw):
        out, code = io.StringIO(), 0
        saved = sys.modules.get("ensurepip")
        real_platform, real_version = sysconfig.get_platform, sys.version_info
        real_var = sysconfig.get_config_var
        try:
            sysconfig.get_platform = lambda: platform
            sysconfig.get_config_var = lambda name: (
                int(free_threaded) if name == "Py_GIL_DISABLED" else real_var(name))
            sys.version_info = (3, 12, 10, "final", 0)
            if not ensurepip:
                sys.modules["ensurepip"] = None   # import ensurepip -> ImportError
            with redirect_stdout(out):
                exec(argv[argv.index("-c") + 1], {})
        except BaseException:   # noqa: BLE001 - the "Python" exited with an error
            code = 1
        finally:
            sysconfig.get_platform, sys.version_info = real_platform, real_version
            sysconfig.get_config_var = real_var
            if saved is None:
                sys.modules.pop("ensurepip", None)
            else:
                sys.modules["ensurepip"] = saved
        return subprocess.CompletedProcess(argv, code, out.getvalue() if not code else "",
                                           "")
    monkeypatch.setattr(pyget.subprocess, "run", run)
    monkeypatch.setattr(pyget.shutil, "which",
                        lambda n: r"C:\Python312\python.exe" if n == "python" else None)
    monkeypatch.setattr(pyget.os, "name", "nt")


def test_a_64_bit_pc_python_with_pip_is_used(monkeypatch):
    fake_python(monkeypatch)
    assert pyget.pc_python() == r"C:\Python312\python.exe"


@pytest.mark.parametrize("platform", ["win-arm64", "win32"])
def test_a_pc_python_the_packages_dont_exist_for_isnt_used(monkeypatch, platform):
    """Speech recognition (ctranslate2) has no ARM64 or 32-bit Windows packages: pip
    would fail on it every time. The add-on's own x64 Python is got instead."""
    fake_python(monkeypatch, platform=platform)
    assert pyget.pc_python() is None


def test_a_free_threaded_python_isnt_used(tmp_path, monkeypatch):
    """3.13t / 3.14t call themselves 3.13 / 3.14, but numpy and onnxruntime have no packages
    for them: pip said "No matching distribution found" every time. The add-on's own Python
    is got instead, and an environment made from one isn't kept."""
    fake_python(monkeypatch, free_threaded=True)
    assert pyget.pc_python() is None
    assert not pyget.usable_venv(tmp_path)
    fake_python(monkeypatch)
    assert pyget.pc_python() and pyget.usable_venv(tmp_path)


def test_a_pc_python_without_pip_isnt_used(monkeypatch):
    """`python -m venv` fails on a Python installed without pip (no ensurepip)."""
    fake_python(monkeypatch, ensurepip=False)
    assert pyget.pc_python() is None


NO_MATCH = ["ERROR: No matching distribution found for onnxruntime==1.0"]


@pytest.fixture
def no_packages_for(tmp_path, monkeypatch, seen):
    """The packaged app on a PC whose own Python passes every check, with pip finding no
    package for an environment made from any Python in the set this gives; and what ran."""
    m = addon(tmp_path / "live-voice", [["{base_python}", "-m", "venv", "{dir}/.venv"],
                                       ["{python}", "-m", "pip", "install", "example"]])
    pc, own = r"C:\Python314\python.exe", str(pyget.private_python(m.path))
    bad, ran, made_from = {pc}, [], []

    def get(folder, on_line):
        Path(own).parent.mkdir()
        Path(own).touch()
        return own

    def run(argv, *_, **_kw):
        ran.append(argv[2])
        if argv[2] == "venv":
            made_from.append(argv[0])
            return 0, []
        return (1, NO_MATCH) if made_from[-1] in bad else (0, [])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(pyget, "pc_python", lambda: pc)
    monkeypatch.setattr(pyget, "_version", lambda exe, **_: (3, 14))
    monkeypatch.setattr(pyget, "get", get)
    monkeypatch.setattr(modules, "_run_step", run)
    return m, bad, ran, made_from, pc, own


def test_no_packages_for_the_pcs_python_gets_the_add_on_its_own(no_packages_for, seen):
    m, _bad, ran, made_from, pc, own = no_packages_for
    assert modules.install(m, print)
    assert made_from == [pc, own] and ran == ["venv", "pip"] * 2
    assert "addon-got-python" in seen and "addon-installed-live-voice" in seen
    assert not any(n.startswith("addon-failed") for n in seen)


def test_no_packages_for_its_own_python_either_fails_once(no_packages_for, seen):
    """e.g. pip told to use another site that hasn't got them: no third go."""
    m, bad, ran, _made_from, _pc, own = no_packages_for
    bad.add(own)
    assert not modules.install(m, print)
    assert ran == ["venv", "pip"] * 2
    assert seen.count("addon-failed-live-voice-pip") == 1


def test_no_packages_and_no_python_to_be_got_is_the_same_failure(no_packages_for, seen,
                                                                 monkeypatch):
    m, _bad, ran, *_ = no_packages_for

    def offline(*_):
        raise pyget.GetError("no")
    monkeypatch.setattr(pyget, "get", offline)
    assert not modules.install(m, print)
    assert ran == ["venv", "pip"]
    assert "addon-failed-live-voice-pip" in seen


# ---------------------------------------------------------------- the speech model
@pytest.fixture
def helper(monkeypatch):
    monkeypatch.syspath_prepend(str(LIVE))
    for key in ("HF_HUB_DISABLE_XET", "HF_HUB_DOWNLOAD_TIMEOUT", "HF_HUB_ETAG_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)   # put back as they were afterwards
    for name in ("helper", "protocol"):
        sys.modules.pop(name, None)
    import helper
    yield helper
    for name in ("helper", "protocol"):
        sys.modules.pop(name, None)


def fake_whisper(monkeypatch, fails: int):
    """faster_whisper whose download fails `fails` times first (a dropped connection)."""
    calls = {"download": 0, "loaded": []}

    def download_model(name, local_files_only=False):
        calls["download"] += 1
        if calls["download"] <= fails:
            raise OSError("connection reset")
        return f"models/{name}"

    class WhisperModel:
        def __init__(self, name, **kw):
            if "/" not in name:          # a size: it downloads it itself, once
                name = download_model(name)
            calls["loaded"].append(name)

    fw = types.ModuleType("faster_whisper")
    fw.WhisperModel = WhisperModel
    utils = types.ModuleType("faster_whisper.utils")
    utils.download_model = download_model
    utils._MODELS = {"base.en": "Systran/faster-whisper-base.en"}
    fw.utils = utils
    monkeypatch.setitem(sys.modules, "faster_whisper", fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utils)
    return calls


def test_the_speech_model_download_tries_again(helper, monkeypatch, capsys):
    calls = fake_whisper(monkeypatch, fails=2)
    monkeypatch.setattr(helper.time, "sleep", lambda s: None)
    assert helper.main(["--download", "base.en"]) == 0
    assert calls["download"] == 3 and calls["loaded"] == ["models/base.en"]
    assert "Speech model ready." in capsys.readouterr().out


def test_the_speech_model_download_gives_up_with_a_message(helper, monkeypatch, capsys):
    fake_whisper(monkeypatch, fails=99)
    monkeypatch.setattr(helper.time, "sleep", lambda s: None)
    assert helper.main(["--download", "base.en"]) == 1
    assert "Couldn't download the speech model" in capsys.readouterr().out


def test_hugging_face_waits_longer_than_10_s(helper):
    """Its default 10 s per read drops a download through a slow proxy or Tor."""
    import os
    assert int(os.environ["HF_HUB_DOWNLOAD_TIMEOUT"]) >= 60
    assert int(os.environ["HF_HUB_ETAG_TIMEOUT"]) >= 60


def test_an_install_that_crashes_says_its_type_and_place(tmp_path, seen, monkeypatch):
    from soundboard import __version__
    monkeypatch.setattr(usage, "_pending", [])
    monkeypatch.setattr(usage, "_failed", set())

    def boom(d, on_line):
        raise KeyError("D:/private/x")
    monkeypatch.setattr(pyget, "for_module", boom)
    with pytest.raises(KeyError):
        modules.install(addon(tmp_path / "live-voice", [[PY, "-c", "pass"]]), print)
    event = flat_name(usage._pending[0])
    assert len(usage._pending) == 1
    assert event.startswith(f"failed/{__version__}/addon-other/live-voice/KeyError@"
                            "soundboard/addons/modules.py:")
    assert "private" not in event


@pytest.mark.parametrize("printed, why", [
    ("", "silent"),
    ("ERROR: Could not find a version that satisfies the requirement torch==9", "no-match"),
    ("WARNING: Retrying ... ReadTimeoutError: Read timed out.", "network"),
    ("SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED]'))", "cert"),
    ("SSLError(SSLEOFError(8, '[SSL: UNEXPECTED_EOF_WHILE_READING]'))", "ssl"),
    ("Couldn't download the speech model (502 Bad Gateway). Check your internet", "proxy"),
    ("An error happened while trying to locate the file on the Hub", "network"),
    ("Unable to copy 'venvlauncher.exe' to '.venv/Scripts/python.exe'", "denied"),
    ("OSError: [Errno 28] No space left on device", "disk"),
    ("RuntimeError: bad allocation", "memory"),      # the speech engine's own words
    ("ERROR: Could not install packages due to an OSError: [WinError 5] Access is denied",
     "denied"),
    ("OSError: [WinError 206] The filename or extension is too long", "long-path"),
    ("error: Microsoft Visual C++ 14.0 or greater is required", "build"),
    ("Error: Command '['x\\\\Scripts\\\\python.exe', '-m', 'ensurepip', '--upgrade', "
     "'--default-pip']' returned non-zero exit status 1.", "ensurepip"),
])
def test_a_failed_step_counts_why_from_what_it_printed(tmp_path, monkeypatch, caplog,
                                                       printed, why):
    """"pip failed" told nothing: why it did is read from the end of what it printed, logged
    with those lines, and counted as a fixed word (never the text)."""
    got = []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    code = f"import sys; print({printed!r}) if {printed!r} else None; sys.exit(1)"
    m = addon(tmp_path / "live-voice", [["{python}", "-c", code, "-m", "pip", "install"]])
    with caplog.at_level("WARNING"):
        assert not modules.install(m, lambda line: None)
    assert got == [("addon-step", "live-voice", "pip", why)]
    assert why in modules.OUTPUT_WORDS
    assert f"({why})" in caplog.text
    if printed:
        assert printed in caplog.text


@pytest.mark.parametrize("printed, code, why", [
    ("something nobody has seen", 1, "exit-1"),
    ("ERROR: Exception:\nTraceback (most recent call last):\n"
     "OSError: [Errno 22] Invalid argument: 'x:\\\\y\\\\z'", 1, "OSError-errno-22"),
    ("ERROR: Could not install packages due to an OSError: [WinError 1920] cannot access",
     1, "OSError-err-1920"),
    ("pip._vendor.urllib3.exceptions.ProtocolError: ('Connection lost')", 2, "ProtocolError"),
    ("Fatal Python error: something broke", 3, "exit-3"),
])
def test_a_failure_nothing_names_says_its_error_class_or_exit_code(tmp_path, monkeypatch,
                                                                   printed, code, why):
    """"other" told nothing: it says the error class the step printed, with its Windows
    or errno number, else how the step ended; never any of the text."""
    got = []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    step = f"import sys; print({printed!r}); sys.exit({code})"
    m = addon(tmp_path / "live-voice", [["{python}", "-c", step, "-m", "pip", "install"]])
    assert not modules.install(m, lambda line: None)
    assert got == [("addon-step", "live-voice", "pip", why)]
    assert usage._DETAIL.fullmatch(why)
    assert modules._output_why(printed.splitlines()) == "other"   # only what was unnamed


# ------------------------------------------------- a file pip wrote that was gone again
def gone(path) -> str:
    return ("ERROR: Could not install packages due to an OSError: [Errno 2] No such file or "
            f"directory: {str(path)!r}")


def pip_says(monkeypatch, *said):
    """Each run of the pip step prints the next of `said` and fails; after those it works."""
    left = list(said)

    def step(argv, cwd, on_line, **_kw):
        return (1, [left.pop(0)]) if left else (0, [])
    monkeypatch.setattr(modules, "_run_step", step)
    monkeypatch.setattr(modules, "cpp_runtime", lambda venv: None)


PIP_STEP = [["{python}", "-m", "pip", "install", "-r", "{dir}/requirements.txt"]]


def test_a_file_removed_while_pip_ran_is_tried_again(tmp_path, monkeypatch):
    """A clean-up of the temp folder (or an antivirus) took a file pip had just written:
    the install stopped there with "failed (exit code 1)", though the next try works."""
    got, lines = [], []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    pip_says(monkeypatch, gone(r"C:\x\Temp\pip-unpack-a1\numpy.whl"))
    assert modules.install(addon(tmp_path / "live-voice", PIP_STEP), lines.append), lines
    assert got == []


@pytest.mark.parametrize("where, free, why", [
    ("temp/pip-unpack-a1/numpy.whl", 9e9, "file-gone-temp"),
    ("live-voice/.venv/Scripts/f2py.exe", 9e9, "file-gone-program"),
    ("live-voice/.venv/Lib/x.py", 9e9, "file-gone-addon"),
    ("elsewhere/x.py", 9e9, "file-gone-other"),
    ("temp/pip-unpack-a1/numpy.whl", 1e8, "file-gone-temp-low-disk"),
])
@pytest.mark.parametrize("long", ["", "\\\\?\\"])
def test_a_file_that_keeps_going_missing_is_said_and_counted(tmp_path, monkeypatch, where,
                                                             free, why, long):
    got, lines = [], []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    monkeypatch.setattr(modules.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setattr(modules.shutil, "disk_usage",
                        lambda p: types.SimpleNamespace(free=int(free)))
    pip_says(monkeypatch, *[gone(long + str(tmp_path / where))] * modules.STEP_TRIES)
    assert not modules.install(addon(tmp_path / "live-voice", PIP_STEP), lines.append)
    assert got == [("addon-step", "live-voice", "pip", why)]
    assert usage._DETAIL.fullmatch(why)
    assert "went missing" in lines[-1]


def test_a_missing_file_in_another_step_is_not_called_gone(tmp_path, monkeypatch):
    """A self-test whose file never was there: trying again can't help."""
    got, ran = [], []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    monkeypatch.setattr(modules, "_run_step", lambda *a, **_kw: ran.append(1) or (
        1, ["FileNotFoundError: [Errno 2] No such file or directory: 'x.json'"]))
    m = addon(tmp_path / "live-voice", [["{python}", "{dir}/engine.py", "--self-test"]])
    assert not modules.install(m, lambda line: None)
    assert got == [("addon-step", "live-voice", "step", "FileNotFoundError-errno-2")]
    assert len(ran) == 1


def test_a_full_disk_says_how_much_room_it_needs(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: None)
    pip_says(monkeypatch, "ERROR: Could not install packages due to an OSError: [Errno 28] "
                          "No space left on device")
    assert not modules.install(addon(tmp_path / "live-voice", PIP_STEP), lines.append)
    assert lines[-1] == ("the disk is full: this add-on needs about "
                         f"{modules.SPACE_NEEDED['live-voice']} MB free to install")
    assert modules._why_words("disk", None, "voice-trainer").endswith(" GB free to install")
    assert modules._why_words("disk", None, "somebody-elses") == "The disk is full"
    assert set(modules.SPACE_NEEDED) == set(usage.ADDONS) - {"other"}


def test_a_path_too_long_says_so(tmp_path, monkeypatch):
    """pip's own hint, under the same [Errno 2]: never taken for a file that was removed."""
    got, lines = [], []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    pip_says(monkeypatch, gone("C:\\" + "x" * 270) + "\nHINT: This error might have occurred "
             "since this system does not have Windows Long Path support enabled.")
    assert not modules.install(addon(tmp_path / "live-voice", PIP_STEP), lines.append)
    assert got == [("addon-step", "live-voice", "pip", "long-path")]
    assert "too long for Windows" in lines[-1]


def test_a_hang_nothing_names_says_it_timed_out(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    monkeypatch.setattr(modules, "INSTALL_STEP_TIMEOUT_S", 0.5)
    step = "import time; print('working on it', flush=True); time.sleep(60)"
    m = addon(tmp_path / "live-voice", [["{python}", "-c", step, "-m", "pip", "install"]])
    assert not modules.install(m, lambda line: None)
    assert got == [("addon-step", "live-voice", "pip", "timed-out")]


def test_the_counted_error_class_never_carries_the_text():
    assert modules._other_why(["OSError: [Errno 13] x:\\y\\secret"], 1) == "OSError-errno-13"
    assert modules._other_why(["it said MyError at the end", "and then this"], 1) == "MyError"
    assert modules._other_why([], 5) == "exit-5"


# ---------------------------------------------------------------- what the relay saw
def through_the_relay(url="https://pypi.example/simple/"):
    """A step that goes online the way pip does: through the relay child_env gives it,
    hearing only its "502 Bad Gateway" or "403 Forbidden". Fails the way pip then does."""
    return ("import sys, urllib.request\n"
            f"try: urllib.request.urlopen({url!r}, timeout=20)\n"
            "except OSError as e: print('WARNING: Retrying:', e)\n"
            "print('ERROR: No matching distribution found for numpy')\n"
            "sys.exit(1)\n")


@pytest.fixture
def counted(monkeypatch):
    got = []
    monkeypatch.setattr(usage, "used", lambda name: None)
    monkeypatch.setattr(usage, "failed", lambda what, *d: got.append((what, *d)))
    net.configure("direct")
    return got


@pytest.mark.parametrize("error, why, words", [
    (socket.gaierror(11001, "getaddrinfo failed"), "dns", "couldn't connect to pypi.example"),
    (TimeoutError("timed out"), "conn-timeout", "couldn't connect to pypi.example"),
    (ConnectionRefusedError(10061, "refused"), "refused", "couldn't connect to pypi.example"),
    (OSError(10051, "unreachable"), "no-connect", "couldn't connect to pypi.example"),
    (net.ProxyError("Couldn't reach the proxy at h:1. Nothing was sent without it."), "proxy",
     "Couldn't reach the proxy at h:1. Nothing was sent without it"),
])
def test_what_pip_cant_reach_is_said_tried_again_and_counted(tmp_path, monkeypatch, counted,
                                                             error, why, words):
    """pip through the relay only says "Cannot connect to proxy", in Direct mode too, then
    "No matching distribution": counted as a proxy problem, and the user read "failed
    (exit code 1)". The relay knows what really happened."""
    tries = []

    def cant(host, port, **kw):
        tries.append(host)
        raise error
    monkeypatch.setattr(netrelay.netconnect, "_open", cant)
    lines = []
    m = addon(tmp_path / "live-voice", [[PY, "-c", through_the_relay(), "-m", "pip"]])
    assert not modules.install(m, lines.append)
    assert counted == [("addon-step", "live-voice", "pip", why)]
    assert why in modules.OUTPUT_WORDS
    assert len(tries) == modules.STEP_TRIES
    assert lines[-1].startswith(words)   # the last line is what the failed toast shows


def test_a_name_leading_home_is_said_and_not_tried_again(tmp_path, monkeypatch, counted):
    tries = []

    def home(host, port, **kw):
        tries.append(host)
        raise net.LeadsHome(f"Not connecting to {host}: it leads to this PC or your home network")
    monkeypatch.setattr(netrelay.netconnect, "_open", home)
    lines = []
    m = addon(tmp_path / "live-voice", [[PY, "-c", through_the_relay(), "-m", "pip"]])
    assert not modules.install(m, lines.append)
    assert counted == [("addon-step", "live-voice", "pip", "home")]
    assert tries == ["pypi.example"]
    assert lines[-1] == "Not connecting to pypi.example: it leads to this PC or your home network"


def test_an_old_relay_failure_isnt_blamed_on_a_later_step(tmp_path, monkeypatch, counted):
    def cant(host, port, **kw):
        raise TimeoutError("timed out")
    monkeypatch.setattr(netrelay.netconnect, "_open", cant)
    m = addon(tmp_path / "live-voice", [[PY, "-c", through_the_relay(), "-m", "pip"]])
    modules.install(m, print)
    assert net.relay_failure("addons", 0.0) is not None
    assert net.relay_failure("voices", 0.0) is None
    counted.clear()
    code = "import sys; print('something nobody has seen'); sys.exit(1)"
    modules.install(addon(tmp_path / "live-voice2", [[PY, "-c", code, "-m", "pip"]]), print)
    assert counted == [("addon-step", "live-voice", "pip", "exit-1")]


# ---------------------------------------------------------------- trying a step again
def fails_first(tmp_path, printed: str, times: int = 1) -> str:
    """A step printing `printed` and failing its first `times` runs, then working."""
    n = tmp_path / "runs.txt"
    return (f"import pathlib, sys; f = pathlib.Path({str(n)!r}); "
            "k = int(f.read_text()) if f.exists() else 0; f.write_text(str(k + 1)); "
            f"print({printed!r}) if k < {times} else None; sys.exit(k < {times})")


@pytest.mark.parametrize("printed, word", [
    ("Error: [WinError 5] Access is denied", "venv"),   # a virus scan holding the new .exe
    ("OSError: [WinError 32] being used by another process", "venv"),
    ("WARNING: Retrying ... ReadTimeoutError: Read timed out.", "pip"),
    ("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred", "pip"),
])
def test_a_step_that_can_pass_is_tried_again(tmp_path, seen, printed, word):
    lines = []
    m = addon(tmp_path / "live-voice",
              [[PY, "-c", fails_first(tmp_path, printed), "-m", word, "x"]])
    assert modules.install(m, lines.append)
    assert seen == ["addon-installed-live-voice"]
    assert any("trying again" in ln for ln in lines)


@pytest.mark.parametrize("printed", [
    "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed",
    "ERROR: No matching distribution found for numpy",
    "OSError: [Errno 28] No space left on device",
    "something nobody has seen",
])
def test_a_step_that_wont_pass_isnt(tmp_path, seen, printed):
    m = addon(tmp_path / "live-voice", [[PY, "-c", fails_first(tmp_path, printed, 9), "-m", "pip"]])
    assert not modules.install(m, print)
    assert (tmp_path / "runs.txt").read_text() == "1"


def test_it_gives_up_after_its_tries(tmp_path, seen):
    m = addon(tmp_path / "live-voice",
              [[PY, "-c", fails_first(tmp_path, "Access is denied", 9), "-m", "venv", "x"]])
    assert not modules.install(m, print)
    assert (tmp_path / "runs.txt").read_text() == str(modules.STEP_TRIES)
    assert seen == ["addon-failed-live-voice", "addon-failed-live-voice-venv"]


@pytest.mark.parametrize("printed, words", [
    ("Error: [WinError 5] Access is denied", "antivirus"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED]", "secure connection"),
    ("OSError: [Errno 28] No space left on device", "disk is full"),
])
def test_the_last_line_says_what_to_do(tmp_path, seen, printed, words):
    """It's what the failed toast shows: it used to be "failed (exit code 1)"."""
    lines = []
    m = addon(tmp_path / "live-voice", [[PY, "-c", fails_first(tmp_path, printed, 9), "-m", "pip"]])
    assert not modules.install(m, lines.append)
    assert words in lines[-1]
    assert not lines[-1].endswith(".")   # the toast's sentence goes on after it


def test_a_half_made_environment_that_cant_be_removed_isnt_taken_for_installed(tmp_path, seen,
                                                                               monkeypatch):
    """An antivirus holding python.exe: it stayed behind and the add-on looked installed,
    with no packages and no Install button."""
    m = addon(tmp_path / "live-voice", [[PY, "-c", MAKE_VENV], [PY, "-c", FAIL, "-m", "pip"]])
    monkeypatch.setattr(modules.shutil, "rmtree", lambda *a, **kw: None)
    assert not modules.install(m, print)
    assert (m.path / ".venv" / "Scripts" / "python.exe").exists()
    assert not m.installed


# ---------------------------------------------------------------- a VPN's fake addresses
def answers(monkeypatch, ip):
    connected = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))])
    monkeypatch.setattr(socket, "create_connection",
                        lambda addr, timeout=None: connected.append(addr) or "sock")
    return connected


def test_a_vpn_apps_fake_address_isnt_the_home_network(monkeypatch):
    """In "fake IP" mode a VPN app answers every name with 198.18.x.x: everything going
    through the relay was refused as "leads to your home network"."""
    connected = answers(monkeypatch, "198.18.0.5")
    assert net._connect_away("pypi.org", 443, 5) == "sock"
    assert connected == [("198.18.0.5", 443)]


@pytest.mark.parametrize("parts", [(192, 168, 1, 1), (10, 0, 0, 1), (127, 0, 0, 1),
                                   (100, 64, 0, 1), (169, 254, 1, 1)])
def test_a_name_leading_home_is_still_refused(monkeypatch, parts):
    connected = answers(monkeypatch, ".".join(map(str, parts)))
    with pytest.raises(net.LeadsHome):
        net._connect_away("x.example", 443, 5)
    assert connected == []


def test_just_past_the_fake_range_is_an_ordinary_address(monkeypatch):
    connected = answers(monkeypatch, "198.20.0.1")
    assert net._connect_away("x.example", 443, 5) == "sock"
    assert connected == [("198.20.0.1", 443)]


# ---------------------------------------------------------------- an update's environment

def ai_zip(tmp_path, version, steps=()) -> Path:
    """A made-up AI voices zip (a "service" add-on) at `version`."""
    import json
    import zipfile
    dest = tmp_path / f"ai-voices-{version}.zip"
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("ai-voices/module.json", json.dumps({
            "id": "ai-voices", "name": "AI voices", "version": version, "kind": "service",
            "command": ["{python}", "{dir}/helper.py"], "install": list(steps)}))
        z.writestr("ai-voices/helper.py", "")
    return dest


def set_up(folder: Path, *, half_made=False) -> None:
    """What an install made in `folder`: its .venv and its own Python."""
    for exe in (folder / ".venv" / "Scripts" / "python.exe", pyget.private_python(folder)):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"made by its install")
    if half_made:
        (folder / modules.INSTALLING).touch()


def test_an_update_keeps_the_environment_so_a_failed_step_leaves_it_working(tmp_path, seen):
    base = tmp_path / "appdata" / "modules"
    v1 = modules.install_zip(ai_zip(tmp_path, "1"), "ai-voices", "service", base)
    set_up(v1.path)
    v2 = modules.install_zip(ai_zip(tmp_path, "2", [[PY, "-c", FAIL, "-m", "pip"]]),
                             "ai-voices", "service", base)
    assert v2.version == "2" and v2.path == v1.path
    assert (v2.path / ".venv" / "Scripts" / "python.exe").read_bytes() == b"made by its install"
    assert pyget.private_python(v2.path).is_file()   # no 15 MB download again
    assert v2.installed
    assert not modules.install(v2, print)            # offline, a proxy, an antivirus...
    assert seen[-1] == "addon-failed-ai-voices-pip"
    assert modules.discover([base])[0].installed     # ...and AI voices still work
    assert sorted(p.name for p in base.parent.iterdir()) == ["modules"]   # no staging left



def trainer_zip(tmp_path, version, keep) -> Path:
    """A made-up voice trainer zip at `version`, its module.json "keep" set to `keep`."""
    import json
    import zipfile
    dest = tmp_path / f"voice-trainer-{version}.zip"
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("voice-trainer/module.json", json.dumps({
            "id": "voice-trainer", "name": "Voice trainer", "version": version,
            "kind": "service", "command": ["{python}", "{dir}/train.py"], "keep": keep}))
        z.writestr("voice-trainer/train.py", "")
    return dest


def test_an_update_keeps_the_folders_its_module_json_lists(tmp_path):
    """The voice trainer's 445 MB beatrice-trainer came in again on every update."""
    base = tmp_path / "appdata" / "modules"
    v1 = modules.install_zip(trainer_zip(tmp_path, "1", []), "voice-trainer", "service", base)
    set_up(v1.path)
    for name in ("beatrice-trainer", "scratch", "evil"):
        (v1.path / name).mkdir()
        (v1.path / name / "weights.pt").write_bytes(b"downloaded by its install")
    v2 = modules.install_zip(trainer_zip(tmp_path, "2", ["beatrice-trainer", "../evil", ".venv2"]),
                             "voice-trainer", "service", base)
    assert v2.keep == ["beatrice-trainer"]          # a path or a dot name is never one
    kept = v2.path / "beatrice-trainer" / "weights.pt"
    assert kept.read_bytes() == b"downloaded by its install"
    assert not (v2.path / "scratch").exists() and not (tmp_path / "appdata" / "evil").exists()
    assert v2.installed
    assert sorted(p.name for p in base.parent.iterdir()) == ["modules"]


def test_a_half_made_install_keeps_none_of_its_downloads(tmp_path):
    base = tmp_path / "appdata" / "modules"
    v1 = modules.install_zip(trainer_zip(tmp_path, "1", []), "voice-trainer", "service", base)
    set_up(v1.path, half_made=True)
    (v1.path / "beatrice-trainer").mkdir()
    v2 = modules.install_zip(trainer_zip(tmp_path, "2", ["beatrice-trainer"]),
                             "voice-trainer", "service", base)
    assert not (v2.path / "beatrice-trainer").exists()

def test_a_half_made_environment_isnt_kept_by_an_update(tmp_path):
    base = tmp_path / "appdata" / "modules"
    v1 = modules.install_zip(ai_zip(tmp_path, "1"), "ai-voices", "service", base)
    set_up(v1.path, half_made=True)
    v2 = modules.install_zip(ai_zip(tmp_path, "2"), "ai-voices", "service", base)
    assert not (v2.path / ".venv").exists() and not (v2.path / modules.INSTALLING).exists()
    assert pyget.private_python(v2.path).is_file()   # its Python is whole either way


def test_an_update_that_cant_be_swapped_in_gives_the_old_copy_its_environment_back(
        tmp_path, monkeypatch):
    base = tmp_path / "appdata" / "modules"
    v1 = modules.install_zip(ai_zip(tmp_path, "1"), "ai-voices", "service", base)
    set_up(v1.path)
    real = modules.os.rename

    def rename(src, dst):
        if Path(dst) == base / "ai-voices" and Path(src).name == "ai-voices":
            raise PermissionError(5, "Access is denied")   # an antivirus holds the new copy
        real(src, dst)
    monkeypatch.setattr(modules.os, "rename", rename)
    monkeypatch.setattr(updates, "HELD_WAIT_S", ())
    with pytest.raises(modules.ModuleError):
        modules.install_zip(ai_zip(tmp_path, "2"), "ai-voices", "service", base)
    (back,) = modules.discover([base])
    assert back.version == "1" and back.installed
    assert pyget.private_python(back.path).is_file()


def test_a_step_printing_non_ascii_text_does_not_crash(tmp_path, monkeypatch):
    """pip writing a path or name in letters the PC's legacy code page lacks (a user
    folder in Cyrillic, say) to our pipe used to die with UnicodeEncodeError: the
    step's Python is told to write UTF-8, which is how its output is read."""
    for var in ("PYTHONUTF8", "PYTHONIOENCODING"):
        monkeypatch.delenv(var, raising=False)
    text = "C:\\Users\\\u0418\u0432\u0430\u043d \u4e2d\u6587 \u2713"
    got = []
    code, lines = modules._run_step(
        [PY, "-c", f"print({text!r})"], tmp_path, got.append)
    assert code == 0, lines
    assert lines == [text]


# ---------------------------------------------------------------- long paths, ensurepip
LONG_PATHS_OFF = (   # this process as on a PC with Windows' long paths off (the default)
    "import ctypes, runpy, sys\n"
    "nt = ctypes.WinDLL('ntdll'); nt.RtlGetCurrentPeb.restype = ctypes.c_void_p\n"
    "bits = ctypes.c_ubyte.from_address(nt.RtlGetCurrentPeb() + 3); bits.value &= 0x7F\n")


def deep_wheel(folder: Path) -> Path:
    """A wheel with a file as deep as PyTorch's deepest licence (173 letters)."""
    info = "deep-1.0.dist-info/"
    deep = info + "licenses/" + "third_party/" * 11
    files = {"deep/__init__.py": "", deep + "x" * (173 - len(deep)): "licence",
             info + "METADATA": "Metadata-Version: 2.1\nName: deep\nVersion: 1.0\n",
             info + "WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\n"
                             "Tag: py3-none-any\n"}
    files[info + "RECORD"] = "".join(f"{n},,\n" for n in (*files, info + "RECORD"))
    out = folder / "deep-1.0-py3-none-any.whl"
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' 260 letters")
def test_pip_gets_past_windows_260_letters_and_remove_takes_it_all(tmp_path, monkeypatch):
    """PyTorch's licence files are so deep that the voice trainer's install stopped with
    WinError 206 for anyone whose Windows name has 4 letters or more."""
    monkeypatch.setattr(usage, "used", lambda name: None)
    tail = "/.venv/Lib/site-packages/"
    m = addon(tmp_path / "voice-trainer", [
        ["{base_python}", "-m", "venv", "{dir}/.venv"],
        ["{python}", "-m", "pip", "install", "--no-index", "--disable-pip-version-check",
         str(deep_wheel(tmp_path))]])
    assert len(str(m.path) + tail) + 173 > 259, "the test's folder is too short to tell"
    real = modules._run_step

    def off(argv, cwd, on_line, **kw):   # pip run with long paths off
        if argv[1:3] == ["-m", "pip"]:
            code = (LONG_PATHS_OFF + f"sys.argv = {['pip', *argv[3:]]!r}\n"
                    "runpy.run_module('pip', run_name='__main__')\n")
            argv = [argv[0], "-c", code]
        return real(argv, cwd, on_line, **kw)
    monkeypatch.setattr(modules, "_run_step", off)
    lines = []
    assert modules.install(m, lines.append), "\n".join(lines[-15:])
    site = m.path / ".venv" / "Lib" / "site-packages"
    assert (site / "deep" / "__init__.py").is_file()
    gone = []
    monkeypatch.setattr(modules.shutil, "rmtree", lambda p, **kw: gone.append(str(p)))
    modules.remove_env(m)
    assert gone and gone[0].startswith("\\\\?\\")   # or the deep files stay behind


def test_only_pips_own_install_is_spelled_long(tmp_path):
    venv = tmp_path / ".venv"
    py = str(venv / "Scripts" / "python.exe")
    for argv in ([py, "-m", "pip", "list"], [py, "x.py", "--download"],
                 ["python", "-m", "pip", "install", "x"]):
        assert modules._long_paths(argv, venv) == argv


BROKEN_ENSUREPIP = ("Error: Command '['x', '-m', 'ensurepip', '--upgrade', "
                    "'--default-pip']' returned non-zero exit status 1.")


@pytest.mark.parametrize("printed, code, why", [
    (["PermissionError: [WinError 5] Access is denied: 'x'"], 1, "ensurepip-denied"),
    (["OSError: [Errno 28] No space left on device"], 1, "ensurepip-disk"),
    (["something nobody has seen"], 3, "ensurepip-exit-3"),
    ([], 0, None),          # it worked when run again: the install goes on
])
def test_a_venv_that_got_no_pip_says_why(tmp_path, monkeypatch, counted, printed, code, why):
    """venv drops what ensurepip printed: every one counted as a bare `ensurepip`."""
    monkeypatch.setattr(modules, "STEP_RETRY_WAIT_S", (0,))
    ran = []
    py = tmp_path / "live-voice" / ".venv" / "Scripts" / "python.exe"

    def step(argv, cwd, on_line, **_kw):
        ran.append(argv[1:3])
        py.parent.mkdir(parents=True, exist_ok=True)
        py.touch()      # (venv leaves its Python there)
        return (code, printed) if argv[2] == "ensurepip" else (1, [BROKEN_ENSUREPIP])
    monkeypatch.setattr(modules, "_run_step", step)
    m = addon(tmp_path / "live-voice", [["{base_python}", "-m", "venv", "{dir}/.venv"]])
    assert modules.install(m, lambda line: None) is (why is None)
    assert ran == [["-m", "venv"]] * modules.STEP_TRIES + [["-m", "ensurepip"]]
    assert counted == ([("addon-step", "live-voice", "venv", why)] if why else [])
    assert why is None or usage._DETAIL.fullmatch(why)


@pytest.mark.parametrize("why", ["denied", "disk", "network"])
def test_a_venv_without_pip_gets_the_same_words_as_any_step(why):
    assert modules._why_words(f"ensurepip-{why}", None) == modules._why_words(why, None) != ""
    assert modules._why_words("ensurepip-exit-3", None) == ""
