"""*Enjoying Onion Board?*: a thumbs up or down, and a line of words, from people who
really use the app.

Open time doesn't count: things done do (sounds played, plus features used: a voice,
sounds added, a recording...). usage.open_tick adds what's new since its last tick, so
it only counts while the usage count is on: with it off, the answer would go nowhere, so
it's never asked. It's first asked at a start once FIRST things were done in all, on any
number of days. After that it's asked again, at most ASKS times in all, once AGAIN more
things were done and AGAIN_DAYS days went by since the last time. Once they send words
it's never asked again. Each showing counts as soon as it shows, whether they answer,
close it or quit. The card itself is ui/window/enjoycontrol.py; the answers go out with
usage.survey.

Config: enjoy_total (things done, ever), enjoy_asks (times shown), enjoy_at (enjoy_total
when last shown), enjoy_last (when, epoch seconds), enjoy_told (they sent words: never
again). enjoy_state is "done" once it was shown (what an older version reads: it never
asks again after that) and enjoy_days the per-date counts an older version kept (only
read once, to carry their count over).

A thumb down with no reason opens the uninstaller (ui/window/enjoycontrol.py), which first
marks HKCU\\Software\\OnionBoard ThumbsDownUninstall (mark_uninstall). If the uninstall goes
through, the uninstaller turns that into Goodbye, and a later install says goodbye and
offers one more chance, once (installer/OnionBoard.iss, InitializeSetup). The app
starting again (the uninstaller cancelled) takes the mark away (unmark_uninstall)."""
from __future__ import annotations

import time

try:
    import winreg
except ImportError:   # not Windows: no uninstaller, nothing to mark
    winreg = None

REG_KEY = r"Software\OnionBoard"
REG_MARK = "ThumbsDownUninstall"

FIRST = 60              # things done in all before it's first asked
AGAIN = 300             # ...then this many more before each next time
AGAIN_DAYS = 21         # ...and at least this many days since the last time
ASKS = 3                # asked at most this many times, ever
DAY = 86400.0

_seen: dict = {}        # the last totals add() was given, this run (never saved)


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _carry_over(cfg) -> None:
    """Settings from an older version: its per-date counts become the total, and a
    showing it already did counts as the first (asked again once AGAIN more are done)."""
    if not _int(cfg.enjoy_total) and isinstance(cfg.enjoy_days, dict):
        cfg.enjoy_total = sum(_int(v) for v in cfg.enjoy_days.values())
    if cfg.enjoy_state == "done" and not _int(cfg.enjoy_asks):
        cfg.enjoy_asks = 1
        cfg.enjoy_at = _int(cfg.enjoy_total)
        cfg.enjoy_last = time.time()


def _stopped(cfg) -> bool:
    return bool(cfg.enjoy_told) or _int(cfg.enjoy_asks) >= ASKS


def add(cfg, plays: int, uses: int) -> None:
    """Things done += what's new in the running totals `plays` (sounds played, ever) and
    `uses` (features used, this run). The first call of a run only notes them."""
    last = dict(_seen)
    _seen.update(plays=plays, uses=uses)
    if not last:
        return
    _carry_over(cfg)
    if _stopped(cfg):
        return
    new = max(0, plays - last.get("plays", plays)) + max(0, uses - last.get("uses", uses))
    if new:
        cfg.enjoy_total = _int(cfg.enjoy_total) + new


def due(cfg, now: float | None = None) -> bool:
    """Time to ask (at a start)?"""
    _carry_over(cfg)
    if _stopped(cfg):
        return False
    total, asks = _int(cfg.enjoy_total), _int(cfg.enjoy_asks)
    if not asks:
        return total >= FIRST
    now = time.time() if now is None else now
    try:
        last = float(cfg.enjoy_last or 0)
    except (TypeError, ValueError):
        last = 0.0
    return total - _int(cfg.enjoy_at) >= AGAIN and now - last >= AGAIN_DAYS * DAY


def asked(cfg, now: float | None = None) -> None:
    """It showed: the next time is AGAIN things and AGAIN_DAYS days away (or never)."""
    _carry_over(cfg)
    cfg.enjoy_asks = _int(cfg.enjoy_asks) + 1
    cfg.enjoy_at = _int(cfg.enjoy_total)
    cfg.enjoy_last = time.time() if now is None else now
    cfg.enjoy_state = "done"


def told(cfg) -> None:
    """They sent words: never asked again."""
    cfg.enjoy_told = True


def forget_run() -> None:
    """Tests: a fresh run."""
    _seen.clear()


def mark_uninstall() -> None:
    """The uninstaller is about to open after a thumb down: its end turns this into the
    reinstall goodbye (installer/OnionBoard.iss)."""
    if winreg is None:
        return
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as k:
            winreg.SetValueEx(k, REG_MARK, 0, winreg.REG_DWORD, 1)
    except OSError:
        pass


def unmark_uninstall() -> None:
    """Started again after that: the uninstall didn't happen, so no goodbye."""
    if winreg is None:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, REG_MARK)
    except OSError:
        pass
