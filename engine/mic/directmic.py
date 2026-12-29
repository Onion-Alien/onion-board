"""The mic effect: what others hear goes straight into your real mic, no virtual cable.
Setup -> Your mic -> Driver.

How: a small Windows audio effect (engine/native/directmic/obmic.cpp, an "APO" like Equalizer
APO's) runs inside Windows' audio engine on one microphone, in front of every app that
records it. Discord and games keep using the normal mic, so there's nothing to pick
there, and nothing is injected into any game. Soundpad works this way.

Board <-> effect: a shared file, %ProgramData%\\OnionBoard\\MicPlugin\\ring2.bin (the
folder lets the audio engine's account and signed-in users read and write it):

  header (HEADER bytes; little-endian; offsets in bytes)
  0   u32 magic "OBMC"          4   u32 version (2)
  8   u32 rate (48000)          12  u32 capacity: frames in the main ring (power of 2)
  16  u64 frames written (board)                24  u64 board's last write (GetTickCount64)
  32  u32 enabled (board)       36  u32 mode (board): 0 add, 1 replace
  40  f32 gain (board)          44  f32 mic gain (board, add mode; 0 = muted)
  48  u32 mic capacity: frames in the clean-mic ring (power of 2)
  52  i32 publisher: the slot owner writing the clean mic
  56  u64 clean-mic frames written (effect)    64  u32 the clean mic's rate
  68  u32 lead (board): ring frames the effect reads behind the board (0 = 20 ms)
  72  u64 the clean mic's last block (GetTickCount64)
  80  u32 the running effect's version
  84  u32 the process id of the board writing (another board backs off; the effect
      doesn't read it)
  256 SLOTS slots of 64 bytes, one per app recording the mic (SLOT below)
  HEADER: f32[capacity] what others hear, mono, at `rate`
  then:   f32[mic capacity][2] the clean mic, at the mic's rate

The effect publishes the clean mic (after the mic's own driver effect, before anything
of the board's); the board's mic comes from there, so its meter, mic check and voice
changer never hear its own sounds come back. Each block of clean mic in, the board
renders the same stretch of what others hear and writes it out: it runs on the mic's
clock, so the two never drift apart. In replace mode (the default) that is the whole
send mix, your processed voice included, and the effect puts it in place of the mic
(about 30 ms later); add mode adds only the sounds on top of the mic. The board late
with a block: the effect fills in with the clean mic from the moment that block was
to be made from (`set_sync`), so the voice carries on. The board gone: the effect
crossfades back to the plain mic. Nobody recording
the mic: the effect doesn't run, and the board keeps time on its own clock.

Installing needs admin once (Windows' prompt): `install()` runs this app again as admin
(`--direct-mic install <endpoint>`), which copies the effect DLL to Program Files,
registers it, puts it on the mic (keeping any effect the mic's driver had, which the
effect then runs first) and restarts Windows' audio service. `uninstall()` puts every
mic back as it was. The DLL that's installed is always this app's own copy, never a path
from the command line, so the admin step can't be pointed at another DLL.

After that first prompt the admin steps go through the mic helper (soundboard/
michelper.py: a SYSTEM scheduled task running a frozen copy of the admin part,
micadmin.py, with its own DLL), with no prompt; `_elevated` tries it first and falls
back to Windows' prompt. Settings can switch the helper off (set_helper): then every
step asks Windows.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import time
import types
from collections.abc import Iterable
from typing import Any
from pathlib import Path

from soundboard.i18n import _
from soundboard.win import processor

# its parts, each building on the ones before; all they have is reached through
# this module too (directmic.status, directmic.admin_install, ...): see _Parts
from engine.mic import micadmin, micbase, micring, micstate
from engine.mic.micbase import *  # noqa: F403
from engine.mic.micring import *  # noqa: F403
from engine.mic.micstate import *  # noqa: F403
from engine.mic.micadmin import *  # noqa: F403

from engine.mic.micbase import FLAG, bundled_dll, data_dir, ring_path
from engine.mic.micstate import capture_endpoints, endpoint_for, installed_on, mic_lookup
from engine.mic.micadmin import (AUDIO_STUCK, EFFECT_NOT_STARTED, MIC_SHUT, MIC_SHUT_UNDONE,
                                 MIC_SILENT, NO_HELPER, UNSTARTED, UNSTARTED_HOW)


log = logging.getLogger(__name__)


_sac_seen: tuple[float, bool] | None = None
SAC_LOOK_S = 60.0   # Smart App Control's state, read again after this


def smart_app_control_on() -> bool:
    """Windows' Smart App Control is on (enforced, not only evaluating): it only lets
    signed or well-known files load, and the mic effect isn't signed, so Windows may
    block it in the audio engine for good, and a repair only puts the same kind of file
    back. Read at most once a SAC_LOOK_S (the card asks every second). Never fails."""
    global _sac_seen
    now = time.monotonic()
    if _sac_seen is not None and now - _sac_seen[0] < SAC_LOOK_S:
        return _sac_seen[1]
    on = False
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Control\CI\Policy") as k:
                on = winreg.QueryValueEx(k, "VerifiedAndReputablePolicyState")[0] == 1
        except OSError:
            on = False
    _sac_seen = (now, on)
    return on


# the processors whose Windows can load the effect. Windows' audio engine is a program of
# the PC's own processor and only loads effects built for it: x64 emulation is for whole
# programs. An ARM build of the effect is all "arm64" here needs
EFFECT_PROCESSORS = ("x64", "")   # ("": Windows didn't say, so it's tried as ever)


def wrong_processor() -> bool:
    """This PC's processor (a Snapdragon) is one the effect isn't built for, so a set-up, a
    repair or a restart can't make it start. Not on a PC where it has run all the same.
    Asked at every redraw: quick, no mic opened. Never fails."""
    return processor.native() not in EFFECT_PROCESSORS and not micring.effect_ever_ran(
        ring_path())


# ---------------------------------------------------------------------- the app's side

def relaunch_params(args: list[str]) -> str:
    parts = []
    if not getattr(sys, "frozen", False):
        parts.append(f'"{Path(__file__).resolve().parents[2] / "main.py"}"')
    return " ".join(parts + [FLAG] + args)


helper_on = True   # Settings: "Don't ask for admin each time" (set_helper)


def set_helper(on: bool):
    """The mic helper switched on or off (Settings, and the saved setting at start).
    Off: every admin step asks Windows, and none sets the helper up again (NO_HELPER);
    taking an installed one away is remove_helper(). On: the next admin step that asks
    Windows anyway puts it back."""
    global helper_on
    helper_on = bool(on)
    if not helper_on:
        from engine.mic import michelper
        michelper.state.set({False: False, True: False}, "switched off")


def helper_note() -> str:
    """Said where Windows asks for the first time: that one Yes also sets up the mic
    helper, and where it's switched off. "" while it is off."""
    return _("It also adds a small helper so Windows won't ask again: you can switch that "
             "off in Settings > Audio.") if helper_on else ""


