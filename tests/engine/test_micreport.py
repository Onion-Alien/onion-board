"""The mic set-up log: what it finds, who it never names, and when it's sent."""
from __future__ import annotations

import re
import sys
import time

import pytest

from engine.mic import micdiag
from soundboard.online.services import micreport

_REAL_SPAWN = micreport._spawn   # before conftest's per-test NO_SPAWN guard


GUID = "{11111111-2222-3333-4444-555555555555}"


def test_scrub_takes_out_who_this_is():
    home = "C:" + r"\Users\Sam Jones"
    env = {"USERPROFILE": home, "USERNAME": "Sam Jones", "COMPUTERNAME": "SAMS-PC"}
    other = "D:" + r"\Users\other"
    text = (home + r"\AppData\x.dll and " + other + r"\y.dll by Sam Jones on SAMS-PC, "
            "sam@example.com, Microphone (Blue Yeti)")
    out = micreport.scrub(text, env)
    for gone in ("Sam Jones", "SAMS-PC", "sam@example.com", "other"):
        assert gone not in out
    assert "Microphone (Blue Yeti)" in out   # the mic's name stays: it's what the log is for


@pytest.mark.parametrize("sddl,want", [
    ("D:P(A;OICI;FA;;;SY)(A;;0x1201bb;;;LS)", True),
    ("D:P(A;OICI;FA;;;SY)(A;OICI;0x1200a9;;;BU)", False),      # read only
    ("D:(D;;FW;;;LS)(A;;FA;;;LS)", False),                     # a Deny wins
    ("D:(A;OICIIO;0x1301bf;;;LS)", False),                     # inherit-only says nothing here
])
def test_access_list_read_for_the_effects_account(sddl, want):
    assert micdiag._lets(sddl, micdiag._RIGHTS_WRITE) is want


def test_enhancements_off_only_when_set():
    assert micdiag.enhancements_off({micdiag.DISABLE_SYSFX: "1"})
    assert not micdiag.enhancements_off({micdiag.DISABLE_SYSFX: "0"})
    assert not micdiag.enhancements_off({})


def looks(monkeypatch, **over):
    """findings() with every look at Windows answered by `over`, else "all fine"."""
    fine = {"dll_lines": ([], []), "log_lines": ([], []), "ring_lines_causes": ([], []),
            "service_lines": ([], []), "event_lines": ([], []), "protection_lines": [],
            "device_lines": [], "mic_check_lines": ([], []), "_run_by_eapo": False,
            "_voice_clarity_on": False, "_clarity_kept": False, "_modes_gone": False,
            "ring_only_for_another": ([], [])}
    fx = over.pop("fx", lambda g: {micdiag.FX % 6: micdiag.CLSID})
    for name, value in {**fine, **over}.items():
        monkeypatch.setattr(micdiag, name, lambda *a, v=value: v)
    monkeypatch.setattr(micdiag, "fx_dump", fx)


@pytest.mark.parametrize("over,word", [
    ({"dll_lines": ([], ["effect-not-registered"])}, "effect-not-registered"),
    ({"dll_lines": (["effect file: not there"], ["effect-file-missing"])}, "effect-file-missing"),
    ({"_voice_clarity_on": True}, "voice-clarity-on"),
    ({"_clarity_kept": True}, "voice-clarity-kept"),
    ({"_modes_gone": True}, "stream-list-gone"),
    ({"log_lines": ([], ["log-file-denied"])}, "log-file-denied"),
    ({"event_lines": ([], ["blocked-by-code-integrity"])}, "blocked-by-code-integrity"),
    ({"mic_check_lines": ([], ["mic-held-exclusively"])}, "mic-held-exclusively"),
])
def test_each_cause_reaches_the_verdict(monkeypatch, over, word):
    looks(monkeypatch, **over)
    micdiag._stages.clear()
    lines = micdiag.findings([GUID])
    assert word in next(s for s in lines if s.startswith("verdict:"))


def test_enhancements_off_and_lost_settings_reach_the_verdict(monkeypatch):
    looks(monkeypatch, fx=lambda g: {micdiag.DISABLE_SYSFX: "1"})
    micdiag._stages.clear()
    verdict = next(s for s in micdiag.findings([GUID]) if s.startswith("verdict:"))
    assert "enhancements-off" in verdict and "settings-lost" in verdict


def test_settings_rewritten_across_the_restart(monkeypatch):
    looks(monkeypatch, fx=lambda g: {micdiag.FX % 6: micdiag.CLSID + "|other"})
    micdiag._stages.clear()
    micdiag._stages["after the write"] = {GUID: {micdiag.FX % 6: micdiag.CLSID}}
    verdict = next(s for s in micdiag.findings([GUID]) if s.startswith("verdict:"))
    assert "settings-rewritten" in verdict
    micdiag._stages.clear()


def test_a_look_that_breaks_is_a_line_and_the_rest_go_on(monkeypatch):
    def broken():
        raise OSError("no")
    looks(monkeypatch, event_lines=([], ["blocked-by-defender"]))
    monkeypatch.setattr(micdiag, "dll_lines", broken)
    lines = micdiag.findings([])
    assert any("broken failed" in s or "failed: OSError" in s for s in lines)
    assert "blocked-by-defender" in next(s for s in lines if s.startswith("verdict:"))


def test_the_step_writes_its_report_as_it_goes(monkeypatch, tmp_path):
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "r.log")
    monkeypatch.setattr(micdiag, "findings", lambda g, code=None: ["=== why", "verdict: x"])
    monkeypatch.setattr(micdiag, "fx_dump", lambda g: {micdiag.FX % 7: "b"})
    micdiag.begin(["install", GUID])
    micdiag.stage("before the write", [GUID])
    for _i in range(3):
        micdiag.log.warning("a line the step logged")
    micdiag.end(8, [GUID])
    text = (tmp_path / "r.log").read_text(encoding="utf-8")
    for want in ("step: install", "--- before the write", " = b", "a line the step logged",
                 "verdict: x", "exit code: 8"):
        assert want in text
    assert text.count("a line the step logged") == 1 and "2 more times" in text
    assert not micdiag.active()
    micdiag.stage("after the step", [GUID])   # nothing begun: no writes, no error
    assert "after the step" not in (tmp_path / "r.log").read_text(encoding="utf-8")


