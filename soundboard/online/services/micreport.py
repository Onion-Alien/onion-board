"""A failed mic effect set-up sends its log by itself: what engine/mic/micdiag.py wrote
during the step, what the effect logged, and a fresh look at the PC, to the same server as
the sound store (SECURITY.md lists it). Mics' names and device details go with it; the
user's name, home folder and PC name are taken out first.

Only the installed app, only with the anonymous count's switch on and outside Offline mode
(usage.enabled, usage._off): none of our own runs ever send one. At most MAX_SENDS a launch,
and one for all copies of the app running at once (_first_copy); the server keeps to a few a
day from one address. Call send() from the UI thread: all the
reading and sending happens on its own thread, and a failure to send is only a log line."""
from __future__ import annotations

import _thread
import ctypes
import logging
import os
import re
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from soundboard import __version__
from soundboard.core.reports import usage
from soundboard.core.runtime import threadnames
from soundboard.online.network import net
from soundboard.sounds import paths

log = logging.getLogger(__name__)

URL = "https://onion-board-store.onion-alien.workers.dev/v1/miclog"   # (store.BASE's server)
MARK = "mic-log-sent-"  # _first_copy's files in the app's folder
MAX_BYTES = 60 * 1024   # the server takes 64 kB
MAX_SENDS = 3           # a launch: someone trying again and again says nothing new
SAME_S = 10 * 60        # another copy of the app sent this kind this lately: the same failure
FRESH_S = 15 * 60       # the admin step's report this recent is about this failure
STEP_KB = 32            # how much of each part goes, from its end
EFFECT_KB = 8
ADMIN_KB = 6
LOOK_KB = 12
_KIND = re.compile(r"[A-Za-z0-9._-]{1,40}")

_sends = 0
_mine: set[str] = set()   # the marks of _first_copy that this copy made


def scrub(text: str, env=None) -> str:
    """`text` without who this is: the home folder, user name, PC name and any e-mail
    address. Mics' and devices' names stay."""
    env = os.environ if env is None else env
    text = re.sub(r"(?i)\b[A-Z]:\\Users\\[^\\\s|,)'\"]+", r"%USERPROFILE%", text)
    # (Windows' event logs name a file by its disk: \Device\HarddiskVolume3\Users\...)
    text = re.sub(r"(?i)(\\HarddiskVolume\d+\\Users)\\[^\\|\n]+", r"\1\\<user>", text)
    for name, instead in (("USERPROFILE", "%USERPROFILE%"), ("USERNAME", "<user>"),
                          ("COMPUTERNAME", "<pc>"), ("USERDOMAIN", "<pc>")):
        value = env.get(name, "")
        if len(value) >= 2:
            text = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", instead, text)
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<e-mail>", text)


def _tail(path, kb: int) -> str:
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - kb * 1024))
            return f.read().decode("utf-8", "replace")
    except OSError as e:
        return f"(can't read it: {type(e).__name__})"


def _skipped(kind: str) -> bool:
    return kind == "virtual-mic" or kind.endswith("-virtual-mic")