def with_helper_note(text: str) -> str:
    """`text` (a whole sentence that says Windows asks) and helper_note() after it."""
    note = helper_note()
    return f"{text} {note}" if note else text


def remove_helper() -> int | None:
    """Take the mic helper away (Windows asks: never through the helper itself). The
    admin copy's exit code, or None if the prompt was turned down or didn't finish."""
    return _elevated(["remove-helper"])


def _elevated(args: list[str], wait_s: float = 300.0, *,
              ask_windows: bool = True) -> int | None:
    """Run the admin command `args`: through the mic helper when it's set up (no
    prompt), else this app's admin copy (Windows asks first; not with `ask_windows`
    False: the app's own repair, which nobody clicked). Its exit code, or None if the
    prompt was turned down, not allowed, or it didn't finish. The audio stop/start and
    the dependent services can take a while on a slow PC, so allow generously.
    The helper's step raising (1) is tried once more through Windows' prompt, when
    asking is allowed: on PCs where the helper's run (as SYSTEM) failed every time, the
    same step run as the user's own admin had set the mic up (helper_fallback says why
    the helper's failed). Turned down, it stays the helper's 1."""
    global _helper_raised
    from engine.mic import michelper
    _helper_raised = None
    mark_logs()
    try:
        code = None if ask_windows and _helper_too_old(args) \
            else _via_helper(args, wait_s, repair=not ask_windows)
        if code == 1 and ask_windows:
            _helper_raised = raised_why(data_dir().parent / "michelper.log")
            log.warning("the mic helper's step failed (code 1): asking Windows instead")
        elif code is not None or not ask_windows:
            return code
        extra = michelper.for_user(args) if helper_on else [NO_HELPER]
        # (not Windows' own error box: closing it reads as a No, and hides the reason)
        def ask():
            return run_elevated(sys.executable, relaunch_params(args + extra), wait_s,
                                progress=data_dir().parent / "directmic-admin.log",
                                own_box=False)
        asked = ask()
        if asked == NOT_STARTED and start_error not in LASTING_ERRORS:
            # Windows can refuse once and allow the next try: a PC whose first set-up
            # couldn't start had the mic working on the second
            from soundboard.core.reports import usage
            usage.failed("mic-code", "no-start-first", f"err-{start_error or 0}")
            time.sleep(START_AGAIN_S)
            asked = ask()
        return 1 if asked is None and code == 1 else asked
    finally:
        # what the UI shows follows the helper as it is now: the prompt's step may
        # have set it up, and another account may have removed it meanwhile
        _helper_check("after a step")


_helper_raised: tuple[str, str, str] | None = None   # set by _elevated


def helper_fallback() -> tuple[str, str, str] | None:
    """raised_why() of the helper's log when the last step's helper run raised and
    Windows' prompt was asked instead (_elevated), once; None if it didn't."""
    global _helper_raised
    why, _helper_raised = _helper_raised, None
    return why


def _helper_check(via: str = "check") -> bool:
    """michelper.ready() again, so michelper.will_ask() is current (on a worker).
    False if the check itself failed."""
    from engine.mic import michelper
    if not helper_on:
        set_helper(False)   # (switched off: never used, so no look either)
        return True
    try:
        michelper.ready(via=via)
        return True
    except Exception:  # noqa: BLE001 - only the texts' "click Yes" depends on it
        log.warning("couldn't check the mic helper", exc_info=True)
        return False


def _helper_too_old(args: list[str]) -> bool:
    """The mic helper there would set this mic up without turning Windows' Voice Clarity
    off, so the effect would never start, or leave it out of voice calls again, or fail it
    for another mic the effect is on: Windows' prompt does it (and updates the helper)."""
    from engine.mic import michelper
    if args[0] not in ("install", "reinstall") or michelper.can_start_on(args[1]):
        return False
    log.info("the mic helper is too old for this mic (Voice Clarity, voice calls, a "
             "missing effect or a second mic): asking Windows")
    return True


def _via_helper(args: list[str], wait_s: float, repair: bool = False) -> int | None:
    """`args` run by the mic helper, or None to ask Windows instead. Setting up needs a
    helper with this app's effect DLL; taking it off works with any helper. So does the
    app's own `repair`, if that helper's effect starts on this mic: it puts back the one
    that was there, which works (updating it is offered, not forced)."""
    from engine.mic import michelper
    try:
        if not helper_on or not michelper.allowed(args):
            return None
        usable = michelper.ready(same_dll=args[0] in ("install", "reinstall"),
                                 via="before a step") \
            or repair and bool(michelper.known(False)) and michelper.can_start_on(args[1])
        return michelper.ask(args, wait_s) if usable else None
    except Exception:  # noqa: BLE001 - Windows' prompt still works
        log.warning("the mic helper failed", exc_info=True)
        return None