def test_a_look_never_fails_the_step(monkeypatch, tmp_path):
    def boom():
        raise PermissionError("denied")
    monkeypatch.setattr(micdiag, "report_path", boom)
    micdiag.begin(["install", GUID])   # no exception
    assert not micdiag.active()
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "no folder" / "r.log")
    micdiag.begin(["install", GUID])
    assert not micdiag.active()


class Cfg:
    net_off: list = []


@pytest.fixture
def sends(monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(micreport.paths, "APP_DIR", tmp_path)   # (another copy's mark)
    monkeypatch.setattr(micreport, "_mine", set())
    monkeypatch.setattr(micreport, "_sends", 0)
    monkeypatch.setattr(micreport, "allowed", lambda cfg: True)
    monkeypatch.setattr(micreport, "build", lambda kind, mic, guid=None: f"{kind} {mic}")
    monkeypatch.setattr(micreport, "_post", lambda kind, body: got.append((kind, body)) or True)
    monkeypatch.setattr(micreport, "_spawn", lambda run: run())   # (here, at once)
    return got


def test_a_failure_sends_its_log_a_few_times_a_launch(sends):
    for _i in range(5):
        micreport.send(Cfg(), "code-8", "Mic")
    assert sends == [("code-8", "code-8 Mic")] * micreport.MAX_SENDS


def test_a_kind_is_only_a_fixed_word(sends):
    micreport.send(Cfg(), "name with spaces\n", "Mic")
    assert sends[0][0] == "other"


def test_a_recovery_report_uses_its_explicit_endpoint(monkeypatch, sends):
    looked = []
    monkeypatch.setattr(micreport, "build", lambda kind, mic, guid=None:
                        looked.append((kind, mic, guid)) or "report")
    assert micreport.send(Cfg(), "recovery-repair-code-8", "Other mic", guid=GUID)
    assert looked == [("recovery-repair-code-8", "Other mic", GUID)]
    assert sends == [("recovery-repair-code-8", "report")]


def test_nothing_goes_with_the_count_off(monkeypatch, sends):
    monkeypatch.setattr(micreport, "allowed", lambda cfg: False)
    assert micreport.send(Cfg(), "code-8", "Mic") is False
    assert not sends


def test_a_switch_turned_off_while_the_log_is_built_sends_nothing(monkeypatch, sends):
    """Building the log takes seconds. A test that turned the count on for a moment had
    its fakes undone by then, and the log went to the real server from the test run."""
    later = []
    monkeypatch.setattr(micreport, "_spawn", later.append)
    assert micreport.send(Cfg(), "code-8", "Mic")
    monkeypatch.setattr(micreport, "allowed", lambda cfg: False)
    (run,) = later
    run()
    assert not sends


def test_no_test_starts_a_real_send():
    from conftest import NO_SPAWN
    assert micreport._spawn is NO_SPAWN   # (the guard in conftest)


def test_it_goes_to_the_stores_server():
    from soundboard.online.services import store
    assert micreport.URL == store.BASE + "/v1/miclog"


def test_later_stages_show_only_what_changed():
    a, b = micdiag.FX % 6, "{0000-tuning},1"
    assert micdiag.fx_changes({a: "x", b: "1"}, {a: "x", b: "1"}) == ["no change"]
    said = micdiag.fx_changes({a: "x"}, {a: "y", b: "2"})
    assert len(said) == 2 and any("x -> y" in s for s in said)
    assert any("(none) -> 2" in s for s in said)
    assert "tuning" not in "\n".join(micdiag.fx_lines({a: "x", b: "1"}))


def test_a_drivers_own_value_and_a_missing_effect_say_so(monkeypatch):
    """A Realtek driver's own value going 0 -> 3 read as Voice Clarity coming back, and an
    effect that isn't on the PC was only a "?"."""
    monkeypatch.setattr(micdiag, "_effect_name", lambda c: "")
    from engine.mic import micstate
    gone = "{17AB05B2-E3B4-43FE-885B-06B84E251E5D}"
    monkeypatch.setattr(micstate, "effect_registered", lambda c: c != gone, raising=False)
    changed, = micdiag.fx_changes({"{00123682-6AD4},0": "0"}, {"{00123682-6AD4},0": "3"})
    assert "0 -> 3" in changed and "the driver's own" in changed
    lines = micdiag.fx_lines({micdiag.FX % 15: gone, micdiag.FX % 0: gone})
    assert [("NOT ON THIS PC" in s) for s in lines] == [True, False, False]


def test_each_stage_says_which_effects_windows_uses(monkeypatch, tmp_path):
    import uuid
    now = [micdiag.OWN_EFFECTS]
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "r.log")
    monkeypatch.setattr(micdiag, "findings", lambda g, code=None: [])
    monkeypatch.setattr(micdiag, "fx_dump", lambda g: {micdiag.FX % 7: "b"})
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path: {
        micdiag.EFFECT_SET: micdiag.OWN_EFFECTS,
        micdiag.EFFECT_SET_NOW: b"A" * 8 + uuid.UUID(now[0]).bytes_le})
    micdiag.begin(["install", GUID])
    micdiag.stage("after the write", [GUID])
    micdiag.stage("the same", [GUID])
    now[0] = micdiag.VOICE_CLARITY
    micdiag.stage("after the restart", [GUID])
    micdiag.end(0)
    said = [s for s in (tmp_path / "r.log").read_text(encoding="utf-8").splitlines()
            if "in use:" in s]
    assert len(said) == 2 and said[0].endswith("in use: Device Default Effects")
    assert "Device Default Effects, in use: Voice Clarity" in said[1]


def test_a_refused_mic_says_windows_microphone_access(monkeypatch):
    from engine.capture import appaudio
    monkeypatch.setattr(appaudio, "mic_open_report", lambda guid, during=None: {
        "opens": False, "hr": 0x80070005, "call": "Initialize"})
    monkeypatch.setattr(micdiag, "_audiodg_files", lambda: (None, "no"))
    set_at = int((time.time() - 40 + 11644473600) * 1e7)
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path: {
        "Value": "Deny", "LastSetTime": set_at} if path.endswith("NonPackaged") else {})
    lines, causes = micdiag.mic_check_lines(GUID)
    said, = [s for s in lines if "microphone access" in s]
    assert "desktop apps Deny (set 4" in said and "policy none" in said
    assert "mic-wont-open" in causes