def build(kind: str, mic: str, guid: str | None = None,
          own_mic: Callable[[str | None], str] | None = None) -> str:
    """The whole log for one failure, the verdicts on top. `own_mic`: Engine.own_mic_line,
    a line about the mic the app itself has open."""
    from engine.mic import directmic, micdiag, processor
    step = micdiag.report_path()
    try:
        age = time.time() - step.stat().st_mtime
    except OSError:
        age = None
    fresh = age is not None and age < FRESH_S
    stale = "none at all" if age is None else f"{age:.0f} s old"
    parts = [("the admin step", _tail(step, STEP_KB) if fresh else
              f"(no report from this step: {stale})")]
    parts.append(("the effect's log", _tail(directmic.data_dir() / micdiag.APO_LOG, EFFECT_KB)))
    if _skipped(kind):
        # The check ran before any admin request. Even a very recent log is
        # from another attempt, possibly on a different mic.
        parts = [("the admin step", "(skipped for this virtual mic)")]
    elif not fresh:
        logs = directmic.admin_logs()
        parts.append(("the newest admin log", _tail(logs[0], ADMIN_KB)))
    try:
        guid = guid or directmic.endpoint_for(mic)
        look = "\n".join(micdiag.snapshot(guid))
    except Exception as e:  # noqa: BLE001 - what's above still goes
        look = f"(the look failed: {type(e).__name__}: {e})"
    # the same mic under another id (its headset in another USB port): nothing took the
    # effect off, it was never on this one
    was = directmic.worked_on(mic)
    if was and guid and was != guid.lower():
        look += f"\nthe effect last worked on this mic under another id: {was}"
    if own_mic is not None:
        try:
            look += "\n" + own_mic(guid)
        except Exception as e:  # noqa: BLE001 - the look still goes
            look += f"\n(the app's own mic: can't tell, {type(e).__name__})"
    parts.append(("a look now", look[-LOOK_KB * 1024:]))
    # (the PC's own: an x64 app on an ARM PC is told x64)
    head = [f"Onion Board {__version__}, mic set-up failed: {kind}", f"mic picked: {mic}",
            f"processor: {processor.native() or 'unknown'}",
            f"verdict: {verdict(kind, parts)}"]
    if guid and (kind == "code-9" or kind.endswith("-code-9")):
        # The admin step checked the original endpoint. A fresh lookup by
        # name can now find another one, even without a past successful setup.
        step_text = parts[0][1]
        old = re.search(r"step: (?:re)?install (\{[0-9a-fA-F-]{36}\})", step_text)
        if (old and old[1].lower() != guid.lower() and "exit code: 9" in step_text
                and f"mic check on {old[1]}: not active" in step_text):
            head[-1] += " different-endpoint"
    if kind.endswith("no-start"):   # Windows never started the step: its answer is the cause
        err = directmic.start_error
        said = f"error-{err}" if err else "no-error-given"
        head[-1] += f" admin-step-not-started-{said}"
        head.append(f"Windows couldn't start {Path(sys.executable).name} as admin: "
                    f"error {err} ({ctypes.FormatError(err).strip() if err else 'none given'})")
        try:
            parts.insert(0, ("why it didn't start", "\n".join(refusals())))
        except Exception as e:  # noqa: BLE001 - what's above still goes
            head.append(f"(the look at why failed: {type(e).__name__}: {e})")
    body = "\n".join(head) + "".join(f"\n\n##### {name}\n{text}" for name, text in parts)
    return scrub(body).encode("utf-8", "replace")[:MAX_BYTES].decode("utf-8", "ignore")