# run_elevated's "no answer came" codes (each reads as unfinished(); counted apart):
UNFINISHED = -1    # it started (its log changed), then went silent for wait_s
NOT_STARTED = -2   # Windows couldn't start it (an error other than a No)
NO_ANSWER = -3     # silent from the start: the prompt still open, or it never got going
UNFINISHED_CODES = (UNFINISHED, NOT_STARTED, NO_ANSWER)
start_error: int | None = None   # Windows' error number of the last NOT_STARTED (0: none given)
# the ones that mean something on the PC refused the program, on every try: a virus
# scanner (225, 226), group policy (786, 1260), only signed programs may run as admin
# (8235), App Control (4551, 4556 to 4559). Smart App Control gives App Control's.
APP_CONTROL_ERRORS = (4551, 4556, 4557, 4558, 4559)
REFUSED_ERRORS = (225, 226, 786, 1260, 8235, *APP_CONTROL_ERRORS)
# the same on every try: the file gone or damaged, a virus scanner's or a policy's no
LASTING_ERRORS = (2, 3, 193, 216, 225, 226, 786, 1260, 8235)
START_AGAIN_S = 2.0   # this long before the second try at the others


PROMPT_CAP_S = 900.0   # an admin step still writing its log is waited for up to this


def wait_for(done, wait_s: float, progress: Path | None, cap_s: float = PROMPT_CAP_S,
             poll_s: float = 1.0) -> bool:
    """Wait for `done(seconds)` (blocks up to that long; True once finished) while
    `progress` (an admin log) keeps changing, up to `cap_s`: a slow PC still at work
    isn't cut off at a fixed time. False once it has been silent for `wait_s`."""
    start = last = time.monotonic()
    mark = _file_mark(progress)
    while True:
        if done(poll_s):
            return True
        now = time.monotonic()
        seen = _file_mark(progress)
        if seen != mark:
            mark, last = seen, now
        if now - start > cap_s or now - last > wait_s:
            return False


def _file_mark(path: Path | None) -> tuple[int, int] | None:
    try:
        st = path.stat() if path is not None else None
    except OSError:
        return None
    return None if st is None else (st.st_size, st.st_mtime_ns)


def run_elevated(exe: str, params: str, wait_s: float = 90.0,
                 progress: Path | None = None, own_box: bool = True) -> int | None:
    """Run `exe` as admin, hidden (Windows asks first). Its exit code; None if the
    prompt was turned down (ERROR_CANCELLED: a No, or a PC that denies admin rights to
    this account); one of UNFINISHED_CODES if it couldn't start otherwise (NOT_STARTED)
    or didn't finish (silent for `wait_s`: the log `progress` didn't change either;
    NO_ANSWER if it never changed, the prompt may still be open: nobody clicked No).
    `own_box`: a program Windows can't start gets Windows' own error box, and closing that
    reads as turned down too (1223); without it, it's NOT_STARTED. NOT_STARTED leaves
    Windows' error number in `start_error`."""
    global start_error
    start_error = None
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
                    ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW),
                             fMask=0x40 if own_box else 0x440,   # (0x400: FLAG_NO_UI)
                             lpVerb="runas", lpFile=exe, lpParameters=params, nShow=0)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    before = _file_mark(progress)
    if not shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        error = ctypes.get_last_error()
        log.info("%s %s not run (error %s)", Path(exe).name, params[-40:], error)
        if error == 1223:   # ERROR_CANCELLED: turned down
            return None
        start_error = error
        return NOT_STARTED
    try:
        handle = info.hProcess
        if not wait_for(lambda t: kernel32.WaitForSingleObject(handle, int(t * 1000)) == 0,
                        wait_s, progress, max(PROMPT_CAP_S, wait_s)):
            log.info("%s %s didn't finish (silent for %.0f s)", Path(exe).name,
                     params[-40:], wait_s)
            return UNFINISHED if _file_mark(progress) != before else NO_ANSWER
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)


def declined() -> str:
    """What install/uninstall return when Windows' admin prompt was turned down."""
    return _("Windows' admin prompt was turned down (or didn't finish).")


def unfinished() -> str:
    """What install/uninstall return when the admin step didn't finish: not a No, so the
    card never says one was clicked."""
    return _("Windows' admin step didn't finish. If its prompt is still open, answer it; "
             "then try again.")


def stuck_half_way() -> str:
    """unfinished() for a step that had started (UNFINISHED), or an earlier one still at it
    (code 4): its prompt was answered, and Windows' audio may still be off
    (_audio_service)."""
    return _("Windows' admin step stopped half-way. If your PC has no sound, restart it, "
             "then try again.")


def _unfinished_text(code: int) -> str:
    return stuck_half_way() if code == UNFINISHED else \
        not_started() if code == NOT_STARTED else unfinished()


def not_started() -> str:
    """What a step returns when Windows couldn't start it at all (NOT_STARTED): no prompt
    is open anywhere, so never "answer it"."""
    return _("Windows couldn't start Onion Board as admin (error {code}). Restart your PC, "
             "then try again.", code=start_error or 0)


def smart_app_stopped() -> str:
    """What install returns when Smart App Control refused to start the admin step. Never
    smart_app_blocks (that's the effect's file, blocked for good): the app itself runs, so
    another try can go through."""
    return _("Windows' Smart App Control stopped Onion Board's set-up (error {code}). Try "
             "again in a minute. If it keeps happening, use the virtual cable: you pick it as "
             "the mic in your games and voice chat.", code=start_error or 0)


def _install_not_started() -> str:
    """not_started() for a set-up: what blocks it when Windows said so, and the cable."""
    if start_error in APP_CONTROL_ERRORS and smart_app_control_on():
        return smart_app_stopped()
    if start_error in REFUSED_ERRORS:
        return security_app_blocks() + f" (error {start_error})"
    return start_failed() + f" (error {start_error or 0})"


def mic_silent() -> str:
    """What a step returns when it was done, but the mic still sends only silence after
    every restart of Windows' audio (MIC_SILENT)."""
    return _("Your mic sends no sound. Is your headset switched off, or its mic muted? "
             "Turn it on or unmute it. Still nothing? Restart your PC, then try again.")


def security_app_blocks() -> str:
    """What install returns when the admin step was refused writing the mic part's file
    into Windows' list of programs (exit code 1 at "register", denied): admin can, so an
    antivirus or another security app blocked it, on every try."""
    return _("Your antivirus or another security app stopped Onion Board's mic part from "
             "being set up. Allow Onion Board in that app, then try again, or use the "
             "cable instead.")