def test_source_runs_never_send(monkeypatch):
    monkeypatch.delenv("ONIONBOARD_NO_STATS", raising=False)
    assert not micreport.allowed(Cfg())   # (a test run isn't frozen)


def test_the_log_stays_under_the_servers_limit(monkeypatch, tmp_path):
    from engine.mic import directmic
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path / "MicPlugin")
    (tmp_path / "MicPlugin").mkdir()
    report = tmp_path / "r.log"
    report.write_text("verdict: effect-file-missing\n" + "x" * 200_000, encoding="utf-8")
    monkeypatch.setattr(micdiag, "report_path", lambda: report)
    monkeypatch.setattr(micdiag, "snapshot", lambda g: ["=== now", "verdict: nothing-found"])
    body = micreport.build("code-8", "Microphone", GUID)
    assert len(body.encode()) <= micreport.MAX_BYTES
    assert body.startswith("Onion Board")


def test_the_log_says_what_can_refuse_an_admin_step(monkeypatch):
    """Only the effect's DLL was looked for in Windows' logs: one that says the app's own
    program was blocked read "0 about the effect"."""
    blocked = {"id": 3077, "time": "2026-12-29T01:39:00", "text":
               r"\Device\HarddiskVolume3\Users\Sam Jones\AppData\OnionBoard.exe | 0xc0e90002"}
    monkeypatch.setattr(micreport.sys, "executable", r"C:\x\OnionBoard.exe")
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path: {
        "ValidateAdminCodeSignatures": 1} if path.endswith("System") else {"Start": 4})
    monkeypatch.setattr(micdiag, "_events", lambda channel, query, count: (
        [blocked, dict(blocked, text="other.dll")] if "CodeIntegrity" in channel else [],
        "can't read it (code 5)" if "AppLocker" in channel else ""))
    lines = micreport.refusals()
    assert "ValidateAdminCodeSignatures 1" in lines[0] and "EnableLUA not set" in lines[0]
    assert lines[0].endswith("its service: DISABLED")
    assert "Code Integrity log: 1 of 2 about onionboard.exe" in lines
    assert "AppLocker log: can't read it (code 5)" in lines
    text = next(s for s in lines if "event 3077" in s)
    out = micreport.scrub(text, {"USERNAME": "sam"})   # (a folder named otherwise)
    assert "Jones" not in out and "OnionBoard.exe" in out


def test_a_windows_report_that_isnt_a_crash_isnt_called_one(monkeypatch):
    """Windows Error Reporting's RADAR_PRE_LEAK_64 report about audiodg (it uses a lot of
    memory) is event 1001 too: it made the verdict say the audio engine crashed, on PCs
    where it ran fine and only never loaded the effect. A real crash still counts."""
    leak = {"id": 1001, "time": "2026-11-07T14:57:05",
            "text": "1423403552265764565 | 5 | RADAR_PRE_LEAK_64 | Not available | 0 | "
                    "audiodg.exe | 10.0.26100.9711"}
    crash = {"id": 1001, "time": "2026-11-07T15:00:00",
             "text": "2213 | 4 | BEX64 | Not available | 0 | audiodg.exe | obmic-1.dll"}
    error = {"id": 1000, "time": "2026-11-07T15:00:00",
             "text": "audiodg.exe | 10.0.26100.1 | obmic-1.dll | c0000005"}

    def events(found):
        return lambda channel, query, count: (found if "EventID=1000" in query else [], "")
    monkeypatch.setattr(micdiag, "_events", events([leak]))
    lines, causes = micdiag.event_lines()
    assert "audio-engine-crashed" not in causes
    assert "audio engine crashes this week: 0" in lines
    for real in (crash, error):
        monkeypatch.setattr(micdiag, "_events", events([leak, real]))
        lines, causes = micdiag.event_lines()
        assert any(c.startswith("audio-engine-crashed") for c in causes)
        assert "audio engine crashes this week: 1" in lines


# Windows' own words for one crash of the audio engine: event 1000, then two reports of it
_CRASH_TEXT = ("AUDIODG.EXE | 10.0.26100.1 | a8202546 | {module} | 10.0.26100.1 | 363d4cb0 | "
               "{code} | 0000000000112f75 | 0xcc0 | 0x1dd916e80455fb2 | "
               "C:\\WINDOWS\\system32\\AUDIODG.EXE | C:\\WINDOWS\\SYSTEM32\\{module} | 01b4f74e")
_REPORT_TEXT = "0 | APPCRASH | Not available | 0 | AUDIODG.EXE | 10.0.26100.1 | c0000374"


def _crash_log(monkeypatch, tmp_path, effect_log, module="ntdll.dll", code="c0000374",
               reports=("2026-12-25T01:40:51", "2026-12-25T01:40:52")):
    """event_lines() on a PC whose audio engine (process 3264, started 2026-12-21 17:12:47)
    crashed at 2026-12-25 01:40:49, with that log of the effect's."""
    events = [{"id": 1001, "time": t, "text": _REPORT_TEXT} for t in reversed(reports)]
    events.append({"id": 1000, "time": "2026-12-25T01:40:49",
                   "text": _CRASH_TEXT.format(module=module, code=code)})
    monkeypatch.setattr(micdiag, "_events", lambda channel, query, count: (
        events if "EventID=1000" in query else [], ""))
    monkeypatch.setattr(micdiag, "data_dir", lambda: tmp_path)
    monkeypatch.setenv("ProgramData", str(tmp_path))
    if effect_log is not None:
        (tmp_path / micdiag.APO_LOG).write_text(effect_log, encoding="utf-8")
    return micdiag.event_lines()


_LOADED = ("2026-12-21 02:55:10 pid 22684: unlock\n"
           "2026-12-21 17:13:23 pid 3264: dll loaded in AUDIODG.EXE\n"
           "2026-12-21 17:13:35 pid 3264: lock: 48000 Hz, 2 ch, float32\n")


