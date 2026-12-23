"""Where "Join the Discord" goes, and the GitHub issue *Report a problem* offers once a report
is sent. Both only open a page in the user's browser.

Feedback and reports themselves are typed and sent in the app (ui/kit/dialogs/
feedbackdialog.py and reportdialog.py, through online/services/messages.py)."""
from __future__ import annotations

import re
import sys
from urllib.parse import parse_qs, quote, urlsplit

from soundboard.core.upkeep.updates import REPO

# the Onion Board Discord server: chat, help, and new versions (a permanent invite)
DISCORD_URL = "https://discord.gg/FhKGaWCWHM"
ISSUE_URL = f"https://github.com/{REPO}/issues/new"
SAID_MAX = 1500   # of what they typed: a browser takes only so long an address


def windows_version() -> str:
    """Windows' version and build, "10-19045" / "11-26100" (11 from build 22000), for a
    report's form ("" off Windows)."""
    try:
        build = sys.getwindowsversion().build
    except AttributeError:
        return ""
    return f"{11 if build >= 22000 else 10}-{build}"


def mic_error(prefix: str, text: str) -> str:
    """A short code for what failed ("mic-open-80070005"): `prefix` and the error
    numbers in an audio error's text (PortAudio's, then Windows'), never the text
    itself (it can hold a device name or a path)."""
    nums = re.findall(r"(?:PaErrorCode|error) (-?\d+)", text or "")
    parts = [f"{int(n) & 0xFFFFFFFF:08X}" if abs(int(n)) > 0xFFFF else n.lstrip("-")
             for n in nums]
    return "-".join([prefix, *parts])[:60]


def problem_url(version: str, about: str = "", said: str = "", ref: str = "") -> str:
    """A new bug report. `about` ("Onion Pocket 0.2.2", an add-on or a part of the app) goes
    in the title and under the version; `said` is what they typed in the app's own form and
    `ref` that report's number."""
    body = (f"**Onion Board version:** {version}\n"
            + (f"**About:** {about}\n" if about else "")
            + (f"**Report number:** {ref}\n" if ref else "")
            + f"\n**What happened?**\n\n{said[:SAID_MAX]}\n\n"
            "**What did you expect?**\n\n")
    name, _, ver = about.rpartition(" ")
    name = name if ver[:1].isdigit() else about     # "Onion Pocket", not its version
    title = f"&title={quote(name + ': ')}" if about else ""
    return f"{ISSUE_URL}?labels=bug{title}&body={quote(body)}"


def with_words(url: str, said: str, ref: str) -> str:
    """An issue already filled in (errors.report_url), with what they typed and the
    report's number on top."""
    title, body = issue_words(url)
    if said:
        body = f"**What happened?** {said[:SAID_MAX]}\n{body}"
    body = f"**Report number:** {ref}\n{body}"
    return f"{ISSUE_URL}?labels=bug&title={quote(title)}&body={quote(body)}"


def issue_words(url: str) -> tuple[str, str]:
    """(title, body) of an issue already filled in (errors.report_url); ("", "") for none."""
    q = parse_qs(urlsplit(url).query)
    return q.get("title", [""])[0], q.get("body", [""])[0]