SECURITY_360 = "360 Total Security"


def _has_360() -> bool:
    """360 Total Security is on this PC: it's known to refuse this. From the admin step's
    own report, or asked now (seconds: on the set-up's worker). Never fails."""
    from engine.mic import micdiag
    try:
        report = micdiag.report_path().read_text("utf-8", "replace")
    except OSError:
        report = ""
    if SECURITY_360 in report:
        return True
    try:
        return any(SECURITY_360 in line for line in micdiag.protection_lines())
    except Exception:  # noqa: BLE001 - only names the app
        log.info("couldn't look for security apps", exc_info=True)
        return False


def app_blocks_set_up(app: str) -> str:
    """security_app_blocks() when it's known which app does it."""
    return _("{app} stopped Onion Board's mic part from being set up. Allow Onion Board in "
             "{app}, then try again, or use the cable instead.", app=app)


_last_raised: tuple[str, str, str] | None = None   # set by _install_on (exit code 1)


def last_raised() -> tuple[str, str, str] | None:
    """raised_why() of the last set-up that ended in exit code 1, once; None if it didn't."""
    global _last_raised
    why, _last_raised = _last_raised, None
    return why


def no_helper() -> str:
    """What install returns when the mic helper couldn't do it and Windows wasn't asked."""
    return _("Onion Board's mic helper didn't answer.")


def no_mic() -> str:
    """What install returns when the mic isn't plugged in (or Windows doesn't list it)."""
    return _("That mic isn't plugged in (or Windows doesn't list it).")


def mic_gone() -> str:
    """What install returns when Windows doesn't know the picked mic at all."""
    return _("Windows doesn't know that mic any more. Pick your mic again (Setup tab → Your mic).")


def mic_unsure() -> str:
    """What install returns when two mics start like the picked mic's name."""
    return _("Two mics have names like that one. Pick yours again (Setup tab → Your mic).")


def no_effect() -> str:
    """What install returns when this copy has no mic effect DLL bundled."""
    return _("This copy of Onion Board has no driver in it.")


# why a set-up failed, as counted (usage MIC_FAILS): the admin step's prompt left
# unanswered (NO_ANSWER), it couldn't start (NOT_STARTED) or it stopped half-way
# (UNFINISHED); the mic silent after it; the mic helper not answering (only the app's
# own repair, which never asks Windows); no such mic; no effect in this copy; or the
# admin step's own exit code: 1 it raised, 2 the mic isn't listed to admins, 3 the effect
# file missing or empty, 4 another copy at it, 5 its data folder couldn't be secured,
# 6 Windows' audio wouldn't stop, 8 the effect didn't start on its mic, 9 a mic stopped
# opening, 10 so the effect came off it again. Never the message, the mic or a path.
FAIL_CODES = (1, 2, 3, 4, 5, 6, EFFECT_NOT_STARTED, MIC_SHUT, MIC_SHUT_UNDONE)
# no such mic, and why (mic_lookup): unplugged or off, two that look alike, unknown.
# Plain "no-mic" is a set-up given no mic at all (and what 2.2 and older counted).
NO_MIC_KINDS = ("no-mic-off", "no-mic-unsure", "no-mic-gone")
FAIL_KINDS = ("unanswered", "no-start", "stuck", "silent", "no-helper", "no-mic",
              *NO_MIC_KINDS, "no-effect", *(f"code-{c}" for c in FAIL_CODES), "code-other",
              "virtual-mic", "arm-pc")
_UNFINISHED_KIND = {NO_ANSWER: "unanswered", NOT_STARTED: "no-start", UNFINISHED: "stuck"}


class Failure(str):
    """install()'s reason in plain words, with `kind`: a fixed word from FAIL_KINDS
    (or "said-no") to count, so nothing matches the translated message."""
    kind: str

    def __new__(cls, text: str, kind: str):
        self = super().__new__(cls, text)
        self.kind = kind
        return self


# exit code 1 (the admin step raised): which part of it, by the deepest of these in the
# admin log's last traceback, what Windows said (RAISED_WHAT) and its error number
# (RAISED_ERR). Counted as these fixed words (usage MIC_RAISED), never the log's text.
# Only Windows 10 PCs failed so far.
RAISED_AT = {"_register_com": "register", "_install_endpoint": "mic-settings",
             "_uninstall_endpoint": "mic-settings", "_strip_endpoint": "mic-settings",
             "_fx_values": "mic-settings", "capture_endpoints": "mic-settings",
             "installed_on": "mic-settings", "_BackupKey": "mic-settings",
             "_make_ring": "ring", "secure_data_dirs": "ring", "_secure_dir": "ring",
             "_clean_base": "ring", "_put_on": "files", "_remove": "files",
             "_audio_service": "audio", "_audio_off": "audio", "_running_dependents": "audio",
             "_enable_privileges": "rights"}
# "unlogged": this step left no traceback in either admin log (it ended before logging)
RAISED_WHERE = (*dict.fromkeys(RAISED_AT.values()), "other", "unlogged")
# what it was: Windows' denied / in use / not found; else, with no Windows error number,
# the kind of Python error (RAISED_KIND: 2.7.1's code 1 at mic-settings had no number,
# and "other" told nothing); else "other"
RAISED_KIND = {"TypeError": "type", "ValueError": "value", "KeyError": "key",
               "AttributeError": "attr", "IndexError": "index", "RuntimeError": "runtime",
               "AssertionError": "assert", "OSError": "os", "TimeoutError": "timeout",
               "TimeoutExpired": "timeout", "MemoryError": "memory",
               "ArgumentError": "ctypes"}   # (a Windows call given a wrong argument)
RAISED_WHAT = ("denied", "in-use", "missing", *dict.fromkeys(RAISED_KIND.values()), "other")
# the Windows error numbers worth telling apart: not found (2, 3), denied (5), in use
# (32, 33), bad parameter (87), a mapped file (1224), a privilege not held (1314)
RAISED_CODES = (2, 3, 5, 32, 33, 87, 1224, 1314)
RAISED_ERR = (*(f"err-{n}" for n in RAISED_CODES), "err-other", "err-none")


