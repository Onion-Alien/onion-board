"""How this copy of the app was opened, in fixed words, for a run that ends with no trace.

A run ended from outside seconds after it began looks the same whether Windows, another
program or the user opened it. exitwatch keeps this in last-run.json, and an `ended` run
is counted with it (exitwatch.ended_attrs). Only the words below: never a program's name."""
from __future__ import annotations

import logging
import os
import sys

log = logging.getLogger(__name__)

# what the program that opened the app is called -> the word for it
_PROGRAMS = {
    "explorer.exe": "explorer",   # a double-click, the Start menu, or the sign-in entry
    "svchost.exe": "task",        # Task Scheduler (or Windows opening it again)
    "taskmgr.exe": "task-manager",
    "cmd.exe": "script", "powershell.exe": "script", "pwsh.exe": "script",
    "wscript.exe": "script", "cscript.exe": "script",
}
BY = (*dict.fromkeys(_PROGRAMS.values()), "setup", "itself", "gone", "other")
HOW = ("tray", "restarted", "window")


def how(argv: list[str]) -> str:
    """Started into the tray (as with Windows), by Windows after it ended, or as usual."""
    return "tray" if "--tray" in argv else "restarted" if "--restarted" in argv else "window"


def word(name: str) -> str:
    """The word for a program's file name; "" is one that has ended since."""
    name = name.lower()
    if not name:
        return "gone"
    if name.startswith("onionboardsetup"):
        return "setup"
    if name in ("onionboard.exe", "python.exe", "pythonw.exe"):
        return "itself"
    return _PROGRAMS.get(name, "other")


def by() -> str:
    """Who opened this copy: one of BY, or "" when it can't be told."""
    if sys.platform != "win32":
        return ""
    try:
        from engine.capture.appprocs import PidTable
        table = PidTable()
        own = table.get(os.getpid())
        return word((table.get(own[0]) or (0, ""))[1]) if own else ""
    except Exception:  # noqa: BLE001 - only a detail: never in the way of a start
        log.debug("couldn't tell who opened the app", exc_info=True)
        return ""