def test_one_audio_engine_crash_is_counted_once(monkeypatch, tmp_path):
    """Windows writes up to three events about one crash: the log said "3 crashes"."""
    lines, causes = _crash_log(monkeypatch, tmp_path, _LOADED)
    assert "audio engine crashes this week: 1" in lines
    # with no event 1000 (cleared, or cut off) its reports still count, once
    monkeypatch.setattr(micdiag, "_events", lambda channel, query, count: (
        [{"id": 1001, "time": t, "text": _REPORT_TEXT}
         for t in ("2026-12-25T09:00:00", "2026-12-25T01:40:52", "2026-12-25T01:40:51")]
        if "EventID=1000" in query else [], ""))
    lines, causes = micdiag.event_lines()
    assert "audio engine crashes this week: 2" in lines and causes == ["audio-engine-crashed"]


@pytest.mark.parametrize("effect_log, cause, said", [
    (_LOADED, "audio-engine-crashed-effect-running", "running then"),
    (_LOADED + "2026-12-21 22:12:25 pid 3264: unlock\n", "audio-engine-crashed-effect-stopped",
     "loaded there but stopped, its last line there 75.5 h before"),
    ("2026-12-21 02:55:10 pid 22684: unlock\n", "audio-engine-crashed-without-effect",
     "never loaded there"),
    # the same process number, but before that process started: another one
    ("2026-12-20 01:00:00 pid 3264: dll loaded in AUDIODG.EXE\n",
     "audio-engine-crashed-without-effect", "never loaded there"),
    ("2026-12-26 02:34:50 pid 3360: dll loaded in AUDIODG.EXE\n", "audio-engine-crashed",
     "can't tell (its log starts later)"),
    (None, "audio-engine-crashed", "can't tell (FileNotFoundError)")])
def test_an_audio_engine_crash_says_if_the_effect_was_in_it(monkeypatch, tmp_path, effect_log,
                                                            cause, said):
    """Damaged memory is always noticed in ntdll.dll, whoever did it. The log said only that
    the audio engine crashed, not whether the effect was even in that process."""
    lines, causes = _crash_log(monkeypatch, tmp_path, effect_log)
    assert causes == [cause]
    line = next(x for x in lines if "c0000374 in ntdll.dll" in x and "the effect:" in x)
    assert said in line and "ran 80.5 h" in line


def test_an_audio_engine_crash_in_our_own_file_says_so(monkeypatch, tmp_path):
    _lines, causes = _crash_log(monkeypatch, tmp_path, _LOADED, "obmic-5f176815cecf.dll",
                                "c0000005")
    assert causes == ["audio-engine-crashed-in-effect"]


def test_an_audio_engine_crash_names_the_effects_in_it(monkeypatch, tmp_path):
    """From Windows' own report of it, which only an admin may read."""
    import os
    died = 1798162849   # 2026-12-25 01:40:49
    report = tmp_path / "Microsoft" / "Windows" / "WER" / "ReportArchive" / "AppCrash_AUDIODG.EXE_1"
    report.mkdir(parents=True)
    windows = os.environ["SystemRoot"]
    (report / "Report.wer").write_text(
        "Version=1\nEventType=APPCRASH\n"
        f"LoadedModule[0]={windows}\\system32\\AUDIODG.EXE\n"
        f"LoadedModule[1]={windows}\\SYSTEM32\\ntdll.dll\n"
        "LoadedModule[2]=C:\\Program Files\\Onion Board Mic\\obmic-5f176815cecf.dll\n"
        f"LoadedModule[3]={windows}\\System32\\DriverStore\\FileRepository\\x\\RltkAPOU642.dll\n",
        encoding="utf-16")
    os.utime(report, (died + 5, died + 5))
    lines, _causes = _crash_log(monkeypatch, tmp_path, _LOADED)
    assert "    loaded in it: obmic-5f176815cecf.dll, RltkAPOU642.dll" in lines
    os.utime(report, (died - 86400, died - 86400))   # another crash's
    lines, _causes = _crash_log(monkeypatch, tmp_path, _LOADED)
    assert "    loaded in it: Windows kept no report" in lines


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' byte-range locks")
def test_the_ring_line_reads_while_a_board_holds_its_lock(monkeypatch, tmp_path):
    """A running board locks 4 bytes of the ring's header (RingWriter.claim): the look
    read past them, buffered, and said "can't read it (PermissionError)" whenever a board
    ran, so the log never showed whether the effect was running."""
    import msvcrt
    import struct

    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 72, micring._tick())
    struct.pack_into("<I", raw, 80, 5)
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    with open(ring, "r+b") as board:   # as the board holds it
        board.seek(84)
        msvcrt.locking(board.fileno(), msvcrt.LK_NBLCK, 4)
        try:
            (line,), ran = micdiag.ring_lines()
        finally:
            board.seek(84)
            msvcrt.locking(board.fileno(), msvcrt.LK_UNLCK, 4)
    assert "effect version 5" in line and "last block 0.0 s ago" in line, line
    assert ran


def test_a_failure_that_went_away_while_its_log_was_built_sends_nothing(sends):
    """The effect running again by the time the log is built (its stream restarted, over
    by itself): no log. Still failing: it goes."""
    micreport.send(Cfg(), "not-running", "Mic", still=lambda: False)
    assert not sends
    micreport.send(Cfg(), "not-running", "Mic", still=lambda: True)
    assert sends == [("not-running", "not-running Mic")]


def test_the_ring_line_says_a_block_from_before_the_last_restart(monkeypatch, tmp_path):
    """The tick restarts at boot, so a block from before a restart is ahead of the clock:
    the line said "last block -15868.9 s ago". It says when it was, and never "ran"."""
    import struct

    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 72, micring._tick() + 15_868_900)
    struct.pack_into("<I", raw, 80, 5)
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    (line,), ran = micdiag.ring_lines()
    assert "last block before the last restart" in line and " -" not in line, line
    assert not ran


def _verdict(lines):
    return next(s for s in lines if s.startswith("verdict:"))


def test_a_mic_the_effect_shut_is_the_verdict_not_what_taking_it_off_left(monkeypatch):
    """Exit code 10: the effect came off a mic that wouldn't open with it (a Bluetooth
    hands-free headset's), which unregisters it and empties the mic's settings. Those were
    in the verdict as if they were why it failed."""
    looks(monkeypatch, dll_lines=([], ["effect-not-registered"]), fx=lambda g: {},
          mic_check_lines=([], ["engine-did-not-load-effect"]))
    micdiag._stages.clear()
    verdict = _verdict(micdiag.findings([GUID], micdiag.MIC_SHUT_UNDONE))
    assert verdict == "verdict: mic-wont-open-with-effect"
    assert "effect-not-registered" in _verdict(micdiag.findings([GUID], 8))