def admin_logs() -> list[Path]:
    """The logs an admin step writes to: its own (Windows' prompt) and the mic
    helper's (a step the helper ran logs there), newest first."""
    base = data_dir().parent
    logs = [base / "directmic-admin.log", base / "michelper.log"]

    def mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    return sorted(logs, key=mtime, reverse=True)


_log_marks: dict[Path, int] = {}   # mark_logs(): each admin log's size before a step


def mark_logs():
    """Note how far each admin log goes before a step: what's read back about it
    (raised_why, stuck_why) is only what that step wrote. A traceback or a stuck line
    from an older step was counted for a new one that had logged none."""
    marks = {}
    for path in admin_logs():
        try:
            marks[path] = path.stat().st_size
        except OSError:
            marks[path] = 0
    _log_marks.clear()
    _log_marks.update(marks)


def _log_tail(path: Path) -> str:
    """The end of the admin log `path`, from its mark_logs() mark on (all of it again
    when it's shorter now: started afresh at its size cap)."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            mark = _log_marks.get(path, 0)
            f.seek(max(mark if mark <= size else 0, size - 64 * 1024))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def raised_why(log_path: Path | None = None) -> tuple[str, str, str]:
    """(where, what, err) the admin step's last exception was, from the tail of its log
    (users may read it): RAISED_WHERE, RAISED_WHAT and RAISED_ERR words, ("unlogged",
    "other", "err-none") when no log has one since mark_logs(). Without `log_path`, the
    newest of admin_logs() that has one. Its type and our deepest line are counted too
    (usage.warned_at), like an error the app caught itself: the words above can't tell
    which line it was."""
    for path in [log_path] if log_path else admin_logs():
        tail = _log_tail(path)
        start = tail.rfind("Traceback (most recent call last):")
        if start >= 0:
            break
    else:
        return "unlogged", "other", "err-none"
    lines = tail[start:].splitlines()[1:]
    funcs = [m.group(1) for m in map(re.compile(r'\s*File ".*", line \d+, in (\S+)').match,
                                     lines) if m]
    where = next((RAISED_AT[f] for f in reversed(funcs) if f in RAISED_AT), "other")
    last = next((s for s in lines if s and not s[0].isspace()), "")
    what = ("denied" if re.match(r"PermissionError|.*\[(WinError 5|Errno 13)\]", last) else
            "in-use" if re.match(r".*\[WinError (32|33)\]", last) else
            "missing" if re.match(r"FileNotFoundError|.*\[WinError [23]\]", last) else
            "other")
    m = re.match(r".*\[WinError (\d+)\]", last)
    err = ("err-none" if not m else
           f"err-{m.group(1)}" if int(m.group(1)) in RAISED_CODES else "err-other")
    kind = re.match(r"([\w.]+)", last)
    name = kind.group(1).rpartition(".")[2] if kind else ""
    if what == "other" and not m:
        what = RAISED_KIND.get(name, "other")
    _count_raised(kind.group(1) if kind else "", lines)
    if err == "err-other" and m:   # a number RAISED_ERR doesn't list: the number itself
        from soundboard.core.reports import usage
        usage.failed("mic-code-1", f"err-{m.group(1)}")
    return where, what, err


def _count_raised(name: str, lines: list[str]):
    """Count the admin step's exception as its type and the deepest of our own lines in
    its traceback (usage.warned_at: never the message, a path or a mic)."""
    from soundboard.core.reports import usage
    ours = usage._ours("\n".join(lines))
    usage.warned_at(name, ours[-1] if ours else "")


# exit code 6 (Windows' audio wouldn't stop): which of its two services was still up,
# from the AUDIO_STUCK line the admin step logs (stuck_why); "unknown": the line says
# it couldn't tell; "unlogged": the step logged none since mark_logs()
STUCK_WHICH = ("audio", "builder", "both", "unknown", "other", "unlogged")


def stuck_why(log_path: Path | None = None) -> str:
    """Which of Windows' audio services the last step that got exit code 6 couldn't
    stop: a STUCK_WHICH word."""
    for path in [log_path] if log_path else admin_logs():
        tail = _log_tail(path)
        at = tail.rfind(AUDIO_STUCK)
        if at >= 0:
            up = tail[at + len(AUDIO_STUCK):].partition("\n")[0].lower()
            audio, builder = "audiosrv" in up, "audioendpointbuilder" in up
            return ("both" if audio and builder else "audio" if audio else
                    "builder" if builder else "unknown" if "unknown" in up else "other")
    return "unlogged"


# exit code 8 (the effect didn't start on its mic): what the effect's own log showed
# instead (micadmin UNSTARTED_HOW, from the UNSTARTED line the admin step logs);
# "unlogged": the step logged none since mark_logs() (a helper from before it did)
UNSTARTED_WHY = (*UNSTARTED_HOW, "other", "unlogged")


def unstarted_why(log_path: Path | None = None) -> str:
    """What the effect's log showed when the last step got exit code 8: a
    UNSTARTED_WHY word."""
    for path in [log_path] if log_path else admin_logs():
        tail = _log_tail(path)
        at = tail.rfind(UNSTARTED)
        if at >= 0:
            how = tail[at + len(UNSTARTED):].partition("\n")[0].strip()
            return how if how in UNSTARTED_HOW else "other"
    return "unlogged"


def fail_kind(err: str) -> str:
    """Which of FAIL_KINDS install()'s result `err` is ("code-other" for any other text)."""
    kind = getattr(err, "kind", "")
    return kind if kind in FAIL_KINDS else "code-other"


def install(mic_name: str | None, *, clean: bool = False,
            ask_windows: bool = True, force: bool = False) -> str | None:
    """Put the effect on the mic called `mic_name` (Windows asks for admin, unless the
    mic helper does it, or `ask_windows` is False). `force`: also on a mic it
    never worked in (blocking_app, blocking_driver). None when done, else what went
    wrong, in plain words."""
    guid = endpoint_for(mic_name)
    if guid is None:
        why = mic_lookup(mic_name)[1] or "gone"
        text = {"off": no_mic, "unsure": mic_unsure}.get(why, mic_gone)()
        return Failure(text, f"no-mic-{why}")
    return install_on(guid, clean=clean, ask_windows=ask_windows, force=force)


