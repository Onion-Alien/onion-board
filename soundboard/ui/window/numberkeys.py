"""Play by number (Settings → Hotkeys, off by default): hold a key, type a sound's number,
let go, and it plays, with no hotkey set on the sound. The number is the sound's place on
the board under All, in the order the pads are in; the cards and the overlay's tiles show it.
Sounds in a category hidden from All come after the ones All shows, so All has no gaps.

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
        self._order: list[str] = []        # the sounds in the board's order
        self._ids: list[str] = []          # ...in number order: #1 first
        self._numbers: dict[str, int] = {}
        self._typed = ""
        self._watch = QTimer(self)
        self._watch.setInterval(POLL_MS)
        self._watch.timeout.connect(self._look)

    # ------------------------------------------------------------------ which is which
    def renumber(self, ids: list[str] | None = None):
        """The board's order changed (`ids`), or what All shows, or numbers went on or
        off: tell the pads."""
        pads, hidden = self.mw.pads, self.mw.cfg.hidden_from_all
        if ids is not None:
            self._order = ids
        order = self._order
        if hidden:   # (sorted keeps the board's order within each half)
            order = sorted(order, key=lambda sid: sid in pads and not library.in_view(
                pads[sid].meta.tags, "", hidden=hidden))
        self._ids = order
        self._numbers = {sid: n for n, sid in enumerate(order, 1)}
        for sid, pad in pads.items():
            pad.set_number(self.number(sid))

    def number(self, sid: str) -> int:
        """The number that plays this sound, 0 while numbers are off."""
        return self._numbers.get(sid, 0) if self.mw.cfg.number_keys else 0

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

    def takes(self, combo: str) -> bool:
        """Is `combo` one of the digits' keys?"""
        mine = {winkeys.parse(c) for c in combos(self.mw.cfg.number_keys)}
        return bool(mine) and not winkeys.from_device(combo) and winkeys.parse(combo) in mine

    def clashes(self) -> list[str]:
        """The digits' keys that already do something else (that wins)."""
        mw = self.mw
        used = [*mw.hkctl._global_combos(), *(m.hotkey for m in mw.cfg.sounds if m.hotkey)]
        return list(dict.fromkeys(c for c in used if self.takes(c)))