def _effect_log(monkeypatch, tmp_path, text):
    monkeypatch.setattr(micdiag, "data_dir", lambda: tmp_path)
    (tmp_path / micdiag.APO_LOG).write_text(text, encoding="utf-8")


def test_formats_the_effect_was_asked_for_and_never_ran_with(monkeypatch, tmp_path):
    """The engine loaded it and asked it for formats, but never locked it: on two PCs a
    USB mic behind Intel's audio asked only for formats it doesn't take."""
    old = ("1 pid 1: dll loaded in AUDIODG.EXE\n"
           "2 pid 1: format asked: tag 65534, 48000 Hz, 2 ch, 32 bits (other side set)\n"
           "3 pid 1: lock: 48000 Hz, 2 ch, float 1\n")
    new = ("4 pid 2: dll loaded in AUDIODG.EXE\n"
           "5 pid 2: initialize: endpoint {X}, 56 bytes, discovery 0, child no\n"
           "6 pid 2: format asked: tag 65534, 48000 Hz, 1 ch, 32 bits (other side set)\n"
           "7 pid 2: format asked: tag 65534, 48000 Hz, 1 ch, 16 bits (other side set)\n")
    _effect_log(monkeypatch, tmp_path, old + new)
    lines, causes = micdiag.effect_said()
    assert causes == ["format-refused"]
    assert "48000 Hz, 1 ch, 32 bits, tag 65534, 48000 Hz, 1 ch, 16 bits" in lines[0]
    _effect_log(monkeypatch, tmp_path, old)   # it ran: nothing to say
    assert micdiag.effect_said() == ([], [])


def test_a_drivers_effects_in_the_audio_engine_are_named():
    """They're under Windows' folder: every log said "its other files: none"."""
    store = r"C:\Windows\System32\DriverStore\FileRepository\x.inf_amd64\RltkAPOU64.dll"
    for path, named in ((store, True), (r"C:\Windows\System32\SomeApo.dll", True),
                        (r"C:\Windows\System32\ntdll.dll", False),
                        (r"C:\Program Files\X\x.dll", True)):
        assert micdiag._worth_naming(path, r"c:\windows") is named, path


def test_not_loaded_is_found_without_rights_to_the_audio_engine(monkeypatch, tmp_path):
    """As admin the engine's files can't be listed (error 5): the verdict said
    nothing-found, and the same set-up as SYSTEM said engine-did-not-load-effect. The
    effect writing nothing and running on nothing while the mic is open says it too."""
    from engine.capture import appaudio

    def opens(guid, during):
        during()
        return {"opens": True, "format": "48000 Hz"}
    monkeypatch.setattr(appaudio, "mic_open_report", opens)
    monkeypatch.setattr(micdiag, "_audiodg_files", lambda: (None, "can't look inside it"))
    monkeypatch.setattr(micdiag, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(micdiag, "ring_lines", lambda: ([], False))
    assert "engine-did-not-load-effect" in micdiag.mic_check_lines(GUID)[1]
    assert micdiag.mic_check_lines(GUID, ours=False)[1] == []   # it isn't on the mic
    (tmp_path / micdiag.APO_LOG).write_text("x", encoding="utf-8")   # it wrote: it loaded
    assert micdiag.mic_check_lines(GUID)[1] == []


def test_mic_check_requires_ring_tick_to_advance_during_open(monkeypatch, tmp_path):
    """A ring block from 7 s earlier (within RING_FRESH_MS = 120 s) must not count as
    proof the effect loaded during mic_check_lines when its tick never moved."""
    import struct

    from engine.capture import appaudio
    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 72, micring._tick() - 7000)
    ring.write_bytes(bytes(raw))
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    monkeypatch.setattr(micdiag, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(micdiag, "_audiodg_files", lambda: (None, "can't look inside it"))

    def unchanged(guid, during):
        during()
        return {"opens": True, "format": "48000 Hz"}

    monkeypatch.setattr(appaudio, "mic_open_report", unchanged)
    lines, causes = micdiag.mic_check_lines(GUID)
    assert "engine-did-not-load-effect" in causes
    assert any("wrote nothing while the mic was open" in line for line in lines)

    def advances(guid, during):
        struct.pack_into("<Q", raw, 72, micring._tick())
        ring.write_bytes(bytes(raw))
        during()
        return {"opens": True, "format": "48000 Hz"}

    monkeypatch.setattr(appaudio, "mic_open_report", advances)
    assert micdiag.mic_check_lines(GUID)[1] == []

    # Truncated or bad-magic ring headers return None safely.
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"short")
    assert micdiag.read_ring_head(bad) is None
    bad_magic = bytearray(raw)
    bad_magic[:4] = b"\x00\x00\x00\x00"
    bad.write_bytes(bytes(bad_magic))
    assert micdiag.read_ring_head(bad) is None


@pytest.mark.parametrize("frames,ran,said,cause", [
    (4800, True, "4800 frames, the effect ran on it: yes", []),
    (4800, False, "4800 frames, the effect ran on it: NO", ["effect-not-run-on-sound"]),
    (0, False, "0 frames, the effect ran on it: NO", ["mic-gives-no-sound"]),
])
def test_the_log_says_if_the_mic_or_only_the_effect_was_dead(monkeypatch, tmp_path, frames,
                                                             ran, said, cause):
    """A log said the effect was started on the mic and its last block was 6 s old, and
    nothing in it told a mic that gives no sound from an effect Windows skips."""
    import struct

    from engine.capture import appaudio
    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    struct.pack_into("<Q", raw, 72, micring._tick() - 6200)
    ring.write_bytes(bytes(raw))

    def opened(guid, during):
        if ran:
            struct.pack_into("<Q", raw, 72, micring._tick())
            ring.write_bytes(bytes(raw))
        during()
        return {"opens": True, "format": "44100 Hz", "frames": frames}
    monkeypatch.setattr(appaudio, "mic_open_report", opened)
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    monkeypatch.setattr(micdiag, "_audiodg_files", lambda: (None, "can't look inside it"))
    monkeypatch.setattr(micdiag, "_still_running", lambda guid: True)
    lines, causes = micdiag.mic_check_lines(GUID)
    assert any(line.endswith(said) for line in lines), lines
    assert causes == cause