def install_on(guid: str | None, *, clean: bool = False,
               ask_windows: bool = True, force: bool = False) -> str | None:
    """install() for the mic with endpoint GUID `guid` (it comes off any other mic). How
    long it took goes to the usage count (usage.timed), with how it ended as a fixed word."""
    import time
    began = time.monotonic()
    err = _install_on(guid, clean=clean, ask_windows=ask_windows, force=force)
    from soundboard.core.reports import usage
    usage.timed("mic-setup", time.monotonic() - began, ok="yes" if err is None else
                getattr(err, "kind", "other"), how="reinstall" if clean else "install")
    return err


def _install_on(guid: str | None, *, clean: bool, ask_windows: bool,
                force: bool = False) -> str | None:
    if guid is None:
        return Failure(no_mic(), "no-mic")
    if not bundled_dll().is_file():
        return Failure(no_effect(), "no-effect")
    if wrong_processor():   # (nor with `force`: there's nothing it could change)
        return Failure(arm_pc(), "arm-pc")
    app = "" if force else blocking_app(guid)
    if app:
        # no admin prompt and no audio restarts for a set-up that won't work there
        # (unless they chose Try anyway: `force`)
        return Failure(app_mic(app), "virtual-mic")
    brand = "" if force else blocking_driver(guid)
    if brand:
        return Failure(driver_mic(brand), "virtual-mic")   # (the same: nothing was tried)
    global _last_raised
    _last_raised = None
    code = _elevated(["reinstall" if clean else "install", guid], ask_windows=ask_windows)
    if code == 1:
        # where it raised, read once here (it's counted as it's read): the mic card
        # counts it too (last_raised)
        _last_raised = raised_why()
        if _last_raised[:2] == ("register", "denied"):
            # every try the same: the admin step made its own key, but writing the
            # effect's file into it was refused. Admin can, so a security app said no
            text = app_blocks_set_up(SECURITY_360) if _has_360() else security_app_blocks()
            return Failure(text + " (code 1)", "code-1")
    if code is None:
        return Failure(declined(), "said-no") if ask_windows else \
            Failure(no_helper(), "no-helper")
    if code == NOT_STARTED:
        from soundboard.core.reports import usage
        usage.failed("mic-code", "no-start", f"err-{start_error or 0}")
        return Failure(_install_not_started(), _UNFINISHED_KIND[code])
    if code in UNFINISHED_CODES:
        return Failure(_unfinished_text(code), _UNFINISHED_KIND[code])
    if code == MIC_SILENT:
        return Failure(mic_silent(), "silent")
    if code in (EFFECT_NOT_STARTED, MIC_SHUT_UNDONE) and smart_app_control_on():
        # on every mic, and a restart won't help: never "Restart your PC and try again"
        return Failure(smart_app_blocks() + f" (code {code})", f"code-{code}")
    if code in (EFFECT_NOT_STARTED, MIC_SHUT_UNDONE) and _is_virtual(guid):
        # a restart won't help there: what does is the cable (Use the cable, beside it)
        app = mic_app(guid)   # (Try anyway: named here too)
        text = app_mic(app) if app else effect_not_started_virtual()
        return Failure(text + f" (code {code})", f"code-{code}")
    if code == EFFECT_NOT_STARTED and _driver_brand(guid):   # (Try anyway)
        return Failure(driver_mic(_driver_brand(guid)) + f" (code {code})", f"code-{code}")
    if code == EFFECT_NOT_STARTED:
        unstarted = unstarted_why()
        if unstarted == "never-logged":
            # Windows never ran the effect on this PC, in either slot, after every restart:
            # far fewer of those PCs got it working later than ones where it had run before,
            # so the cable comes first, not "Restart your PC and try again"
            return Failure(effect_never_ran() + f" (code {code})", f"code-{code}")
        if unstarted == "enh-off":
            return Failure(enhancements_off_text() + f" (code {code})", f"code-{code}")
    if code in _CODE_TEXT:   # what to do, not just a number
        return Failure(_CODE_TEXT[code]() + f" (code {code})", f"code-{code}")
    if code:
        if code not in FAIL_CODES:   # "code-other" alone can't tell a crash from a refusal
            from soundboard.core.reports import usage
            usage.failed("mic-code", f"exit-{code & 0xFFFFFFFF}")
        return Failure(_("Installing failed (code {code}). The log is in {folder}.",
                         code=code, folder=data_dir().parent),
                       f"code-{code}" if code in FAIL_CODES else "code-other")
    return None


def audio_stuck() -> str:
    """What install returns when Windows' audio wouldn't stop for the change (exit code 6)."""
    return _("Windows' sound wouldn't pause, so your mic wasn't changed. Close games and "
             "voice chat apps, or restart your PC.")


def effect_not_started() -> str:
    """What install returns when the step was done but Windows didn't start the effect on
    the mic (EFFECT_NOT_STARTED)."""
    return _("Windows didn't start Onion Board on your mic. Restart your PC and try again. "
             "If that doesn't help, use the virtual cable: you pick it as the mic in your "
             "games and voice chat.")


def effect_never_ran() -> str:
    """effect_not_started() when the effect has never run on this PC at all (unstarted_why
    "never-logged"): Windows' sound didn't load it on this mic, whatever was tried, and
    trying again or restarting rarely changes that."""
    return _("Windows' sound has never started Onion Board's mic part on this PC, even "
             "after several tries, so trying again rarely helps. Use the virtual cable "
             "instead: pick it as the mic in your games and voice chat. Your voice goes "
             "through it too.")