def refusals() -> list[str]:
    """What on this PC can refuse to start the app as admin: Windows' settings for it, the
    service that does it (Application Information), and what Windows' own logs say about the
    app's program this week (micdiag looks for the effect's file, not for the app)."""
    import winreg
    from engine.mic import micdiag
    uac = micdiag._key_values(winreg.HKEY_LOCAL_MACHINE,
                              r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System")
    names = ("EnableLUA", "ConsentPromptBehaviorAdmin", "ConsentPromptBehaviorUser",
             "ValidateAdminCodeSignatures", "TypeOfAdminApprovalMode")
    service = micdiag._key_values(winreg.HKEY_LOCAL_MACHINE,
                                  r"SYSTEM\CurrentControlSet\Services\Appinfo")
    start = {2: "automatic", 3: "when needed", 4: "DISABLED"}.get(service.get("Start", -1), "?")
    out = ["running as admin: " + ", ".join(f"{n} {uac.get(n, 'not set')}" for n in names)
           + f"; its service: {start}"]
    app = Path(sys.executable).name.lower()
    for channel, name in (("Microsoft-Windows-CodeIntegrity/Operational", "Code Integrity"),
                          ("Microsoft-Windows-AppLocker/EXE and DLL", "AppLocker"),
                          ("Microsoft-Windows-Windows Defender/Operational", "Defender")):
        got, why = micdiag._events(channel, f"*[System[{micdiag._RECENT}]]", 500)
        found = [e for e in got if app in e["text"].lower()]
        out.append(f"{name} log: " + (why or f"{len(found)} of {len(got)} about {app}"))
        out += [f"  {e['time']} event {e['id']}: {e['text'][:300]}" for e in found[:6]]
    return out


def verdict(kind: str, parts: list[tuple[str, str]]) -> str:
    """The one verdict on top. The admin step's, when this failure had one: it looked as
    admin or SYSTEM, into the audio engine too, which the look as the signed-in user can't
    (the two once said opposite things on top of the same log). Else the look's."""
    if _skipped(kind):
        # directmic.blocking_app: no step ran, none was due
        return "virtual-mic-skipped"
    for _name, text in parts:   # the admin step comes first
        found = re.findall(r"^.*?verdict: (.*)$", text, re.M)
        if found:
            return found[-1].strip()
    return "none"


def _post(kind: str, body: str, timeout: float = 20) -> bool:
    req = urllib.request.Request(URL, data=body.encode("utf-8"), method="POST", headers={
        "User-Agent": "OnionBoard (mic log)", "Content-Type": "text/plain; charset=utf-8",
        "X-Onion-Version": __version__, "X-Onion-Kind": kind})
    try:
        with net.urlopen(req, timeout=timeout, feature=usage.FEATURE) as r:
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001 - offline, switched off meanwhile, server down
        log.info("the mic log wasn't sent: %s", e)
        return False


def allowed(cfg) -> bool:
    """The anonymous count's own gate: the installed app, its switch on, not Offline."""
    return usage.enabled() and not usage._off(cfg)


def _first_copy(kind: str) -> bool:
    """No other copy of the app sent a log of this kind in the last SAME_S: one failure
    once sent five in the same second, each built on its own, and MAX_SENDS only counts
    within one copy. The first one leaves a mark (an empty file, made only if it isn't there
    yet) in the app's folder; its own later logs still go. A set-up whose effect didn't start
    (code-8) holds a not-running one back the same way: the app opened again after it finds
    the same mic still without it. When it can't tell, it goes."""
    folder = paths.APP_DIR
    now = int(time.time() // SAME_S)
    names = [f"{MARK}{kind}-{n}" for n in (now, now - 1)]
    same = names + [f"{MARK}code-8-{n}" for n in (now, now - 1) if kind == "not-running"]
    try:
        for old in folder.glob(f"{MARK}*"):
            if time.time() - old.stat().st_mtime > SAME_S:
                old.unlink(missing_ok=True)
        if any((folder / name).exists() for name in same if name not in _mine):
            return False
        if names[0] not in _mine:
            (folder / names[0]).touch(exist_ok=False)
            _mine.add(names[0])
    except FileExistsError:   # another copy was a moment sooner
        return False
    except OSError:
        log.debug("couldn't leave the mic log's mark", exc_info=True)
    return True


def send(cfg, kind: str, mic: str | None, still: Callable[[], bool] | None = None, *,
         guid: str | None = None,
         own_mic: Callable[[str | None], str] | None = None) -> bool:
    """Send the log of this failure, on its own thread. Whether one is on its way.
    `still`: asked once the log is built (that takes seconds); False = it works again by
    now (a mic stream restarting), and nothing goes. `own_mic`: see build."""
    global _sends
    if not allowed(cfg) or _sends >= MAX_SENDS:
        return False
    _sends += 1
    kind = kind if _KIND.fullmatch(kind or "") else "other"
    mic = mic or ""
    began = usage.times_off()

    def run():
        try:
            more: dict[str, Any] = {} if own_mic is None else {"own_mic": own_mic}
            body = build(kind, mic, guid, **more) if guid is not None else \
                build(kind, mic, **more)
            if still is not None and not still():
                log.info("the mic log wasn't sent: it works again (%s)", kind)
                return
            # building it takes seconds (Windows' event logs): the switch or Offline mode
            # can have gone off meanwhile (and on again: this one still doesn't go)
            if not allowed(cfg) or usage.times_off() != began:
                return
            if not _first_copy(kind):
                log.info("the mic log wasn't sent: another copy sent one (%s)", kind)
                return
            if _post(kind, body):
                log.info("the mic log was sent (%s)", kind)
        except Exception:  # noqa: BLE001 - only a log: the app goes on
            log.warning("couldn't send the mic log", exc_info=True)
    _spawn(run)
    return True


def _spawn(run):
    """Run `run` on its own thread without waiting for it to get going (`Thread.start`
    waits with no limit, freezing the window while a thread can't start). Tests never do:
    conftest swaps this out."""
    def body():
        threading.current_thread().name = "mic-log"
        try:
            run()
        finally:
            threadnames.over()
    _thread.start_new_thread(body, ())