def test_the_app_s_own_mic_is_in_the_log_and_never_costs_the_rest(monkeypatch, tmp_path):
    from engine.mic import directmic
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "none.log")
    monkeypatch.setattr(micdiag, "snapshot", lambda g: ["=== now", "verdict: nothing-found"])
    log = micreport.build("not-running", "Mic", GUID, lambda guid: f"own mic, asked of {guid}")
    assert f"own mic, asked of {GUID}" in log

    def fails(guid):
        raise OSError("no")
    log = micreport.build("not-running", "Mic", GUID, fails)
    assert "verdict: nothing-found" in log and "own mic: can't tell, OSError" in log


def test_a_shut_mic_and_the_current_one_can_have_different_ids(monkeypatch, tmp_path):
    from engine.mic import directmic
    new = "{22222222-3333-4444-5555-666666666666}"
    report = tmp_path / "setup.log"
    report.write_text(f"+   0.00s step: install {GUID}\n"
                      f"+  60.00s mic check on {GUID}: not active (4)\n"
                      "+  61.00s verdict: settings-lost mic-not-active\n"
                      "+  61.00s exit code: 9\n", encoding="utf-8")
    monkeypatch.setattr(micdiag, "report_path", lambda: report)
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(directmic, "worked_on", lambda mic: None)
    monkeypatch.setattr(micdiag, "snapshot", lambda g: [f"mic check on {g}: opens"])
    for guid, changed in [(new, True), (GUID.upper(), False)]:
        head = micreport.build("code-9", "Mic", guid).split("\n\n")[0]
        assert ("different-endpoint" in head) is changed
        assert "mic-not-active" in head


def test_the_log_says_when_the_mic_is_back_under_another_id(monkeypatch, tmp_path):
    """Log 1500 read as Windows taking the effect off a mic; it was never on that id."""
    from engine.mic import directmic
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(micdiag, "report_path", lambda: tmp_path / "none.log")
    monkeypatch.setattr(micdiag, "snapshot", lambda g: ["=== now", "verdict: settings-lost"])
    for was, said in (("{old}", True), (GUID.lower(), False), (None, False)):
        monkeypatch.setattr(directmic, "worked_on", lambda mic, was=was: was)
        log = micreport.build("taken-off", "Mic", GUID)
        assert ("under another id: {old}" in log) is said


def test_an_effect_already_running_isnt_called_not_loaded(monkeypatch, tmp_path):
    """One start of the effect serves every app, so with the board's own stream on the mic
    opening it again writes nothing: five logs said engine-did-not-load-effect though the
    effect's log showed it started on that mic seconds before, and never stopped."""
    from engine.capture import appaudio
    monkeypatch.setattr(appaudio, "mic_open_report",
                        lambda guid, during: during() or {"opens": True, "format": "48000 Hz"})
    monkeypatch.setattr(micdiag, "_audiodg_files", lambda: (None, "can't look inside it"))
    monkeypatch.setattr(micdiag, "ring_lines", lambda: ([], False))
    monkeypatch.setattr(micdiag, "_heard_from_effect", lambda since: False)
    monkeypatch.setattr(micdiag, "_audiodg_pids", lambda: [2])
    started = ("1 pid 2: dll loaded in AUDIODG.EXE\n"
               f"2 pid 2: initialize: endpoint {GUID.upper()}, 56 bytes, discovery 0, child no\n"
               "3 pid 2: lock: 48000 Hz, 2 ch, float32, max 480 frames, ring open, slot 0\n")
    not_loaded = ["engine-did-not-load-effect"]
    _effect_log(monkeypatch, tmp_path, started)
    assert micdiag.mic_check_lines(GUID)[1] == []
    for text in (started + "4 pid 2: unlock\n",            # stopped again
                 started.replace("pid 2", "pid 1"),         # an audio engine that's gone
                 started.replace(GUID.upper(), "{OTHER}")):   # on another mic
        _effect_log(monkeypatch, tmp_path, text)
        assert micdiag.mic_check_lines(GUID)[1] == not_loaded, text


def test_the_log_says_which_mic_the_board_told_the_effect_to_run_on(monkeypatch, tmp_path):
    """The effect stands down on every mic but that one, and then looks exactly like one
    that never loaded. Read while a board runs, past the bytes it locks."""
    import msvcrt
    import struct

    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)

    def told(only):
        raw = bytearray(micring.new_ring_bytes())
        struct.pack_into("<I", raw, micring.HEAD.fields["only_mic"][1], only)
        ring.write_bytes(bytes(raw))
        with open(ring, "r+b") as board:
            board.seek(84)
            msvcrt.locking(board.fileno(), msvcrt.LK_NBLCK, 4)
            try:
                return micdiag.ring_only_for_another(GUID)
            finally:
                board.seek(84)
                msvcrt.locking(board.fileno(), msvcrt.LK_UNLCK, 4)
    assert told(0)[1] == [] and "any mic" in told(0)[0][0]
    assert told(micring.mic_hash(GUID))[1] == []
    lines, causes = told(micring.mic_hash("{an-old-id}"))
    assert causes == ["effect-told-another-mic"] and "ANOTHER mic" in lines[0]
    looks(monkeypatch, ring_only_for_another=(lines, causes))
    assert _verdict(micdiag.findings([GUID])) == "verdict: effect-told-another-mic"


def test_an_older_apps_effect_file_is_named(monkeypatch, tmp_path):
    installed, bundled = tmp_path / "obmic-old.dll", tmp_path / "obmic.dll"
    installed.write_bytes(b"old")
    # (of another length: written again below, a file of the same length within one tick of
    # Windows' file clock is taken for the one before, micstate._digest)
    bundled.write_bytes(b"newer")
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path: {"": str(installed)})
    monkeypatch.setattr(micdiag, "bundled_dll", lambda: bundled)
    monkeypatch.setattr(micdiag, "_sddl", lambda p: "")
    assert "effect-file-old" in micdiag.dll_lines()[1]
    bundled.write_bytes(b"old")
    assert "effect-file-old" not in micdiag.dll_lines()[1]