def enhancements_off_text() -> str:
    """effect_not_started() when Windows has Audio enhancements switched off on the mic
    (unstarted_why "enh-off"): Windows starts no mic effect while it is off."""
    return _("Windows has Audio enhancements turned off for this mic, so Onion Board "
             "can't run on it. Open Windows Sound settings, pick this mic, turn Audio "
             "enhancements back on (Device Default Effects), then try again. If it keeps "
             "turning off, use the virtual cable instead.")


def smart_app_blocks() -> str:
    """Smart App Control is on and the effect doesn't run (smart_app_control_on): the mic
    card's reason, and what install returns. A repair or a restart changes nothing."""
    return _("Windows' Smart App Control is blocking Onion Board's mic part "
             "on this PC, so your sounds can't go into your mic, and a "
             "repair can't change that. Use the virtual cable instead: your "
             "voice and sounds go in together, and you pick it as the mic "
             "in your games and voice chat.")


def arm_pc() -> str:
    """wrong_processor(): the mic card's reason, and what install returns."""
    return _("Onion Board's driver doesn't work on this PC yet, because it has an ARM "
             "processor (like Snapdragon). Use the virtual cable instead: pick it as the "
             "mic in your games and voice chat. Your voice goes through it too.")


def effect_not_started_virtual() -> str:
    """effect_not_started() for a virtual mic another app makes (NVIDIA Broadcast's, on
    the PCs that sent their logs): its driver doesn't let Windows run Onion Board in it,
    and restarting the PC doesn't change that."""
    return _("Your mic is a virtual one made by another app, and Windows won't run "
             "Onion Board inside it. Use the virtual cable instead: pick it as the mic in "
             "your games and voice chat. Your voice goes through it too.")


def app_mic(app: str) -> str:
    """What install returns on the virtual mic of `app`, one of NO_EFFECT_MICS."""
    return _("Your mic is made by {app}, and Windows usually won't run Onion Board inside "
             "it. Pick your real mic, or use the virtual cable.", app=app)


def driver_mic(brand: str) -> str:
    """What install returns on a mic of `brand`, one of NO_EFFECT_DRIVERS: a real mic, so
    there's no other one to pick. The box says it too (virtualmicbox)."""
    return _("Windows usually won't run Onion Board on {brand} mics. Use the virtual cable "
             "instead: pick it as the mic in your games and voice chat. Your voice goes "
             "through it too.", brand=brand)


# virtual mics of apps that do the voice work in their own process and hand the result to
# a driver Windows may never run a mic effect in: PCs with one sent a mic log where it
# started in neither slot, after 70-150 s and up to five audio restarts. Only failed set-ups
# send a log, though: of the 17 PCs that used Try anyway on one of these, it went on on 13,
# and 9 of them then heard the app's test sound in that mic (NVIDIA Broadcast's failed on
# all three PCs whose logs tell). So the box says it might not work,
# never that it won't, and which app each one was is counted (VIRTUAL_APPS). Matched in the
# mic's device name (beside it, the app's own name to tell the user). Other virtual mics
# still get the set-up: a test PC's ran the effect in the stream slot, AudioRelay's runs it
# in the old-style one (micdriver) and Iriun Webcam's (drivers 1.4 and 1.5) in the usual one.
NO_EFFECT_MICS = {"nvidia broadcast": "NVIDIA Broadcast", "voicemod": "Voicemod",
                  "krisp": "Krisp", "easeus": "EaseUS",
                  "steam streaming microphone": "Steam", "droidcam audio": "DroidCam",
                  "mixline record": "MIXLINE", "maono ai microphone": "Maono",
                  "nvidia rtx voice": "NVIDIA RTX Voice", "ivcam": "iVCam",
                  "virtual desktop audio": "Virtual Desktop",
                  "asus utility": "ASUS Utility"}
# every app whose virtual mic is counted by name (usagenames.VIRTUAL_MIC_APPS), by a part
# of its device name: did the set-up work there or not. Any other one is "other"
VIRTUAL_APPS = {"nvidia broadcast": "nvidia-broadcast", "voicemod": "voicemod",
                "audiorelay": "audiorelay", "krisp": "krisp", "easeus": "easeus",
                "steam streaming": "steam", "droidcam": "droidcam", "mixline": "mixline",
                "maono": "maono", "nvidia rtx voice": "rtx-voice", "ivcam": "ivcam",
                "virtual desktop": "virtual-desktop", "iriun": "iriun",
                "asus utility": "asus", "steelseries": "sonar", "voicemeeter": "voicemeeter"}
# how Windows found a virtual mic: software (ROOT, SW, SWD), or Krisp's own bus
VIRTUAL_ENUMS = ("ROOT", "SW", "SWD", "KRISPVUSB")


def blocking_app(guid: str | None) -> str:
    """mic_app(), but "" for a mic the effect has run on, as blocking_driver: PCs it works
    on after Try anyway had every update and repair of it stopped by the box."""
    app = mic_app(guid)
    return "" if app and _ran_on(guid or "") else app


def mic_app(guid: str | None) -> str:
    """The app whose virtual mic (VIRTUAL_ENUMS, NO_EFFECT_MICS) the mic `guid` is, ""
    for any other mic. Reads the registry. Never fails."""
    try:
        guid = (guid or "").lower()
        e = next((e for e in capture_endpoints() if e["guid"] == guid), None)
        if e is None or e.get("enum", "").upper() not in VIRTUAL_ENUMS:
            return ""
        device = e.get("device", "").lower()
        return next((app for part, app in NO_EFFECT_MICS.items() if part in device), "")
    except Exception:  # noqa: BLE001
        log.info("couldn't tell what kind of mic it is", exc_info=True)
        return ""


def virtual_app(mic_name: str | None) -> str:
    """Whose virtual mic the one called `mic_name` is, as one of VIRTUAL_APPS' words or
    "other"; "" for a real mic. Reads the registry. Never fails."""
    try:
        if micstate.mic_kind(mic_name) != "virtual":
            return ""
        guid = endpoint_for(mic_name)
        e = next((e for e in capture_endpoints() if e["guid"] == guid), {})
        device = e.get("device", "").lower()
        return next((app for part, app in VIRTUAL_APPS.items() if part in device), "other")
    except Exception:  # noqa: BLE001
        log.info("couldn't tell whose virtual mic it is", exc_info=True)
        return ""


