"""Send feedback and Report a problem: what someone typed, sent when they press Send, to the
same server as the anonymous count (SECURITY.md lists it).

Nothing in a message says who or which PC it's from: no install ID, only the version, the
system (win11), what they typed and, if they want a reply, how to reach them. The app's log
goes only when they pressed *Send with the log*; the box shows exactly what that is
(`log_text`), with the user's name, home folder, PC name and any e-mail address taken out.

`send` waits for the server: call it, and `log_text`, off the UI thread."""
from __future__ import annotations

import json
import logging
import secrets
import urllib.request

from soundboard import __version__
from soundboard.core.diagnostics import applog
from soundboard.core.reports import usage
from soundboard.core.reports.usagetags import os_tag
from soundboard.online.network import net, netlog

log = logging.getLogger(__name__)

URL = "https://onion-board-count.onion-alien.workers.dev/v2/messages"   # (usage.ENDPOINT's)
FEATURE = net.MESSAGE   # no switch of its own (they pressed Send), but not in Offline mode
TIMEOUT_S = 20
TEXT_MAX = 4000         # the server's own limits
CONTACT_MAX = 120
LOG_BYTES = 80 * 1024
LOG_LINES = 400
_REF = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # nothing that reads like something else


def new_ref() -> str:
    """The number a message is known by, made here so sending it again can't make two."""
    return "".join(secrets.choice(_REF) for _i in range(8))


def scrub(text: str) -> str:
    from soundboard.online.services import micreport
    return micreport.scrub(applog.scrub(text))


def log_text(cfg, extra: str = "") -> str:
    """What *Send with the log* adds: the PC in a few lines, `extra` (what the place they
    came from knows), this run's last crash report and the end of the app's log."""
    def of(name: str) -> str:
        return str(getattr(cfg, name, "") or "-")
    head = [f"Onion Board {__version__}", f"Windows: {applog.windows_name()}",
            f"Mic: {of('mic_device')}", f"Headphones: {of('mon_device')}",
            f"Sounds go to: {of('route')}", f"Theme: {of('theme')}",
            f"Lite mode: {'on' if getattr(cfg, 'lite_mode', False) else 'off'}"]
    parts = ["\n".join(head)]
    if extra:
        parts.append(extra.strip())
    tail = applog.log_excerpt(LOG_LINES)
    crash = applog.recent()
    if crash:   # (it ends with the log's last lines, which are below already)
        parts.append(crash[-1].text.split("\nLast ", 1)[0].strip())
    if tail:
        parts.append("The app's log\n-------------\n" + tail)
    top, end = scrub("\n\n".join(parts[:-1])), scrub(parts[-1])
    room = max(0, LOG_BYTES - len(top.encode("utf-8")))
    end = end.encode("utf-8")[-room:].decode("utf-8", "ignore") if room else ""
    return f"{top}\n\n{end}".strip().encode("utf-8")[:LOG_BYTES].decode("utf-8", "ignore")


def send(kind: str, ref: str, text: str, *, contact: str = "", about: str = "",
         picks=(), log_: str = "") -> None:
    """One message; raises when the server didn't take it. `kind`: feedback, problem or
    micfail. A copy that never counts (from source, our own PCs) sends it marked as a test."""
    body = {"ref": ref, "kind": kind, "app": "board", "version": __version__, "os": os_tag(),
            "text": text[:TEXT_MAX], "contact": contact[:CONTACT_MAX], "about": about[:1000],
            "picks": list(picks), "log": log_, "test": not usage.enabled()}
    req = urllib.request.Request(
        URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "OnionBoard"})
    netlog.cause(FEATURE, "You pressed Send (feedback or a problem report)")
    with net.urlopen(req, timeout=TIMEOUT_S, feature=FEATURE) as r:
        r.read()
    log.info("message sent (%s)", kind)