def test_equalizer_apo_in_the_effects_place_is_named(monkeypatch):
    eapo = "{EACD2258-FCAC-4FF4-B36D-419E924A6D79}"
    looks(monkeypatch, fx=lambda g: {micdiag.FX % 5: eapo})
    monkeypatch.setattr(micdiag, "_effect_name",
                        lambda c: "EqualizerAPO Pre-Mix Class EqualizerAPO.dll")
    micdiag._stages.clear()
    assert _verdict(micdiag.findings([GUID])) == "verdict: settings-lost equalizer-apo-on-mic"


def test_skipping_a_virtual_mic_does_not_attach_another_setup(monkeypatch, tmp_path):
    from engine.mic import directmic
    report = tmp_path / "recent.log"
    report.write_text("earlier mic setup, exit code: 0", encoding="utf-8")
    monkeypatch.setattr(micdiag, "report_path", lambda: report)
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(directmic, "worked_on", lambda name: None)
    monkeypatch.setattr(micdiag, "snapshot", lambda guid: ["current mic"])
    for kind in ("virtual-mic", "recovery-install-virtual-mic"):
        body = micreport.build(kind, "Mic", GUID)
        assert "virtual-mic-skipped" in body and "current mic" in body
        assert "earlier mic setup" not in body


def test_one_verdict_on_top_the_admin_steps(monkeypatch, tmp_path):
    """The step as SYSTEM and the look as the user both wrote one, and they were both put
    on top, saying opposite things."""
    from engine.mic import directmic
    monkeypatch.setattr(directmic, "data_dir", lambda: tmp_path / "MicPlugin")
    (tmp_path / "MicPlugin").mkdir()
    report = tmp_path / "r.log"
    report.write_text("+  72.28s verdict: engine-did-not-load-effect\n", encoding="utf-8")
    monkeypatch.setattr(micdiag, "report_path", lambda: report)
    monkeypatch.setattr(micdiag, "snapshot", lambda g: ["=== now", "verdict: nothing-found"])
    head = micreport.build("code-8", "Microphone", GUID).split("\n\n")[0].splitlines()
    assert [s for s in head if "verdict" in s] == ["verdict: engine-did-not-load-effect"]
    report.unlink()   # no step: the look's
    head = micreport.build("not-running", "Microphone", GUID).split("\n\n")[0]
    assert head.endswith("verdict: nothing-found")
    head = micreport.build("virtual-mic", "Microphone", GUID).split("\n\n")[0]
    assert head.endswith("verdict: virtual-mic-skipped")


def test_spawn_never_waits_for_the_thread_to_get_going(monkeypatch):
    """micreport.send runs on the UI thread; Thread.start waits with no limit for the new
    thread to run and froze the window permanently when a thread couldn't start."""
    import threading
    import time

    def stuck(self):
        time.sleep(3)
        raise AssertionError("Thread.start was used")
    monkeypatch.setattr(threading.Thread, "start", stuck)
    done = threading.Event()
    names = []

    def work():
        names.append(threading.current_thread().name)
        done.set()

    t0 = time.monotonic()
    _REAL_SPAWN(work)
    assert time.monotonic() - t0 < 0.5
    assert done.wait(5)
    assert names == ["mic-log"]