# real mics whose own driver never runs a mic effect: how Windows found them (its driver's
# own bus) and the brand to tell the user. All 13 PCs with a Focusrite one that sent a mic
# log, on 8 versions of its driver, failed in both slots after 2 minutes; on two of them the
# effect ran on another mic. One on Windows' own USB driver (USB) still gets the set-up.
NO_EFFECT_DRIVERS = {"FOCUSRITEUSB": "Focusrite"}


def _driver_brand(guid: str | None) -> str:
    """The brand of the mic `guid` if its driver is one of NO_EFFECT_DRIVERS, else "".
    Reads the registry. Never fails."""
    try:
        guid = (guid or "").lower()
        enum = next((e.get("enum", "") for e in capture_endpoints() if e["guid"] == guid), "")
        return NO_EFFECT_DRIVERS.get(enum.upper(), "")
    except Exception:  # noqa: BLE001
        log.info("couldn't tell what kind of mic it is", exc_info=True)
        return ""


def blocking_driver(guid: str | None) -> str:
    """_driver_brand(), but "" for a mic the effect has run on: PCs where it works send no
    log, so there may be some, and their updates and repairs go on as ever."""
    brand = _driver_brand(guid)
    return "" if brand and _ran_on(guid or "") else brand


def _ran_on(guid: str) -> bool:
    """The effect has started on the mic `guid`, by proof for that mic itself: a set-up saw it
    (micstate.started_on), its log names it, or it runs there now (micdiag.runs_now). Its log
    starts afresh once it's full, and an older effect dropped lines in a burst, so only a
    whole one, from its first "dll loaded" line on with none skipped, says it never did.
    That it's on this mic and has run on some mic isn't proof, nor is stream_only from an
    older version: NVIDIA Broadcast's mic counted as one it works on, and never ran it.
    Opens the mic: not on the UI thread. Never fails."""
    guid = guid.lower()
    if micstate.started_on(guid):
        return True
    try:
        text = (data_dir() / micadmin.APO_LOG).read_text("utf-8", "replace").lower()
    except OSError:
        text = ""
    started = micstate.starts(text)
    if guid in started:
        return True
    if started and "dll loaded" in text.partition("\n")[0] and "lines skipped)" not in text:
        return False
    try:
        from engine.mic import micdiag
        return micdiag.runs_now(guid, installed_on())
    except Exception:  # noqa: BLE001
        log.info("couldn't tell if the effect ran on this mic", exc_info=True)
        return False


def real_mics(names: Iterable[str]) -> list[str]:
    """Those of the mics called `names` that are devices plugged in now, not virtual mics
    another app makes. Reads the registry: not on the UI thread. Never fails."""
    try:
        real = {e["guid"] for e in capture_endpoints()
                if e["active"] and e.get("enum", "").upper() not in (*VIRTUAL_ENUMS, "")}
        return [n for n in names if endpoint_for(n) in real]
    except Exception:  # noqa: BLE001
        log.info("couldn't look for a real mic", exc_info=True)
        return []


def _is_virtual(guid: str) -> bool:
    """micstate.endpoint_kind() says the mic `guid` is a virtual one. Never fails."""
    try:
        return micstate.endpoint_kind(guid) == "virtual"
    except Exception:  # noqa: BLE001
        log.info("couldn't tell what kind of mic it is", exc_info=True)
        return False


def start_failed() -> str:
    """What install returns when the admin step stopped before it began (exit code 5):
    Windows didn't give it the rights it needs, or it couldn't make Onion Board's folder in
    %ProgramData% safe (why: its event, in the mic log). Nothing on the mic changed."""
    return _("Windows stopped Onion Board's set-up before it could change anything on "
             "your mic. Restart your PC and try again. If that doesn't help, use the "
             "virtual cable: you pick it as the mic in your games and voice chat.")


def mic_shut() -> str:
    """What install returns when the step was done but a mic stopped opening (MIC_SHUT)."""
    return _("Onion Board is on your mic, but since then a mic won't open. Restart your PC.")


# a mic that wouldn't open with the effect on it has it off again and works: as far as
# the user goes, Windows didn't start it
_CODE_TEXT = {4: stuck_half_way, 5: start_failed, 6: audio_stuck,
              EFFECT_NOT_STARTED: effect_not_started,
              MIC_SHUT: mic_shut, MIC_SHUT_UNDONE: effect_not_started}


def cleanup(guid: str) -> str | None:
    """admin_cleanup() on the mic with endpoint GUID `guid` (Windows asks first)."""
    code = _elevated(["cleanup", guid])
    if code is None:
        return declined()
    if code in UNFINISHED_CODES:
        return _unfinished_text(code)
    return _("Cleaning up failed (code {code}).", code=code) if code else None


def uninstall(guid: str | None = None) -> str | None:
    """Take the effect off every mic, or only off the mic with endpoint GUID `guid`."""
    code = _elevated(["uninstall", guid] if guid else ["uninstall"])
    if code is None:
        return declined()
    if code in UNFINISHED_CODES:
        return _unfinished_text(code)
    if code == MIC_SILENT:
        return mic_silent()
    return _("Removing failed (code {code}).", code=code) if code else None


# ---------------------------------------------------------------------- one module

# The mic effect was one module, and the app, the mic helper and the tests still use it
# as one: what a part has is read here (directmic.admin_install, the private names
# too), and a name set here (a test's monkeypatch) is set in every part that has the
# same thing, so it reaches the code that uses it wherever that code now lives.
_PARTS = (micbase, micring, micstate, micadmin)
_UNSET = object()


def __getattr__(name: str) -> Any:
    for part in _PARTS:
        if name in vars(part):
            return vars(part)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _Parts(types.ModuleType):
    def __setattr__(self, name: str, value):
        old = getattr(self, name, _UNSET)
        if old is not _UNSET:
            for part in _PARTS:
                if vars(part).get(name, _UNSET) is old:
                    setattr(part, name, value)
        if name in vars(self) or not any(name in vars(part) for part in _PARTS):
            super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Parts
