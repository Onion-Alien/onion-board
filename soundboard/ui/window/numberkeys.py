"""Play by number (Settings → Hotkeys, off by default): hold a key, type a sound's number,
let go, and it plays, with no hotkey set on the sound. The number is the sound's place in
the category showing (its tab, picked by click, hotkey or the overlay's R), in the order
the pads are in: always 1, 2, 3... with no gaps. Or its place in All, whatever is showing
(cfg.number_all); sounds hidden from All come after the rest then. The cards and the
overlay's tiles show it.

Each digit is an ordinary hotkey (Alt+5) registered after every other one, so a key that
already does something keeps doing it. Letting go of the held key ends the number: #5
mustn't play while 56 is still being typed."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from soundboard.control.hotkeys import winkeys
from soundboard.core.community import achievements
from soundboard.core.reports import usage
from soundboard.i18n import _
from soundboard.sounds import library
from soundboard.ui.window.controller import Controller

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow

log = logging.getLogger(__name__)

DIGIT = "__digit__:"   # hotkey action prefix: this digit of a number being typed
POLL_MS = 15           # how often the held key is looked at while a number is typed
MAX_DIGITS = 5         # (more than any board has: a longer one is no sound's number)


def combos(held: str) -> dict[str, str]:
    """combo -> action for every digit with `held` ("alt", "ctrl+shift"...), {} for "".
    The number pad only with Ctrl: Alt + its digits types characters (Alt+0233), and
    with Shift they're arrows."""
    if not held:
        return {}
    rows = ("", "num ") if held == "ctrl" else ("",)
    return {f"{held}+{row}{d}": f"{DIGIT}{d}" for row in rows for d in range(10)}


class NumberKeys(Controller):
    """The numbers of one MainWindow's sounds, and the one being typed."""

    def __init__(self, mw: MainWindow):
        super().__init__(mw)
        self._order: list[str] = []        # every sound, in the board's order
        self._ids: list[str] = []          # the ones with a number: #1 first
        self._numbers: dict[str, int] = {}
        self._typed = ""
        self._watch = QTimer(self)
        self._watch.setInterval(POLL_MS)
        self._watch.timeout.connect(self._look)

    # ------------------------------------------------------------------ which is which
    def renumber(self, ids: list[str] | None = None):
        """The board's order changed (`ids`), or the category showing or what's in it, or
        numbers went on or off: tell the pads."""
        pads, cfg = self.mw.pads, self.mw.cfg
        if ids is not None:
            self._order = ids
        cat, sub = ("", "") if cfg.number_all else (cfg.category, cfg.subcategory)
        shown, rest = [], []
        for sid in self._order if cfg.number_keys else ():
            tags = pads[sid].meta.tags if sid in pads else []
            (shown if library.in_view(tags, cat, sub, cfg.hidden_from_all) else rest).append(sid)
        self._ids = shown + rest if cfg.number_all else shown
        self._numbers = {sid: n for n, sid in enumerate(self._ids, 1)}
        for sid, pad in pads.items():
            pad.set_number(self.number(sid))

    def number(self, sid: str) -> int:
        """The number that plays this sound: 0 while numbers are off, or when it isn't in
        the category they count."""
        return self._numbers.get(sid, 0)

    # ------------------------------------------------------------------ typing one
    def digit(self, action: str):
        """One of combos()'s keys was pressed."""
        self._typed += action[len(DIGIT):]
        if not self._watch.isActive():
            self._watch.start()

    def _look(self):
        parsed = winkeys.parse(f"{self.mw.cfg.number_keys or 'alt'}+0")
        want = parsed[0] if parsed else 0
        if winkeys.held_mods() & want == want:
            return
        self._watch.stop()
        typed, self._typed = self._typed, ""
        if self.mw.cfg.number_keys and self.mw.hkctl.hotkeys_on:
            self.play(typed)

    def play(self, typed: str):
        mw = self.mw
        n = int(typed) if len(typed) <= MAX_DIGITS else 0
        if not 1 <= n <= len(self._ids):
            log.info("no sound has the number typed (%d sounds)", len(self._ids))
            usage.used("number-keys-none")
            mw.playctl.cue("fail")
            mw.toast(_("There's no sound #{n}.", n=typed[:MAX_DIGITS]), "warn", key="hotkey")
            return
        log.debug("sound played by its number")
        usage.used("number-keys-played")
        achievements.played_by("hotkey", hidden=not mw.isVisible() or mw.isMinimized())
        mw.playctl.press(self._ids[n - 1])

    # ------------------------------------------------------------------ settings
    def set_held(self, held: str):
        """Settings → Hotkeys: the key to hold ("" = numbers off)."""
        mw = self.mw
        mw.cfg.number_keys = held
        log.info("play by number: %s", held or "off")
        mw._save_now()
        self.renumber()
        mw.hkctl.register_hotkeys()
        mw.tabctl.bind_tab_keys()   # (Ctrl+1... is a number now, or a tab again)

    def set_all(self, on: bool):
        """Settings → Hotkeys: number the sounds in All always, or in the open category."""
        self.mw.cfg.number_all = on
        log.info("play by number: counts %s", "All" if on else "the open category")
        self.mw._save_now()
        self.renumber()

    def takes(self, combo: str) -> bool:
        """Is `combo` one of the digits' keys?"""
        mine = {winkeys.parse(c) for c in combos(self.mw.cfg.number_keys)}
        return bool(mine) and not winkeys.from_device(combo) and winkeys.parse(combo) in mine

    def clashes(self) -> list[str]:
        """The digits' keys that already do something else (that wins)."""
        mw = self.mw
        used = [*mw.hkctl._global_combos(), *(m.hotkey for m in mw.cfg.sounds if m.hotkey)]
        return list(dict.fromkeys(c for c in used if self.takes(c)))