@pytest.mark.parametrize("behind, runs", [(5900, True), (0, False), (5900, False)])
def test_the_look_tells_a_running_effect_by_its_own_count(monkeypatch, tmp_path, behind, runs):
    """Five logs of one failure (1442-1446) had three different clean-mic counts, so the
    effect ran on, and each said its last block was 5.9 s old: the log shows both, from
    two looks, and names it. An effect that really stopped is only "no new block"."""
    import struct

    from engine.mic import micring
    ring = tmp_path / "ring2.bin"
    raw = bytearray(micring.new_ring_bytes())
    count = [1_000_000]

    def write():
        struct.pack_into("<Q", raw, 56, count[0])
        struct.pack_into("<Q", raw, 72, count[0] // 48 if not runs else 10_000 + count[0] // 48)
        ring.write_bytes(bytes(raw))

    def later(_s):
        if runs:
            count[0] += 24_000   # 500 ms of blocks
            write()
    write()
    monkeypatch.setattr(micdiag, "ring_path", lambda: ring)
    monkeypatch.setattr(micdiag.time, "sleep", later)
    monkeypatch.setattr(micdiag, "_tick", lambda: 10_000 + 1_024_000 // 48 + behind)
    (line,), causes = micdiag.ring_moving()
    if runs:
        assert "+24000 clean-mic frames" in line and "+500 ms" in line, line
        assert "5900 ms behind" in line, line
        assert causes == ["effect-runs-but-reads-as-stopped"]
    else:
        assert "no new block" in line and not causes, line


def test_a_working_effect_is_not_called_stopped(monkeypatch, tmp_path):
    heads = iter([(48_000, 1000, 6), (72_000, 1500, 6)])
    monkeypatch.setattr(micdiag, "read_ring_head", lambda: next(heads))
    monkeypatch.setattr(micdiag.time, "sleep", lambda s: None)
    monkeypatch.setattr(micdiag, "_tick", lambda: 1510)
    assert micdiag.ring_moving()[1] == []


def test_five_copies_send_one_log(tmp_path):
    """One failure sent five logs in the same second, each built on its own: a copy counts
    only its own (MAX_SENDS). Five real processes at once, one folder: one log goes."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    go = tmp_path / "go"
    code = ("import sys, time, pathlib\n"
            "from soundboard.sounds import paths\n"
            "paths.APP_DIR = pathlib.Path(sys.argv[1])\n"
            "from soundboard.online.services import micreport as m\n"
            "m.allowed = lambda cfg: True\n"
            "m.build = lambda kind, mic, guid=None: 'log'\n"
            "m._post = lambda kind, body: print('SENT', flush=True) or True\n"
            "m._spawn = lambda run: run()\n"
            "print('ready', flush=True)\n"
            "end = time.time() + 60\n"
            "while not pathlib.Path(sys.argv[2]).exists() and time.time() < end:\n"
            "    time.sleep(0.001)\n"
            "m.send(None, 'not-running', 'Mic', still=lambda: True)\n")
    folder = tmp_path / "app"
    folder.mkdir()
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path),
           "PYTHONPATH": os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")])}
    copies = [subprocess.Popen([sys.executable, "-c", code, str(folder), str(go)], cwd=root,
                               env=env, stdout=subprocess.PIPE, text=True) for _ in range(5)]
    try:
        for p in copies:
            assert p.stdout is not None and p.stdout.readline().strip() == "ready"
        go.touch()
        said = [p.communicate(timeout=60)[0].split() for p in copies]
    finally:
        for p in copies:
            p.kill()
    assert sum(said, []) == ["SENT"]


def test_an_old_mark_goes_and_the_next_failure_is_sent(monkeypatch, sends):
    """Another copy's mark holds a log back for SAME_S only, and only its own kind."""
    now = [1_000_000 * micreport.SAME_S + 5.0]
    monkeypatch.setattr(micreport.time, "time", lambda: now[0])
    import os
    n = int(now[0] // micreport.SAME_S)
    mark = micreport.paths.APP_DIR / f"{micreport.MARK}not-running-{n}"
    mark.touch()
    os.utime(mark, (now[0], now[0]))
    micreport.send(Cfg(), "not-running", "Mic")
    assert not sends
    micreport.send(Cfg(), "code-8", "Mic")
    assert [k for k, _ in sends] == ["code-8"]
    now[0] += 2 * micreport.SAME_S
    micreport.send(Cfg(), "not-running", "Mic")
    assert [k for k, _ in sends] == ["code-8", "not-running"]
    assert not mark.exists()


def test_the_app_opened_again_after_a_failed_set_up_sends_no_second_log(monkeypatch, sends):
    """A mic log pair: code-8, the app closed and opened again, and 8 s later not-running,
    the same mic still without the effect."""
    micreport.send(Cfg(), "code-8", "Mic")
    monkeypatch.setattr(micreport, "_mine", set())   # (opened again)
    monkeypatch.setattr(micreport, "_sends", 0)
    micreport.send(Cfg(), "not-running", "Mic")
    assert [k for k, _ in sends] == ["code-8"]
    micreport.send(Cfg(), "taken-off", "Mic")   # another failure's
    now = micreport.time.time() + 2 * micreport.SAME_S
    monkeypatch.setattr(micreport.time, "time", lambda: now)
    micreport.send(Cfg(), "not-running", "Mic")
    assert [k for k, _ in sends] == ["code-8", "taken-off", "not-running"]


def test_the_look_says_how_many_copies_run():
    (line,), _ = micdiag._copies()
    assert "copies of this app running: " in line and "shutting down: no" in line, line
    assert "started ?" not in line


def test_the_look_says_how_the_mics_driver_streams():
    fmt = bytes.fromhex("4100000001000000feff020080bb000000650400060018001600")
    assert micdiag.stream_line({micdiag.EVENT_DRIVEN: 1, micdiag.DEVICE_FORMAT: fmt}) == \
        "driven by events: 1, device format: 48000 Hz, 2 ch, 24 bit, tag 0xfffe"
    for none in ({}, {micdiag.DEVICE_FORMAT: b"\x41"}):
        assert micdiag.stream_line(none) == "driven by events: does not say, device format: ?"


def test_the_look_says_when_the_mics_settings_and_driver_last_changed(monkeypatch):
    """Mics lost the effect's settings and no log could say to what. The driver's registry
    key can't: a Realtek or Intel driver writes to it at every start of Windows, so a log
    read as if its driver was put on just then. Windows' own date of it is what counts."""
    def filetime(ago):
        return int((time.time() - ago + 11644473600) * 1e7)
    keys = {rf"{micdiag.CAPTURE_KEY}\{GUID}\Properties":
            {"{b3f8fa53-0004-438e-9003-51a46e139bfc},2": "{1}.USB\\VID_1\\5",
             micdiag.DRIVER_PUT_ON: b"\x40\0\0\0\x01\0\0\0"
                                    + filetime(9000).to_bytes(8, "little")},
            r"SYSTEM\CurrentControlSet\Enum\USB\VID_1\5": {"Driver": r"{4d36}\0001"}}
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path: keys.get(path, {}))
    asked = []
    monkeypatch.setattr(micdiag, "_changed", lambda path: asked.append(path) or "60 s ago")
    monkeypatch.setattr(micdiag, "_driver_put_on",
                        lambda device: filetime(500) if device == r"USB\VID_1\5" else None)
    changed, driver = micdiag.device_lines(GUID)[-2:]
    assert "its effect settings 60 s ago, our notes on it 60 s ago, Windows started " in changed
    assert asked == [rf"{micdiag.CAPTURE_KEY}\{GUID}\FxProperties",
                     rf"{micdiag.ENDPOINTS_KEY}\{GUID}"]
    ours, mics = re.findall(r"(\d+) s ago", driver)
    assert abs(int(ours) - 500) <= 2 and abs(int(mics) - 9000) <= 2, driver


def test_windows_tells_when_a_devices_driver_was_put_on():
    """The real call: every PC has this device; one that never was there has no date."""
    when = micdiag._driver_put_on("HTREE\\ROOT\\0")
    assert when is None or 0 < micdiag._unix(when) < time.time()
    assert micdiag._driver_put_on(r"USB\VID_NOT&PID_THERE\1") is None
    assert micdiag._filetime(None) is micdiag._filetime(b"short") is None
    assert micdiag._ago(None) == "?"


@pytest.mark.parametrize("flag, said", [(b"\xff\xff", "offered"), (b"\0\0", "not offered"),
                                        (None, "doesn't say")])
def test_the_look_says_if_the_mic_offers_raw_streams(monkeypatch, flag, said):
    props = {} if flag is None else {"{8943b373-388c-4395-b557-bc6dbaffafdb},2":
                                     b"\x0b\0\0\0\x01\0\0\0" + flag + b"\0\0"}
    monkeypatch.setattr(micdiag, "_key_values", lambda root, path:
                        props if path.endswith("Properties") else {})
    assert f"  raw streams (no effects in them): {said}" in micdiag.device_lines(GUID)


def test_when_a_registry_key_last_changed():
    said = micdiag._changed(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion")
    assert said.endswith(" s ago") and float(said.split()[0]) > -5, said
    assert micdiag._changed(r"SOFTWARE\Onion Board\not there") == "? (FileNotFoundError)"
