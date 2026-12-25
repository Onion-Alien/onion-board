"""Voicemeeter after Windows' audio restarted: its own audio engine doesn't come back by
itself, so its mics ("Voicemeeter Out B1", the one picked in Discord) send only zeros
until somebody restarts it. restart_audio() does what its menu's "Restart Audio Engine"
does, through the remote control DLL Voicemeeter installs for other programs."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger(__name__)

DLL = "VoicemeeterRemote64.dll"
_KEY = (r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
        r"\VB:Voicemeeter {17359A74-1236-5467}")
TOLD_S = 0.5   # a command sent right before logging out needs a moment to arrive


def is_its_mic(name: str | None) -> bool:
    return "voicemeeter" in (name or "").lower()


def _uninstaller() -> str:
    """The path Voicemeeter's installer left in Windows' list of apps, "" without it."""
    if sys.platform != "win32":
        return ""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _KEY) as k:
            return str(winreg.QueryValueEx(k, "UninstallString")[0])
    except OSError:
        return ""


def _dll() -> Path | None:
    """Its remote control DLL, only from a folder in Program Files."""
    said = _uninstaller().strip().strip('"')
    if not said:
        return None
    path = Path(said).parent / DLL
    homes = [Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)")
             if os.environ.get(k)]
    return path if any(path.is_relative_to(h) for h in homes) and path.is_file() else None


def _load(path: Path):
    return ctypes.WinDLL(str(path))


def restart_audio() -> bool:
    """Restart Voicemeeter's audio engine if it's running (never starts it). True when it
    was told to. Not on the UI thread."""
    path = _dll()
    if path is None:
        return False
    try:
        vm = _load(path)
        login = vm.VBVMR_Login()   # 0: running; 1: installed, not running; < 0: refused
        if login < 0:
            log.info("Voicemeeter's remote control said %s", login)
            return False
        try:
            if login != 0:
                return False
            told = vm.VBVMR_SetParameters(b"Command.Restart=1;") == 0
            time.sleep(TOLD_S)
        finally:
            vm.VBVMR_Logout()
    except (OSError, AttributeError):
        log.info("couldn't reach Voicemeeter", exc_info=True)
        return False
    log.info("told Voicemeeter to restart its audio: %s", "done" if told else "refused")
    return told
